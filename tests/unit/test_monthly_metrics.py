"""Monthly gross margin uses the order scope and fields available in the sample database."""

import json
import sqlite3

import pytest

import server


def quickstart_months(path):
    """The public quickstart is also an acceptance fixture with independent expected answers."""
    from pathlib import Path

    sql = Path(__file__).resolve().parents[2] / "examples" / "sample_db.sql"
    with sqlite3.connect(path) as con:
        con.executescript(sql.read_text())
    return [34.40, 33.85, 34.52, 34.10, 14.97, 14.71]


@pytest.fixture
def tutorial(tmp_path, monkeypatch):
    db = str(tmp_path / "tutorial.db")
    expected = quickstart_months(db)
    monkeypatch.setattr(server, "DB", db)
    monkeypatch.setattr(server, "agent_sql_plan", lambda *args, **kw: None)
    monkeypatch.setattr(server, "_match_qa_skill", lambda q: None)
    monkeypatch.setattr(server, "narrative_llm", lambda *args, **kw: None)
    return server.app.test_client(), db, expected


@pytest.mark.parametrize("route", ["/api/chat", "/api/chat/stream"])
def test_monthly_margin_contract(tutorial, route):
    client, db, expected = tutorial
    body = {"q": "按订单月份统计销售毛利率", "cache_policy": "bypass"}

    def ask():
        r = client.post(route, json=body)
        if route.endswith("/stream"):
            events = [
                json.loads(line[6:])
                for line in r.get_data(as_text=True).splitlines()
                if line.startswith("data: ")
            ]
            return next(e for e in events if e.get("type") == "done")
        return r.get_json()

    answer = ask()
    assert answer["answer_status"]["requested"] == ["毛利率"]
    assert answer["answer_status"]["state"] == "answered"
    assert [row["毛利率_pct"] for row in answer["results"][0]["data"]["rows"]] == expected
    assert "2026-05 的销售收入为 234.55 万元，毛利为 34.50 万元，毛利率为 14.71%。" in answer["narrative"]
    with sqlite3.connect(db) as con:
        con.execute("ALTER TABLE fact_sales_order RENAME COLUMN cost TO unknown_cost")
    answer = ask()
    assert answer["answer_status"]["state"] == "unanswered"
    assert "毛利率" in answer["narrative"]
    assert not answer["results"]


def test_scoped_months_and_partial_margin(tutorial):
    client, db, expected = tutorial

    def answer(question):
        return client.post("/api/chat", json={"q": question, "cache_policy": "bypass"}).get_json()

    window = answer("按月统计2026年4月至2026年5月的收入和销售毛利率")
    assert window["answer_status"]["requested"] == ["收入", "毛利率"]
    assert [r["毛利率_pct"] for r in window["results"][0]["data"]["rows"]] == expected[-2:]
    unsupported = answer("按客户统计销售毛利率")
    assert unsupported["answer_status"]["state"] == "unanswered" and not unsupported["results"]
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE fact_sales_order SET amount=0 WHERE order_date LIKE '2026-05%'")
    partial = answer("按订单月份统计销售毛利率")
    assert partial["answer_status"]["state"] == "partial"
    assert partial["results"][0]["data"]["rows"][-1]["毛利率_pct"] is None


def test_engine_cannot_confirm_a_margin_from_its_own_label(tutorial, monkeypatch):
    client, _, _ = tutorial
    sql = "SELECT amount AS 毛利率_pct FROM fact_sales_order ORDER BY order_date LIMIT 1"
    plan = {"analyses": [{"title": "毛利率", "sql": sql}], "margin_sql": sql}
    monkeypatch.setattr(server, "agent_sql_plan", lambda *a, **kw: plan)
    answer = client.post("/api/chat", json={"q": "按月统计销售毛利率", "cache_policy": "bypass"}).get_json()
    assert answer["results"]
    assert answer["answer_status"]["state"] == "unconfirmed"


@pytest.mark.parametrize("route", ["/api/chat", "/api/chat/stream"])
def test_full_history_templates_respect_unsupported_scope(tutorial, route):
    client, _, _ = tutorial
    for question in ("本月销售收入是多少？", "按月统计已交付订单的收入", "2026年各客户的销售订单金额排名",
                     "上月产量", "按产品统计毛利额"):
        response = client.post(route, json={"q": question, "cache_policy": "bypass"})
        if route.endswith("/stream"):
            events = [json.loads(line[6:]) for line in response.get_data(as_text=True).splitlines()
                      if line.startswith("data: ")]
            assert not any(event["type"] == "result" for event in events)
            answer = events[-1]
        else:
            answer = response.get_json()
        assert answer["results"] == []
        assert answer["answer_status"]["state"] == "unanswered"
        assert "未覆盖" in answer["narrative"]


def test_unsupported_time_or_table_never_becomes_an_all_orders_report(tutorial):
    for q in (
        "按月统计2026年5月至2026年4月的销售毛利率",
        "按月统计已交付订单的销售毛利率",
        "各客户销售订单金额和毛利率排名",
    ):
        assert not server.fallback_plan(q)["analyses"]
    assert not server.fallback_plan("按月统计毛利率", focus_tables=["dim_customer"])["analyses"]


def test_incomplete_amounts_never_estimate_profit(tutorial):
    client, db, _ = tutorial
    with sqlite3.connect(db) as c:
        c.execute("UPDATE fact_sales_order SET cost=NULL WHERE order_date LIKE '2026-05%'")
    reply = client.post(
        "/api/chat", json={"q": "按月统计2026年5月的收入和毛利率", "cache_policy": "bypass"}
    ).get_json()
    row = reply["results"][0]["data"]["rows"][0]
    assert row["收入_万"] is not None and row["毛利率_pct"] is None
    assert reply["answer_status"]["state"] == "partial"
