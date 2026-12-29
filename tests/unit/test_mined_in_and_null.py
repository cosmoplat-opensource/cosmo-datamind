# -*- coding: utf-8 -*-
"""历史 SQL 里的 IN、NOT IN、IS NULL 和 IS NOT NULL 读成过滤条件(DR-236)。"""
import sqlite3

import pytest

import metric_contract as MC
import metric_mining as MM
import metric_pipeline as MP

# 取值里带逗号、括号、引号和 AND;4 号订单没有状态,5 号订单没有金额。
ROWS = [(1, 100.0, "paid", 1), (2, 50.0, "settled", 2), (3, 30.0, "void", 2), (4, 7.0, None, 1),
        (5, None, "paid", 2), (6, 11.0, "a, b", 1), (7, 13.0, "c) AND d", 1), (8, 17.0, "it's", 3)]
DDL = "id INTEGER PRIMARY KEY, amount REAL, status TEXT, region INTEGER"
TAB = {"orders": [("id", "INTEGER"), ("amount", "REAL"), ("status", "TEXT"), ("region", "INTEGER")]}
IR = {"objects": [{"id": "orders", "name": "orders", "cn": "订单", "table": "orders"}], "relations": []}
FIFTY = ", ".join(f"'{i}'" for i in range(49)) + ", 'paid'"


def _sql(where, name="part"):
    return f"SELECT SUM(amount) AS {name} FROM orders WHERE {where}"


def _mined(*statements):
    return MM.collect(TAB, {f"{i}.sql": s for i, s in enumerate(statements)})["candidates"]


@pytest.mark.parametrize("where, filters, total", [
    ("status IN ('paid','settled')", [("status", "in", ["paid", "settled"])], 150),
    ("status NOT IN ('paid', 'settled')", [("status", "not_in", ["paid", "settled"])], 71),     # 状态为空的 7 元不计入
    ("status IS NULL", [("status", "is_null", None)], 7),
    ("status IS NOT NULL", [("status", "not_null", None)], 221),
    ("region in(1)and amount > 7", [("region", "in", [1]), ("amount", ">", 7)], 124),
    ("amount IN (50, 100.0, -3)", [("amount", "in", [-3, 100.0, 50])], 150),
    ("region <> 3 AND status IN ('paid') AND amount IS NOT NULL",
     [("region", "!=", 3), ("status", "in", ["paid"]), ("amount", "not_null", None)], 100),
    ("status IN ('a, b', 'c) AND d')", [("status", "in", ["a, b", "c) AND d"])], 24),
    ("status = 'c) AND d'", [("status", "=", "c) AND d")], 13),
    ("status IN ('it''s') GROUP BY region ORDER BY 1", [("status", "in", ["it's"])], 17),
    (f"status IN ({FIFTY})", [("status", "in", sorted([*map(str, range(49)), "paid"]))], 100),
])
def test_a_listed_or_empty_value_becomes_a_filter_with_the_total_of_its_statement(make_sqlite, where, filters, total):
    db = make_sqlite({"orders": (DDL, ROWS)})
    out = MP.run(db, IR, TAB, {"history.sql": _sql(where)})
    assert out["report"]["rejected"] == []
    metric, = out["metric_layers"]["atomic"]
    assert [(f["col"], f["op"], f["value"]) for f in metric["filters"]] == filters
    with sqlite3.connect(db) as con:
        assert con.execute(_sql(where)).fetchone()[0] == total
    assert metric["status"] == "verified" and metric["evidence"]["value"] == total
    assert "unread_where" not in metric and not MC.suspension(metric)


def test_order_and_repeats_in_a_list_do_not_make_a_second_metric():
    rows = _mined(_sql("status IN ('paid','settled')"), _sql("status IN ('settled', 'paid', 'paid')"))
    assert len(rows) == 1 and len(rows[0]["references"]) == 2


def test_different_lists_and_their_opposites_stay_apart():
    rows = _mined(*map(_sql, ("status IN ('paid')", "status IN ('paid','void')", "status NOT IN ('paid')",
                              "status IS NULL", "status IS NOT NULL", "region IN (1)", "region IN ('1')")))
    assert len({r["id"] for r in rows}) == 7


@pytest.mark.parametrize("sql", [
    "SELECT SUM(amount) AS part FROM (SELECT DISTINCT amount FROM orders WHERE status IN ('paid')) t",
    "SELECT SUM(amount) AS part FROM (SELECT DISTINCT amount FROM orders WHERE status = 'paid') t",
    "SELECT SUM(amount) AS part FROM (SELECT DISTINCT amount FROM orders WHERE status IN ('paid','settled') LIMIT 5) t",
    "SELECT SUM(amount) AS part FROM (SELECT DISTINCT amount FROM orders WHERE status = 'paid' LIMIT 5) t",
    "SELECT SUM(amount) AS part FROM (SELECT amount FROM orders WHERE status IN ('paid') ORDER BY amount LIMIT 1) t",
    "SELECT SUM(amount) AS part FROM (SELECT amount FROM orders WHERE status IN ('paid') GROUP BY amount) t",
    "SELECT SUM(amount) AS part, ')' AS note FROM (SELECT amount FROM orders WHERE status IN ('paid') LIMIT 1) t",
])
def test_a_condition_inside_a_subquery_is_still_not_read(sql):
    metric, = _mined(sql)
    assert metric["filters"] == [] and metric["references"] == [] and metric["unread_where"]


def test_brackets_that_are_closed_or_quoted_do_not_hide_the_condition():
    metric, = _mined("SELECT SUM(amount) AS part, '(' AS note FROM orders WHERE status IN ('paid','settled') LIMIT 5")
    assert metric["filters"] == [{"col": "status", "op": "in", "value": ["paid", "settled"]}]


def test_rebuilding_reads_a_condition_that_was_not_read_before(make_sqlite):
    """改动前保存的条目仍需确认;新条目可以使用,按名称查找时取新条目。"""
    where = "status IN ('paid','settled')"
    old = {"id": "mine.orders.amount.sum.w8ad9ec0d", "name": "part", "layer": "atomic", "table": "orders",
           "measure": {"col": "amount", "agg": "sum"}, "filters": [], "status": "candidate", "unread_where": where}
    ir = {**IR, "metric_layers": {"atomic": [old]}}
    db = make_sqlite({"orders": (DDL, ROWS)})
    ir["metric_layers"] = MP.run(db, ir, TAB, {"history.sql": _sql(where)})["metric_layers"]
    assert len(ir["metric_layers"]["atomic"]) == 2
    found = MC.find_metric(ir, "part")[2]
    assert found["id"] != old["id"] and found["evidence"]["value"] == 150 and not MC.suspension(found)
