#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""智能体工坊(DR-210):用一个已建好的本体搭业务智能体的 harness。

一个智能体由四部分组成,全部是数据,可保存、可导出、可在工作台试聊:
  1. 本体:绑定一个图谱,所有工具调用的 graph 参数固定为它;
  2. 工具:从 DataMind MCP 工具里勾选开放给智能体的子集(工具白名单);
  3. 知识库(RAG):勾选的上传文档 + 本体概念画像,分块后按 BM25 检索,结果带出处;
  4. 护栏:是否允许发起动作、执行前必须检查 SQL、只用 certified 指标对外取数。

护栏不只写在提示词里。工具白名单和图谱固定由执行方强制:工作台试聊在本模块的循环里拦截,
外部客户端经 MCP 服务读取 DATAMIND_AGENT 后只列出、只接受白名单内的工具。高风险动作仍由
DataMind 服务端送人工审批;试聊中的 invoke_action 一律只回显将提交的参数,不发起动作。

本模块只用标准库和仓内纯函数模块,不访问网络、不读写文件;读取文档、调用工具、调用模型
都由调用方以函数传入,便于测试和复用。
"""
from __future__ import annotations

import io
import json
import os
import re
import zipfile

import doc_chunks

# 工具目录:与 mcp_action_server.TOOLS 同名。kind=read 只读;write 会形成业务记录。
TOOL_CATALOG = (
    {"name": "check_readiness", "kind": "read", "cn": "检查是否就绪", "default": True},
    {"name": "search_concept", "kind": "read", "cn": "检索业务概念", "default": True},
    {"name": "describe_metric", "kind": "read", "cn": "查看指标计算规则", "default": True},
    {"name": "query_metric", "kind": "read", "cn": "按已确认指标取数", "default": True},
    {"name": "check_sql", "kind": "read", "cn": "执行前检查 SQL", "default": True},
    {"name": "search_docs", "kind": "read", "cn": "检索知识库", "default": True},
    {"name": "list_actions", "kind": "read", "cn": "列出动作类型", "default": False},
    {"name": "get_action_status", "kind": "read", "cn": "查询动作状态", "default": False},
    {"name": "invoke_action", "kind": "write", "cn": "发起动作", "default": False},
)
TOOL_NAMES = tuple(t["name"] for t in TOOL_CATALOG)
_ACTION_TOOLS = ("list_actions", "get_action_status", "invoke_action")
_GRAPH_TOOLS = ("check_readiness", "search_concept", "describe_metric", "query_metric", "check_sql")

_ID = re.compile(r"^agent_[a-z0-9]{6,32}$")
_MAX_NAME, _MAX_DESC, _MAX_INSTR = 60, 300, 4000
MAX_DOCS = 40
MAX_STEPS = 6
TOOL_RESULT_CHARS = 2400
RUN_SOURCE_ONTOLOGY = "本体概念"


class AgentSpecError(ValueError):
    """智能体配置不合法。args[0] 为给人看的说明,field 指出字段。"""

    def __init__(self, message, field=""):
        super().__init__(message)
        self.field = field


def valid_id(agent_id):
    return isinstance(agent_id, str) and bool(_ID.fullmatch(agent_id))


def _text(body, field, limit, required=False):
    value = body.get(field, "")
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise AgentSpecError(f"{field} 须为字符串", field)
    value = value.strip()
    if required and not value:
        raise AgentSpecError(f"{field} 必填", field)
    if len(value) > limit:
        raise AgentSpecError(f"{field} 不能超过 {limit} 字", field)
    return value


def normalize(body, *, graphs, docs, agent_id, now, previous=None):
    """校验并整理请求体 → 智能体配置。graphs/docs 是当前可选的图谱键与文档名集合。

    规则:图谱必须存在;工具只能取目录里的;动作护栏为 off 时去掉全部动作工具;
    为 propose 时开放全部动作工具(查参数名、发起、跟踪状态缺一不可)。
    """
    if not isinstance(body, dict):
        raise AgentSpecError("请求体必须为 JSON 对象")
    name = _text(body, "name", _MAX_NAME, required=True)
    graph = _text(body, "graph", 200, required=True)
    if graph not in graphs:
        raise AgentSpecError("所选本体不存在或当前不可用", "graph")
    tools = body.get("tools")
    if tools is None:
        tools = [t["name"] for t in TOOL_CATALOG if t["default"]]
    if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
        raise AgentSpecError("tools 须为工具名数组", "tools")
    unknown = sorted(set(tools) - set(TOOL_NAMES))
    if unknown:
        raise AgentSpecError("未知工具:" + "、".join(unknown), "tools")
    raw_guard = body.get("guardrails")
    guard: dict = raw_guard if isinstance(raw_guard, dict) else {}
    actions = guard.get("actions", "off")
    if actions not in ("off", "propose"):
        raise AgentSpecError("动作护栏只能是 off 或 propose", "guardrails")
    chosen = set(tools)
    if actions == "off":
        chosen -= set(_ACTION_TOOLS)
    else:
        chosen |= set(_ACTION_TOOLS)
    if not chosen:
        raise AgentSpecError("至少开放一个工具", "tools")
    raw_know = body.get("knowledge")
    know: dict = raw_know if isinstance(raw_know, dict) else {}
    picked = know.get("docs") or []
    if not isinstance(picked, list) or not all(isinstance(d, str) for d in picked):
        raise AgentSpecError("knowledge.docs 须为文档名数组", "knowledge")
    missing = sorted(set(picked) - set(docs))
    if missing:
        raise AgentSpecError("文档不存在:" + "、".join(missing[:5]), "knowledge")
    if len(set(picked)) > MAX_DOCS:
        raise AgentSpecError(f"知识库最多 {MAX_DOCS} 份文档", "knowledge")
    ontology_cards = know.get("ontology", True) is not False
    if "search_docs" in chosen and not picked and not ontology_cards:
        chosen.discard("search_docs")
    previous = previous or {}
    return {
        "id": agent_id,
        "name": name,
        "description": _text(body, "description", _MAX_DESC),
        "graph": graph,
        "tools": [t for t in TOOL_NAMES if t in chosen],
        "knowledge": {"docs": sorted(set(picked)), "ontology": ontology_cards},
        "guardrails": {"actions": actions, "sql_check": guard.get("sql_check", True) is not False,
                       "certified_only": True},
        "instructions": _text(body, "instructions", _MAX_INSTR),
        "created": previous.get("created") or now,
        "updated": now,
    }


def public_view(agent):
    """MCP 服务读取的最小视图:只需要白名单和固定图谱。"""
    return {"id": agent["id"], "name": agent["name"], "graph": agent["graph"], "tools": list(agent["tools"])}


# ── 知识库(RAG) ──────────────────────────────────────────────────────────────

def knowledge_chunks(agent, read_doc, profiles, lang="zh"):
    """把智能体的知识来源切成片段。read_doc(name)→文本;profiles 是本体概念画像列表。"""
    chunks = []
    for name in agent["knowledge"]["docs"]:
        text = read_doc(name) or ""
        if text.strip():
            chunks += doc_chunks.chunk_text(text, name)
    if agent["knowledge"]["ontology"]:
        import concept_profile
        for p in profiles or []:
            chunks.append({"source": RUN_SOURCE_ONTOLOGY, "path": p.get("cn") or p.get("name") or "",
                           "text": concept_profile.render(p, lang=lang), "line": 0})
    for i, c in enumerate(chunks):
        c["no"] = i + 1
    return chunks


def search(chunks, query, limit=5):
    """BM25 检索,返回带出处的片段。查询为空或无命中时返回空列表。"""
    q = doc_chunks.tokenize(query or "")
    if not q or not chunks:
        return []
    bm = doc_chunks.BM25([doc_chunks.tokenize(c.get("path", "") + "\n" + c["text"]) for c in chunks])
    scored = sorted(((bm.score(i, q), i) for i in range(len(chunks))), key=lambda x: (-x[0], x[1]))
    out = []
    for score, i in scored[:max(1, min(int(limit), 20))]:
        if score <= 0:
            break
        c = chunks[i]
        out.append({"source": c["source"], "path": c.get("path", ""), "line": c.get("line", 0),
                    "score": round(score, 3), "text": c["text"][:1200]})
    return out


def render_hits(hits):
    if not hits:
        return "知识库里没有找到相关内容;换一个说法,或改用 search_concept 查本体。"
    parts = []
    for i, h in enumerate(hits, 1):
        where = h["source"] + (" · " + h["path"] if h.get("path") else "")
        parts.append(f"[{i}] 出处:{where}\n{h['text']}")
    return "\n\n".join(parts)


# ── harness:系统提示词、MCP 配置、导出包 ─────────────────────────────────────

def system_prompt(agent, brief):
    """生成智能体的系统提示词。brief = {graph_name, objects:[中文名…], metrics:[(名,状态)…]}。"""
    tools = set(agent["tools"])
    lines = [f"# {agent['name']}", ""]
    if agent["description"]:
        lines += [agent["description"], ""]
    lines += ["## 你的工作范围", "",
              f"你是基于 DataMind 本体「{brief.get('graph_name') or agent['graph']}」(图谱键 {agent['graph']})工作的业务智能体。"
              "回答只能依据工具返回的本体、指标、知识库和动作记录;工具里查不到的,直接说查不到,不要猜。"]
    objs = [o for o in brief.get("objects") or [] if o][:30]
    if objs:
        lines.append("本体里的主要业务对象:" + "、".join(objs) + "。")
    certified = [n for n, st in brief.get("metrics") or [] if st == "certified"][:30]
    if certified:
        lines.append("业务已确认(certified)、可以对外取数的指标:" + "、".join(certified) + "。")
    lines += ["", "## 工具使用规则", ""]
    rules = []
    if "check_readiness" in tools:
        rules.append("工具报不可达、查不到或返回空时,先用 check_readiness 确认数据源和图谱是否就绪,再判断是不是问题本身的原因。")
    if "search_concept" in tools:
        rules.append("先用 search_concept 把问题里的业务词对应到本体对象,再决定查哪个指标。")
    if "search_docs" in tools:
        rules.append("需要制度、口径说明、字段含义等文字依据时用 search_docs,引用时写出出处(文件和章节)。")
    if "describe_metric" in tools:
        rules.append("回答指标类问题前用 describe_metric 确认计算规则和状态。")
    if "query_metric" in tools:
        rules.append("只用 query_metric 取 certified 指标的数;verified 和 candidate 指标不能当作结论对外给数。")
    if "check_sql" in tools and agent["guardrails"]["sql_check"]:
        rules.append("给用户的任何 SQL,先用 check_sql 检查;不通过就按原因改写,通过之前不要把 SQL 当作可执行答案。")
    if agent["guardrails"]["actions"] == "propose" and "invoke_action" in tools:
        rules.append("发起动作前用 list_actions 查准参数名,并向用户确认参数和发起人(operator);"
                     "高风险动作会进入人工审批,你不能批准。是否写回业务系统以返回的 real_writeback 为准,不要自行声称已执行。")
    else:
        rules.append("你不能发起业务动作。用户要求执行动作时,说明需要由人在 DataMind 动作中心处理。")
    lines += [f"{i}. {r}" for i, r in enumerate(rules, 1)]
    lines += ["", "## 回答格式", "",
              "先给结论,再列依据:用到的对象、指标(带状态)、知识库出处。数字必须来自工具返回,保留单位。"]
    if agent["instructions"]:
        lines += ["", "## 补充要求(由搭建者填写)", "", agent["instructions"]]
    return "\n".join(lines) + "\n"


def mcp_entry(agent, base_url, min_version):
    """单个 MCP 服务条目。DATAMIND_AGENT 让 MCP 服务只开放该智能体的工具并固定图谱。"""
    return {"command": "uvx", "args": ["--from", f"cosmo-datamind-mcp>={min_version}", "cosmo-datamind-mcp"],
            "env": {"DATAMIND_URL": base_url, "DATAMIND_AGENT": agent["id"]}}


def _server_name(agent):
    return "datamind-" + agent["id"].split("_", 1)[1][:8]


def mcp_config(agent, base_url, min_version):
    return {"mcpServers": {_server_name(agent): mcp_entry(agent, base_url, min_version)}}


def claude_command(agent, base_url, min_version):
    e = mcp_entry(agent, base_url, min_version)
    env = " ".join(f"-e {k}={v}" for k, v in e["env"].items())
    return f"claude mcp add {_server_name(agent)} {env} -- uvx " + " ".join(
        f"'{a}'" if ">" in a else a for a in e["args"])


def _readme(agent, base_url, min_version, with_skill=False):
    name = _server_name(agent)
    e = mcp_entry(agent, base_url, min_version)
    toml_args = ", ".join(json.dumps(a) for a in e["args"])
    return "\n".join([
        f"# {agent['name']}", "",
        "由 DataMind 智能体工坊导出。文件说明:", "",
        "- `AGENTS.md`:系统提示词(Codex、Cursor 等读取);`CLAUDE.md` 引用同一份内容(Claude Code 读取)。",
        "- `.mcp.json`:项目级 MCP 配置,Claude Code 在本目录下打开时自动发现。",
        "- `.cursor/mcp.json`:Cursor 的项目级 MCP 配置,内容与 `.mcp.json` 相同。",
        "- `.vscode/mcp.json`:VS Code 的项目级 MCP 配置,顶层键为 `servers`。",
        "- `agent.json`:智能体配置,可在工坊里重新导入。",
        *(["- `.claude/skills/datamind-query/`:问数与核验的 skill(先确认就绪、按指标状态取数、截断和空值不当结论),"
           "Claude Code 在本目录下自动加载。"] if with_skill else []), "",
        "## 使用前", "",
        f"1. 确认 DataMind 工作台在 {base_url} 运行,且智能体 `{agent['id']}` 仍存在。",
        "2. 安装 uv(提供 `uvx` 命令)。", "",
        "## Claude Code", "", "在本目录运行 `claude`,首次会询问是否启用 `.mcp.json` 里的服务。也可以全局注册:", "",
        "```bash", claude_command(agent, base_url, min_version), "```", "",
        "## Codex CLI", "", "写入 `~/.codex/config.toml`,在本目录运行 `codex`:", "",
        "```toml", f"[mcp_servers.{name}]", 'command = "uvx"', f"args = [{toml_args}]",
        f'env = {{ DATAMIND_URL = "{base_url}", DATAMIND_AGENT = "{agent["id"]}" }}', "```", "",
        "## 护栏", "",
        "MCP 服务只列出、只接受该智能体开放的工具,图谱固定为 `" + agent["graph"] + "`;"
        "高风险动作由 DataMind 送人工审批,智能体无法批准。",
    ]) + "\n"


_SKILL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills", "datamind-query")
_REPO_BLOB = "https://github.com/cosmoplat-opensource/cosmo-datamind/blob/master/"
# 问数 skill 用到的工具:智能体开放了其中任何一个,导出包就带上它(DR-213)
_QUERY_SKILL_TOOLS = ("check_readiness", "search_concept", "describe_metric", "query_metric", "check_sql")


def _query_skill_files(agent):
    """问数 skill 放进 .claude/skills/,Claude Code 在项目里自动发现。指向仓库的相对链接改成 GitHub 地址,
    导出包里没有那些文件。skill 目录缺失(精简部署)时不带,不影响其余文件。"""
    if not set(agent.get("tools") or ()) & set(_QUERY_SKILL_TOOLS):
        return {}
    out = {}
    for name in ("SKILL.md", "contract.yaml"):
        try:
            with open(os.path.join(_SKILL_DIR, name), encoding="utf-8") as f:
                text = f.read()
        except OSError:
            return {}
        out[".claude/skills/datamind-query/" + name] = text.replace("](../../", "](" + _REPO_BLOB)
    return out


def bundle(agent, prompt, base_url, min_version):
    """导出包(zip 字节)。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("AGENTS.md", prompt)
        z.writestr("CLAUDE.md", "@AGENTS.md\n")
        cfg = mcp_config(agent, base_url, min_version)
        z.writestr(".mcp.json", json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
        z.writestr(".cursor/mcp.json", json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
        vscode = {"servers": {k: {"type": "stdio", **v} for k, v in cfg["mcpServers"].items()}}
        z.writestr(".vscode/mcp.json", json.dumps(vscode, ensure_ascii=False, indent=2) + "\n")
        z.writestr("agent.json", json.dumps(agent, ensure_ascii=False, indent=2) + "\n")
        skill = _query_skill_files(agent)
        for path, text in skill.items():
            z.writestr(path, text)
        z.writestr("README.md", _readme(agent, base_url, min_version, bool(skill)))
    return buf.getvalue()


# ── 工作台试聊:文本 JSON 协议的工具循环 ───────────────────────────────────────

def _tool_brief(agent, schemas):
    lines = []
    for t in schemas:
        if t["name"] not in agent["tools"]:
            continue
        props = (t.get("inputSchema") or {}).get("properties") or {}
        args = ", ".join(f"{k}: {v.get('description', v.get('type', ''))}" for k, v in props.items() if k != "graph")
        lines.append(f"- {t['name']}({args}):{t['description']}")
    return "\n".join(lines)


def turn_prompt(agent, prompt, schemas, question, steps):
    parts = [prompt, "## 可用工具", "", _tool_brief(agent, schemas), "",
             "## 交互协议", "",
             "每次只输出一个 JSON 对象,不要输出其它文字:",
             '- 调用工具:{"tool": "工具名", "args": {参数}}',
             '- 给出最终回答:{"answer": "回答正文", "sources": ["依据1", "依据2"]}',
             "图谱参数由系统填写,不用传 graph。", "", "## 用户问题", "", question]
    if steps:
        parts += ["", "## 已执行的工具调用", ""]
        for i, s in enumerate(steps, 1):
            parts.append(f"{i}. {s['tool']} {json.dumps(s['args'], ensure_ascii=False)}\n结果:{s['result']}")
    return "\n".join(parts)


def run(agent, prompt, schemas, question, llm, call_tool, extract_json, max_steps=MAX_STEPS):
    """试聊一次。llm(text)→(ok, reply);call_tool(name, args)→(text, is_error)。

    返回 {"answer", "sources", "steps", "stopped"};stopped 为 None 表示正常作答。
    白名单外的工具、试聊中的 invoke_action 都在这里拦下,不会到达 call_tool。
    """
    steps: list[dict] = []
    for _ in range(max_steps):
        ok, reply = llm(turn_prompt(agent, prompt, schemas, question, steps))
        if not ok:
            return {"answer": "", "sources": [], "steps": steps, "stopped": "engine_error",
                    "detail": str(reply)[:300]}
        data = extract_json(reply) if isinstance(reply, str) else None
        if not isinstance(data, dict):
            return {"answer": str(reply or "").strip()[:4000], "sources": [], "steps": steps, "stopped": "unstructured"}
        if "answer" in data:
            src = data.get("sources")
            return {"answer": str(data.get("answer") or "").strip(),
                    "sources": [str(s) for s in src][:20] if isinstance(src, list) else [],
                    "steps": steps, "stopped": None}
        name = data.get("tool")
        raw_args = data.get("args")
        args: dict = raw_args if isinstance(raw_args, dict) else {}
        if not isinstance(name, str) or name not in agent["tools"]:
            result, err = f"工具 {name!r} 不在该智能体开放的工具范围内。可用:{'、'.join(agent['tools'])}", True
        elif name == "invoke_action":
            result, err = ("试聊不发起业务动作。将提交的动作:"
                           + json.dumps({k: args.get(k) for k in ("action_id", "params", "operator")}, ensure_ascii=False)
                           + "。真实发起须在 MCP 客户端里经用户确认,或由人在动作中心操作。"), False
        else:
            if name in _GRAPH_TOOLS:
                args = {**args, "graph": agent["graph"]}
            elif name == "search_docs":
                args = {**args, "agent": agent["id"]}
            result, err = call_tool(name, args)
        steps.append({"tool": name if isinstance(name, str) else str(name), "args": args,
                      "result": str(result)[:TOOL_RESULT_CHARS], "error": bool(err)})
    return {"answer": "", "sources": [], "steps": steps, "stopped": "max_steps"}
