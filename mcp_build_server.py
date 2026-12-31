#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DataMind 本体半自动构建 MCP server(DR-058)。

把「本体构建」暴露给任意 MCP 客户端(Claude Code / hermes / 其它 Agent):
  - list_build_sources  读:可构建的数据源(内置库/上传库/已连接库 + 证据资产)
  - list_build_skills   读:内置/自定义构建技能(注入 prompt 的建模方法)
  - list_built_graphs   读:历史构建产物(对象/关系/verified 计数与验收结果)
  - start_build         写(唯一):发起一次半自动构建,立即返回 job id
  - get_build / wait_build  读:跟踪构建作业(过程事件/汇总/验收结果)
  - get_quality         读:对产物重跑确定性验收(pass/review/fail)
  - review_queue        读:人审队列(candidate/语义存疑等待人处理)

治理边界与动作层 MCP(DR-016)同一哲学,刻意不暴露三类工具:
  1. 没有任何能把关系置为 verified/asserted 的工具 —— verified 只来自服务端
     数据裁决的可回放证据,asserted 只能由人在 DataMind 本体评审页授予;
  2. 没有任何能把指标置为 certified 的工具 —— 计算规则的业务确认只能由人完成;
  3. 没有删除图谱的工具 —— 删除在 UI 有确认流,Agent 侧不开放。
外部 Agent 接入即自动继承「只能发起构建与阅读结论,不能改写结论状态」的规范。

传输:MCP stdio(逐行 JSON-RPC 2.0),协议处理与 mcp_action_server 同构。
日志走 stderr,stdout 只出协议消息。
配置示例(Claude Code): claude mcp add datamind-build -- python3 <本文件绝对路径>
环境变量:DATAMIND_URL;未设时由 DATAMIND_HOST/DATAMIND_PORT 组合(缺省 localhost:8092)。
DATAMIND_MCP_LANG=en 时工具说明和固定文字用英文(DR-238),业务名称、状态码和服务端报错保留原文

构建耗时以分钟计,不能在一次工具调用里同步等完:start_build 返回 job id,
Agent 用 get_build 轮询或 wait_build 阻塞等待(单次至多 120s,可反复调用)。
构建作业由 DataMind 服务端持有(DR-101):本进程退出不影响构建,作业号在另一个进程里同样可查。
"""
import math
import os
import re
import time
import urllib.parse

from mcp_transport import SUPPORTED_PROTOS as SUPPORTED_PROTOS, _log, request_json, serve
from runtime_settings import _default_base as _default_base, service_url

BASE = service_url()
_SERVICE = "datamind-build"

_ENGLISH = os.environ.get("DATAMIND_MCP_LANG") == "en"


def _text(zh: str, en: str) -> str:
    """先选固定文字的语言,再填入业务数据和服务端消息(与 mcp_action_server 相同)。"""
    return en if _ENGLISH else zh



_WAIT_CAP_SECONDS = 120            # 单次 wait_build 的阻塞上限,超过让 Agent 再调
_EVENTS_KEPT = 200                 # 每作业留存的过程事件条数(只保留最近,防长跑撑爆内存)


QUALITY_TEXT: dict = {"pass": _text("通过", "passed"), "review": _text("待复核", "needs review"),
                      "fail": _text("不通过", "failed")}

_DECISION_NOTE = _text(
    "关系/指标状态只由服务端数据裁决与人工评审产生:"
    "verified 需可回放数据证据,asserted/certified 只能由人在 DataMind 界面授予,"
    "本服务器不提供改写状态的工具。",
    "Relation and metric status comes only from checks against the data and from human review. "
    "verified needs data evidence that can be replayed; asserted and certified can only be granted by a person in DataMind. "
    "This server has no tool that changes a status.")


def _caller_headers():
    """宿主经环境变量给出的调用上下文(DR-104):限定的数据来源、调用方、请求号,原样带给 DataMind。
    ATH 适配层用它把智能体限定在用户授权的数据来源上,并让构建记录能与适配层的审计日志对上。"""
    out = {}
    for var, header in (("DATAMIND_SOURCE", "X-DataMind-Source"), ("DATAMIND_ACTOR", "X-DataMind-Actor"),
                        ("DATAMIND_REQUEST_ID", "X-Request-Id")):
        v = "".join(ch for ch in (os.environ.get(var) or "") if ch.isprintable() and ch not in "\r\n")[:120]
        if v:
            out[header] = v
    return out


def _http(method, path, payload=None, timeout=20):
    return request_json(_SERVICE, BASE + path, method, payload, timeout, _caller_headers())


# ── 构建作业(由 DataMind 服务端持有,DR-101)────────────────────────────
# 作业不放在本进程里:本服务器经 stdio 运行,宿主随时可能结束它(每个请求起一个进程的桥接也是如此)。
# 构建交给服务端的 /api/build/jobs,这里只提交、查询;本进程退出不影响构建,作业号在别的进程里同样可查。
def start_job(payload):
    """向服务端提交构建;返回 (job_id, 错误或 None)。payload 已由调用方校验。"""
    d, err = _http("POST", "/api/build/jobs", payload, timeout=30)
    if err:
        return None, err
    return (d or {}).get("job_id"), None


def _fetch_job(job_id, wait=0, seen=None):
    """读取服务端作业并整理成渲染用的记录;返回 (job, 错误或 None)。
    seen 为上一次的记录:只取它之后的事件并接着累积。服务端在「没有新事件」时才真正等待,
    每次都从头取会立即返回,等待就成了不停发请求(DR-251)。"""
    after = seen["next"] if seen else 0
    q = "?after=%d" % after + ("&wait=%d" % wait if wait else "")
    d, err = _http("GET", "/api/build/jobs/" + urllib.parse.quote(job_id, safe="") + q, timeout=max(20, wait + 10))
    if err:
        return None, err
    job: dict = seen or {"events": [], "summary": None, "stats": None, "quality": None,
                         "graph_key": None, "name": None, "method": None, "error": None, "done": False}
    events = d.get("events") or []
    job.update(status=d.get("state") or "running", elapsed=d.get("elapsed") or 0, next=after + len(events))
    for ev in events:
        _record_event(job, ev)
    if job["status"] in ("cancelled", "interrupted"):
        # 已取消、服务重启时中断:都没有产物可确认,按失败报给 Agent,原因用服务端给的说明
        job["status"], job["error"] = "error", d.get("error") or job["error"] or _text("构建未完成", "The build did not finish")
    if job["status"] == "error" and not job["error"]:
        job["error"] = d.get("error") or _text("构建未完成", "The build did not finish")
    if job["status"] == "done" and not job["done"]:
        # DR-056 同规:必须有 done 事件才算完成;状态与事件不一致时按失败处理
        job["status"], job["error"] = "error", _text("构建数据流在完成前结束(未收到 done 事件),产物未确认", "The build stream ended before completion (no done event), so the result is not confirmed")
    return job, None


def _record_event(job, ev):
    if not isinstance(ev, dict):
        return
    kind = ev.get("type")
    if kind == "step":
        job["events"].append("· %s%s" % (ev.get("step", "?"),
                                         (" · " + str(ev.get("info", "")))[:200] if ev.get("info") else ""))
    elif kind in ("log", "status"):
        job["events"].append("  " + str(ev.get("text", ""))[:300])
    elif kind == "error":
        job["error"] = str(ev.get("error", _text("构建失败", "Build failed")))
    elif kind == "done":
        job["done"] = True
        job["summary"] = ev.get("summary")
        job["stats"] = ev.get("stats")
        job["quality"] = ev.get("quality")
        job["graph_key"] = ev.get("graph_key")
        job["name"] = ev.get("name")
        job["method"] = ev.get("method")
    del job["events"][:-_EVENTS_KEPT]


def _render_job(job_id, job, err):
    if job is None:
        return _text("未找到构建作业 %s:%s(作业记录在 DataMind 服务端,服务重启后需重新发起构建)",
                     "Build job %s not found: %s (jobs are kept by the DataMind server; start the build again if the server was restarted)"
                     ) % (job_id, err), True
    if job["status"] == "running":
        tail = job["events"][-5:]
        return (_text("构建进行中 · 已用时 %ds · 过程事件 %d 条(最近):\n%s\n用 get_build 或 wait_build 继续跟踪。",
                      "Build running · %ds elapsed · %d events (latest):\n%s\nCall get_build or wait_build to keep following it.")
                % (int(job["elapsed"]), len(job["events"]),
                   "\n".join(tail) if tail else _text("(尚无事件)", "(no events yet)"))), False
    if job["status"] == "error":
        return (_text("构建失败:%s\n过程尾部:\n%s", "Build failed: %s\nLast events:\n%s")
                % (job["error"], "\n".join(job["events"][-5:]) or _text("(无事件)", "(no events)"))), True
    s = job["stats"] or {}
    q = job["quality"] or {}
    lines = [_text("构建完成 · 图谱 key=%s 「%s」 · 方法:%s", 'Build finished · graph key=%s "%s" · method: %s')
             % (job["graph_key"], job.get("name") or "-", job.get("method") or "-")]
    lines.append(_text("对象 %s · 关系 %s · verified %s · 验收:%s", "Objects %s · relations %s · verified %s · quality: %s")
                 % (s.get("objects", "-"), s.get("links", "-"), s.get("verified", "-"),
                    QUALITY_TEXT.get(q.get("result"), q.get("result") or "-")))
    if q.get("summary"):
        lines.append(_text("验收摘要:阻断 %s · 待审 %s", "Quality summary: blocking %s · to review %s")
                     % (q["summary"].get("blocking_issues", "-"), q["summary"].get("review_items", "-")))
    if job["summary"]:
        lines.append(_text("说明:", "Summary: ") + str(job["summary"])[:600])
    lines.append(_text("关系状态 verified/candidate 由服务端数据裁决产生;", "The server decides verified or candidate from the data. ") + _DECISION_NOTE)
    lines.append(_text("可用 review_queue 查看待人审项,get_quality 复跑验收。", "Use review_queue to see items waiting for review, and get_quality to run the quality checks again."))
    return "\n".join(lines), False


# ── 只读渲染(纯函数,便于单测)─────────────────────────────────────────
def _render_sources(d):
    srcs = d.get("sources") or []
    bound = _caller_headers().get("X-DataMind-Source")
    if bound:  # 宿主把调用方限定在一个数据来源上(DR-104):别的来源连名字也不列出
        srcs = [s for s in srcs if str(s.get("id")) == bound]
    lines = [_text("数据源 %d 个 · 证据资产 %d 项", "Data sources: %d · evidence files: %d") % (len(srcs), len(d.get("assets") or []))]
    for s in srcs:
        lines.append(_text("- id=%s 「%s」 %s · 表 %s · %s", '- id=%s "%s" %s · tables %s · %s')
                     % (s.get("id"), s.get("name"), s.get("kind", "-"),
                        s.get("tables", "-"), _text("就绪", "ready") if s.get("ready") else _text("不可用", "not available")))
    usable = [a for a in (d.get("assets") or []) if a.get("usable")]
    if d.get("assets"):
        lines.append(_text("可作为证据文本注入构建的资产 %d 项:%s", "Files that can be used as evidence in a build: %d (%s)")
                     % (len(usable), _text("、", ", ").join(a["name"] for a in usable[:6]) or _text("(无)", "none")))
    lines.append(_text("start_build 的 source 参数取上面的 id,缺省 uploads(上传库)。", "Use an id above as the source argument of start_build. The default is uploads (uploaded tables)."))
    return "\n".join(lines), False


def _render_skills(skills):
    if not isinstance(skills, list) or not skills:
        return _text("暂无构建技能(本仓内置 ontology-semi-auto 应始终可见;若缺失请检查 skills_seed/)",
                     "No build skills found (the built-in ontology-semi-auto should always be listed; check skills_seed/ if it is missing)"), True
    lines = [_text("构建技能 %d 个(start_build 的 skills 传 name 列表):", "Build skills: %d (pass their names as the skills argument of start_build):") % len(skills)]
    for s in skills:
        lines.append("- %s%s: %s"
                     % (s.get("name"), _text("(内置)", " (built-in)") if s.get("builtin") else _text("(自定义)", " (custom)"),
                        str(s.get("desc", ""))[:120]))
    return "\n".join(lines), False


def _render_built(graphs):
    if not isinstance(graphs, list) or not graphs:
        return _text("尚无构建产物;用 start_build 发起第一次构建。", "No ontology has been built yet. Use start_build to start the first one."), False
    lines = [_text("已构建本体 %d 张(按时间倒序):", "Built ontologies: %d (newest first):") % len(graphs)]
    for g in graphs:
        lines.append(_text("- %s 「%s」 对象 %s · 关系 %s · verified %s · 验收:%s · %s轮 · %s",
                           '- %s "%s" objects %s · relations %s · verified %s · quality: %s · rounds: %s · %s')
                     % (g.get("key"), g.get("name"), g.get("objects"), g.get("links"),
                        g.get("verified"), QUALITY_TEXT.get(g.get("quality_result"), g.get("quality_result")),
                        g.get("rounds", 0), g.get("ts", "")))
    lines.append(_text("迭代已有本体时,start_build 传 base_graph=<key>;只增补与升级,不删除既有结论。", "To extend an existing ontology, pass base_graph=<key> to start_build. It only adds and upgrades; existing conclusions are not removed."))
    return "\n".join(lines), False


def _render_quality(q):
    result = q.get("result") or q.get("gate")
    summary = q.get("summary") or {}
    lines = [_text("验收结果:%s", "Quality result: %s") % QUALITY_TEXT.get(result, result or "-"),
             _text("阻断问题 %s · 待复核 %s · 已核验 verified 关系 %s",
                   "Blocking issues %s · to review %s · verified relations checked %s")
             % (summary.get("blocking_issues", "-"), summary.get("review_items", "-"),
                summary.get("verified_checked", "-"))]
    for item in (q.get("blocking_issues") or [])[:5]:
        lines.append("✗ [%s] %s → %s" % (item.get("type"), item.get("desc"), item.get("fix", ""))[:220])
    for item in (q.get("review_queue") or [])[:5]:
        lines.append("? [%s] %s" % (item.get("type"), str(item.get("desc"))[:160]))
    cq = q.get("cq") or {}
    if cq is not None and not cq.get("provided"):
        lines.append(_text("验收问题:未提供——覆盖率未知,不冒充已验收。", "Acceptance questions: none provided, so coverage is unknown and this must not be reported as accepted."))
    lines.append(_DECISION_NOTE)
    return "\n".join(lines), False


def _render_review(d):
    counts = d.get("counts") or {}
    lines = [_text("图谱 %s · 关系 %d 条:待人审 %d · 已确认 %d · 已否决 %d · 语义争议 %d · 候选对象 %d",
                   "Graph %s · %d relations: waiting for review %d · confirmed %d · rejected %d · disputed meaning %d · candidate objects %d")
             % (d.get("graph"), counts.get("total", 0), counts.get("pending", 0),
                counts.get("approved", 0), counts.get("rejected", 0),
                counts.get("disputed", 0), counts.get("obj_candidate", 0))]
    pending = [r for r in (d.get("rows") or []) if r.get("pending")]
    for r in pending[:8]:
        lines.append(_text("- %s(%s) —%s→ %s(%s) · status=%s semantic=%s · 重叠 %s",
                           "- %s (%s) -%s-> %s (%s) · status=%s semantic=%s · overlap %s")
                     % (r.get("sn"), r.get("s"), r.get("verb"), r.get("tn"), r.get("t"),
                        r.get("status"), r.get("semantic"), r.get("overlap")))
    if len(pending) > 8:
        lines.append(_text("…另有 %d 条待人审(完整清单在 DataMind「本体评审」页)",
                           "%d more waiting for review (the full list is on the Ontology review page in DataMind)") % (len(pending) - 8))
    lines.append(_text("确认/否决须由人在 DataMind 本体评审页操作;",
                       "A person confirms or rejects relations on the Ontology review page in DataMind. ") + _DECISION_NOTE)
    return "\n".join(lines), False


_START_SCHEMA = {
    "type": "object",
    "properties": {
        "q": {"type": "string", "description": _text("建模诉求(建什么本体、覆盖哪些业务,越具体越好)", "What to model: which ontology and which business areas it covers. Be specific.")},
        "source": {"type": "string", "description": _text("数据源 id(list_build_sources 里取),缺省 uploads", "Data source id from list_build_sources. Defaults to uploads.")},
        "name": {"type": "string", "description": _text("目标本体名称(可选)", "Name for the ontology (optional).")},
        "skills": {"type": "array", "items": {"type": "string"},
                   "description": _text("构建技能 name 列表(可选,缺省不注入技能)", "Names of build skills (optional; none are used by default).")},
        "cqs": {"type": "array", "items": {"type": "string"},
                "description": _text("验收问题列表(可选;作为构建后的盲测题,不进提议环节)", "Acceptance questions (optional). They test the result after the build and are not shown to the model that proposes it.")},
        "stability": {"type": "boolean",
                      "description": _text("二次独立生成量化一致性(可选;构建耗时约翻倍)", "Generate a second time independently and measure agreement (optional; roughly doubles the build time).")},
        "base_graph": {"type": "string",
                       "description": _text("在本体上迭代的基础本体 key(可选,仅限 built_* 产物)", "Key of the ontology to extend (optional; built_* graphs only).")},
        "references": {"type": "object",
                       "description": _text("行业/本体标准参照配置(可选;不传沿用服务端默认)", "Industry or ontology standards to refer to (optional; the server default applies when omitted).")},
    },
    "required": ["q"],
    "additionalProperties": False,
}

TOOLS = [
    {"name": "list_build_sources", "title": _text("列出可构建数据源", "List build sources"),
     "description": _text("列出可用于本体构建的数据源(内置库/上传库/已连接库)与可作为证据文本的资产。发起构建前用它确认 source id 与数据就绪状态。", "List the data sources an ontology can be built from (main database, uploaded tables, connected databases) and the files usable as text evidence. Call it before a build to get the source id and check that the data is ready."),
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "list_build_skills", "title": _text("列出构建技能", "List build skills"),
     "description": _text("列出内置与自定义的本体构建技能(建模方法论,注入构建提议环节)。start_build 的 skills 参数传这里的 name。", "List built-in and custom build skills. A skill is a modeling method given to the model when it proposes objects and relations. Pass the names as the skills argument of start_build."),
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "list_built_graphs", "title": _text("列出构建产物", "List built ontologies"),
     "description": _text("列出历史构建的本体图谱:对象/关系/verified 计数、确定性验收结果与构建轮次。迭代构建时把 base_graph 设为对应 key。", "List ontologies built so far, with counts of objects, relations and verified relations, the rule-based quality result and the number of build rounds. To extend one, set base_graph to its key."),
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "start_build", "title": _text("发起本体构建", "Start an ontology build"),
     "description": _text(
                     "发起一次半自动本体构建并立即返回作业 id。流程:LLM 只提议对象与关系,"
                     "服务端用真实数据裁决(取值重叠/父键唯一/命名证据),确定性验收后落盘;"
                     "LLM 离线时自动回退纯数据驱动。用 get_build/wait_build 跟踪。"
                     "构建耗时通常 2-10 分钟。重复发起会产生新图谱(非幂等)。",
                     "Start a semi-automatic ontology build and return a job id at once. The model only proposes objects and relations; "
                     "the server checks them against the data (value overlap, unique parent keys, naming evidence), runs rule-based quality "
                     "checks and saves the result. Without a model it builds from the data alone. Follow it with get_build or wait_build. "
                     "A build usually takes 2 to 10 minutes. Each call creates a new graph (not idempotent)."),
     "inputSchema": _START_SCHEMA,
     "annotations": {"readOnlyHint": False, "destructiveHint": False,
                     "idempotentHint": False, "openWorldHint": False}},
    {"name": "get_build", "title": _text("查询构建作业", "Get build status"),
     "description": _text("查询构建作业当前状态:进行中(返回最近过程事件)/完成(返回图谱 key、统计与验收结果)/失败(返回原因)。server 重启后作业登记即失效。", "Get the current state of a build job: running (latest events), finished (graph key, counts and quality result) or failed (reason). Jobs are lost when the DataMind server restarts."),
     "inputSchema": {"type": "object",
                     "properties": {"job_id": {"type": "string", "description": _text("start_build 返回的作业 id", "Job id returned by start_build.")}},
                     "required": ["job_id"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "wait_build", "title": _text("等待构建完成", "Wait for a build"),
     "description": _text("阻塞等待构建作业结束(至多 120 秒)并返回与 get_build 相同的结论;未结束时返回当前进度,可再次调用继续等。", "Wait up to 120 seconds for a build job to end and return the same result as get_build. If it is still running, the current progress is returned and you can call again."),
     "inputSchema": {"type": "object",
                     "properties": {"job_id": {"type": "string", "description": _text("start_build 返回的作业 id", "Job id returned by start_build.")},
                                    "timeout": {"type": "integer", "description": _text("本次等待秒数,≤120,缺省 120", "Seconds to wait in this call, at most 120. Defaults to 120.")}},
                     "required": ["job_id"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "get_quality", "title": _text("复跑验收检查", "Run quality checks"),
     "description": _text(
                     "对已有图谱重跑确定性验收:图结构、verified 证据契约、定义质量、验收问题盲测。"
                     "只报告问题,不修改图谱。结果 pass/review/fail。",
                     "Run the rule-based quality checks again on a graph: structure, evidence behind verified relations, quality of "
                     "definitions and the acceptance questions. It reports problems and does not change the graph. "
                     "The result is pass, review or fail."),
     "inputSchema": {"type": "object",
                     "properties": {"graph": {"type": "string", "description": _text("图谱 key(list_built_graphs 里取)", "Graph key from list_built_graphs.")}},
                     "required": ["graph"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "review_queue", "title": _text("查看人审队列", "Show the review queue"),
     "description": _text("查看图谱的待人工复核项:candidate 关系、语义存疑关系与候选对象。确认/否决只能在 DataMind 本体评审页由人操作,Agent 只读。", "Show what is waiting for human review in a graph: candidate relations, relations with a doubtful meaning and candidate objects. Only a person can confirm or reject them, on the Ontology review page in DataMind. Agents can only read."),
     "inputSchema": {"type": "object",
                     "properties": {"graph": {"type": "string", "description": _text("图谱 key", "Graph key.")}},
                     "required": ["graph"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
]


def _norm_source(value):
    v = str(value or "uploads").strip()
    return v if re.fullmatch(r"[\w\-]{1,80}", v) else None


def call_tool(name, args):
    """→ (text, is_error)"""
    if not isinstance(args, dict):
        return _text("工具参数必须为 JSON 对象", "Tool arguments must be a JSON object"), True
    if name == "list_build_sources":
        d, err = _http("GET", "/api/build/sources")
        if err:
            return err, True
        return _render_sources(d)
    if name == "list_build_skills":
        d, err = _http("GET", "/api/build/skills")
        if err:
            return err, True
        return _render_skills(d)
    if name == "list_built_graphs":
        d, err = _http("GET", "/api/build/built")
        if err:
            return err, True
        return _render_built(d)
    if name == "start_build":
        q = str(args.get("q") or "").strip()
        if not q:
            return _text("缺少建模诉求 q:请描述要建的本体覆盖哪些业务", "q is required: describe which business areas the ontology should cover"), True
        source = _norm_source(args.get("source"))
        if args.get("source") is not None and source is None:
            return _text("source 含非法字符(只允许字母数字下划线连字符)", "source contains invalid characters (only letters, digits, underscores and hyphens are allowed)"), True
        payload = {"q": q[:2000], "source": source or "uploads"}
        if args.get("name"):
            payload["name"] = str(args["name"])[:60]
        if isinstance(args.get("skills"), list):
            payload["skills"] = [str(x) for x in args["skills"][:10] if str(x).strip()]
        if isinstance(args.get("cqs"), list):
            payload["cqs"] = [str(x)[:500] for x in args["cqs"][:30] if str(x).strip()]
        if isinstance(args.get("stability"), bool):
            payload["stability"] = args["stability"]
        if args.get("base_graph"):
            payload["base_graph"] = str(args["base_graph"])
        if isinstance(args.get("references"), dict):
            payload["references"] = args["references"]
        job_id, jerr = start_job(payload)
        if jerr or not job_id:
            return _text("构建未能发起:%s", "The build could not be started: %s") % (jerr or _text("服务端未返回作业号", "the server returned no job id")), True
        return (_text("构建作业已发起:job_id=%s(source=%s)。构建耗时通常 2-10 分钟,"
                      "用 wait_build(可重复调用,单次至多 %d 秒)或 get_build 跟踪。",
                      "Build started: job_id=%s (source=%s). It usually takes 2 to 10 minutes. "
                      "Follow it with wait_build (can be called repeatedly, up to %d seconds each time) or get_build.")
                % (job_id, payload["source"], _WAIT_CAP_SECONDS)), False
    if name == "get_build":
        job_id = str(args.get("job_id") or "").strip()
        if not job_id:
            return _text("参数 job_id 必填", "job_id is required"), True
        return _render_job(job_id, *_fetch_job(job_id))
    if name == "wait_build":
        job_id = str(args.get("job_id") or "").strip()
        if not job_id:
            return _text("参数 job_id 必填", "job_id is required"), True
        try:
            wait = min(max(1, int(args.get("timeout") or _WAIT_CAP_SECONDS)), _WAIT_CAP_SECONDS)
        except (TypeError, ValueError):
            wait = _WAIT_CAP_SECONDS
        deadline = time.time() + wait
        seen = None
        while True:                                  # 服务端单次最多等 25 秒:分段长轮询直到结束或到时
            left = deadline - time.time()
            job, err = _fetch_job(job_id, min(25, max(0, math.ceil(left))), seen)
            if job is None and seen:                 # 作业刚才还查得到:是这次没连上,不是作业不存在
                return _text("等待构建时未能连上服务:%s\n构建在服务端继续进行,请稍后再调用 wait_build 或 get_build。",
                             "Lost contact with the server while waiting: %s\nThe build continues on the server. "
                             "Call wait_build or get_build again later.") % err, True
            if job is None or job["status"] != "running" or left <= 0:
                return _render_job(job_id, job, err)
            seen = job
    if name == "get_quality":
        g = str(args.get("graph") or "").strip()
        if not g:
            return _text("参数 graph 必填", "graph is required"), True
        d, err = _http("POST", "/api/build/quality", {"graph": g})
        if err:
            return err, True
        return _render_quality(d)
    if name == "review_queue":
        g = str(args.get("graph") or "").strip()
        if not g:
            return _text("参数 graph 必填", "graph is required"), True
        d, err = _http("GET", "/api/ont/review?graph=" + urllib.parse.quote(g))
        if err:
            return err, True
        return _render_review(d)
    return _text("未知工具:{}", "Unknown tool: {}").format(name), True


# DR-212 initialize 的 instructions:工具描述各说各的,这里讲先后顺序和不能做的事
INSTRUCTIONS = _text(
    "DataMind 从数据库结构、取值样本和文档半自动构建企业本体:模型提出候选,服务端用数据核验,人工评审定论。推荐顺序:\n"
    "1. list_build_sources 看有哪些数据源可以构建;需要特定建模方法时用 list_build_skills 查技能名。\n"
    "2. start_build 发起构建(唯一的写操作,耗时以分钟计),立即返回 job_id;不要为同一诉求重复发起。\n"
    "3. wait_build 反复调用直到结束(单次至多 120 秒),或用 get_build 查进度。作业由服务端持有,本进程退出后作业号仍可查。\n"
    "4. get_quality 看验收结论(pass / review / fail),review_queue 看等待人工评审的候选关系和存疑项。\n"
    "list_built_graphs 列出已有的构建产物。verified 只来自服务端可回放的数据证据,asserted 和 certified 只能由人在 "
    "DataMind 界面授予:这里没有改写关系或指标状态、也没有删除图谱的工具,不要声称已经确认了什么。",
    "DataMind builds a business ontology semi-automatically from database structure, sample values and documents. "
    "The model proposes candidates, the server checks them against the data, and people make the final decision. Recommended order:\n"
    "1. list_build_sources shows which data sources can be used. If you need a specific modeling method, look up its name with list_build_skills.\n"
    "2. start_build starts a build (the only write operation, takes minutes) and returns a job_id at once. Do not start it twice for the same request.\n"
    "3. Call wait_build repeatedly until it ends (up to 120 seconds per call), or check progress with get_build. The server keeps the job, "
    "so the job id still works after this process exits.\n"
    "4. get_quality gives the quality result (pass / review / fail). review_queue lists candidate relations and doubtful items waiting for review.\n"
    "list_built_graphs lists existing ontologies. verified comes only from data evidence the server can replay; asserted and certified can only be "
    "granted by a person in DataMind. No tool here changes the status of a relation or metric or deletes a graph, so do not claim that you confirmed anything."
)


def main():
    serve(_SERVICE, _text("DataMind 本体构建", "DataMind ontology build"), TOOLS, call_tool, INSTRUCTIONS)


if __name__ == "__main__":
    _log("datamind-build MCP server 启动 · BASE=" + BASE)
    main()
