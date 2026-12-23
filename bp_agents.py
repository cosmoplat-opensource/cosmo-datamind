#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""智能体工坊 blueprint(DR-210)。

路由(9):
  GET  /api/studio/agents                    智能体列表 + 可选项(图谱、文档、工具目录)
  POST /api/studio/agents                    新建(无 id)或修改(带 id)
  GET  /api/studio/agents/<id>               单个智能体
  GET  /api/studio/agents/<id>/profile       MCP 服务读取的白名单视图
  POST /api/studio/agents/<id>/delete        删除
  GET  /api/studio/agents/<id>/harness       系统提示词、MCP 配置、Claude Code 注册命令
  GET  /api/studio/agents/<id>/export        导出包(zip)
  POST /api/studio/agents/<id>/run           工作台试聊(需要智能引擎)
  GET  /api/knowledge/search          知识库检索(MCP 工具 search_docs 调用)

依赖由 server 在注册时注入(configure_agents),本模块不 import server。
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid

from flask import Blueprint, Response, jsonify, request

import agent_studio as AS
import concept_profile

bp_agents = Blueprint("agents", __name__)
MAX_AGENTS = 50
_DEPS: dict = {}


def configure_agents(*, store_path, write_json, write_lock, list_graphs, load_graph, list_docs, read_doc,
                     run_llm, call_tool, extract_json, mcp_version):
    """list_graphs()→[{id,name}];load_graph(key)→IR|None;list_docs()→[文件名];read_doc(名)→文本;
    run_llm(sid, prompt)→(ok, reply)|None(无可用引擎);call_tool(name, args)→(text, is_error)。"""
    _DEPS.update(locals())


class _StoreError(Exception):
    pass


@bp_agents.errorhandler(_StoreError)
def _store_unreadable(exc):
    return jsonify({"error": str(exc), "code": "agent_store_unreadable"}), 503


def _load():
    path = _DEPS["store_path"]()
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        # 读不出来就停下:当成空列表的话,下一次保存会覆盖掉全部智能体
        raise _StoreError("智能体配置文件无法读取，请检查后重试") from exc
    if not isinstance(data, list):
        raise _StoreError("智能体配置文件格式不对，请检查后重试")
    return [a for a in data if isinstance(a, dict) and AS.valid_id(a.get("id"))]


def _find(agent_id):
    if not AS.valid_id(agent_id):
        return None
    return next((a for a in _load() if a["id"] == agent_id), None)


def _graph_options():
    return [{"id": str(g["id"]), "name": str(g.get("name") or g["id"])}
            for g in _DEPS["list_graphs"]() if g.get("id") and g.get("available", True) is not False]


def _brief(agent):
    ir = _DEPS["load_graph"](agent["graph"]) or {}
    names = {g["id"]: g["name"] for g in _graph_options()}
    objs = [o.get("cn") or o.get("name") or "" for o in (ir.get("objects") or []) if isinstance(o, dict)]
    metrics = []
    raw_layers = ir.get("metric_layers")
    layers: dict = raw_layers if isinstance(raw_layers, dict) else {}
    for arr in layers.values():
        for m in arr if isinstance(arr, list) else []:
            if isinstance(m, dict) and m.get("name"):
                metrics.append((str(m["name"]), m.get("status") or "candidate"))
    return {"graph_name": names.get(agent["graph"], agent["graph"]), "objects": objs, "metrics": metrics}, ir


def _base_url():
    return request.host_url.rstrip("/")


def _not_found():
    return jsonify({"error": "智能体不存在", "code": "agent_not_found"}), 404


@bp_agents.get("/api/studio/agents")
def agents_list():
    return jsonify({"agents": _load(),
                    "options": {"graphs": _graph_options(), "docs": sorted(_DEPS["list_docs"]()),
                                "tools": list(AS.TOOL_CATALOG), "max_docs": AS.MAX_DOCS}})


@bp_agents.post("/api/studio/agents")
def agents_save():
    body = request.get_json(silent=True) or {}
    agent_id = body.get("id")
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    with _DEPS["write_lock"]:
        items = _load()
        previous = None
        if agent_id:
            previous = next((a for a in items if a["id"] == agent_id), None) if AS.valid_id(agent_id) else None
            if previous is None:
                return _not_found()
        elif len(items) >= MAX_AGENTS:
            return jsonify({"error": f"已有 {MAX_AGENTS} 个智能体(上限),请先删除不用的", "code": "agent_limit"}), 409
        try:
            agent = AS.normalize(body, graphs={g["id"] for g in _graph_options()}, docs=set(_DEPS["list_docs"]()),
                                 agent_id=agent_id or "agent_" + uuid.uuid4().hex[:12], now=now, previous=previous)
        except AS.AgentSpecError as exc:
            return jsonify({"error": str(exc), "code": "invalid_param", "field": exc.field}), 400
        items = [agent if a["id"] == agent["id"] else a for a in items] if previous else [agent] + items
        _DEPS["write_json"](_DEPS["store_path"](), items)
    return jsonify({"ok": True, "agent": agent})


@bp_agents.get("/api/studio/agents/<agent_id>")
def agents_get(agent_id):
    agent = _find(agent_id)
    return jsonify({"agent": agent}) if agent else _not_found()


@bp_agents.get("/api/studio/agents/<agent_id>/profile")
def agents_profile(agent_id):
    agent = _find(agent_id)
    return jsonify(AS.public_view(agent)) if agent else _not_found()


@bp_agents.post("/api/studio/agents/<agent_id>/delete")
def agents_delete(agent_id):
    with _DEPS["write_lock"]:
        items = _load()
        kept = [a for a in items if a["id"] != agent_id]
        if len(kept) == len(items):
            return _not_found()
        _DEPS["write_json"](_DEPS["store_path"](), kept)
    return jsonify({"ok": True})


def _prompt(agent):
    return AS.system_prompt(agent, _brief(agent)[0])


@bp_agents.get("/api/studio/agents/<agent_id>/harness")
def agents_harness(agent_id):
    agent = _find(agent_id)
    if not agent:
        return _not_found()
    base, ver = _base_url(), _DEPS["mcp_version"]
    return jsonify({"prompt": _prompt(agent), "mcp_config": AS.mcp_config(agent, base, ver),
                    "claude_command": AS.claude_command(agent, base, ver), "mcp_min_version": ver})


@bp_agents.get("/api/studio/agents/<agent_id>/export")
def agents_export(agent_id):
    agent = _find(agent_id)
    if not agent:
        return _not_found()
    data = AS.bundle(agent, _prompt(agent), _base_url(), _DEPS["mcp_version"])
    fname = "datamind-" + agent["id"] + ".zip"
    return Response(data, mimetype="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


def _chunks_for(agent, lang="zh"):
    _brief_, ir = _brief(agent)
    profiles = concept_profile.build(ir) if agent["knowledge"]["ontology"] else []
    return AS.knowledge_chunks(agent, _DEPS["read_doc"], profiles, lang=lang)


_LIMIT = re.compile(r"^\d{1,2}$")


@bp_agents.get("/api/knowledge/search")
def knowledge_search():
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"error": "参数 q 必填", "code": "param_required", "field": "q"}), 400
    if len(q) > 500:
        return jsonify({"error": "检索词过长(超过 500 字)", "code": "invalid_param", "field": "q"}), 400
    raw = request.args.get("limit") or "5"
    limit = max(1, min(int(raw), 10)) if _LIMIT.fullmatch(raw) else 5
    agent_id = request.args.get("agent")
    if agent_id:
        agent = _find(agent_id)
        if not agent:
            return _not_found()
    else:
        # 未指定智能体:检索全部上传文档 + 指定(或缺省)图谱的概念画像
        options = [g["id"] for g in _graph_options()]
        graph = request.args.get("graph") or (options[0] if options else "")
        if graph not in options:
            return jsonify({"error": "所选本体不存在或当前不可用", "code": "graph_not_found", "field": "graph"}), 400
        agent = {"graph": graph, "knowledge": {"docs": sorted(_DEPS["list_docs"]())[:AS.MAX_DOCS], "ontology": True}}
    hits = AS.search(_chunks_for(agent, request.args.get("lang", "zh")), q, limit)
    return jsonify({"hits": hits, "rendered": AS.render_hits(hits)})


@bp_agents.post("/api/studio/agents/<agent_id>/run")
def agents_run(agent_id):
    agent = _find(agent_id)
    if not agent:
        return _not_found()
    body = request.get_json(silent=True) or {}
    q = body.get("q")
    if not isinstance(q, str) or not q.strip():
        return jsonify({"error": "问题必填", "code": "param_required", "field": "q"}), 400
    if len(q) > 2000:
        return jsonify({"error": "问题过长(超过 2000 字),请精简后重试", "code": "invalid_param", "field": "q"}), 400
    sid = f"agent_{agent['id'][6:14]}_{uuid.uuid4().hex[:6]}"
    step = {"n": 0}

    def llm(text):
        step["n"] += 1
        out = _DEPS["run_llm"](f"{sid}_{step['n']}", text)
        if out is None:
            raise _EngineUnavailable()
        return out

    try:
        result = AS.run(agent, _prompt(agent), _tool_schemas(), q.strip(), llm, _DEPS["call_tool"], _DEPS["extract_json"])
    except _EngineUnavailable:
        return jsonify({"error": "智能引擎不可用，无法试聊。可在引擎设置里配置模型，或导出后在 MCP 客户端里使用。",
                        "code": "engine_unavailable"}), 503
    return jsonify(result)


class _EngineUnavailable(Exception):
    pass


def _tool_schemas():
    import mcp_action_server
    return mcp_action_server.TOOLS
