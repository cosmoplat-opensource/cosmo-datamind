# -*- coding: utf-8 -*-
"""WHERE 未能读入的指标候选(DR-233):单独成项,不判 verified,人工确认前不参与问数。

库里 100 元:已支付 40、已结清 20、已作废 40。已支付或已结清的正确合计是 60。"""
import json

import pytest

import concept_profile
import metric_contract as MC
import metric_mining as MM
import metric_pipeline as MP
import qa_measure
import query_evidence
import server
import srv_graph_store
from tests.patching import patch_everywhere

PAID = "SELECT SUM(amount) AS paid_revenue FROM orders WHERE status = 'paid' OR status = 'settled'"
TOTAL = "SELECT SUM(amount) AS total_amount FROM orders"
ROWS = [(1, 40.0, "paid", "2026-01-05"), (2, 20.0, "settled", "2026-01-06"), (3, 40.0, "void", "2026-01-07")]
DDL = "id INTEGER PRIMARY KEY, amount REAL, status TEXT, order_date DATE"
TAB = {"orders": [("id", "INTEGER"), ("amount", "REAL"), ("status", "TEXT"), ("order_date", "DATE")]}
IR = {"objects": [{"id": "orders", "name": "orders", "cn": "订单", "table": "orders"}], "relations": []}
PLAIN_ID = "mine.orders.amount.sum"


def _mined(*statements, gold=None):
    sql = {f"{i}.sql": s for i, s in enumerate(statements)}
    return MM.collect(TAB, sql, None, None, gold)["candidates"]


def _run(db, *statements, gold=None):
    sql = {f"{i}.sql": s for i, s in enumerate(statements)}
    layers = MP.run(db, IR, TAB, sql, None, None, gold)["metric_layers"]
    return {**IR, "metric_layers": layers}


def _by_name(ir):
    return {m["name"]: m for m in ir["metric_layers"]["atomic"]}


# ── 从上传到问数 ────────────────────────────────────────────────────

@pytest.fixture
def build(tmp_path, make_sqlite, monkeypatch, runtime_queue):
    """上传 .sql 文件并构建图谱,返回图谱键。"""
    patch_everywhere(monkeypatch, "WORK", str(tmp_path))
    patch_everywhere(monkeypatch, "DB", make_sqlite({"orders": (DDL, ROWS)}))
    patch_everywhere(monkeypatch, "_load_conns", lambda: [])
    patch_everywhere(monkeypatch, "_eval_items", lambda: [])
    proposal = {"objects": [{"name": "orders", "cn": "订单", "table": "orders", "kind": "entity"}], "relations": []}

    def go(*statements):
        for i, s in enumerate(statements):
            (tmp_path / f"uploads_{i}.sql").write_text(s, encoding="utf-8")
        runtime_queue("invalid", proposal, *[(False, "busy")] * 6)
        reply = server.app.test_client().post("/api/build/inquire", json={"source": "demo", "q": "订单信息"})
        out = [json.loads(s[6:]) for s in reply.get_data(as_text=True).splitlines() if s.startswith("data: ")]
        assert out[-1]["type"] == "done", out[-1]
        return out[-1]["graph_key"]
    return go


def _listed(key):
    layers = server.app.test_client().get(f"/api/metrics?graph={key}").get_json()
    return {m["name"]: m for m in layers["atomic"]}


@pytest.mark.parametrize("statements", [(PAID, TOTAL), (TOTAL, PAID)], ids=["filtered-first", "total-first"])
def test_a_built_graph_keeps_the_total_apart_from_the_metric_whose_filter_was_not_read(build, statements):
    listed = _listed(build(*statements))
    assert set(listed) == {"paid_revenue", "total_amount"}
    total, paid = listed["total_amount"], listed["paid_revenue"]
    assert total["id"] == PLAIN_ID and total["status"] == "verified" and total["evidence"]["value"] == 100
    assert not total["suspension"]
    assert paid["id"] != PLAIN_ID and paid["status"] == "candidate" and paid["evidence"]["match"] is None
    assert "WHERE status = 'paid' OR status = 'settled'" in paid["suspension"]


def test_questions_use_the_metric_only_after_a_person_confirms_it(build):
    key, client = build(PAID, TOTAL), server.app.test_client()
    question = "paid_revenue 是多少"
    mid = _listed(key)["paid_revenue"]["id"]

    def quick():
        return client.get(f"/api/metric/quick?graph={key}&name={mid}")

    def rules():
        return [x for x in server.build_context(question, graph_keys=[key]).splitlines() if x.startswith("相关指标")]

    assert quick().status_code == 409 and quick().get_json()["code"] == "metric_not_usable"
    assert not any("paid_revenue" in x for x in rules())
    ir = srv_graph_store.load_ir(key)
    assert qa_measure.source(question, ir) is None and not server._metric_cards(question, ir)
    assert query_evidence.contracts(question, ir) == []            # 不核对,也不因此拒绝回答
    assert server._direct_plan(question, ir) is None

    done = client.post("/api/metric/status", json={"graph": key, "metric": mid, "status": "certified", "reviewer": "王工"})
    assert done.status_code == 200
    assert client.post("/api/metric/adjudicate", json={"graph": key}).status_code == 200
    kept = _listed(key)["paid_revenue"]
    assert kept["status"] == "certified" and not kept["suspension"]  # 重新核验不会再拿原语句否定人工确认
    assert quick().status_code == 200
    ir = srv_graph_store.load_ir(key)
    assert qa_measure.source(question, ir).label == "paid_revenue"
    assert [m["name"] for m in query_evidence.contracts(question, ir)] == ["paid_revenue"]
    assert any("paid_revenue" in x for x in rules())


# ── 标识与合并 ──────────────────────────────────────────────────────

@pytest.mark.parametrize("where", [
    "status LIKE 'pa%'", "amount BETWEEN 1 AND 50", "status = 'paid' OR amount > 9", "(status = 'paid')",
    "status IN ('paid', NULL)", "status IN (SELECT status FROM t LIMIT 5)", "status IN (lower('PAID'))", "status IN ()",
    "lower(status) IN ('paid')", "status IN ('paid') AND amount BETWEEN 1 AND 50",
    f"status IN ({', '.join(repr(str(i)) for i in range(51))})",
])
def test_every_unread_condition_gets_its_own_entry(where):
    paid, total = _mined(f"SELECT SUM(amount) AS part FROM orders WHERE {where} GROUP BY status LIMIT 5", TOTAL)
    assert paid["unread_where"] == where and paid["references"] == [] and paid["filters"] == []
    assert total["id"] == PLAIN_ID and paid["id"].startswith(PLAIN_ID + ".w")
    assert len(total["references"]) == 1


def test_a_bracket_directly_after_where_is_still_a_condition():
    paid, _total = _mined("SELECT SUM(amount) AS part FROM orders WHERE(status = 'paid')", TOTAL)
    assert paid["unread_where"] == "(status = 'paid')"


def test_spacing_and_keyword_case_do_not_change_the_id():
    rows = _mined(PAID, "select sum(amount) as again from orders where  STATUS = 'paid'\n or  status='settled'  ;")
    assert len(rows) == 1 and rows[0]["name"] == "paid_revenue" and len(rows[0]["provenance"]) == 2


@pytest.mark.parametrize("a, b", [
    ("status IN ('paid')", "status IN ('void')"),
    ("status IN ('Paid')", "status IN ('paid')"),
    ("status IN ('in  transit')", "status IN ('in transit')"),
    ("status IN ('order placed')", "status IN ('order void')"),
    ("id IN (SELECT id FROM t LIMIT 5) AND amount > 1", "id IN (SELECT id FROM t LIMIT 9) AND amount > 1"),
])
def test_different_conditions_stay_apart(a, b):
    rows = _mined(*(f"SELECT SUM(amount) AS part FROM orders WHERE {w}" for w in (a, b)))
    assert len({r["id"] for r in rows}) == 2


def test_conditions_that_can_be_read_are_unchanged(make_sqlite):
    ir = _run(make_sqlite({"orders": (DDL, ROWS)}),
              "SELECT SUM(amount) AS void_amount FROM orders WHERE status = 'void'", TOTAL)
    void = _by_name(ir)["void_amount"]
    assert void["id"] == PLAIN_ID + ".fa3ac0b0d" and "unread_where" not in void
    assert void["status"] == "verified" and void["evidence"]["value"] == 40 and not MC.suspension(void)


# ── 核验 ────────────────────────────────────────────────────────────

def test_it_is_not_verified_even_when_the_condition_removes_nothing_today(make_sqlite):
    """当前数据全部满足条件时,不带条件的合计与原语句相等,也与参考值相等。"""
    db = make_sqlite({"orders": (DDL, ROWS[:2])})
    ir = _run(db, PAID, gold=[{"id": "g1", "gold_sql": PAID, "gold": 60}])
    again = MP.readjudicate(db, ir)["metric_layers"]["atomic"]
    for m in (*ir["metric_layers"]["atomic"], *again):
        assert m["status"] == "candidate" and m["evidence"]["value"] == 60
        assert m["evidence"]["match"] is None and m["evidence"]["reference"] is None
        assert m["unread_where"] == "status = 'paid' OR status = 'settled'"


def test_a_reference_answer_is_not_attached_to_it():
    rows = _mined(gold=[{"id": "g1", "gold_sql": PAID, "gold": 60}, {"id": "g2", "gold_sql": TOTAL, "gold": 100}])
    assert [[r["kind"] for r in m["references"]] for m in rows] == [[], ["sql", "value"]]


def test_confirmation_can_be_withdrawn_and_a_disabled_metric_stays_disabled():
    m = {"name": "paid_revenue", "unread_where": "status IN ('paid')", "status": "certified"}
    assert not MC.suspension(m)
    assert "status IN ('paid')" in MC.suspension({**m, "status": "candidate"})
    assert "已停用" in MC.suspension({**m, "status": "deprecated"})


# ── 其他读取方 ──────────────────────────────────────────────────────

def test_it_does_not_replace_or_block_a_usable_metric_of_the_same_name(make_sqlite):
    ir = _run(make_sqlite({"orders": (DDL, ROWS)}), PAID.replace("paid_revenue", "total_amount"), TOTAL)
    assert len(ir["metric_layers"]["atomic"]) == 2
    assert [c["id"] for _m, c in MC.registered(ir)] == [PLAIN_ID]
    assert qa_measure.source("total_amount 是多少", ir).label == "total_amount"
    assert query_evidence.contracts("total_amount 是多少", ir) == []
    assert MC.find_metric(ir, "total_amount")[2]["id"] == PLAIN_ID    # 按名称取数的调用方不会遇到重名


def test_rebuilding_a_saved_graph_gives_the_total_its_own_name_back(make_sqlite):
    db = make_sqlite({"orders": (DDL, ROWS)})
    old = {**_by_name(_run(db, TOTAL))["total_amount"], "name": "paid_revenue"}        # 改动前合并出的条目
    saved = {**IR, "metric_layers": {"atomic": [old]}}
    layers = MP.run(db, saved, TAB, {"a.sql": PAID, "b.sql": TOTAL})["metric_layers"]
    now = _by_name({"metric_layers": layers})
    assert set(now) == {"paid_revenue", "total_amount"} and now["total_amount"]["id"] == PLAIN_ID
    assert now["paid_revenue"]["status"] == "candidate" and MC.suspension(now["paid_revenue"])


def test_the_concept_profile_lists_it_without_a_calculation_rule(make_sqlite):
    ir = _run(make_sqlite({"orders": (DDL, ROWS)}), PAID, TOTAL)
    rules = {m["name"]: m["caliber"] for m in concept_profile.build(ir)[0]["metrics"]}
    assert rules["paid_revenue"] == "" and rules["total_amount"].startswith("SUM(amount)")
