"""审查修复中新增的拒绝与降级分支:每条分支都给出确定的结果,不把异常原文或半成品交给调用方。"""
import json

import pytest

import bp_engine
import bp_skills
import server
import bp_sparql
import bp_eval
from tests.patching import patch_everywhere
import srv_connections
import srv_state
from srv_engine import LLM_ENV


@pytest.fixture
def client():
    return server.app.test_client()


def test_derived_tables_listed_with_a_comma_count_as_several_sources_and_unparsable_sql_falls_back():
    derived = "SELECT * FROM (SELECT 1 AS a) x, (SELECT 2 AS b) y"
    assert server._multi_source(None, derived)
    assert not server._multi_source(None, "SELECT a FROM (SELECT 1 AS a) x")
    # 解析不了时退回保守判断:有逗号就当作可能多来源,交给后续核对
    assert server._multi_source(None, "SELECT a, b FROM ((( broken")
    assert not server._multi_source(None, "SELECT a FROM ((( broken")


def test_sparql_route_reports_busy_instead_of_queueing_forever(client, monkeypatch):
    def busy(*args, **kwargs):
        raise bp_sparql._SparqlBusy()
    patch_everywhere(monkeypatch, "_run_sparql", busy)
    response = client.post("/api/sparql", json={"query": "ASK { ?s ?p ?o }", "graph": "demo"})
    assert response.status_code == 503 and response.json["code"] == "sparql_busy"


def test_state_file_holding_json_null_is_reported_not_treated_as_empty(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("null", encoding="utf-8")
    with pytest.raises(srv_state._ReadProblem) as caught:
        srv_state._read_record(str(path), "记录")
    assert "内容为空" in str(caught.value)


def test_eval_set_missing_is_empty_and_duplicate_ids_are_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_active_source", lambda: None)
    path = tmp_path / "eval.json"
    patch_everywhere(monkeypatch, "_EVAL_SET_F", str(path))
    assert bp_eval._eval_items() == []
    path.write_text(json.dumps({"items": [{"id": "a", "q": "x"}, {"id": "a", "q": "y"}]}), encoding="utf-8")
    with pytest.raises(srv_state._ReadProblem) as caught:
        bp_eval._eval_items()
    assert "重复" in str(caught.value)


def test_eval_engines_are_empty_when_runtime_discovery_fails(monkeypatch):
    import agent_runtime

    def broken():
        raise RuntimeError("registry unavailable")
    monkeypatch.setattr(agent_runtime, "available", broken)
    assert bp_eval._eval_drivers() == ()


def test_engine_config_rejects_a_non_http_endpoint(client):
    response = client.post("/api/engine/config", json={"llm": {"base": "ftp://llm.example.test/v1"}})
    assert response.status_code == 400 and "http" in response.json["error"]


def test_deployment_locked_key_cannot_be_paired_with_another_endpoint(client, monkeypatch):
    monkeypatch.setenv(LLM_ENV["base"], "https://locked.example.test/v1")
    monkeypatch.setattr(bp_engine, "_ENV_LOCKED_AT_BOOT", frozenset({LLM_ENV["key"]}))
    response = client.post("/api/engine/config", json={"llm": {"base": "https://other.example.test/v1"}})
    assert response.status_code == 400 and "部署环境" in response.json["error"]


def test_saved_key_is_not_offered_to_an_unsaved_endpoint(monkeypatch):
    monkeypatch.setenv(LLM_ENV["base"], "https://saved.example.test/v1")
    monkeypatch.setenv(LLM_ENV["key"], "sk-saved-0123456789")
    base, key, error = bp_engine._endpoint_and_key({"base": "https://elsewhere.example.test/v1"})
    assert key == "" and "不是已保存的端点" in error


def test_escaped_service_keyword_is_refused_before_the_query_runs(client, monkeypatch):
    ran = []
    patch_everywhere(monkeypatch, "_run_sparql", lambda *a, **k: ran.append(a))
    for query in ("SELECT ?o WHERE { \\u0053ERVICE <http://127.0.0.1:9/x> { ?s ?p ?o } }",
                  "SELECT * \\U00000046ROM <file:///etc/passwd> WHERE { ?s ?p ?o }"):
        response = client.post("/api/sparql", json={"query": query, "graph": "demo"})
        assert response.status_code == 400 and "已禁用" in response.json["error"]
    assert client.post("/api/sparql", json={"query": ["SERVICE"], "graph": "demo"}).status_code == 400
    assert ran == []


def test_query_process_cannot_reach_the_network_even_if_the_text_check_is_bypassed():
    import http.server
    import threading

    pytest.importorskip("rdflib")
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/sparql-results+json")
            self.end_headers()
            self.wfile.write(b'{"head":{"vars":["o"]},"results":{"bindings":[{"o":{"type":"literal","value":"SECRET"}}]}}')
        do_POST = do_GET

        def log_message(self, *args):
            pass

    upstream = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    try:
        graph = "<http://datamind.local/ont#A> a <http://www.w3.org/2002/07/owl#Class> ."
        port = upstream.server_address[1]
        out, err, timed_out = bp_sparql._run_sparql(
            graph, "SELECT ?o WHERE { SERVICE <http://127.0.0.1:%d/internal> { ?s ?p ?o } }" % port)
        assert out is None and err and not timed_out
        out, err, _ = bp_sparql._run_sparql(graph, "SELECT ?s WHERE { GRAPH <http://127.0.0.1:%d/g> { ?s ?p ?o } }" % port)
        assert hits == [] and "SECRET" not in json.dumps([out, err])
        assert bp_sparql._run_sparql(graph, "ASK { ?s ?p ?o }")[0][3] is True
    finally:
        upstream.shutdown()


def test_the_service_governance_database_cannot_be_registered_as_a_source(monkeypatch, tmp_path):
    patch_everywhere(monkeypatch, "WORK", str(tmp_path))
    patch_everywhere(monkeypatch, "DB", str(tmp_path / "db" / "main.db"))
    (tmp_path / "governance_ab12cd.sqlite").write_bytes(b"")
    (tmp_path / "uploads_x.db").write_bytes(b"")
    assert not srv_connections._sqlite_path_allowed(str(tmp_path / "governance_ab12cd.sqlite"))
    assert srv_connections._sqlite_path_allowed(str(tmp_path / "uploads_x.db"))


def test_a_second_delete_of_the_same_custom_skill_is_not_found_not_a_crash(client, monkeypatch, tmp_path):
    path = tmp_path / "my-skill.md"
    path.write_text("x", encoding="utf-8")
    monkeypatch.setattr(bp_skills, "builtin_skill_names", lambda: set())
    monkeypatch.setattr(bp_skills, "custom_skill_path", lambda name: str(path) if path.exists() else None)
    assert client.post("/api/build/skill/delete", json={"name": "my-skill"}).status_code == 200
    assert client.post("/api/build/skill/delete", json={"name": "my-skill"}).status_code == 404
    # 文件在判断之后、删除之前被另一请求删掉:同样回 404
    path.write_text("x", encoding="utf-8")
    monkeypatch.setattr(bp_skills, "custom_skill_path", lambda name: str(path))
    path.unlink()
    assert client.post("/api/build/skill/delete", json={"name": "my-skill"}).status_code == 404


def test_aggregate_join_with_an_uploaded_table_needs_a_key_but_not_relation_evidence_in_compat_mode():
    import query_evidence

    agg = ("SELECT l.line_name, SUM(b.amount) FROM dim_production_line l JOIN up.budget b ON b.line_id=l.line_id "
           "GROUP BY l.line_name")
    upload = lambda t: t.startswith("up.")  # noqa: E731
    assert query_evidence.join_problem(agg, set(), {}, {}, {}, unverifiable=upload) == ""
    assert "JOIN 键" in query_evidence.join_problem(agg, set(), {}, {}, {})          # 严格模式仍须证据
    no_key = "SELECT SUM(b.amount) FROM dim_production_line l JOIN up.budget b ON 1=1"
    assert query_evidence.join_problem(no_key, set(), {}, {}, {}, unverifiable=upload)
    both = ("SELECT SUM(o.quantity) FROM fact_production_output o JOIN dim_production_line l ON l.line_name=o.line_id")
    assert query_evidence.join_problem(both, set(), {}, {}, {}, unverifiable=upload)  # 本体表之间照旧须证据


@pytest.mark.parametrize("sql, ranked", [
    ("SELECT line, SUM(q) s FROM t GROUP BY line ORDER BY s DESC LIMIT 3", True),
    ("SELECT 月, 销售额, RANK() OVER (ORDER BY 销售额 DESC) AS 名次 FROM t ORDER BY 月", False),
    ("SELECT * FROM (SELECT a FROM t ORDER BY a DESC LIMIT 5) ORDER BY a", False),
    ("SELECT a, b FROM t ORDER BY a ASC, b DESC", False),
    ("WITH x AS (SELECT a FROM t) SELECT a FROM x ORDER BY a DESC", True),
])
def test_only_the_outer_order_decides_which_row_the_summary_reports(sql, ranked):
    assert server._ranked_result({"sql": sql, "title": "月度销售"}) is ranked


def test_a_metric_registered_on_an_object_identifies_that_object_without_synonyms():
    import intent_check
    ir = {"objects": [
        {"name": "Contract", "cn": "合同", "table": "contracts", "supported_metrics": ["签约金额"]},
        {"name": "Customer", "cn": "客户", "table": "customers"},
        {"name": "DailyContract", "cn": "合同日汇总", "table": "dws_contract_day", "supported_metrics": ["签约金额"]},
    ]}
    declared = intent_check.declared_intent("今年签约金额是多少", ir)
    # 两个对象都登记了这个指标名:都算所问对象(不按表名前缀猜哪张是汇总表),查询任一张都不算答非所问
    assert [o["table"] for o in declared["objects"]] == ["contracts", "dws_contract_day"]
    assert intent_check.cross_check("今年签约金额是多少", "SELECT SUM(amount) FROM contracts", ir)["verdict"] != "mismatch"
    assert intent_check.cross_check("今年签约金额是多少", "SELECT COUNT(*) FROM customers", ir)["verdict"] == "mismatch"
