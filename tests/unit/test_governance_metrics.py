"""Independent expectations for sample metrics on alternative source schemas."""

import sqlite3
from contextlib import closing

import pytest

import monthly_metrics as monthly
import sales_by_line as lines
import server


def test_actual_profit_precedes_cost_and_incomplete_month_is_partial():
    with closing(sqlite3.connect(":memory:")) as con:
        con.row_factory = sqlite3.Row
        con.executescript("""
            CREATE TABLE fact_sales_order(order_date, amount, cost, gross_profit_actual);
            INSERT INTO fact_sales_order VALUES
            ('2026-01-10', 10000, 9000, 2000), ('2026-01-30', 30000, 10000, 3000),
            ('2026-02-02', 10000, 1000, NULL), ('2026-03-01', 10000, 8000, 1000);
        """)
        fields = monthly.columns(con, "fact_sales_order")
        sql = monthly.sales_query(fields, ("2026-01", "2026-02"))
        rows = [dict(r) for r in con.execute(sql)]
        assert rows == [
            {"月": "2026-01", "收入_万": 4, "毛利_万": 0.5, "毛利率_pct": 12.5},
            {"月": "2026-02", "收入_万": 1, "毛利_万": None, "毛利率_pct": None},
        ]
        status = monthly.answer_status(
            "各月收入、毛利及毛利率", {}, [{"sql": sql, "data": {"rows": rows}}], sql
        )
        assert status["computed"] == ["收入", "部分月份毛利", "部分月份毛利率"]
        assert status["state"] == "partial"
        with pytest.raises(ValueError):
            monthly.columns(con, "dim_product")


def test_bad_month_ranges_and_missing_fields():
    assert not monthly.sales_query({"cost", "amount"})
    assert not monthly.production_query({"output_date", "qty_actual"})
    for months in [("2026-03", "2026-02"), ("2026-13", "2026-13"), ("2026-01",), ("2026-01", None)]:
        with pytest.raises(ValueError, match="月份范围"):
            monthly.sales_query({"order_date", "amount", "cost"}, months)


@pytest.mark.parametrize("day,qty", [("output_date", "quantity"), ("stat_date", "qty_actual")])
def test_monthly_output_on_either_schema(tmp_path, day, qty):
    db = str(tmp_path / "output.db")
    with closing(sqlite3.connect(db)) as con:
        con.executescript(f"""
            CREATE TABLE fact_production_output({day} DATE, {qty} INT);
            INSERT INTO fact_production_output VALUES
            ('2025-02-04', 3), ('2025-02-05', 4), ('2025-03-06', NULL), ('2025-03-07', 5);
        """)
        sql = server._monthly_sql(db, production=True)
        assert con.execute(sql).fetchall() == [("2025-02", 7), ("2025-03", None)]


def test_sales_by_line_clarification_and_unverified_answers():
    short = "各产品线已交付销售额和毛利率"
    full = lines.followup(short, "标准")
    assert full == "各产品线已交付订单销售额和标准毛利率"
    assert not lines.followup(full, "实际")
    assert not lines.followup(short, "只看2025年")
    result = [{"sql": "SELECT 1", "data": {"rows": [{"销售额_元": 10}]}}]
    assert lines.verified_status(full, result, {}) is None
    assert lines.rule_cards(full, result) is None


def test_line_query_requires_keys_columns_and_requested_scope():
    with closing(sqlite3.connect(":memory:")) as con:

        def plan(question):
            return lines.plan(con, lines.scope(question), lambda **kw: "")

        full = "各产品线已交付订单销售额和标准毛利率"
        assert "唯一键" in plan(full)["unavailable"]
        con.execute("CREATE TABLE dim_product(prod_id TEXT PRIMARY KEY)")
        assert "维表字段" in plan(full)["unavailable"]
        con.execute("ALTER TABLE dim_product ADD COLUMN prod_line_id INT")
        con.execute("CREATE TABLE dim_product_line(prod_line_id INT PRIMARY KEY, prod_line_name TEXT)")
        con.execute("CREATE TABLE fact_sales_order(prod_id TEXT, amount REAL)")
        assert "订单日期" in plan("2026年" + full)["unavailable"]
        assert "交付状态" in plan(full)["unavailable"]
        partial = plan("各产品线已交付订单销售额和毛利率")
        assert "实际毛利率或标准毛利率" in partial["unavailable"]
        assert "全部订单或已交付订单" not in partial["unavailable"]
        assert "实际毛利率或标准毛利率" not in plan("各产品线销售额和标准毛利率")["unavailable"]

@pytest.mark.parametrize("invalid", ["待核对", b"1", float("inf"), -float("inf")])
def test_invalid_measurements_are_never_aggregated_as_zero(invalid):
    with closing(sqlite3.connect(":memory:")) as con:
        con.executescript("""
            CREATE TABLE fact_sales_order(order_date, amount, cost, gross_profit_actual, prod_id);
            CREATE TABLE dim_product(prod_id, prod_line_id);
            CREATE TABLE dim_product_line(prod_line_id, prod_line_name);
            CREATE TABLE fact_production_output(output_date, quantity);
            INSERT INTO fact_sales_order VALUES ('2026-01-01',100,80,20,1);
        """)
        con.execute("INSERT INTO fact_sales_order VALUES ('2026-01-02',100,?,?,1)", (invalid, invalid))
        con.execute("INSERT INTO fact_production_output VALUES ('2026-01-02',?)", (invalid,))
        monthly_sql = monthly.sales_query({"order_date", "amount", "cost"})
        line_sql = lines.sql_for(lines.scope("各产品线全部订单销售额和实际毛利率"), True)
        assert con.execute(monthly_sql).fetchone() == ("2026-01", 0.02, None, None)
        assert con.execute(line_sql).fetchone()[2:] == (200, 1, None)
        assert con.execute(monthly.production_query({"output_date", "quantity"})).fetchone()[1] is None
        con.execute("UPDATE fact_sales_order SET amount=? WHERE order_date='2026-01-01'", (invalid,))
        assert con.execute(monthly_sql).fetchone()[1:] == (None, None, None)
        assert con.execute(line_sql).fetchone()[2] is None
