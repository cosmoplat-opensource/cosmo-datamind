# -*- coding: utf-8 -*-
"""DR-212:MCP 的就绪检查、initialize 说明、取数截断标记,以及 MCP 调用的接口在服务端都存在。"""
import json
from urllib.parse import urlsplit

import pytest

import mcp_action_server as M
import mcp_build_server as B
import mcp_transport as T


def _http(answers, calls=None):
    """按路径(不含查询串)给出 (data, err);calls 记下每次请求。"""
    def req(method, path, payload=None):
        if calls is not None:
            calls.append((method, path))
        return answers.get(urlsplit(path).path, (None, "HTTP 404"))
    return req


GOOD = {
    "/api/health": ({"ok": True}, None),
    "/api/db/check": ({"ok": True, "tables": 12}, None),
    "/api/graphs": ([{"id": "demo", "nodes": 30, "available": True}], None),
    "/api/metrics": ({"core": [{"name": "产量", "status": "certified"}, {"name": "良率", "status": "verified"}]}, None),
}


def test_a_ready_deployment_says_so_on_the_first_line():
    r = M.readiness(_http(GOOD), "demo")
    assert r["ready"] is True and r["blockers"] == [] and r["certified_metrics"] == 1 and r["objects"] == 30
    text, is_err = M._render_readiness(r)
    assert text.splitlines()[0].startswith("结论:ready=true") and is_err is False


def test_a_graph_over_an_unreadable_source_is_not_ready():
    # 本体能查、图谱看着正常,数据源却读不了:只有就绪检查能在提问前说出来
    answers = {**GOOD, "/api/db/check": (None, "数据库不可用，请检查数据库文件和访问权限")}
    r = M.readiness(_http(answers), "demo")
    assert r["ready"] is False and r["graph_found"] is True and r["data_source"] is False
    assert any("check_sql" in b and "query_metric" in b for b in r["blockers"])
    text, is_err = M._render_readiness(r)
    assert text.startswith("结论:ready=false") and is_err is True


def test_an_empty_source_and_an_empty_graph_are_blockers():
    answers = {**GOOD, "/api/db/check": ({"ok": True, "tables": 0}, None),
               "/api/graphs": ([{"id": "demo", "nodes": 0}], None)}
    r = M.readiness(_http(answers), "demo")
    assert r["ready"] is False and len(r["blockers"]) == 2


def test_an_unreachable_service_is_one_blocker_and_nothing_else_is_probed():
    calls = []
    r = M.readiness(_http({}, calls), "demo")
    assert calls == [("GET", "/api/health")]
    assert r["service"] is False and len(r["blockers"]) == 1 and "DATAMIND_URL" in r["blockers"][0]


def test_a_graph_of_another_source_is_a_blocker():
    r = M.readiness(_http({**GOOD, "/api/graphs": ([{"id": "other", "nodes": 5}], None)}), "demo")
    assert r["ready"] is False and r["graph_found"] is False and "不存在" in r["blockers"][0]


def test_what_cannot_be_checked_is_not_reported_as_ready():
    r = M.readiness(_http({**GOOD, "/api/graphs": (None, "HTTP 500"), "/api/metrics": (None, "HTTP 500")}), "demo")
    assert r["blockers"] == [] and len(r["unverified"]) == 2 and r["ready"] is False
    assert r["graph_found"] is None and r["certified_metrics"] is None
    assert "无法核实 2 项" in M._render_readiness(r)[0]


def test_no_certified_metric_limits_query_metric_but_does_not_block():
    r = M.readiness(_http({**GOOD, "/api/metrics": ({"core": [{"name": "良率", "status": "verified"}]}, None)}), "demo")
    assert r["ready"] is True and r["certified_metrics"] == 0 and "query_metric" in r["limits"][0]


def test_readiness_runs_against_the_real_application_in_process():
    import server
    r = M.readiness(server._agent_inproc_http, "demo")
    assert r["service"] is True and r["data_source"] is True and r["graph_found"] is True and r["objects"] > 0


def test_agent_mode_pins_the_graph_of_readiness():
    seen = []
    _tools, call = M.scoped({"id": "agent_abcdef123456", "name": "x", "graph": "g1", "tools": ["check_readiness"]})
    orig = M.readiness
    try:
        M.readiness = lambda req, graph: seen.append(graph) or orig(_http(GOOD), graph)
        call("check_readiness", {"graph": "demo"})
    finally:
        M.readiness = orig
    assert seen == ["g1"]


# ── 取数结果的截断标记 ──
def _quick(rows, truncated=False):
    return {"/api/metric/contract": ({"metric": {"name": "产量", "status": "certified"}}, None),
            "/api/metric/quick": ({"metric": "产量", "unit": "件", "agg_note": "求和", "sql": "SELECT 1",
                                   "data": {"rows": rows, **({"truncated": True} if truncated else {})}}, None)}


@pytest.mark.parametrize("n,server_cut,shown,flag", [
    (3, False, 3, "false"),
    (70, False, 60, "true"),          # MCP 只列前 60 行:必须说出来
    (5, True, 5, "true"),             # 服务端已截断(超过 500 行)
])
def test_query_metric_states_whether_the_rows_are_complete(n, server_cut, shown, flag):
    rows = [{"月份": i, "产量": i} for i in range(n)]
    text, is_err = M.call_tool("query_metric", {"name": "产量"}, http=_http(_quick(rows, server_cut)))
    lines = text.splitlines()
    assert is_err is False and len(lines) == 1 + shown + 1
    assert lines[-1].startswith(f"返回 {n} 行") and f"truncated={flag}" in lines[-1]
    assert ("不能据此给出排名" in lines[-1]) is (flag == "true")


# ── initialize 的 instructions ──
def _initialize(instructions):
    msg = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
    return T._handle("svc", "t", [], lambda n, a: ("", False), msg, instructions)["result"]


def test_initialize_carries_instructions_only_when_given():
    assert _initialize("先 a 再 b")["instructions"] == "先 a 再 b"
    assert "instructions" not in _initialize(None)


def test_action_instructions_name_the_order_and_the_only_write():
    text = M.instructions(t["name"] for t in M.TOOLS)
    assert {t["name"] for t in M.TOOLS} == {t["name"] for t in M.TOOLS if t["name"] in text}
    order = [text.index(n) for n in ("check_readiness", "search_concept", "describe_metric", "query_metric")]
    assert order == sorted(order)
    assert "除 invoke_action 外所有工具都只读" in text and M.instructions([]) == ""


def test_build_instructions_cover_every_build_tool_and_the_status_boundary():
    assert {t["name"] for t in B.TOOLS} == {t["name"] for t in B.TOOLS if t["name"] in B.INSTRUCTIONS}
    assert "start_build" in B.INSTRUCTIONS and "certified" in B.INSTRUCTIONS


# ── MCP 调用的每个接口在服务端都存在(接口改名后工具会静默失效) ──
_ARGS = {"invoke_action": {"action_id": "a", "params": {}, "operator": "o"}, "get_action_status": {"id": "x"},
         "search_concept": {"q": "q"}, "describe_metric": {"name": "n"}, "query_metric": {"name": "n"},
         "check_sql": {"sql": "SELECT 1"}, "search_docs": {"q": "q"}, "start_build": {"q": "q"},
         "get_build": {"job_id": "j"}, "wait_build": {"job_id": "j", "timeout": 1}, "get_quality": {"graph": "g"},
         "review_queue": {"graph": "g"}}
_RICH = {"metric": {"name": "n", "status": "certified"}, "types": [], "items": [], "hits": [], "state": "done"}


def _called_routes(monkeypatch):
    calls = []

    def record(method, path, payload=None, timeout=None):
        calls.append((method, path))
        return json.loads(json.dumps(_RICH)), None
    for t in M.TOOLS:
        M.call_tool(t["name"], _ARGS.get(t["name"], {}), http=record)
    M.agent_profile("agent_abcdef123456", http=record, attempts=1)
    monkeypatch.setattr(B, "_http", record)
    for t in B.TOOLS:
        B.call_tool(t["name"], _ARGS.get(t["name"], {}))
    return calls


def test_every_route_an_mcp_tool_calls_exists_in_the_application(monkeypatch):
    import server
    adapter = server.app.url_map.bind("localhost")
    calls = _called_routes(monkeypatch)
    assert {(m, urlsplit(p).path) for m, p in calls} >= {("GET", "/api/health"), ("POST", "/api/build/jobs")}
    missing = []
    for method, path in calls:
        try:
            adapter.match(urlsplit(path).path, method=method)
        except Exception as e:                    # NotFound / MethodNotAllowed
            missing.append(f"{method} {path}: {type(e).__name__}")
    assert missing == []


# ── 安装后的包与源码一致(CI 在干净环境里运行 scripts/mcp_wheel_smoke.py) ──
def _launcher(tmp_path, module):
    import sys
    from pathlib import Path
    script = tmp_path / module
    script.write_text(f"#!/bin/sh\nexec {sys.executable} {Path(__file__).resolve().parents[2] / (module + '.py')}\n")
    script.chmod(0o755)
    return str(script)


def test_wheel_smoke_accepts_matching_entry_points_and_names_any_mismatch(tmp_path):
    from scripts import mcp_wheel_smoke as S
    command = _launcher(tmp_path, "mcp_action_server")
    assert S.check(command, [t["name"] for t in M.TOOLS]) == []
    problems = S.check(command, [t["name"] for t in M.TOOLS][1:])
    assert len(problems) == 1 and "与源码" in problems[0]


def test_ci_installs_the_wheel_outside_the_repository_on_python_3_10():
    from pathlib import Path
    import yaml
    ci = yaml.safe_load((Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    job = ci["jobs"]["mcp_py310"]
    assert job["steps"][1]["with"]["python-version"] == "3.10"
    script = "\n".join(s.get("run", "") for s in job["steps"])
    assert "python -m build --wheel" in script and "python -m venv /tmp/mcp-smoke" in script
    assert "scripts/mcp_wheel_smoke.py /tmp/mcp-smoke/bin" in script
    assert "mcp_py310" in ci["jobs"]["required_unit_gate"]["needs"]
