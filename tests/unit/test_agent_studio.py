# -*- coding: utf-8 -*-
"""智能体工坊(DR-210):配置校验、harness 生成、知识库检索、试聊循环和 MCP 智能体模式。"""
import io
import json
import zipfile

import pytest

import agent_studio as AS
import mcp_action_server as M

GRAPHS = {"g1"}
NOW = "2026-12-20 10:00:00"


def _agent(**body):
    base = {"name": "计划员助手", "graph": "g1"}
    base.update(body)
    return AS.normalize(base, graphs=GRAPHS, docs={"制度.md"}, agent_id="agent_abcdef123456", now=NOW)


# ── 配置校验 ──

def test_defaults_open_read_tools_only_and_keep_ontology_knowledge():
    a = _agent()
    assert a["tools"] == ["search_concept", "describe_metric", "query_metric", "check_sql", "search_docs"]
    assert a["guardrails"] == {"actions": "off", "sql_check": True, "certified_only": True}
    assert a["knowledge"] == {"docs": [], "ontology": True}


@pytest.mark.parametrize("body,field", [
    ({"name": ""}, "name"),
    ({"graph": "missing"}, "graph"),
    ({"tools": ["search_concept", "drop_table"]}, "tools"),
    ({"tools": "search_concept"}, "tools"),
    ({"knowledge": {"docs": ["不存在.md"]}}, "knowledge"),
    ({"guardrails": {"actions": "execute"}}, "guardrails"),
    ({"instructions": "长" * 4001}, "instructions"),
])
def test_invalid_specs_name_the_field(body, field):
    with pytest.raises(AS.AgentSpecError) as e:
        _agent(**body)
    assert e.value.field == field


def test_actions_off_removes_every_action_tool_even_if_ticked():
    a = _agent(tools=["search_concept", "invoke_action", "list_actions"], guardrails={"actions": "off"})
    assert a["tools"] == ["search_concept"]


def test_actions_propose_opens_lookup_invoke_and_status_together():
    a = _agent(tools=["search_concept"], guardrails={"actions": "propose"})
    assert {"list_actions", "invoke_action", "get_action_status"} <= set(a["tools"])


def test_search_docs_is_dropped_when_the_agent_has_no_knowledge():
    a = _agent(knowledge={"docs": [], "ontology": False})
    assert "search_docs" not in a["tools"]


def test_update_keeps_creation_time():
    a = AS.normalize({"name": "x", "graph": "g1"}, graphs=GRAPHS, docs=set(), agent_id="agent_abcdef123456",
                     now="later", previous={"created": NOW})
    assert (a["created"], a["updated"]) == (NOW, "later")


# ── harness ──

BRIEF = {"graph_name": "生产本体", "objects": ["生产工单", "产线"], "metrics": [("良品率", "certified"), ("工时", "candidate")]}


def test_prompt_lists_scope_certified_metrics_and_rules():
    p = AS.system_prompt(_agent(instructions="结论放第一句"), BRIEF)
    assert "生产本体" in p and "生产工单、产线" in p
    assert "良品率" in p and "工时" not in p
    assert "check_sql" in p and "你不能发起业务动作" in p and "结论放第一句" in p


def test_prompt_for_action_agents_says_approval_is_human():
    p = AS.system_prompt(_agent(guardrails={"actions": "propose"}), BRIEF)
    assert "人工审批" in p and "你不能批准" in p and "你不能发起业务动作" not in p


def test_bundle_pins_the_agent_and_mcp_version():
    a = _agent()
    z = zipfile.ZipFile(io.BytesIO(AS.bundle(a, "PROMPT", "http://h:8092", "1.2.0")))
    assert sorted(z.namelist()) == [".mcp.json", "AGENTS.md", "CLAUDE.md", "README.md", "agent.json"]
    assert z.read("AGENTS.md").decode() == "PROMPT" and z.read("CLAUDE.md").decode() == "@AGENTS.md\n"
    (entry,) = json.loads(z.read(".mcp.json"))["mcpServers"].values()
    assert entry["env"] == {"DATAMIND_URL": "http://h:8092", "DATAMIND_AGENT": a["id"]}
    assert "cosmo-datamind-mcp>=1.2.0" in entry["args"]
    assert "DATAMIND_AGENT=" + a["id"] in AS.claude_command(a, "http://h:8092", "1.2.0")


# ── 知识库 ──

DOC = "# 生产制度\n\n## 工单关闭\n\n生产工单完工后 24 小时内由班组长关闭。\n\n## 设备点检\n\n每班开工前点检。\n"
PROFILE = {"key": "wo", "name": "work_order", "cn": "生产工单", "kind": "", "table": "work_order", "aliases": [],
           "definition": "车间下达的生产任务", "columns": [], "relations": [], "metrics": []}


def test_search_returns_cited_chunks_from_docs_and_ontology():
    a = _agent(knowledge={"docs": ["制度.md"], "ontology": True})
    chunks = AS.knowledge_chunks(a, lambda n: DOC, [PROFILE])
    hits = AS.search(chunks, "工单什么时候关闭", 3)
    assert hits[0]["source"] == "制度.md" and "工单关闭" in hits[0]["path"]
    assert any(h["source"] == AS.RUN_SOURCE_ONTOLOGY for h in hits)
    assert "出处:制度.md" in AS.render_hits(hits)


def test_unselected_documents_are_not_searched():
    a = _agent()
    chunks = AS.knowledge_chunks(a, lambda n: pytest.fail("不应读取未勾选的文档"), [])
    assert AS.search(chunks, "工单", 3) == []


# ── 试聊循环 ──

def _llm(*replies):
    queue = list(replies)
    seen = []

    def call(text):
        seen.append(text)
        return True, json.dumps(queue.pop(0), ensure_ascii=False)
    return call, seen


def test_run_executes_allowed_tools_with_the_pinned_graph():
    a = _agent()
    calls = []
    llm, seen = _llm({"tool": "search_concept", "args": {"q": "工单", "graph": "other"}},
                     {"answer": "工单 24 小时内关闭", "sources": ["制度.md"]})
    out = AS.run(a, "P", M.TOOLS, "工单多久关闭", llm,
                 lambda n, args: (calls.append((n, args)) or ("命中 生产工单", False)), json.loads)
    assert calls == [("search_concept", {"q": "工单", "graph": "g1"})]
    assert out["stopped"] is None and out["answer"] == "工单 24 小时内关闭" and out["sources"] == ["制度.md"]
    assert "命中 生产工单" in seen[1]


def test_run_blocks_tools_outside_the_allowlist():
    a = _agent()
    llm, _ = _llm({"tool": "invoke_action", "args": {}}, {"answer": "无法执行"})
    out = AS.run(a, "P", M.TOOLS, "q", llm, lambda *x: pytest.fail("白名单外的工具不应执行"), json.loads)
    assert out["steps"][0]["error"] and "不在该智能体开放的工具范围内" in out["steps"][0]["result"]


def test_trial_never_invokes_actions_even_for_action_agents():
    a = _agent(guardrails={"actions": "propose"})
    llm, _ = _llm({"tool": "invoke_action", "args": {"action_id": "freeze", "params": {"lot": "L1"}, "operator": "张三"}},
                  {"answer": "已列出将提交的动作"})
    out = AS.run(a, "P", M.TOOLS, "冻结 L1", llm, lambda *x: pytest.fail("试聊不应发起动作"), json.loads)
    assert "试聊不发起业务动作" in out["steps"][0]["result"] and '"lot": "L1"' in out["steps"][0]["result"]


def test_run_passes_the_agent_to_knowledge_search():
    a = _agent()
    calls = []
    llm, _ = _llm({"tool": "search_docs", "args": {"q": "点检", "agent": "agent_other00000"}}, {"answer": "a"})
    AS.run(a, "P", M.TOOLS, "q", llm, lambda n, args: (calls.append(args) or ("x", False)), json.loads)
    assert calls == [{"q": "点检", "agent": a["id"]}]


def test_run_stops_after_the_step_limit_and_on_free_text():
    a = _agent()
    llm, _ = _llm(*[{"tool": "check_sql", "args": {"sql": "select 1"}}] * 2)
    out = AS.run(a, "P", M.TOOLS, "q", llm, lambda *x: ("通过", False), json.loads, max_steps=2)
    assert out["stopped"] == "max_steps" and len(out["steps"]) == 2
    out = AS.run(a, "P", M.TOOLS, "q", lambda t: (True, "直接回答"), lambda *x: None, lambda r: None)
    assert out["stopped"] == "unstructured" and out["answer"] == "直接回答"
    out = AS.run(a, "P", M.TOOLS, "q", lambda t: (False, "超时"), lambda *x: None, json.loads)
    assert out["stopped"] == "engine_error"


# ── MCP 智能体模式 ──

PROFILE_VIEW = {"id": "agent_abcdef123456", "name": "x", "graph": "g1", "tools": ["search_concept", "search_docs"]}


def test_scoped_server_lists_and_accepts_only_allowlisted_tools(monkeypatch):
    sent = []
    monkeypatch.setattr(M, "_http", lambda method, path, payload=None: (sent.append(path) or {"hits": [1], "rendered": ["r"]}, None))
    tools, call = M.scoped(PROFILE_VIEW)
    assert [t["name"] for t in tools] == ["search_concept", "search_docs"]
    text, err = call("invoke_action", {"action_id": "a", "params": {}, "operator": "u"})
    assert err and "未对该智能体开放" in text and sent == []
    call("search_concept", {"q": "工单", "graph": "other"})
    call("search_docs", {"q": "点检", "agent": "agent_other00000"})
    assert "graph=g1" in sent[0] and "agent=agent_abcdef123456" in sent[1]


def test_scoped_server_fails_closed_when_the_profile_cannot_be_read(monkeypatch):
    monkeypatch.setattr(M, "_http", lambda *a, **k: (None, "DataMind 服务不可达"))
    profile, err = M.agent_profile("agent_abcdef123456", attempts=2, wait=0)
    assert profile is None and err
    tools, call = M.scoped(profile)
    assert tools == [] and call("search_concept", {"q": "x"})[1] is True


def test_search_docs_tool_requires_a_query(monkeypatch):
    monkeypatch.setattr(M, "_http", lambda *a, **k: pytest.fail("空检索词不应发请求"))
    assert M.call_tool("search_docs", {"q": "  "}) == ("参数 q 必填", True)


# ── HTTP ──

@pytest.fixture
def studio(tmp_path, monkeypatch):
    import server
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(server, "WORK", str(work))
    (work / "uploads_制度.md").write_text(DOC, encoding="utf-8")
    client = server.app.test_client()
    graph = client.get("/api/studio/agents").get_json()["options"]["graphs"][0]["id"]
    return client, graph, work


def _create(client, graph, **body):
    r = client.post("/api/studio/agents", json={"name": "工单助手", "graph": graph, **body})
    assert r.status_code == 200, r.get_json()
    return r.get_json()["agent"]


def test_http_create_update_profile_export_and_delete(studio):
    client, graph, work = studio
    opts = client.get("/api/studio/agents").get_json()["options"]
    assert "制度.md" in opts["docs"] and [t["name"] for t in opts["tools"]] == list(AS.TOOL_NAMES)
    a = _create(client, graph, knowledge={"docs": ["制度.md"]})
    assert client.get(f"/api/studio/agents/{a['id']}/profile").get_json() == AS.public_view(a)
    r = client.post("/api/studio/agents", json={"id": a["id"], "name": "改名", "graph": graph})
    assert r.get_json()["agent"]["name"] == "改名" and r.get_json()["agent"]["created"] == a["created"]
    h = client.get(f"/api/studio/agents/{a['id']}/harness").get_json()
    assert "改名" in h["prompt"] and "DATAMIND_AGENT=" + a["id"] in h["claude_command"]
    z = client.get(f"/api/studio/agents/{a['id']}/export")
    assert z.mimetype == "application/zip" and "AGENTS.md" in zipfile.ZipFile(io.BytesIO(z.data)).namelist()
    assert client.post(f"/api/studio/agents/{a['id']}/delete").get_json() == {"ok": True}
    assert client.get(f"/api/studio/agents/{a['id']}").status_code == 404
    assert client.post("/api/studio/agents", json={"id": a["id"], "name": "x", "graph": graph}).status_code == 404


def test_http_rejects_bad_specs_and_unknown_ids(studio):
    client, graph, _ = studio
    r = client.post("/api/studio/agents", json={"name": "x", "graph": graph, "tools": ["drop_table"]})
    assert r.status_code == 400 and r.get_json()["field"] == "tools"
    assert client.get("/api/studio/agents/../profile").status_code == 404
    assert client.get("/api/studio/agents/agent_zzzzzz/profile").status_code == 404


def test_http_knowledge_search_is_scoped_to_the_agent(studio):
    client, graph, _ = studio
    with_doc = _create(client, graph, knowledge={"docs": ["制度.md"], "ontology": False})
    without = _create(client, graph, knowledge={"docs": [], "ontology": False}, tools=["search_concept"])
    hit = client.get(f"/api/knowledge/search?agent={with_doc['id']}&q=工单关闭").get_json()
    assert hit["hits"][0]["source"] == "制度.md"
    assert client.get(f"/api/knowledge/search?agent={without['id']}&q=工单关闭").get_json()["hits"] == []
    assert client.get("/api/knowledge/search?q=").status_code == 400


def test_http_corrupt_store_is_reported_not_overwritten(studio):
    client, graph, work = studio
    (work / "agents.json").write_text("{broken", encoding="utf-8")
    r = client.post("/api/studio/agents", json={"name": "x", "graph": graph})
    assert r.status_code == 503 and r.get_json()["code"] == "agent_store_unreadable"
    assert (work / "agents.json").read_text(encoding="utf-8") == "{broken"


def test_http_trial_runs_real_tools_in_process_and_never_invokes_actions(studio, runtime_queue):
    client, graph, work = studio
    a = _create(client, graph, guardrails={"actions": "propose"}, knowledge={"docs": ["制度.md"]})
    rt, calls = runtime_queue({"tool": "search_docs", "args": {"q": "工单关闭"}},
                              {"tool": "invoke_action", "args": {"action_id": "x", "params": {}, "operator": "张三"}},
                              {"answer": "24 小时内关闭", "sources": ["制度.md · 工单关闭"]})
    before = client.get("/api/action/log").get_json()
    out = client.post(f"/api/studio/agents/{a['id']}/run", json={"q": "工单多久关闭"}).get_json()
    assert out["stopped"] is None and out["answer"] == "24 小时内关闭"
    assert "生产工单完工后 24 小时内" in out["steps"][0]["result"]
    assert "试聊不发起业务动作" in out["steps"][1]["result"]
    assert client.get("/api/action/log").get_json() == before
    assert len(calls) == 3 and "## 可用工具" in calls[0][0]


def test_http_trial_without_an_engine_is_503(studio, monkeypatch):
    import server
    client, graph, _ = studio
    a = _create(client, graph)
    monkeypatch.setattr(server, "_drv_order", lambda: [])
    r = client.post(f"/api/studio/agents/{a['id']}/run", json={"q": "你好"})
    assert r.status_code == 503 and r.get_json()["code"] == "engine_unavailable"
    assert client.post(f"/api/studio/agents/{a['id']}/run", json={"q": " "}).status_code == 400
