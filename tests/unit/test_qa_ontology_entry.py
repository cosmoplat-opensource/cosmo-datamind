# -*- coding: utf-8 -*-
"""从本体新建深度问数的作用域与可执行性回归。"""
import json
import pathlib
import pytest

import server
import srv_graph_store
import usage_stat
from tests.ui_page import page_source
from tests.patching import patch_everywhere


ROOT = pathlib.Path(__file__).resolve().parents[2]
UI = page_source()
QA_UI = (ROOT / "ui" / "modules" / "qa-ontology.js").read_text(encoding="utf-8")
QA_HISTORY = (ROOT / "ui" / "modules" / "qa-history.js").read_text(encoding="utf-8")
I18N = (ROOT / "ui" / "modules" / "i18n.js").read_text(encoding="utf-8")   # 界面文字词典(DR-207)


@pytest.fixture
def order_sources(make_sqlite, monkeypatch):
    schema = ("id INTEGER, amount REAL", [])
    patch_everywhere(monkeypatch, "DB", make_sqlite({"fact_order": schema}, "main.db"))
    patch_everywhere(monkeypatch, "UPLOAD_DB", make_sqlite({"upload_order": schema}, "uploads.db"))


def test_graph_profile_distinguishes_main_upload_and_unavailable(order_sources):
    ir = {"objects": [
        {"id": "a", "table": "fact_order"},
        {"id": "b", "tables": ["upload_order"]},
        {"id": "c", "table": "external_order"},
    ]}
    profile = server._qa_graph_profile(ir)
    assert profile["queryable"] is True
    assert profile["available_tables"] == ["fact_order", "up.upload_order"]
    assert profile["unavailable_tables"] == ["external_order"]
    summary = server._qa_graph_summary(ir)
    assert summary["available_table_count"] == 2
    assert summary["unavailable_table_count"] == 1
    assert "available_tables" not in summary


def test_qa_anchor_qualifies_upload_and_removes_unavailable_binding(order_sources, monkeypatch):
    ir = {"objects": [
        {"id": "a", "table": "fact_order"},
        {"id": "b", "tables": ["upload_order"]},
        {"id": "c", "table": "external_order"},
    ], "links": []}
    monkeypatch.setattr(server, "_anchor_ir", lambda keys: (json.loads(json.dumps(ir)), ["custom"], ""))
    actual, keys, fallback, profile = server._qa_anchor_ir(["custom"])
    assert (keys, fallback, profile["queryable"]) == (["custom"], "", True)
    assert [o.get("table") for o in actual["objects"]] == ["fact_order", "up.upload_order", None]
    assert actual["objects"][1]["tables"] == ["up.upload_order"]
    assert actual["objects"][2]["qa_unavailable_table"] == "external_order"


def test_selected_unqueryable_ontology_stops_before_llm(monkeypatch):
    ir = {"objects": [{"id": "x", "cn": "外部订单", "table": "not_connected_table"}], "links": []}
    monkeypatch.setattr(server, "_anchor_ir", lambda keys: (json.loads(json.dumps(ir)), ["custom"], ""))
    client = server.app.test_client()
    sync = client.post("/api/chat", json={"q": "订单有多少", "graphs": ["custom"], "nocache": True})
    assert sync.status_code == 422
    assert sync.get_json()["code"] == "ontology_not_queryable"
    stream = client.post("/api/chat/stream", json={"q": "订单有多少", "graphs": ["custom"], "nocache": True})
    body = stream.get_data(as_text=True)
    assert '"code": "ontology_not_queryable"' in body
    assert "尚未接入当前问数连接" in body
    assert "plan_ready" not in body


def test_selected_ontology_strict_gate_rejects_other_catalog_table():
    ir = {"objects": [{"id": "a", "table": "allowed_table"}], "links": []}
    ok, why = server._validate_sql_ontology("SELECT * FROM other_table", ir, strict=True)
    assert ok is False and "不在本体" in why


def test_fallback_answers_customer_ranking_instead_of_monthly_sales():
    # 维度与连接路径取自图谱登记的关系,不在代码里写表名
    plan = server.fallback_plan("各客户的销售订单金额排名", srv_graph_store.load_ir("demo"))
    assert len(plan["analyses"]) == 1
    analysis = plan["analyses"][0]
    assert analysis["title"] == "客户销售额排名（默认范围：全部订单）"
    assert 'LEFT JOIN "dim_customer"' in analysis["sql"]
    assert 'GROUP BY 1, "__k0" ORDER BY 2 DESC' in analysis["sql"] and analysis["sql"].endswith("LIMIT 50")


def test_selected_built_ontology_executes_correct_fallback_end_to_end(monkeypatch):
    # 固定使用示例库，避免本机 DATAMIND_DB 指向不包含销售订单表的数据库。
    patch_everywhere(monkeypatch, "DB", str(ROOT / "examples" / "demo_metrics.db"))
    monkeypatch.setattr(server, "agent_sql_plan", lambda *_a, **_kw: None)
    monkeypatch.setattr(server, "_match_qa_skill", lambda _q: None)
    monkeypatch.setattr(server, "narrative_llm", lambda *_a, **_kw: None)
    monkeypatch.setattr(usage_stat, "record", lambda *_a, **_kw: None)
    server._QA_CACHE.clear()
    response = server.app.test_client().post("/api/chat", json={
        "q": "各客户的销售订单金额排名", "graphs": ["built_qsdemo"], "nocache": True})
    assert response.status_code == 200
    data = response.get_json()
    assert data["anchor"]["ontology"]["keys"] == ["built_qsdemo"]
    assert data["results"][0]["title"] == "客户销售额排名"
    assert data["results"][0]["data"]["rows"]
    assert data["results"][0]["data"]["columns"] == ["客户", "销售额_元"]


def test_ui_has_direct_entry_dynamic_scope_and_conversation_snapshot():
    assert 'id="g_ask"' in UI and "dqStartFromOntology($('#g_sel').value)" in UI
    assert "/assets/modules/qa-ontology.js" in UI
    assert "dqStartFromOntology" in QA_UI
    assert "scope: dqScopeSnapshot()" in QA_HISTORY
    assert "dqRestoreScope(c)" in QA_HISTORY
    assert "graphNames: dqScopeNames(DQ_DS)" in QA_UI
    assert "availableCount: dqScopeAvailable(DQ_DS)" in QA_UI
    assert "anchor.ontology.names" in QA_UI
    assert "tx('qa.hero.keep')" in QA_UI and "'qa.hero.keep': '新对话沿用该本体。'" in I18N
    assert "tx('qa.ds.all_graphs'" in UI and "全选可问数图谱" in I18N
