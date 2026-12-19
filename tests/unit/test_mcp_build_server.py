"""构建工具的声明、作业状态和权限。"""
import time

import pytest

mcp = pytest.importorskip("mcp_build_server")


class TestToolDeclarations:
    def test_start_build_requires_q_only(self):
        by = {t["name"]: t for t in mcp.TOOLS}
        assert by["start_build"]["inputSchema"]["required"] == ["q"]
        assert by["get_build"]["inputSchema"]["required"] == ["job_id"]
        assert by["wait_build"]["inputSchema"]["required"] == ["job_id"]
        assert by["get_quality"]["inputSchema"]["required"] == ["graph"]
        assert by["review_queue"]["inputSchema"]["required"] == ["graph"]

    def test_only_start_build_is_a_write_tool(self):
        writers = {t["name"] for t in mcp.TOOLS if not t["annotations"].get("readOnlyHint")}
        assert writers == {"start_build"}
        a = next(t["annotations"] for t in mcp.TOOLS if t["name"] == "start_build")
        assert a["destructiveHint"] is False and a["idempotentHint"] is False


class TestGovernanceBoundary:
    """构建产物状态只由服务端数据裁决与人工评审产生;Agent 工具面不得绕过。"""

    def test_status_writing_tools_are_never_exposed(self):
        names = {t["name"] for t in mcp.TOOLS}
        banned = {"set_verified", "set_asserted", "set_certified", "approve", "deny",
                  "approve_action", "delete_graph", "review", "confirm_metric"}
        assert not (names & banned)
        assert names == {"list_build_sources", "list_build_skills", "list_built_graphs",
                         "start_build", "get_build", "wait_build", "get_quality", "review_queue"}

    def test_unknown_tool_is_rejected(self):
        text, is_err = mcp.call_tool("set_verified", {})
        assert is_err and "未知工具" in text


class TestBaseResolution:
    def test_wildcard_host_falls_back_to_loopback(self, monkeypatch):
        monkeypatch.setenv("DATAMIND_HOST", "0.0.0.0")
        monkeypatch.setenv("DATAMIND_PORT", "9001")
        assert mcp._default_base() == "http://localhost:9001"

    def test_host_and_port_compose(self, monkeypatch):
        monkeypatch.setenv("DATAMIND_HOST", "example.internal")
        monkeypatch.setenv("DATAMIND_PORT", "8100")
        assert mcp._default_base() == "http://example.internal:8100"


class TestStartBuild:
    """构建作业由 DataMind 服务端持有(DR-101):这里只提交和查询,作业不在 MCP 进程里。"""

    def _fake_server(self, monkeypatch, events, state="done", submit_error=None):
        seen = {"posts": [], "gets": []}

        def fake(method, path, payload=None, timeout=20):
            if method == "POST":
                seen["posts"].append((path, payload))
                return (None, submit_error) if submit_error else ({"job_id": "bj_fake01", "state": "running"}, None)
            seen["gets"].append(path)
            if "bj_fake01" not in path:
                return None, "构建作业不存在"
            return {"job_id": "bj_fake01", "state": state, "events": events, "next": len(events), "elapsed": 3.2}, None
        monkeypatch.setattr(mcp, "_http", fake)
        return seen

    def _start(self, **args):
        text, err = mcp.call_tool("start_build", {"q": "建本体", **args})
        assert not err and "job_id=" in text, text
        return text.split("job_id=")[1].split("(")[0].strip()

    def test_requires_q(self):
        text, err = mcp.call_tool("start_build", {})
        assert err and "q" in text

    def test_rejects_bad_source(self):
        text, err = mcp.call_tool("start_build", {"q": "建销售本体", "source": "../etc"})
        assert err and "source" in text

    def test_job_is_submitted_to_the_server_and_reports_done(self, monkeypatch):
        seen = self._fake_server(monkeypatch, [
            {"type": "step", "step": "intake", "ok": True, "info": "接收诉求"},
            {"type": "status", "text": "数据验证中"},
            {"type": "done", "graph_key": "built_ab12cd", "name": "销售本体",
             "method": "LLM 辅助提议", "summary": "覆盖订单与客户",
             "stats": {"objects": 9, "links": 10, "verified": 6},
             "quality": {"result": "review", "summary": {"blocking_issues": 0, "review_items": 3}}},
        ])
        job_id = self._start(q="建销售本体", source="demo", skills=["ontology-semi-auto"], cqs=["上月销售额多少?"])
        assert job_id == "bj_fake01"
        path, payload = seen["posts"][0]
        assert path == "/api/build/jobs"
        assert payload["q"] == "建销售本体" and payload["source"] == "demo"
        assert payload["skills"] == ["ontology-semi-auto"] and payload["cqs"] == ["上月销售额多少?"]
        text, err = mcp.call_tool("get_build", {"job_id": job_id})
        assert not err and "built_ab12cd" in text and "verified 6" in text and "待复核" in text

    def test_job_survives_the_process_that_started_it(self, monkeypatch):
        """另一个进程(没有任何本地状态)凭作业号就能查到结果:桥接层每个请求起一个进程时必须如此。"""
        self._fake_server(monkeypatch, [{"type": "done", "graph_key": "built_x", "stats": {}, "quality": {}}])
        assert not hasattr(mcp, "_JOBS")
        text, err = mcp.call_tool("get_build", {"job_id": "bj_fake01"})
        assert not err and "built_x" in text

    def test_submit_failure_is_reported_not_swallowed(self, monkeypatch):
        self._fake_server(monkeypatch, [], submit_error="只能在自建本体(built_*)上迭代")
        text, err = mcp.call_tool("start_build", {"q": "建本体", "base_graph": "demo"})
        assert err and "built_" in text

    def test_state_done_without_a_done_event_is_an_error_not_success(self, monkeypatch):
        """DR-056 同规:必须有 done 事件才算完成;半程流不得冒充成功。"""
        self._fake_server(monkeypatch, [{"type": "step", "step": "intake", "ok": True, "info": "接收诉求"}])
        text, err = mcp.call_tool("get_build", {"job_id": "bj_fake01"})
        assert err and "done" in text

    def test_error_event_marks_job_failed(self, monkeypatch):
        self._fake_server(monkeypatch, [{"type": "error", "error": "数据源为空"}], state="error")
        text, err = mcp.call_tool("get_build", {"job_id": "bj_fake01"})
        assert err and "数据源为空" in text

    @pytest.mark.parametrize("state,why", [("cancelled", "构建已取消"), ("interrupted", "服务重启,构建中断")])
    def test_cancelled_or_interrupted_job_is_reported_as_failed_with_the_reason(self, monkeypatch, state, why):
        seen = self._fake_server(monkeypatch, [{"type": "error", "error": why}], state=state)
        text, err = mcp.call_tool("get_build", {"job_id": "bj_fake01"})
        assert err and why in text and seen["gets"]

    def test_get_build_unknown_job_is_an_error(self, monkeypatch):
        self._fake_server(monkeypatch, [])
        text, err = mcp.call_tool("get_build", {"job_id": "bj_nope"})
        assert err and "未找到" in text

    def test_get_build_running_shows_progress(self, monkeypatch):
        self._fake_server(monkeypatch, [{"type": "step", "step": "intake", "ok": True, "info": "接收诉求"}],
                          state="running")
        text, err = mcp.call_tool("get_build", {"job_id": "bj_fake01"})
        assert not err and "构建进行中" in text and "接收诉求" in text

    def test_wait_build_returns_when_finished(self, monkeypatch):
        seen = self._fake_server(monkeypatch, [{"type": "done", "graph_key": "built_x", "stats": {}, "quality": {}}])
        text, err = mcp.call_tool("wait_build", {"job_id": "bj_fake01", "timeout": 5})
        assert not err and "built_x" in text and "wait=" in seen["gets"][0]

    def test_wait_build_gives_up_at_its_deadline_while_still_running(self, monkeypatch):
        self._fake_server(monkeypatch, [], state="running")
        t0 = time.time()
        text, err = mcp.call_tool("wait_build", {"job_id": "bj_fake01", "timeout": 1})
        assert not err and "构建进行中" in text and time.time() - t0 < 5

    @pytest.mark.parametrize("tool", ["get_build", "wait_build"])
    @pytest.mark.parametrize("args", [{}, {"job_id": ""}, {"job_id": "   "}, {"job_id": "\t"}])
    def test_build_status_tools_reject_blank_job_id_without_http(self, monkeypatch, tool, args):
        calls = []
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: calls.append((a, k)) or (None, "HTTP 404"))
        text, err = mcp.call_tool(tool, args)
        assert err is True and text == "参数 job_id 必填" and not calls


class TestRenderers:
    """工具回文是模型唯一能读到的东西:参数名、状态、验收语义必须原样传达。"""

    def test_sources_renders_ids_and_readiness(self, monkeypatch):
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: (
            {"sources": [{"id": "demo", "name": "示例主库", "kind": "sqlite", "tables": 108, "ready": True},
                         {"id": "uploads", "name": "上传数据库", "kind": "sqlite", "tables": 0, "ready": False}],
             "assets": [{"name": "说明.md", "usable": True}]}, None))
        text, err = mcp.call_tool("list_build_sources", {})
        assert not err and "id=demo" in text and "就绪" in text and "不可用" in text
        assert "说明.md" in text and "source" in text

    def test_skills_empty_is_honest_error(self, monkeypatch):
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: ([], None))
        text, err = mcp.call_tool("list_build_skills", {})
        assert err and "暂无" in text

    def test_built_graphs_render_quality_and_hint(self, monkeypatch):
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: (
            [{"key": "built_a1", "name": "销售本体", "objects": 9, "links": 10,
              "verified": 6, "quality_result": "review", "rounds": 2, "ts": "09-11 10:00"}], None))
        text, err = mcp.call_tool("list_built_graphs", {})
        assert not err and "built_a1" in text and "待复核" in text and "base_graph" in text

    def test_quality_renders_result_and_issues(self, monkeypatch):
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: (
            {"result": "fail", "summary": {"blocking_issues": 1, "review_items": 2, "verified_checked": 6},
             "blocking_issues": [{"type": "verified_missing_join_key", "desc": "缺连接键", "fix": "重新取证"}],
             "review_queue": [{"type": "candidate_relations", "desc": "3 条候选"}],
             "cq": {"provided": False}}, None))
        text, err = mcp.call_tool("get_quality", {"graph": "built_a1"})
        assert not err and "不通过" in text and "缺连接键" in text and "重新取证" in text
        assert "未提供" in text and "不冒充已验收" in text

    def test_review_queue_renders_pending_and_human_boundary(self, monkeypatch):
        monkeypatch.setattr(mcp, "_http", lambda method, path, payload=None: (
            {"graph": "built_a1", "counts": {"total": 10, "pending": 2, "approved": 5,
                                             "rejected": 1, "disputed": 2, "obj_candidate": 1},
             "rows": [{"sn": "销售订单", "s": "fact_sales_order", "verb": "关联",
                       "tn": "客户", "t": "dim_customer", "status": "candidate",
                       "semantic": "pass", "overlap": 88.0, "pending": True},
                      {"sn": "工单", "s": "fact_wo", "verb": "关联", "tn": "客户",
                       "t": "dim_customer", "status": "verified", "semantic": "fail",
                       "overlap": 90.0, "pending": True}]}, None))
        text, err = mcp.call_tool("review_queue", {"graph": "built_a1"})
        assert not err
        assert "待人审 2" in text and "fact_sales_order" in text and "88.0" in text
        assert "由人在 DataMind" in text or "界面" in text

    def test_upstream_error_is_surfaced_as_tool_error(self, monkeypatch):
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: (None, "DataMind 服务不可达"))
        for tool in ("list_build_sources", "list_build_skills", "list_built_graphs"):
            text, err = mcp.call_tool(tool, {})
            assert err and "不可达" in text

    @pytest.mark.parametrize("tool", ["get_quality", "review_queue"])
    @pytest.mark.parametrize("args", [{}, {"graph": ""}, {"graph": "   "}, {"graph": "\t"}])
    def test_quality_and_review_tools_reject_blank_graph_without_http(self, monkeypatch, tool, args):
        calls = []
        monkeypatch.setattr(mcp, "_http", lambda *a, **k: calls.append((a, k)) or ({}, None))
        text, err = mcp.call_tool(tool, args)
        assert err is True and text == "参数 graph 必填" and not calls


class TestLogSanitization:
    def test_control_characters_are_stripped(self, capsys):
        mcp._log("正常\n伪造的第二行\r\x1b[2J")
        err = capsys.readouterr().err
        assert err.count("\n") == 1 and "␊" in err
