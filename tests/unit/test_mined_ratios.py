# -*- coding: utf-8 -*-
"""历史 SQL 里由多个聚合算出的列读成组合指标(DR-251)。"""
import sqlite3

import pytest

import metric_contract as MC
import metric_mining as MM
import metric_pipeline as MP

ROWS = [(1, "N", 600.0, 150.0, 3), (2, "N", 100.0, 10.0, 1), (3, "S", 400.0, 50.0, 3)]
DDL = "id INTEGER PRIMARY KEY, region TEXT, revenue REAL, profit REAL, buyer INTEGER"
TAB = {"orders": [("id", "INTEGER"), ("region", "TEXT"), ("revenue", "REAL"), ("profit", "REAL"), ("buyer", "INTEGER")]}
IR = {"objects": [{"id": "orders", "name": "orders", "cn": "订单", "table": "orders"}], "relations": []}
MARGIN = "SUM(profit) / SUM(revenue) AS margin"


@pytest.fixture
def db(make_sqlite):
    return make_sqlite({"orders": (DDL, ROWS)})


def _run(db, sql):
    out = MP.run(db, IR, TAB, {"a.sql": sql})
    assert out["report"]["rejected"] == []
    return {m["name"]: m for m in out["metric_layers"]["composite"]}, out


@pytest.mark.parametrize("expression, formula", [
    ("SUM(profit) / SUM(revenue)", "profit_sum / revenue_sum"),
    ("100.0 * SUM(profit) / NULLIF(SUM(revenue), 0)", "100.0 * profit_sum / ( revenue_sum )"),
    ("ROUND(100 * SUM(profit) / SUM(revenue), 1)", "100 * profit_sum / revenue_sum"),
    ("SUM(revenue) - SUM(profit)", "revenue_sum - profit_sum"),
    ("(SUM(revenue) - SUM(profit)) / SUM(revenue)", "( revenue_sum - profit_sum ) / revenue_sum"),
    ("SUM(revenue) / COUNT(*)", "revenue_sum / orders_rows"),
    ("SUM(revenue) / COUNT(DISTINCT buyer)", "revenue_sum / buyer_count_distinct"),
    ("CAST(COUNT(DISTINCT buyer) AS REAL) / COUNT(buyer)", "buyer_count_distinct / buyer_count"),
    ("MAX(revenue) - MIN(revenue)", "revenue_max - revenue_min"),
])
@pytest.mark.parametrize("where", ["", " WHERE region = 'N'"])
def test_a_ratio_or_difference_becomes_a_metric_with_the_value_of_its_statement(db, expression, formula, where):
    sql = f"SELECT {expression} AS wanted FROM orders{where}"
    metrics, _ = _run(db, sql)
    metric = metrics["wanted"]
    assert list(metrics) == ["wanted"] and metric["formula"] == formula and len(metric["filters"]) == bool(where)
    with sqlite3.connect(db) as con:
        expected = con.execute(sql).fetchone()[0]
    assert metric["status"] == "verified" and metric["evidence"]["value"] == pytest.approx(expected, abs=1e-9)
    assert not MC.suspension(metric)


def test_a_ratio_is_checked_per_group_next_to_other_measures(db):
    metrics, out = _run(db, f"SELECT region, COUNT(*) AS n, {MARGIN}, SUM(revenue) AS revenue FROM orders GROUP BY region")
    assert metrics["margin"]["status"] == "verified" and metrics["margin"]["dimensions"] == ["region"]
    assert {m["name"]: m["status"] for m in out["metric_layers"]["atomic"]} == {"n": "verified", "revenue": "verified"}
    assert MP.readjudicate(db, {**IR, "metric_layers": out["metric_layers"]})["report"]["verified"] == 3


def test_one_formula_is_one_metric_and_filters_keep_metrics_apart():
    def mined(*parts):
        return MM.collect(TAB, {f"{i}.sql": f"SELECT {p}" for i, p in enumerate(parts)})["candidates"]
    same = mined(f"{MARGIN} FROM orders", "ROUND(SUM( profit )/SUM(revenue), 4) AS profit_rate FROM orders")
    assert [m["name"] for m in same] == ["margin"] and len(same[0]["references"]) == 2
    apart = mined(f"{MARGIN} FROM orders", f"{MARGIN} FROM orders WHERE region = 'N'", "SUM(revenue) / SUM(profit) FROM orders")
    assert len({m["id"] for m in apart}) == 3 and apart[2]["name"] == "revenue_sum / profit_sum"


@pytest.mark.parametrize("gold, status", [(210 / 1100, "verified"), (0.3, "candidate")])
def test_a_calibrated_value_is_compared_with_the_ratio(db, gold, status):
    out = MP.run(db, IR, TAB, gold_items=[{"id": "g1", "gold_sql": f"SELECT {MARGIN} FROM orders", "gold": gold}])
    metric, = out["metric_layers"]["composite"]
    assert metric["status"] == status and metric["evidence"]["reference"]["kind"] == "value"


def test_a_statement_that_divides_whole_numbers_does_not_verify_the_ratio(db):
    """SQLite 里 7 / 3 = 2,组合指标得到 2.33:两者不同,由人工判断哪个对。"""
    metrics, _ = _run(db, "SELECT SUM(buyer) / COUNT(*) AS per_order FROM orders")
    assert metrics["per_order"]["evidence"]["value"] == pytest.approx(7 / 3) and metrics["per_order"]["status"] == "candidate"


def test_missing_values_do_not_verify_the_ratio(db):
    with sqlite3.connect(db) as con:
        con.execute("UPDATE orders SET profit = NULL WHERE id = 2")
    metrics, _ = _run(db, f"SELECT {MARGIN} FROM orders")
    assert metrics["margin"]["status"] == "candidate" and metrics["margin"]["evidence"]["value"] is None


@pytest.mark.parametrize("expression", [
    "COALESCE(SUM(profit), 0) / SUM(revenue)", "NULLIF(SUM(profit), 0) / SUM(revenue)", "SUM(profit) / SUM(revenue) > 0.1",
    "SUM(DISTINCT profit) / SUM(revenue)", "SUM(profit) / SUM(SUM(revenue)) OVER ()", "SUM(profit) / COUNT(*) margin",
    "SUM(profit) / SUM(revenue) * id", "MAX(SUM(profit), 0) / 2",
    "CAST(SUM(profit) AS INTEGER) / SUM(revenue)", "SUM(orders) / SUM(profit) + SUM(*)",
])
def test_an_expression_that_is_not_understood_is_only_listed(expression):
    out = MM.collect(TAB, {"a.sql": f"SELECT {expression} FROM orders"})
    assert out["candidates"] == [] and [s["reason"].endswith(expression) for s in out["skipped"]] == [True]


@pytest.mark.parametrize("revenue, value, status", [
    ((600.0, 0.0, 0.0), 0.35, "verified"),            # 有的行为 0,合计不为 0
    ((0.0, 0.0, 0.0), None, "candidate"),             # 分母合计为 0:结果为空,不算已核验
])
@pytest.mark.parametrize("divisor", ["SUM(revenue)", "NULLIF(SUM(revenue), 0)"])
def test_a_zero_denominator_gives_no_value(db, divisor, revenue, value, status):
    with sqlite3.connect(db) as con:
        con.executemany("UPDATE orders SET revenue = ? WHERE id = ?", [(r, i) for i, r in enumerate(revenue, 1)])
    metrics, _ = _run(db, f"SELECT SUM(profit) / {divisor} AS margin FROM orders")
    assert metrics["margin"]["status"] == status
    assert metrics["margin"]["evidence"]["value"] == (value and pytest.approx(value))


NORTH = "SUM(CASE WHEN region = 'N' THEN revenue ELSE 0 END)"
SOUTH = "SUM(CASE WHEN region = 'S' THEN revenue END)"


@pytest.mark.parametrize("expression", [
    f"{NORTH} / SUM(revenue)", f"SUM(revenue) / {NORTH}", f"{NORTH} / {SOUTH}",
    "1.0 * COUNT(CASE WHEN region = 'N' THEN 1 END) / COUNT(*)",
    "SUM(revenue) FILTER (WHERE region = 'N') / SUM(revenue)", "SUM(profit) / SUM(revenue) FILTER (WHERE region = 'N')",
])
def test_parts_with_different_filters_are_only_listed(expression):
    """组合指标的各输入共用一组过滤条件,所以分子、分母条件不同的比率不登记,也不把其中一项登记成指标。"""
    out = MM.collect(TAB, {"a.sql": f"SELECT {expression} AS share FROM orders"})
    assert out["candidates"] == [] and [s["reason"].endswith(f"{expression} AS share") for s in out["skipped"]] == [True]


def test_a_share_that_is_only_listed_does_not_stop_the_measure_next_to_it(db):
    sql = f"SELECT region, SUM(revenue) AS revenue, {NORTH} / SUM(revenue) AS share FROM orders GROUP BY region"
    metrics, out = _run(db, sql)
    assert metrics == {} and {m["name"]: m["status"] for m in out["metric_layers"]["atomic"]} == {"revenue": "verified"}


def test_a_single_window_sum_is_no_ratio():
    out = MM.collect(TAB, {"a.sql": "SELECT region, SUM(revenue) OVER () AS total FROM orders"})
    assert [(c["name"], c["layer"]) for c in out["candidates"]] == [("revenue_sum", "atomic")] and out["skipped"] == []


def test_two_inputs_that_would_share_a_name_are_not_mixed_up():
    tab = {"t": [("a", "REAL"), ("a_count", "REAL")]}
    metric, = MM.collect(tab, {"a.sql": "SELECT COUNT(DISTINCT a) / COUNT(a) AS r FROM t"})["candidates"]
    assert metric["measure"]["parts"] == {"a_count_distinct": {"col": "a", "agg": "count_distinct"},
                                          "a_count": {"col": "a", "agg": "count"}}
    clash = {"t": [("t", "REAL")]}
    out = MM.collect(clash, {"a.sql": "SELECT SUM(t) / COUNT(*) AS r FROM t"})["candidates"]
    assert out[0]["formula"] == "t_sum / t_rows"
