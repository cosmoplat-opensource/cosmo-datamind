# -*- coding: utf-8 -*-
"""一条历史 SQL 算出多项指标时,每项与来源结果里自己的那一列比较(DR-248)。"""
import sqlite3

import pytest

import metric_contract as MC
import metric_mining as MM
import metric_pipeline as MP

ROWS = [(1, "N", 600.0, 150.0, "2026-01-03"), (2, "N", 100.0, 10.0, "2026-02-05"), (3, "S", 400.0, 50.0, "2026-02-09")]
DDL = "id INTEGER PRIMARY KEY, region TEXT, revenue REAL, profit REAL, order_date TEXT"
TAB = {"orders": [("id", "INTEGER"), ("region", "TEXT"), ("revenue", "REAL"), ("profit", "REAL"), ("order_date", "TEXT")]}
IR = {"objects": [{"id": "orders", "name": "orders", "cn": "订单", "table": "orders"}], "relations": []}


@pytest.fixture
def db(make_sqlite):
    return make_sqlite({"orders": (DDL, ROWS)})


def _run(db, *statements):
    out = MP.run(db, IR, TAB, {f"{i}.sql": s for i, s in enumerate(statements)})
    assert out["report"]["rejected"] == []
    return {m["name"]: m for m in out["metric_layers"]["atomic"]}, out["report"]["skipped"]


@pytest.mark.parametrize("sql, values", [
    ("SELECT SUM(revenue) AS rev, SUM(profit) AS prof FROM orders", {"rev": 1100, "prof": 210}),
    ("SELECT region, COUNT(*) AS n, SUM(revenue) AS rev FROM orders GROUP BY region", {"n": 3, "rev": 1100}),
    ("SELECT SUM(revenue) AS rev, region, AVG(profit) AS avg_profit FROM orders GROUP BY region", {"rev": 1100, "avg_profit": 70}),
    ("SELECT substr(order_date, 1, 7) AS m, region, MAX(revenue) AS top, COUNT(DISTINCT region) AS regions FROM orders "
     "GROUP BY substr(order_date, 1, 7), region ORDER BY COUNT(DISTINCT region) DESC", {"top": 600, "regions": 2}),
    ("SELECT region, SUM(revenue) AS rev, SUM(revenue * 2) AS twice, GROUP_CONCAT(id, ', FROM (') AS ids, "
     "SUM(SUM(revenue)) OVER () AS whole, ROW_NUMBER() OVER (ORDER BY region) AS line FROM orders GROUP BY region", {"rev": 1100}),
    ("SELECT 1.0 * SUM(revenue) AS rev, 1 * COUNT(*) AS n FROM orders", {"rev": 1100, "n": 3}),
])
def test_each_metric_is_checked_against_its_own_column(db, sql, values):
    metrics, _ = _run(db, sql)
    assert {n: m["evidence"]["value"] for n, m in metrics.items() if n in values} == values
    for name in values:
        assert metrics[name]["status"] == "verified" and not MC.suspension(metrics[name]), name


def test_a_different_value_in_its_own_column_still_fails(db):
    """别的列相同不算一致:HAVING 去掉了一个地区,两项的来源数值都比计算规则少。"""
    metrics, _ = _run(db, "SELECT region, COUNT(*) AS n, SUM(revenue) AS rev FROM orders GROUP BY region HAVING SUM(revenue) > 500")
    assert set(metrics) == {"n", "rev"}
    assert all(m["status"] == "candidate" and MC.suspension(m) for m in metrics.values())
    reference = {"kind": "sql", "sql": "SELECT SUM(revenue), SUM(profit) FROM orders", "dimensions": []}
    contract = MC.normalize({"name": "rev", "table": "orders", "measure": {"col": "revenue", "agg": "sum"}}, IR)
    match = {i: MC.adjudicate(db, contract, IR, [{**reference, "columns": [i]}])["evidence"]["match"] for i in (0, 1)}
    assert match == {0: True, 1: False}


@pytest.mark.parametrize("sql", [
    "SELECT *, SUM(revenue) AS rev, COUNT(*) AS n FROM orders",
    "SELECT o.*, SUM(revenue) AS rev, COUNT(*) AS n FROM orders o",
    # id 和 revenue 恰好是结果的第 1、3 列,把 * 当成一列就会拿来源表的原值当作合计
    "SELECT *, COUNT(*) AS n, SUM(revenue) AS rev FROM orders GROUP BY id",
    "WITH t AS (SELECT SUM(revenue) AS rev, COUNT(*) AS n FROM orders) SELECT n, rev FROM t",
    "WITH t AS (SELECT SUM(revenue) AS rev, COUNT(*) AS n FROM orders) SELECT rev, n FROM t",
    "SELECT SUM(revenue) AS rev, COUNT(*) AS n FROM (SELECT * FROM orders LIMIT 1) t",
    "SELECT SUM(revenue) AS rev, COUNT(*) AS n FROM orders UNION SELECT 1, 2",
    "SELECT SUM(revenue) AS rev, COUNT(*) AS n FROM orders GROUP BY region",
    "SELECT region, 'x' AS tag, SUM(revenue) AS rev, COUNT(*) AS n FROM orders GROUP BY region",
])
def test_nothing_is_verified_when_the_columns_cannot_be_matched(db, sql):
    metrics, _ = _run(db, sql)
    assert metrics and all(m["status"] == "candidate" for m in metrics.values())


@pytest.mark.parametrize("columns", [[5], [-1], ["0"], [True], "0", [0, 1, 2]])
def test_unusable_positions_are_a_mismatch_and_not_an_error(db, columns):
    contract = MC.normalize({"name": "rev", "table": "orders", "measure": {"col": "revenue", "agg": "sum"}}, IR)
    out = MC.adjudicate(db, contract, IR, [{"kind": "sql", "sql": "SELECT SUM(revenue), SUM(profit) FROM orders",
                                            "dimensions": [], "columns": columns}])
    assert out["evidence"]["match"] is False and out["status"] == "candidate"


@pytest.mark.parametrize("expression", ["COALESCE(SUM(profit), 0) / SUM(revenue)", "SUM(profit) / SUM(revenue) > 0.1",
                                        "ROUND(NULLIF(SUM(profit), 0) / SUM(revenue), 4)", "SUM(DISTINCT profit) - SUM(revenue)"])
@pytest.mark.parametrize("order", ["{0} AS margin, SUM(revenue) AS revenue", "SUM(revenue) AS revenue, {0} AS margin"])
def test_the_name_of_a_ratio_never_goes_to_one_of_its_parts(db, expression, order):
    metrics, skipped = _run(db, f"SELECT region, {order.format(expression)} FROM orders GROUP BY region")
    assert list(metrics) == ["revenue"] and metrics["revenue"]["status"] == "verified"
    reason, = [s["reason"] for s in skipped]
    assert reason.startswith("由多个聚合算出的列") and reason.endswith(f"{expression} AS margin")


def test_the_name_of_a_scaled_total_does_not_go_to_the_total(db):
    metrics, _ = _run(db, "SELECT 100 * SUM(revenue) AS cents FROM orders", "SELECT 100 - SUM(profit) AS rest FROM orders")
    assert set(metrics) == {"revenue_sum", "profit_sum"}


def test_the_check_can_be_repeated_from_the_saved_graph(db):
    out = MP.run(db, IR, TAB, {"a.sql": "SELECT region, COUNT(*) AS n, SUM(revenue) AS rev FROM orders GROUP BY region"})
    saved = {**IR, "metric_layers": out["metric_layers"]}
    assert MP.readjudicate(db, saved)["report"]["verified"] == 2
    with sqlite3.connect(db) as con:
        con.execute("UPDATE orders SET revenue = 'x' WHERE id = 1")
    again = {m["name"]: m["status"] for m in MP.readjudicate(db, saved)["metric_layers"]["atomic"]}
    assert again["n"] == "verified"


def test_one_measure_keeps_its_reference_as_before():
    metric, = MM.collect(TAB, {"a.sql": "SELECT region, SUM(revenue) AS rev FROM orders GROUP BY region"})["candidates"]
    assert "columns" not in metric["references"][0]
