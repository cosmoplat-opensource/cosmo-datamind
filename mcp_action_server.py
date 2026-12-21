#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DataMind 动作层 MCP server(DR-016)。

把动作中心暴露给任意 MCP 客户端(Claude Code / hermes / 其它 Agent):
  - list_actions       读:动作类型目录(参数 schema / 风险级)
  - invoke_action      写(唯一):保存决策记录 —— 低风险直接登记,高风险进入人工审批队列
  - get_action_status  读:跟踪动作记录及人工审批结果
  - search_docs        读:检索知识库(上传文档 + 本体概念画像,DR-210)

设置 DATAMIND_AGENT=<智能体 id> 时进入智能体模式(DR-210):启动时向 DataMind 读取该智能体的
工具白名单与图谱,只列出、只接受白名单内的工具,图谱参数和知识库固定为该智能体的;读取失败时
不开放任何工具。

没有配置执行器的动作只保存决策记录(decision_capture),不写回业务系统;此时 executed
表示决策已登记,不表示设备动作或业务修改已执行。部署方为动作配置了执行器时,低风险动作
在发起时、高风险动作在批准后调用执行器;是否写回一律以服务端返回的 real_writeback 为准,
本文件的说明文字按每次返回的实际字段生成,不写死。

治理语义全部保留在 DataMind 服务端(单一实现):参数校验、风险分级、审批队列、
决策捕获审计。审批(approve/deny)**故意不暴露**为工具 —— 批准是人的专属入口
(动作中心页面),外部 Agent 接入即自动继承"只能提议改变,不能批准改变"的规范。

传输:MCP stdio(逐行 JSON-RPC 2.0)。日志走 stderr,stdout 只出协议消息。
配置示例(Claude Code): claude mcp add datamind-actions -- python3 <本文件绝对路径>
环境变量:DATAMIND_URL;未设时由 DATAMIND_HOST/DATAMIND_PORT 组合(缺省 localhost:8092)
"""
import json
import os
import urllib as urllib

from mcp_transport import SUPPORTED_PROTOS as SUPPORTED_PROTOS, _log, request_json, serve
from runtime_settings import _default_base as _default_base, service_url

BASE = service_url()
_SERVICE = "datamind-actions"

_DECISION_CAPTURE_NOTE = "当前接口仅保存决策记录，未写回业务系统（decision_capture，real_writeback=False）。"
_STATUS_CN = {"pending": "待人工审批", "executing": "已发出调用，尚无回执", "executed": "已登记", "denied": "已驳回",
              "failed": "执行失败", "unknown": "结果未知"}
_OUTCOME_NEXT = {
    "pending": "wait_for_approval",
    "executing": "check_status",
    "executed": "none",
    "denied": "none",
    "failed": "review_failure",
    "unknown": "manual_verify",
}
_OUTCOME_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "description": "动作记录 id"},
        "outcome": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["pending", "executing", "executed", "denied", "failed", "unknown"]},
                "mode": {"type": "string", "enum": ["decision_capture", "simulate", "executor"]},
                "writeback": {"type": ["boolean", "null"]},
                "retry_safe": {"type": "boolean"},
                "next": {"type": "string"},
            },
            "required": ["status", "mode", "writeback", "retry_safe", "next"],
            "additionalProperties": False,
        },
    },
    "required": ["id", "outcome"],
    "additionalProperties": False,
}


class _ToolResult(tuple):
    """兼容旧调用方的 3 元返回:仍可 `text, is_err = call_tool(...)` 解包。"""

    __slots__ = ()

    def __new__(cls, text, is_error, structured=None):
        return tuple.__new__(cls, (text, is_error, structured))

    def __iter__(self):
        yield self[0]
        yield self[1]


def _outcome(record):
    """唯一的动作结论真相源:structuredContent 与文本结论都基于此结果,避免两处各算一遍。"""
    r = record if isinstance(record, dict) else {}
    status = r.get("status") or "unknown"
    mode = r.get("execution_mode") or "decision_capture"
    writeback = r.get("real_writeback")
    # 只有明确失败且明确未写回时才可重试;unknown/executing/pending 等一律不安全。
    retry_safe = status == "failed" and writeback is False
    return {
        "status": status,
        "mode": mode,
        "writeback": writeback,
        "retry_safe": retry_safe,
        "next": _OUTCOME_NEXT.get(status, "manual_verify"),
    }


def _structured(record, outcome=None):
    rid = (record or {}).get("id")
    if not isinstance(rid, str) or not rid:
        return None
    return {"id": rid, "outcome": _outcome(record) if outcome is None else outcome}


def _outcome_note(outcome):
    """把 outcome 值映射回 _writeback_note 认识的记录字段,确保文本与结构化同源。"""
    return {
        "status": outcome["status"],
        "execution_mode": outcome["mode"],
        "real_writeback": outcome["writeback"],
    }


def _result(text, is_err, structured=None):
    if structured is None:
        return text, is_err
    return _ToolResult(text, is_err, structured)


def _writeback_note(record):
    """按服务端返回的实际字段说明这条记录有没有写回业务系统,不预设「一定没写回」。"""
    mode, written = record.get("execution_mode"), record.get("real_writeback")
    if mode == "simulate":
        return "本次为只读试算，未写回业务系统（real_writeback=False）。" if written is False \
            else "本次为只读试算，但执行器的回执与此不符，是否写回需人工核对业务系统。"
    if mode == "executor":
        if written is True:
            return "执行器回执：已写回业务系统（real_writeback=True）。"
        if written is False:
            return "已调用执行器，回执显示未写回业务系统（real_writeback=False）。"
        return "已调用执行器，但没有拿到明确回执，无法确定是否已写回业务系统，需人工核对。"
    if written is False:
        return _DECISION_CAPTURE_NOTE
    return "是否写回业务系统不明确，请以动作中心的记录为准。"


def _catalog_note(execution):
    """动作目录的总体说明:有执行器时如实说哪些动作会调用执行器。"""
    execution = execution if isinstance(execution, dict) else {}
    executors = [str(x) for x in execution.get("executors") or []]
    if not executors:
        return _DECISION_CAPTURE_NOTE
    trial = {str(x) for x in execution.get("simulate_only") or []}
    writers = [x for x in executors if x not in trial]
    note = "以下动作配置了执行器，低风险在发起时、高风险在人工批准后调用："
    if writers:
        note += "可写回业务系统的 " + "、".join(writers) + "；"
    if trial:
        note += "只做试算、不写回的 " + "、".join(sorted(trial)) + "；"
    return note + "其余动作只保存决策记录，不写回业务系统。"

# annotations(MCP 2025-03-26 起):向客户端声明行为提示,便于其做审批分流与
# 并发调度。按规范这些只是 hint、不构成安全边界——真正的治理(风险分级/人审
# 队列)仍在 DataMind 服务端强制执行。
TOOLS = [
    {
        "name": "list_actions",
        "title": "列出动作类型",
        "description": "列出本体动作类型目录:每个动作的 id、名称、作用对象、风险级(low=直接登记/high=须人审批)、参数 schema 与记录内容说明。没有配置执行器的动作只保存决策记录,不写回业务系统;配置了执行器的动作会在返回里列出,是否写回以每条记录的 real_writeback 为准。发起动作前先查询准确的参数名。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "invoke_action",
        "title": "发起动作",
        "description": ("发起动作并保存决策记录,这是本服务器唯一的写路径。低风险直接登记;"
                        "高风险进入人工审批队列(pending),由人在 DataMind 动作中心批准或驳回,"
                        "Agent 无法审批。没有配置执行器的动作只形成决策记录,不写回业务系统;"
                        "配置了执行器的动作会调用执行器,是否写回以返回的 real_writeback 为准。"
                        "operator 必填(发起人姓名或工号,写入审计)。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action_id": {"type": "string", "description": "动作类型 id(见 list_actions)"},
                "params": {"type": "object", "description": "动作参数,键名须与该动作的参数 schema 一致"},
                "operator": {"type": "string", "description": "发起人(姓名或工号,必填,入审计)"},
            },
            "required": ["action_id", "params", "operator"],
            "additionalProperties": False,
        },
        "outputSchema": _OUTCOME_SCHEMA,
        # 只新增记录/入队,不改写不删除,故非破坏性;重复发起会产生两条动作记录,故非幂等
        "annotations": {"readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "get_action_status",
        "title": "查询动作状态",
        "description": "查询动作决策记录:pending(待人批)/ executing(已发出调用,尚无回执)/ executed(已登记)/ failed(执行失败)/ unknown(结果未知,需人工核对)/ denied(被驳回),并返回审批意见及记录内容。是否写回业务系统以记录的 real_writeback 为准;没有配置执行器时 executed 只表示决策已登记。",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string", "description": "invoke_action 返回的动作记录 id"}},
            "required": ["id"],
            "additionalProperties": False,
        },
        "outputSchema": _OUTCOME_SCHEMA,
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    # ── 只读语义工具(DR-055):检索概念画像、查看指标计算规则、按 certified 指标取数;不新增任何写路径 ──
    {
        "name": "search_concept",
        "title": "检索业务概念",
        "description": "按业务词检索本体概念画像:返回命中的对象(中文名/表/定义/属性/沿已验证关系可达的邻居/绑定指标)。先用它锚定问题涉及的对象,再决定查哪个指标。",
        "inputSchema": {"type": "object",
                        "properties": {"q": {"type": "string", "description": "业务词或问题片段"},
                                       "graph": {"type": "string", "description": "图谱键,缺省为示例本体"}},
                        "required": ["q"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "describe_metric",
        "title": "查看指标计算规则",
        "description": "返回指标的契约计算规则(聚合/过滤/时间列/可用维度/状态/编译 SQL)。状态含义:certified=业务已确认;verified=执行核验与参照一致;candidate=未核验,不得据此作答。",
        "inputSchema": {"type": "object",
                        "properties": {"name": {"type": "string", "description": "指标名称,可用 search_concept 查询"},
                                       "graph": {"type": "string", "description": "图谱键,缺省为示例本体"}},
                        "required": ["name"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "query_metric",
        "title": "按 certified 指标取数",
        "description": "按指标契约确定性编译 SQL 并只读执行(按时间粒度分桶)。只接受 certified 指标;verified/candidate 会被拒绝并说明原因——对外取数只用业务确认过的指标。",
        "inputSchema": {"type": "object",
                        "properties": {"name": {"type": "string", "description": "指标名称,可用 search_concept 查询"},
                                       "graph": {"type": "string", "description": "图谱键,缺省为示例本体"}},
                        "required": ["name"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "check_sql",
        "title": "执行前检查 SQL",
        "description": "执行前按本体检查一条 SQL:只读、表在本体范围内、连接键落在已验证或人工确认的关系上、关联后的聚合不重复计数、表与列存在。只检查不执行;返回结论、原因和每个连接条件对应的关系状态。不通过时按原因改写后再提交。",
        "inputSchema": {"type": "object",
                        "properties": {"sql": {"type": "string", "description": "单条 SELECT / WITH 查询"},
                                       "graph": {"type": "string", "description": "图谱键,缺省为当前数据库的默认本体"},
                                       "tables": {"type": "array", "items": {"type": "string"}, "description": "可选:进一步限定可读的表"}},
                        "required": ["sql"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    # ── 知识库检索(DR-210):上传文档与本体概念画像分块后按 BM25 检索,结果带出处 ──
    {
        "name": "search_docs",
        "title": "检索知识库",
        "description": "在知识库里检索制度、设计文档、口径说明等文字依据,返回最相关的片段及出处(文件 · 章节)。智能体模式下只检索该智能体勾选的文档和本体概念;否则检索全部上传文档和指定图谱的概念。引用时写明出处。",
        "inputSchema": {"type": "object",
                        "properties": {"q": {"type": "string", "description": "要找的内容,业务词或问题片段"},
                                       "limit": {"type": "integer", "description": "返回片段数,1–10,缺省 5"},
                                       "graph": {"type": "string", "description": "图谱键,缺省为示例本体;智能体模式下忽略"},
                                       "agent": {"type": "string", "description": "智能体 id,只检索它的知识库;智能体模式下由服务固定"}},
                        "required": ["q"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
]


def _http(method, path, payload=None):
    return request_json(_SERVICE, BASE + path, method, payload, 15)


def call_tool(name, args, http=None):
    """→ (text, is_error)。http(method, path, payload)→(data, err) 缺省走 DATAMIND_URL;
    工作台试聊在进程内调用时传入自己的实现,工具语义与 MCP 客户端看到的完全一致。"""
    req = http or _http
    if not isinstance(args, dict):
        return "工具参数必须为 JSON 对象", True
    if name == "list_actions":
        d, err = req("GET", "/api/actions")
        if err: return err, True
        out = [f"动作类型 {len(d.get('types', []))} 个 · 待人批 {d.get('pending', 0)} · 已登记 {d.get('executed', 0)}",
               _catalog_note(d.get("execution")), ""]
        for t in d.get("types", []):
            ps = "; ".join(f"{p['name']}({p['cn']}{',必填' if p.get('required') else ''}"
                           + (f",可选值:{'/'.join(p['options'])}" if p.get("options") else "") + ")"
                           for p in t.get("params", []))
            out.append(f"- id={t['id']} 「{t['cn']}」 对象:{t.get('object','-')} 风险:{t.get('risk')}"
                       f"({'高风险,须人审批' if t.get('risk')=='high' else '低风险,直接登记'})\n  参数:{ps}\n  说明:{t.get('desc','')}")
        return "\n".join(out), False
    if name == "invoke_action":
        action_id = str(args.get("action_id") or "").strip()
        if not action_id: return "参数 action_id 必填", True
        operator = str(args.get("operator") or "").strip()
        if not operator: return "参数 operator 必填", True
        params = args.get("params", {})
        if not isinstance(params, dict):
            return "动作 params 必须为 JSON 对象", True
        payload = {"action_id": action_id, "params": params,
                   "operator": operator}
        d, err = req("POST", "/api/action/invoke", payload)
        if err: return f"发起失败:{err}", True
        status = d.get("status", "unknown")
        outcome = _outcome(d)
        structured = _structured(d, outcome)
        status = outcome["status"]
        if status == "pending":
            text = (f"已提交,记录 id={d['id']},状态={status}:该动作为高风险,已进入人工审批队列,"
                    f"须由人在 DataMind 动作中心批准或驳回。可用 get_action_status 跟踪。"
                    "批准之前只保存了决策记录，未写回业务系统。")
            return _result(text, False, structured)
        result = d.get("result") if isinstance(d.get("result"), dict) else {}
        detail = str(result.get("summary") or result.get("violation") or result.get("error") or "")[:300]
        if d.get("ok") is False or status in ("failed", "unknown", "executing"):
            # 服务端说没有成功:不能回一句「已保存」了事,要让调用方知道这次动作没有办成
            text = (f"动作没有成功,记录 id={d.get('id')},状态={status}({_STATUS_CN.get(status, '未知状态')})。"
                    + (f"说明:{detail}。" if detail else "") + _writeback_note(_outcome_note(outcome))
                    + ("结果未知时请勿重复发起,先由人核对业务系统。" if status != "failed" else ""))
            return _result(text, True, structured)
        text = (f"已保存动作决策记录并写入审计日志,记录 id={d['id']},状态={status}。"
                + (f"执行器结论:{detail}。" if detail else "") + _writeback_note(_outcome_note(outcome)))
        return _result(text, False, structured)
    if name == "get_action_status":
        action_id = str(args.get("id") or "").strip()
        if not action_id: return "参数 id 必填", True
        d, err = req("GET", "/api/action/log")
        if err: return err, True
        it = next((x for x in d.get("items", []) if x.get("id") == action_id), None)
        if not it:
            if d.get("truncated"):
                return (f"未在最近的动作记录中找到 {action_id}:接口只返回最近 200 条已了结记录"
                        "(及全部未了结记录),该记录可能在最近 200 条之外,请在 DataMind 动作中心核对。"), True
            return f"未找到动作记录 {action_id}", True
        outcome = _outcome(it)
        status = outcome["status"]
        lines = [f"动作「{it.get('action_cn')}」 状态:{status}({_STATUS_CN.get(status, '未知状态')}) "
                 f"发起人:{it.get('operator')} 时间:{it.get('ts')}",
                 "尚未批准，目前只保存了决策记录，未写回业务系统。" if status in ("pending", "denied") else _writeback_note(_outcome_note(outcome))]
        if it.get("approver"):
            lines.append(f"审批人:{it['approver']}" + (f" 意见:{it['approve_comment']}" if it.get("approve_comment") else ""))
        if it.get("effects"):
            lines.append("记录内容:" + " / ".join(it["effects"]))
        result = it.get("result") if isinstance(it.get("result"), dict) else {}
        detail = str(result.get("summary") or result.get("violation") or result.get("error") or "")[:300]
        if detail:
            lines.append("执行器说明:" + detail)
        if status == "pending":
            lines.append("仍在等待人工审批(Agent 无法批准,请等待或提醒审批人)。")
        elif status == "executing":
            lines.append("调用已发出、回执未到,请稍后再查;不要重复发起。")
        elif status == "unknown":
            lines.append("无法确定是否已执行,须由人核对业务系统后在动作中心处置;不要重复发起。")
        elif status == "failed":
            lines.append("这次动作没有成功。")
        structured = _structured(it, outcome)
        text = "\n".join(lines)
        return _result(text, False, structured)
    if name == "search_concept":
        from urllib.parse import quote
        q = str(args.get("q") or "").strip()
        if not q: return "参数 q 必填", True
        g = quote(str(args.get("graph") or "demo"))
        d, err = req("GET", f"/api/ont/profile?graph={g}&q={quote(q)}")
        if err: return err, True
        if not d.get("hits"): return "未命中任何概念;换一个业务词或先列出图谱对象。", False
        return "\n\n".join(d.get("rendered") or []), False
    if name in ("describe_metric", "query_metric"):
        from urllib.parse import quote
        metric_name = str(args.get("name") or "").strip()
        if not metric_name: return "参数 name 必填", True
        g, n = quote(str(args.get("graph") or "demo")), quote(metric_name)
        d, err = req("GET", f"/api/metric/contract?graph={g}&name={n}")
        if err: return err, True
        m = d.get("metric") or {}
        st = m.get("status") or "candidate"
        if name == "describe_metric":
            lines = [f"指标「{m.get('name')}」 状态:{st} 分层:{d.get('layer')} 绑定表:{m.get('table') or '-'}"]
            if d.get("caliber"): lines.append("计算规则:" + d["caliber"])
            if d.get("compiled_sql"): lines.append("SQL:" + d["compiled_sql"])
            ad = d.get("allowed_dimensions") or {}
            if ad:
                related = [str(o["object"]) + (f'（{o["role"]}）' if o.get("role") else "")
                           for o in ad.get("objects") or []]
                lines.append("可下钻:" + "、".join(ad.get("columns") or []) + " | 关联对象:" + "、".join(related))
            if st != "certified": lines.append("提示:该计算规则尚未经业务确认(certified),对外作答请注明。")
            return "\n".join(lines), False
        if st != "certified":
            return f"拒绝取数:指标「{m.get('name')}」状态为 {st},只有 certified 指标可对外取数;请先在 DataMind 由业务确认计算规则。", True
        d2, err = req("GET", f"/api/metric/quick?graph={g}&name={n}")
        if err: return err, True
        rows = d2.get("data", {}).get("rows") or []
        head = [f"指标「{d2.get('metric')}」 单位:{d2.get('unit') or '-'} 计算规则:{d2.get('agg_note')} SQL:{d2.get('sql')}"]
        return "\n".join(head + [json.dumps(r, ensure_ascii=False) for r in rows[:60]]), False
    if name == "check_sql":
        sql = str(args.get("sql") or "").strip()
        if not sql: return "参数 sql 必填", True
        payload = {"sql": sql}
        if args.get("graph"): payload["graphs"] = [str(args["graph"])]
        if isinstance(args.get("tables"), list): payload["tables"] = [str(t) for t in args["tables"]]
        d, err = req("POST", "/api/ont/check", payload)
        if err: return f"检查失败:{err}", True
        joins = "; ".join(f"{j['left']} = {j['right']}({j.get('relation') or '未经验证'})" for j in d.get("joins") or [])
        lines = ["通过" if d.get("ok") else "不通过:" + (d.get("reason") or "原因未知")]
        if d.get("tables"): lines.append("读到的表:" + "、".join(d["tables"]))
        if joins: lines.append("连接条件:" + joins)
        return "\n".join(lines), False
    if name == "search_docs":
        from urllib.parse import quote
        q = str(args.get("q") or "").strip()
        if not q: return "参数 q 必填", True
        agent = str(args.get("agent") or "").strip()
        path = f"/api/knowledge/search?q={quote(q)}&limit={_limit(args.get('limit'))}"
        if agent: path += "&agent=" + quote(agent)
        elif args.get("graph"): path += "&graph=" + quote(str(args["graph"]))
        d, err = req("GET", path)
        if err: return err, True
        return d.get("rendered") or "知识库里没有找到相关内容。", False
    return f"未知工具:{name}", True


def _limit(value):
    try:
        return max(1, min(int(value), 10))
    except (TypeError, ValueError):
        return 5


# ── 智能体模式(DR-210):设置 DATAMIND_AGENT 后只开放该智能体的工具,图谱固定 ──
_GRAPH_ARG_TOOLS = ("search_concept", "describe_metric", "query_metric", "check_sql")


def agent_profile(agent_id, http=None, attempts=3, wait=1.0):
    """读取智能体的工具白名单与图谱。读不到时返回 (None, 原因),调用方须拒绝开放任何工具。"""
    import time
    from urllib.parse import quote
    err = ""
    for i in range(attempts):
        d, err = (http or _http)("GET", f"/api/studio/agents/{quote(agent_id)}/profile")
        if not err and isinstance(d, dict) and isinstance(d.get("tools"), list) and d.get("graph"):
            return d, ""
        err = err or "智能体配置不完整"
        if i + 1 < attempts:
            time.sleep(wait)
    return None, err


def scoped(profile):
    """→ (tools, call_tool):只含白名单工具;图谱参数与知识库强制为该智能体的。
    profile 为 None 时不开放任何工具(失败即关闭),调用时说明原因。"""
    if profile is None:
        def refuse(name, args):
            return "智能体配置读取失败，本服务未开放任何工具。请确认 DataMind 正在运行且 DATAMIND_AGENT 正确，然后重启 MCP 服务。", True
        return [], refuse
    allowed = [t for t in TOOLS if t["name"] in set(profile["tools"])]
    names = {t["name"] for t in allowed}

    def call(name, args):
        if name not in names:
            return f"工具 {name} 未对该智能体开放。", True
        if not isinstance(args, dict):
            return call_tool(name, args)
        args = dict(args)
        if name in _GRAPH_ARG_TOOLS:
            args["graph"] = profile["graph"]
        if name == "search_docs":
            args["agent"] = profile["id"]
        return call_tool(name, args)
    return allowed, call


def main():
    agent_id = (os.environ.get("DATAMIND_AGENT") or "").strip()
    if not agent_id:
        serve(_SERVICE, "DataMind 动作层", TOOLS, call_tool)
        return
    profile, err = agent_profile(agent_id)
    if profile is None:
        _log(f"智能体 {agent_id} 配置读取失败({err}),不开放任何工具")
    tools, call = scoped(profile)
    serve(_SERVICE, "DataMind 智能体 " + ((profile or {}).get("name") or agent_id), tools, call)


if __name__ == "__main__":
    _log("datamind-actions MCP server 启动 · BASE=" + BASE)
    main()
