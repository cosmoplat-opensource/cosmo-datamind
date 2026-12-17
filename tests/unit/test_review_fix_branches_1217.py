"""审查修复中新增的拒绝与降级分支:每条分支都给出确定的结果,不把异常原文或半成品交给调用方。"""
import json

import pytest

import bp_engine
import server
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
        raise server._SparqlBusy()
    monkeypatch.setattr(server, "_run_sparql", busy)
    response = client.post("/api/sparql", json={"query": "ASK { ?s ?p ?o }", "graph": "demo"})
    assert response.status_code == 503 and response.json["code"] == "sparql_busy"


def test_state_file_holding_json_null_is_reported_not_treated_as_empty(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("null", encoding="utf-8")
    with pytest.raises(server._ReadProblem) as caught:
        server._read_record(str(path), "记录")
    assert "内容为空" in str(caught.value)


def test_eval_set_missing_is_empty_and_duplicate_ids_are_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_active_source", lambda: None)
    path = tmp_path / "eval.json"
    monkeypatch.setattr(server, "_EVAL_SET_F", str(path))
    assert server._eval_items() == []
    path.write_text(json.dumps({"items": [{"id": "a", "q": "x"}, {"id": "a", "q": "y"}]}), encoding="utf-8")
    with pytest.raises(server._ReadProblem) as caught:
        server._eval_items()
    assert "重复" in str(caught.value)


def test_eval_engines_are_empty_when_runtime_discovery_fails(monkeypatch):
    import agent_runtime

    def broken():
        raise RuntimeError("registry unavailable")
    monkeypatch.setattr(agent_runtime, "available", broken)
    assert server._eval_drivers() == ()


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
