#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DataMind 动作层 MCP server(DR-016)。

把动作中心暴露给任意 MCP 客户端(Claude Code / hermes / 其它 Agent):
  - list_actions       读:动作类型目录(参数 schema / 风险级)
  - invoke_action      写(唯一):保存决策记录 —— 低风险直接登记,高风险进入人工审批队列
  - get_action_status  读:跟踪动作记录及人工审批结果
  - search_docs        读:检索知识库(上传文档 + 本体概念画像,DR-210)
  - check_readiness    读:服务、数据源、图谱、certified 指标是否就绪(DR-212)

initialize 返回 instructions(DR-212),按实际开放的工具说明推荐的调用顺序。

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
环境变量:DATAMIND_URL;未设时由 DATAMIND_HOST/DATAMIND_PORT 组合(缺省 localhost:8092)。
安装包在都没有设置、本机也没有 DataMind 时改用附带的示例数据(DR-223)
"""
import json
import os
import urllib as urllib

import mcp_sample
from mcp_transport import SUPPORTED_PROTOS as SUPPORTED_PROTOS, _log, request_json, serve
from runtime_settings import _default_base as _default_base, service_url

BASE = service_url()
_SERVICE = "datamind-actions"

_ENGLISH = os.environ.get("DATAMIND_MCP_LANG") == "en"


def _text(zh: str, en: str) -> str:
    """Select a fixed template before inserting business data or upstream messages."""
    return en if _ENGLISH else zh


_DECISION_CAPTURE_NOTE = _text("当前接口仅保存决策记录，未写回业务系统（decision_capture，real_writeback=False）。",
    "Only a decision was saved. Nothing was written to the business system (decision_capture, real_writeback=False).")
# 动作结论的中文说法(DR-211):与页面词典 ui/modules/i18n.js 的 action.* 词条一致(单测锁定)
_STATUS_ZH = {"pending": "待审批", "executing": "已发出调用，尚无回执", "executed": "已完成", "denied": "已驳回",
              "failed": "未成功", "unknown": "结果未知"}
_WRITEBACK_ZH = {"written": "已写回业务系统", "not_written": "未写回业务系统", "unknown": "是否写回未知，须人工核对业务系统"}
_NEXT_ZH = {"none": "", "await_approval": "等待审批人在动作中心批准或驳回",
            "check_later": "稍后再查，不要重复发起", "reconcile": "由人核对业务系统后在动作中心处置，不要重复发起",
            "retry": "确定没有办成也没有写回，可以修正后重新发起"}


_STATUS_EN = {
    "pending": "Awaiting approval",
    "executing": "Sent, no receipt yet",
    "executed": "Completed",
    "denied": "Denied",
    "failed": "Failed",
    "unknown": "Outcome unknown"
}
_STATUS = _STATUS_EN if _ENGLISH else _STATUS_ZH
_WRITEBACK_EN = {
    "written": "Written to the business system",
    "not_written": "Not written to the business system",
    "unknown": "Unknown whether it was written; check the business system"
}
_WRITEBACK = _WRITEBACK_EN if _ENGLISH else _WRITEBACK_ZH
_NEXT_EN = {
    "await_approval": "Waiting for an approver to approve or deny it in the action center",
    "check_later": "Check again later; do not submit it again",
    "reconcile": "A person must check the business system and resolve it in the action center; do not submit it again",
    "retry": "It did not run and nothing was written; you can fix it and submit again",
    "none": ""
}
_NEXT = _NEXT_EN if _ENGLISH else _NEXT_ZH


def _outcome_fallback(record):
    """服务端没有返回 outcome(1.1.5 及更早)时按同一规则推导;须与 srv_actions.action_outcome 一致(单测锁定)。"""
    status = record.get("status")
    status = status if status in _STATUS_ZH else "unknown"
    written = record.get("real_writeback")
    if status in ("pending", "denied"):
        writeback = "not_written"
    elif status == "executing":
        writeback = "unknown"
    else:
        writeback = {True: "written", False: "not_written"}.get(written, "unknown") \
            if isinstance(written, bool) else "unknown"
    retry_safe = status == "failed" and writeback == "not_written"
    if status == "pending":
        step = "await_approval"
    elif status == "executing":
        step = "check_later"
    elif status == "unknown" or (status == "failed" and writeback == "unknown"):
        step = "reconcile"
    elif retry_safe:
        step = "retry"
    else:
        step = "none"
    return {"status": status, "mode": str(record.get("execution_mode") or "decision_capture"),
            "writeback": writeback, "retry_safe": retry_safe, "next": step}


def _outcome(record):
    o = record.get("outcome")
    if isinstance(o, dict) and o.get("status") in _STATUS_ZH and o.get("writeback") in _WRITEBACK_ZH \
            and o.get("next") in _NEXT_ZH:
        return o
    return _outcome_fallback(record)


def _outcome_line(o):
    """一行固定格式的结论:代码给智能体判断,括号里的说法给人看。"""
    line = (f"{_text('结论:', 'Outcome: ')}status={o['status']}({_STATUS[o['status']]}) · writeback={o['writeback']}"
            f"({_WRITEBACK[o['writeback']]}) · retry_safe={'true' if o.get('retry_safe') else 'false'}"
            f" · next={o['next']}")
    return line + (f"({_NEXT[o['next']]})" if _NEXT[o["next"]] else "")


_OUTCOME_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "description": _text("动作记录 id", "Action record ID")},
        "outcome": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["pending", "executing", "executed", "denied", "failed", "unknown"]},
                "mode": {"type": "string"},
                "writeback": {"type": "string", "enum": ["written", "not_written", "unknown"]},
                "retry_safe": {"type": "boolean"},
                "next": {"type": "string", "enum": ["none", "await_approval", "check_later", "reconcile", "retry"]},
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


def _structured(record, outcome=None):
    """结构化结论与文本结论共用同一个 _outcome() 结果;无有效 id 时不产出 structuredContent。"""
    rid = (record or {}).get("id")
    if not isinstance(rid, str) or not rid:
        return None
    return {"id": rid, "outcome": _outcome(record) if outcome is None else outcome}


def _result(text, is_err, structured=None):
    if structured is None:
        return text, is_err
    return _ToolResult(text, is_err, structured)


def _writeback_note(record):
    """按服务端返回的实际字段说明这条记录有没有写回业务系统,不预设「一定没写回」。"""
    mode, written = record.get("execution_mode"), record.get("real_writeback")
    if mode == "simulate":
        return _text("本次为只读试算，未写回业务系统（real_writeback=False）。",
            "Read-only trial. Nothing was written to the business system (real_writeback=False).") if written is False \
            else _text("本次为只读试算，但执行器的回执与此不符，是否写回需人工核对业务系统。",
                "The executor receipt conflicts with a read-only trial. Check the business system manually.")
    if mode == "executor":
        if written is True:
            return _text("执行器回执：已写回业务系统（real_writeback=True）。",
                "The executor confirmed a write to the business system (real_writeback=True).")
        if written is False:
            return _text("已调用执行器，回执显示未写回业务系统（real_writeback=False）。",
                "The executor confirmed no write to the business system (real_writeback=False).")
        return _text("已调用执行器，但没有拿到明确回执，无法确定是否已写回业务系统，需人工核对。",
            "The executor was called without a clear receipt. Check the business system manually.")
    if written is False:
        return _DECISION_CAPTURE_NOTE
    return _text("是否写回业务系统不明确，请以动作中心的记录为准。",
        "Write-back is uncertain. Check the record in the action center.")


def _catalog_note(execution):
    """动作目录的总体说明:有执行器时如实说哪些动作会调用执行器。"""
    execution = execution if isinstance(execution, dict) else {}
    executors = [str(x) for x in execution.get("executors") or []]
    if not executors:
        return _DECISION_CAPTURE_NOTE
    trial = {str(x) for x in execution.get("simulate_only") or []}
    writers = [x for x in executors if x not in trial]
    note = _text("以下动作配置了执行器，低风险在发起时、高风险在人工批准后调用：",
        "Low-risk actions call their executors immediately. High-risk actions wait for human approval. ")
    if writers:
        note += _text("可写回业务系统的 ", "Can write to the business system: ") + _text("、", ", ").join(writers) + _text("；", ". ")
    if trial:
        note += _text("只做试算、不写回的 ", "Read-only trials: ") + _text("、", ", ").join(sorted(trial)) + _text("；", ". ")
    return note + _text("其余动作只保存决策记录，不写回业务系统。",
        "Other actions only record decisions and do not write to the business system.")

# annotations(MCP 2025-03-26 起):向客户端声明行为提示,便于其做审批分流与
# 并发调度。按规范这些只是 hint、不构成安全边界——真正的治理(风险分级/人审
# 队列)仍在 DataMind 服务端强制执行。
TOOLS = [
    # ── 就绪检查(DR-212):本体能查、看着一切正常,数据源却读不了时,query_metric / check_sql 要到调用时才失败。
    #    一次调用把几项事实合成一个结论,先排除「环境没就绪」,再去怀疑问题本身 ──
    {
        "name": "check_readiness",
        "title": _text("检查是否就绪", "Check readiness"),
        "description": (_text("检查这套 DataMind 现在能不能回答问题:服务可达、数据源可读且有表、图谱存在且有对象、有没有可对外取数的 certified 指标。首次使用,或其他工具报不可达、查不到、返回空时先调用它。第一行是固定格式的结论 ready=true/false;每个阻断项都附处理办法,无法核实的项单独列出。",
            "Check the service, data source, tables, graph objects and certified metrics before the first question or after an empty result. The first line reports ready=true/false. Blockers include remedies and unverified checks are listed separately.")),
        "inputSchema": {"type": "object",
                        "properties": {"graph": {"type": "string", "description": _text("图谱键,缺省为示例本体", "Graph key. Defaults to the demo ontology.")}},
                        "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "list_actions",
        "title": _text("列出动作类型", "List action types"),
        "description": _text("列出本体动作类型目录:每个动作的 id、名称、作用对象、风险级(low=直接登记/high=须人审批)、参数 schema 与记录内容说明。没有配置执行器的动作只保存决策记录,不写回业务系统;配置了执行器的动作会在返回里列出,是否写回以每条记录的 real_writeback 为准。发起动作前先查询准确的参数名。",
            "Look up action IDs, names, objects, risk, parameter schemas and effects before submitting. Actions without executors only record decisions. For actions with executors check real_writeback on each record."),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "invoke_action",
        "title": _text("发起动作", "Submit an action"),
        "description": (_text("发起动作并保存决策记录,这是本服务器唯一的写路径。低风险直接登记;高风险进入人工审批队列(pending),由人在 DataMind 动作中心批准或驳回,Agent 无法审批。没有配置执行器的动作只形成决策记录,不写回业务系统;配置了执行器的动作会调用执行器,是否写回以返回的 real_writeback 为准。operator 必填(发起人姓名或工号,写入审计)。",
            "The only write tool. Low-risk decisions are recorded directly. High-risk requests stay pending until a human approves or denies them in the action center. Agents cannot approve. Actions without executors only record decisions. Check real_writeback for executor results. The audit log requires an operator.")),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action_id": {"type": "string", "description": _text("动作类型 id(见 list_actions)", "Action type ID from list_actions.")},
                "params": {"type": "object", "description": _text("动作参数,键名须与该动作的参数 schema 一致", "Parameters matching the action schema.")},
                "operator": {"type": "string", "description": _text("发起人(姓名或工号,必填,入审计)", "Required name or employee ID for the audit log.")},
                "objects": {"type": "array", "maxItems": 50, "items": {"type": "object"},
                            "description": _text("动作针对的对象,每个给出绑定表的主键,如 {\"order_id\": 12}。动作有前置条件(见 list_actions)时必填;服务端按当前数据核对状态,不满足时不会发起。", "Objects to act on, each given by the primary key of the bound table, such as {\"order_id\": 12}. Required when the action has conditions (see list_actions). The server checks their current state and refuses if a condition is not met.")},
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
        "title": _text("查询动作状态", "Get action status"),
        "description": _text("查询动作决策记录:pending(待审批)/ executing(已发出调用,尚无回执)/ executed(已完成)/ failed(未成功)/ unknown(结果未知,需人工核对)/ denied(已驳回),并返回审批意见及记录内容。结果第一行是固定格式的结论:status、writeback(written / not_written / unknown)、retry_safe、next;是否写回业务系统以 writeback 为准,executed 只表示动作已办结。",
            "Read the decision, review and effects. The first line reports status, writeback (written, not_written or unknown), retry_safe and next. Executed means completed, not necessarily written. Check unknown outcomes manually."),
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string", "description": _text("invoke_action 返回的动作记录 id", "Record ID returned by invoke_action.")}},
            "required": ["id"],
            "additionalProperties": False,
        },
        "outputSchema": _OUTCOME_SCHEMA,
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    # ── 只读语义工具(DR-055):检索概念画像、查看指标计算规则、按 certified 指标取数;不新增任何写路径 ──
    {
        "name": "search_concept",
        "title": _text("检索业务概念", "Find business concepts"),
        "description": _text("按业务词检索本体概念画像:返回命中的对象(中文名/表/定义/属性/沿已验证关系可达的邻居/绑定指标)。先用它锚定问题涉及的对象,再决定查哪个指标。",
            "Find ontology objects by business term. Inspect their names, tables, definitions, attributes, verified neighbors and metrics before choosing a metric."),
        "inputSchema": {"type": "object",
                        "properties": {"q": {"type": "string", "description": _text("业务词或问题片段", "Business term or part of a question.")},
                                       "graph": {"type": "string", "description": _text("图谱键,缺省为示例本体", "Graph key. Defaults to the demo ontology.")}},
                        "required": ["q"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "describe_metric",
        "title": _text("查看指标计算规则", "Describe a metric"),
        "description": _text("返回指标的契约计算规则(聚合/过滤/时间列/可用维度/状态/编译 SQL)。状态含义:certified=业务已确认;verified=执行核验与参照一致;candidate=未核验,不得据此作答。",
            "Inspect aggregation, filters, time column, dimensions, status and compiled SQL. Certified means business approved, verified means matched a reference, and candidate is unverified. Do not use candidates as answers."),
        "inputSchema": {"type": "object",
                        "properties": {"name": {"type": "string", "description": _text("指标名称,可用 search_concept 查询", "Metric name from search_concept.")},
                                       "graph": {"type": "string", "description": _text("图谱键,缺省为示例本体", "Graph key. Defaults to the demo ontology.")}},
                        "required": ["name"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "query_metric",
        "title": _text("按 certified 指标取数", "Query a certified metric"),
        "description": _text("按指标契约确定性编译 SQL 并只读执行(按时间粒度分桶)。只接受 certified 指标;verified/candidate 会被拒绝并说明原因——对外取数只用业务确认过的指标。",
            "Compile and run a read-only query using the metric contract and time buckets. Only certified metrics are accepted. The tool explains refusals for verified or candidate metrics."),
        "inputSchema": {"type": "object",
                        "properties": {"name": {"type": "string", "description": _text("指标名称,可用 search_concept 查询", "Metric name from search_concept.")},
                                       "graph": {"type": "string", "description": _text("图谱键,缺省为示例本体", "Graph key. Defaults to the demo ontology.")}},
                        "required": ["name"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "check_sql",
        "title": _text("执行前检查 SQL", "Check SQL before execution"),
        "description": _text("执行前按本体检查一条 SQL:只读、表在本体范围内、连接键落在已验证或人工确认的关系上、关联后的聚合不重复计数、表与列存在。只检查不执行;返回结论、原因和每个连接条件对应的关系状态。不通过时按原因改写后再提交。",
            "Check a read-only query without running it. Validate table scope, columns, verified or approved joins and duplicate counting. Review the reasons and join status before resubmitting."),
        "inputSchema": {"type": "object",
                        "properties": {"sql": {"type": "string", "description": _text("单条 SELECT / WITH 查询", "One SELECT or WITH query.")},
                                       "graph": {"type": "string", "description": _text("图谱键,缺省为当前数据库的默认本体",
                                           "Graph key. Defaults to the current database ontology.")},
                                       "tables": {"type": "array", "items": {"type": "string"}, "description": _text("可选:进一步限定可读的表", "Optional additional restriction on readable tables.")}},
                        "required": ["sql"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    # ── 知识库检索(DR-210):上传文档与本体概念画像分块后按 BM25 检索,结果带出处 ──
    {
        "name": "search_docs",
        "title": _text("检索知识库", "Search the knowledge base"),
        "description": _text("在知识库里检索制度、设计文档、口径说明等文字依据,返回最相关的片段及出处(文件 · 章节)。智能体模式下只检索该智能体勾选的文档和本体概念;否则检索全部上传文档和指定图谱的概念。引用时写明出处。",
            "Find policy, design and metric excerpts with file and section references. Agent mode limits results to selected documents and concepts. Otherwise search uploaded documents and the selected graph. Cite the source."),
        "inputSchema": {"type": "object",
                        "properties": {"q": {"type": "string", "description": _text("要找的内容,业务词或问题片段", "Business term or part of a question.")},
                                       "limit": {"type": "integer", "description": _text("返回片段数,1–10,缺省 5", "Number of excerpts from 1 to 10. Defaults to 5.")},
                                       "graph": {"type": "string", "description": _text("图谱键,缺省为示例本体;智能体模式下忽略",
                                           "Graph key. Defaults to the demo ontology. Ignored in agent mode.")},
                                       "agent": {"type": "string", "description": _text("智能体 id,只检索它的知识库;智能体模式下由服务固定",
                                           "Restrict search to this agent's knowledge base. Fixed in agent mode.")}},
                        "required": ["q"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
]


def _http(method, path, payload=None):
    if mcp_sample.SAMPLE.active(BASE):              # DR-223 没有连接部署时用随包附带的示例数据
        return mcp_sample.SAMPLE.request(method, path, payload)
    return request_json(_SERVICE, BASE + path, method, payload, 15)


def call_tool(name, args, http=None):
    """→ (text, is_error)。http(method, path, payload)→(data, err) 缺省走 DATAMIND_URL;
    工作台试聊在进程内调用时传入自己的实现,工具语义与 MCP 客户端看到的完全一致。"""
    req = http or _http
    if not isinstance(args, dict):
        return _text("工具参数必须为 JSON 对象", "Tool arguments must be a JSON object"), True
    if name == "list_actions":
        d, err = req("GET", "/api/actions")
        if err: return err, True
        out = [_text("动作类型 {} 个 · 待审批 {} · 已完成 {}",
            "Action types: {} · Pending: {} · Completed: {}").format(len(d.get('types', [])),
            d.get('pending', 0),
            d.get('executed', 0)),
               _catalog_note(d.get("execution")), ""]
        for t in d.get("types", []):
            ps = "; ".join(f"{p['name']}({p['cn']}{_text(',必填', ', required') if p.get('required') else ''}"
                           + (_text(",可选值:{}", ", options: {}").format('/'.join(p['options'])) if p.get("options") else "") + ")"
                           for p in t.get("params", []))
            out.append(_text("- id={} 「{}」 对象:{} 风险:{}({})\n  参数:{}\n  说明:{}",
                "- id={} \"{}\" Object: {} Risk: {} ({})\n  Parameters: {}\n  Description: {}").format(t['id'],
                t['cn'],
                t.get('object','-'),
                t.get('risk'),
                _text('高风险,须人审批', 'high risk, human approval required') if t.get('risk')=='high' else _text('低风险,直接登记', 'low risk, recorded directly'),
                ps,
                t.get('desc','')))
            if t.get("preconditions"):
                out.append(_text("  对象须满足:{}。发起时在 objects 里给出 {} 的主键", "  Conditions: {}. Give the primary keys of {} in objects.").format(
                    "; ".join(" ".join([c["col"], c["op"], json.dumps(c["value"], ensure_ascii=False) if "value" in c else ""]).strip()
                              for c in t["preconditions"]), t.get("object_table")))
        return "\n".join(out), False
    if name == "invoke_action":
        action_id = str(args.get("action_id") or "").strip()
        if not action_id: return _text("参数 action_id 必填", "action_id is required"), True
        operator = str(args.get("operator") or "").strip()
        if not operator: return _text("参数 operator 必填", "operator is required"), True
        params = args.get("params", {})
        if not isinstance(params, dict):
            return _text("动作 params 必须为 JSON 对象", "Action params must be a JSON object"), True
        payload = {"action_id": action_id, "params": params,
                   "operator": operator}
        if args.get("objects") is not None:
            payload["objects"] = args["objects"]
        d, err = req("POST", "/api/action/invoke", payload)
        if err: return _text("发起失败:{}", "Submission failed: {}").format(err), True
        o = _outcome(d)
        status = o["status"]
        structured = _structured(d, o)
        if status == "pending":
            text = (_outcome_line(o) + _text("\n已提交,记录 id={}:该动作为高风险,已进入人工审批队列,须由人在 DataMind 动作中心批准或驳回。可用 get_action_status 跟踪。批准之前只保存了决策记录，未写回业务系统。",
                "\nSubmitted record id={}. A human must approve or deny this high-risk request in the DataMind action center. Track it with get_action_status. Until approval only the decision is recorded. Nothing has been written to the business system.").format(d['id']))
            return _result(text, False, structured)
        result = d.get("result") if isinstance(d.get("result"), dict) else {}
        detail = str(result.get("summary") or result.get("violation") or result.get("error") or "")[:300]
        if d.get("ok") is False or status in ("failed", "unknown", "executing"):
            # 服务端说没有成功:不能回一句「已保存」了事,要让调用方知道这次动作没有办成
            text = (_outcome_line(o) + _text("\n动作没有成功,记录 id={}。",
                "\nAction did not complete successfully, record id={}. ").format(d.get('id'))
                    + (_text("说明:{}。", "Details: {}. ").format(detail) if detail else "") + _writeback_note(d)
                    + ("" if o["retry_safe"] else _text("请勿重复发起,先由人核对业务系统。",
                        " Do not submit again. Have a person check the business system first.")))
            return _result(text, True, structured)
        text = (_outcome_line(o) + _text("\n已保存动作决策记录并写入审计日志,记录 id={}。",
            "\nDecision saved and audited, record id={}. ").format(d['id'])
                + (_text("执行器结论:{}。", "Executor result: {}. ").format(detail) if detail else "") + _writeback_note(d))
        return _result(text, False, structured)
    if name == "get_action_status":
        action_id = str(args.get("id") or "").strip()
        if not action_id: return _text("参数 id 必填", "id is required"), True
        d, err = req("GET", "/api/action/log")
        if err: return err, True
        it = next((x for x in d.get("items", []) if x.get("id") == action_id), None)
        if not it:
            if d.get("truncated"):
                return (_text("未在最近的动作记录中找到 {}:接口只返回最近 200 条已了结记录(及全部未了结记录),该记录可能在最近 200 条之外,请在 DataMind 动作中心核对。",
                    "Record {} was not found among open records and the latest 200 closed records. Check the DataMind action center for older records.").format(action_id)), True
            return _text("未找到动作记录 {}", "Action record {} not found").format(action_id), True
        o = _outcome(it)
        status = o["status"]
        lines = [_outcome_line(o),
                 _text("动作「{}」 发起人:{} 时间:{}", "Action \"{}\" Operator: {} Time: {}").format(it.get('action_cn'), it.get('operator'), it.get('ts')),
                 _text("尚未批准，目前只保存了决策记录，未写回业务系统。",
                     "Not approved. Only the decision was recorded. Nothing was written to the business system.") if status in ("pending", "denied") else _writeback_note(it)]
        if it.get("approver"):
            lines.append(_text("审批人:{}", "Reviewer: {}").format(it['approver']) + (_text(" 意见:{}", " Comment: {}").format(it['approve_comment']) if it.get("approve_comment") else ""))
        if it.get("effects"):
            lines.append(_text("记录内容:", "Recorded effects: ") + " / ".join(it["effects"]))
        result = it.get("result") if isinstance(it.get("result"), dict) else {}
        detail = str(result.get("summary") or result.get("violation") or result.get("error") or "")[:300]
        if detail:
            lines.append(_text("执行器说明:", "Executor details: ") + detail)
        if status == "pending":
            lines.append(_text("仍在等待人工审批(Agent 无法批准,请等待或提醒审批人)。",
                "Awaiting human approval. Agents cannot approve. Wait or contact the reviewer."))
        elif status == "executing":
            lines.append(_text("调用已发出、回执未到,请稍后再查;不要重复发起。",
                "No receipt yet. Check later and do not submit again."))
        elif status == "unknown":
            lines.append(_text("无法确定是否已执行,须由人核对业务系统后在动作中心处置;不要重复发起。",
                "Outcome unknown. A person must check the business system and resolve it in the action center. Do not submit again."))
        elif status == "failed":
            lines.append(_text("这次动作没有成功。", "The action failed."))
        structured = _structured(it, o)
        text = "\n".join(lines)
        return _result(text, False, structured)
    if name == "search_concept":
        from urllib.parse import quote
        q = str(args.get("q") or "").strip()
        if not q: return _text("参数 q 必填", "q is required"), True
        g = quote(str(args.get("graph") or "demo"))
        d, err = req("GET", f"/api/ont/profile?graph={g}&q={quote(q)}" + _text("", "&lang=en"))
        if err: return err, True
        if not d.get("hits"): return _text("未命中任何概念;换一个业务词或先列出图谱对象。",
            "No concepts matched. Try another business term or list graph objects first."), False
        return "\n\n".join(d.get("rendered") or []), False
    if name in ("describe_metric", "query_metric"):
        from urllib.parse import quote
        metric_name = str(args.get("name") or "").strip()
        if not metric_name: return _text("参数 name 必填", "name is required"), True
        g, n = quote(str(args.get("graph") or "demo")), quote(metric_name)
        d, err = req("GET", f"/api/metric/contract?graph={g}&name={n}" + _text("", "&lang=en"))
        if err: return err, True
        m = d.get("metric") or {}
        st = m.get("status") or "candidate"
        if name == "describe_metric":
            lines = [_text("指标「{}」 状态:{} 分层:{} 绑定表:{}",
                "Metric \"{}\" Status: {} Layer: {} Table: {}").format(m.get('name'), st, d.get('layer'), m.get('table') or '-')]
            if d.get("caliber"): lines.append(_text("计算规则:", "Calculation: ") + d["caliber"])
            if d.get("compiled_sql"): lines.append("SQL:" + d["compiled_sql"])
            ad = d.get("allowed_dimensions") or {}
            if ad:
                related = [str(o["object"]) + (f'（{o["role"]}）' if o.get("role") else "")
                           for o in ad.get("objects") or []]
                lines.append(_text("可下钻:", "Drill down: ") + _text("、", ", ").join(ad.get("columns") or []) + _text(" | 关联对象:", " | Related objects: ") + _text("、", ", ").join(related))
            if st != "certified": lines.append(_text("提示:该计算规则尚未经业务确认(certified),对外作答请注明。",
                "This calculation is not certified by the business. Disclose that limitation when reporting it."))
            return "\n".join(lines), False
        if st != "certified":
            return _text("拒绝取数:指标「{}」状态为 {},只有 certified 指标可对外取数;请先在 DataMind 由业务确认计算规则。",
                "Refused to query metric \"{}\" with status {}. Only certified metrics can be reported. Ask the business owner to confirm the calculation in DataMind.").format(m.get('name'), st), True
        d2, err = req("GET", f"/api/metric/quick?graph={g}&name={n}" + _text("", "&lang=en"))
        if err: return err, True
        data = d2.get("data") if isinstance(d2.get("data"), dict) else {}
        rows = data.get("rows") or []
        head = [_text("指标「{}」 单位:{} 计算规则:{} SQL:{}",
            "Metric \"{}\" Unit: {} Calculation: {} SQL: {}").format(d2.get('metric'),
            d2.get('unit') or '-',
            d2.get('agg_note'),
            d2.get('sql'))]
        shown = rows[:_ROWS_SHOWN]
        # DR-212 截断要说出来:只给前几行时,调用方不能把它当完整结果去排名或求总数
        partial = data.get("truncated") is True or len(rows) > len(shown)
        count = (_text("返回 {} 行", "Returned {} rows").format(len(rows)) + (_text("以上(服务端已截断)", " or more (server truncated)") if data.get("truncated") is True else "")
                 + (_text(",下面只列前 {} 行", ", showing only the first {} rows").format(len(shown)) if len(rows) > len(shown) else ""))
        tail = [f"{count} · truncated={'true' if partial else 'false'}"
                + (_text(";结果不完整,不能据此给出排名、总数或「全部」类结论",
                    ". Partial results cannot support rankings, totals or exhaustive claims.") if partial else "")]
        return "\n".join(head + [json.dumps(r, ensure_ascii=False) for r in shown] + tail), False
    if name == "check_readiness":
        return _render_readiness(readiness(req, str(args.get("graph") or "demo")))
    if name == "check_sql":
        sql = str(args.get("sql") or "").strip()
        if not sql: return _text("参数 sql 必填", "sql is required"), True
        payload = {"sql": sql}
        if args.get("graph"): payload["graphs"] = [str(args["graph"])]
        if isinstance(args.get("tables"), list): payload["tables"] = [str(t) for t in args["tables"]]
        d, err = req("POST", "/api/ont/check", payload)
        if err: return _text("检查失败:{}", "Check failed: {}").format(err), True
        joins = "; ".join(f"{j['left']} = {j['right']}({j.get('relation') or _text('未经验证', 'unverified')})" for j in d.get("joins") or [])
        lines = [_text("通过", "Passed") if d.get("ok") else _text("不通过:", "Failed: ") + (d.get("reason") or _text("原因未知", "Unknown reason"))]
        if d.get("tables"): lines.append(_text("读到的表:", "Tables read: ") + _text("、", ", ").join(d["tables"]))
        if joins: lines.append(_text("连接条件:", "Join conditions: ") + joins)
        return "\n".join(lines), False
    if name == "search_docs":
        from urllib.parse import quote
        q = str(args.get("q") or "").strip()
        if not q: return _text("参数 q 必填", "q is required"), True
        agent = str(args.get("agent") or "").strip()
        path = f"/api/knowledge/search?q={quote(q)}&limit={_limit(args.get('limit'))}"
        if agent: path += "&agent=" + quote(agent)
        elif args.get("graph"): path += "&graph=" + quote(str(args["graph"]))
        d, err = req("GET", path + _text("", "&lang=en"))
        if err: return err, True
        return d.get("rendered") or _text("知识库里没有找到相关内容。", "No relevant knowledge base entries found."), False
    return _text("未知工具:{}", "Unknown tool: {}").format(name), True


_ROWS_SHOWN = 60


def readiness(req, graph):
    """把几项互不相关的事实合成一个结论 → dict。

    blockers:确定无法回答问题的原因,每条带处理办法;unverified:探查本身失败、无法确认的项;
    limits:不妨碍问答、但会让某个工具用不了的情况。各项为 None 表示没有查到。
    ready = 没有 blockers 也没有 unverified:查不清楚的不能报成就绪。
    """
    out: dict = {"ready": False, "graph": graph, "service": None, "data_source": None, "graph_found": None,
                 "objects": None, "certified_metrics": None, "blockers": [], "unverified": [], "limits": []}
    _d, err = req("GET", "/api/health")
    if err:
        out["service"] = False
        out["blockers"].append(_text("DataMind 服务不可用:{}。确认服务已启动、DATAMIND_URL 指向它",
            "DataMind unavailable: {}. Check that the service is running and DATAMIND_URL points to it.").format(err))
        return out                      # 服务不可达时其余几项一定查不到,不再逐条报
    out["service"] = True
    d, err = req("GET", "/api/db/check")
    if err:
        out["data_source"] = False
        out["blockers"].append(_text("数据源读不了:{}。check_sql 和 query_metric 都无法执行;请在 DataMind 检查当前数据源的连接和文件权限",
            "Cannot read the data source: {}. check_sql and query_metric cannot run. Check the connection and file permissions in DataMind.").format(err))
    else:
        tables = d.get("tables") if isinstance(d, dict) else None
        out["data_source"] = isinstance(tables, int) and tables > 0
        if not out["data_source"]:
            out["blockers"].append(_text("数据源里没有数据表。请在 DataMind 上传数据或切换到有数据的数据源",
                "No tables found. Upload data or switch to a populated source in DataMind."))
    graphs, err = req("GET", "/api/graphs")
    if err or not isinstance(graphs, list):
        out["unverified"].append(_text("图谱列表读取失败,无法确认图谱「{}」:{}",
            "Cannot verify graph \"{}\" because the graph list could not be read: {}").format(graph, err or _text('返回格式不对', 'invalid response format')))
    else:
        row = next((g for g in graphs if isinstance(g, dict) and g.get("id") == graph), None)
        out["graph_found"] = row is not None and row.get("available") is not False
        if row is None:
            out["blockers"].append(_text("图谱「{}」不存在或不属于当前数据源。先在 DataMind 构建本体,或换成当前数据源下的图谱键",
                "Graph \"{}\" is missing or belongs to another source. Build the ontology or choose a graph for this source.").format(graph))
        elif row.get("available") is False:
            out["blockers"].append(_text("图谱「{}」暂时无法读取:{}", "Cannot read graph \"{}\": {}").format(graph, row.get('error') or _text('文件损坏或无权限', 'damaged file or permission denied')))
        else:
            nodes = row.get("nodes")
            out["objects"] = nodes if isinstance(nodes, int) else None
            if nodes == 0:
                out["blockers"].append(_text("图谱「{}」里没有对象,search_concept 什么也查不到。请先完成构建",
                    "Graph \"{}\" has no objects for search_concept. Finish building it first.").format(graph))
    from urllib.parse import quote
    layers, err = req("GET", "/api/metrics?graph=" + quote(graph))
    if err or not isinstance(layers, dict):
        out["unverified"].append(_text("指标列表读取失败:{}", "Cannot read the metric list: {}").format(err or _text('返回格式不对', 'invalid response format')))
    else:
        certified = sum(1 for entries in layers.values() if isinstance(entries, list)
                        for m in entries if isinstance(m, dict) and m.get("status") == "certified")
        out["certified_metrics"] = certified
        if certified == 0:
            out["limits"].append(_text("没有 certified 指标:query_metric 无法取数;describe_metric 仍可查看规则,计算规则须由业务在 DataMind 确认",
                "No certified metrics. query_metric cannot retrieve data. Inspect rules with describe_metric and ask the business owner to confirm them in DataMind."))
    out["ready"] = not out["blockers"] and not out["unverified"]
    return out


def _render_readiness(r):
    def flag(v):
        return _text("未知", "unknown") if v is None else (_text("是", "yes") if v else _text("否", "no"))
    lines = [_text("结论:ready={}", "Outcome: ready={}").format('true' if r['ready'] else 'false')
             + (_text("(可以开始问数)", " (ready for questions)") if r["ready"] else
                _text("(阻断 {} 项、无法核实 {} 项,先处理再提问)",
                    " ({} blockers, {} unverified checks. Resolve them first.)").format(len(r['blockers']), len(r['unverified']))),
             _text("服务可达:{} · 数据源可读:{} · 图谱「{}」存在:{}",
                 "Service reachable: {} · Data source readable: {} · Graph \"{}\" exists: {}").format(flag(r['service']),
                 flag(r['data_source']),
                 r['graph'],
                 flag(r['graph_found']))
             + (_text("(对象 {} 个)", " ({} objects)").format(r['objects']) if r["objects"] is not None else "")
             + _text(" · certified 指标:", " · Certified metrics: ") + (_text("未知", "unknown") if r["certified_metrics"] is None else _text("{} 个", "{}").format(r['certified_metrics']))]
    lines += [_text("阻断:", "Blocker: ") + b for b in r["blockers"]]
    lines += [_text("无法核实:", "Unverified: ") + u for u in r["unverified"]]
    lines += [_text("限制:", "Limit: ") + x for x in r["limits"]]
    return "\n".join(lines), not r["ready"]


_INSTRUCTION_STEPS = (
    ("check_readiness", _text("首次使用,或其他工具报不可达、查不到、返回空时,先用 check_readiness 确认服务、数据源、图谱和指标是否就绪;空结果更常见的原因是环境没就绪,不是问题没理解。",
        "Start with check_readiness on first use or after empty results or connection failures. Verify service, source, graph and metric readiness.")),
    ("search_concept", _text("用 search_concept 把问题里的业务词对到本体对象,不要凭字面猜表名。",
        "Use search_concept to match business terms to ontology objects instead of guessing tables.")),
    ("describe_metric", _text("回答指标类问题前用 describe_metric 看计算规则和状态:certified 才能对外给数,verified 和 candidate 只能注明后参考。",
        "Check definitions and status with describe_metric. Report only certified numbers. Label verified or candidate information as provisional.")),
    ("query_metric", _text("取数用 query_metric(只接受 certified 指标)。结果带 truncated 标记,截断时不能据此给排名或总数。",
        "Use query_metric for certified metrics. If truncated, do not infer rankings or totals.")),
    ("check_sql", _text("自己写的 SQL 先用 check_sql 检查,通过前不要当作可执行的答案。",
        "Validate SQL with check_sql before presenting it as executable.")),
    ("search_docs", _text("需要制度、口径说明等文字依据时用 search_docs,引用写明出处。",
        "Use search_docs for policies or definitions and cite the source.")),
    ("invoke_action", _text("动作:先 list_actions 查准参数,再 invoke_action 发起(唯一的写操作;高风险进入人工审批,你不能批准),用 get_action_status 跟踪。结果第一行是结论,按其中的 next 行事;next 不是 retry 时不要重复发起。",
        "Check parameters with list_actions before invoke_action, the only write. High-risk actions require human approval. Agents cannot approve. Track with get_action_status and follow next. Never resubmit unless next=retry.")),
)


def instructions(names):
    """按实际开放的工具生成 initialize 的 instructions(DR-212),不提没开放的工具。"""
    names = set(names)
    steps = [text for tool, text in _INSTRUCTION_STEPS if tool in names]
    if not steps:
        return ""
    head = (_text("DataMind 把业务问题对到企业本体(对象、已验证的关系、指标计算规则)上,再按确认过的规则取数。推荐顺序:",
        "DataMind maps questions to ontology objects, verified relationships and metric rules before retrieving data. Recommended order:"))
    tail = _text("这里没有浏览原始库表的工具:问题经由本体回答。",
        "Answer through the ontology. Raw tables cannot be browsed here. ") + (
        _text("除 invoke_action 外所有工具都只读。",
            "All tools except invoke_action are read-only.") if "invoke_action" in names else _text("所有工具都只读。", "All tools are read-only."))
    return head + "\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1)) + "\n" + tail


def _limit(value):
    try:
        return max(1, min(int(value), 10))
    except (TypeError, ValueError):
        return 5


# ── 智能体模式(DR-210):设置 DATAMIND_AGENT 后只开放该智能体的工具,图谱固定 ──
_GRAPH_ARG_TOOLS = ("check_readiness", "search_concept", "describe_metric", "query_metric", "check_sql")


def agent_profile(agent_id, http=None, attempts=3, wait=1.0):
    """读取智能体的工具白名单与图谱。读不到时返回 (None, 原因),调用方须拒绝开放任何工具。"""
    import time
    from urllib.parse import quote
    err = ""
    for i in range(attempts):
        d, err = (http or _http)("GET", f"/api/studio/agents/{quote(agent_id)}/profile")
        if not err and isinstance(d, dict) and isinstance(d.get("tools"), list) and d.get("graph"):
            return d, ""
        err = err or _text("智能体配置不完整", "Incomplete agent configuration")
        if i + 1 < attempts:
            time.sleep(wait)
    return None, err


def scoped(profile):
    """→ (tools, call_tool):只含白名单工具;图谱参数与知识库强制为该智能体的。
    profile 为 None 时不开放任何工具(失败即关闭),调用时说明原因。"""
    if profile is None:
        def refuse(name, args):
            return _text("智能体配置读取失败，本服务未开放任何工具。请确认 DataMind 正在运行且 DATAMIND_AGENT 正确，然后重启 MCP 服务。",
                "No tools available. Check DataMind and DATAMIND_AGENT, then restart the MCP server."), True
        return [], refuse
    allowed = [t for t in TOOLS if t["name"] in set(profile["tools"])]
    names = {t["name"] for t in allowed}

    def call(name, args):
        if name not in names:
            return _text("工具 {} 未对该智能体开放。", "Tool {} is not available to this agent.").format(name), True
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
        serve(_SERVICE, _text("DataMind 动作层", "DataMind Actions"), TOOLS, mcp_sample.with_notice(call_tool, english=_ENGLISH), instructions(t["name"] for t in TOOLS))
        return
    profile, err = agent_profile(agent_id)
    if profile is None:
        _log(_text("智能体 {} 配置读取失败({}),不开放任何工具",
            "Agent {} configuration failed ({}). No tools available.").format(agent_id, err))
    tools, call = scoped(profile)
    serve(_SERVICE, _text("DataMind 智能体 ", "DataMind Agent ") + ((profile or {}).get("name") or agent_id), tools, call,
          instructions(t["name"] for t in tools))


if __name__ == "__main__":
    _log(_text("datamind-actions MCP server 启动 · BASE=",
        "Starting datamind-actions MCP server · BASE=") + BASE)
    main()
