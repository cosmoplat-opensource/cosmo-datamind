"""Independent expectations for sample metrics on alternative source schemas."""

import sqlite3
from contextlib import closing

import pytest

import metric_contract as mc
import sales_by_line as lines
import server


def _sales_metrics(table="fact_sales_order", day="order_date"):
    base = {"table": table, "time": {"col": day, "grain": "month"}, "unit": "元", "decimals": 2}
    return {"metric_layers": {"atomic": [
        {**base, "id": "s", "name": "销售额", "synonyms": ["收入"], "measure": {"col": "amount", "agg": "sum"}},
        {**base, "id": "c", "name": "成本", "measure": {"col": "cost", "agg": "sum"}},
    ], "composite": [
        {"id": "p", "name": "毛利", "layer": "composite", "unit": "元", "decimals": 2, "measure": {"agg": "formula"},
         "inputs": ["s", "c"], "formula": "销售额 - 成本"},
        {"id": "r", "name": "毛利率", "layer": "composite", "unit": "%", "decimals": 2, "measure": {"agg": "formula"},
         "inputs": ["s", "c"], "formula": "(销售额 - 成本) / 销售额 * 100"},
    ]}}


def _contract(ir, name):
    return next(c for _raw, c in mc.registered(ir) if c["name"] == name)


def test_incomplete_month_is_partial_and_named_per_metric():
    with closing(sqlite3.connect(":memory:")) as con:
        con.row_factory = sqlite3.Row
        con.executescript("""
            CREATE TABLE fact_sales_order(order_date, amount, cost);
            INSERT INTO fact_sales_order VALUES
            ('2026-01-10', 10000, 9000), ('2026-01-30', 30000, 10000),
            ('2026-02-02', 10000, NULL), ('2026-03-01', 10000, 8000);
        """)
        margin = _contract(_sales_metrics(), "毛利率")
        sql = mc.compile_sql(margin, grain="month", between=("2026-01", "2026-02"), inputs=True, units=True)
        rows = [dict(r) for r in con.execute(sql)]
        assert rows == [
            {"期间": "2026-01", "销售额_元": 40000, "成本_元": 19000, "毛利率_pct": 52.5},
            {"期间": "2026-02", "销售额_元": 10000, "成本_元": None, "毛利率_pct": None},
        ]
        plan = {"analyses": [{"sql": sql, "measures": {"销售额": "销售额_元", "毛利率": "毛利率_pct"}}]}
        status = server._contract_status("各月收入及毛利率", plan, [{"sql": sql, "data": {"rows": rows}}], {})
        assert status["computed"] == ["销售额", "部分期间毛利率"] and status["state"] == "partial"
        missing = server._contract_status("各月毛利率", plan, [], {})
        assert missing["state"] == "unanswered" and missing["requested"] == ["销售额", "毛利率"]


def test_bad_period_ranges_and_unresolvable_composites():
    margin = _contract(_sales_metrics(), "毛利率")
    for between in [("2026-03", "2026-02"), ("2026-13", "2026-13"), ("2026-01",), ("2026-01", None)]:
        with pytest.raises(ValueError, match="期间范围"):
            mc.compile_sql(margin, grain="month", between=between)
    with pytest.raises(ValueError, match="期间范围"):
        mc.compile_sql(margin, between=("2026-01", "2026-01"))
    ir = _sales_metrics()
    bad = ir["metric_layers"]["composite"]
    for change, message in [({"formula": "销售额 - 利润"}, "未登记为输入"), ({"formula": "销售额 -"}, "不完整"),
                            ({"formula": "销售额; DROP"}, "只能包含"), ({"inputs": ["s", "zz"]}, "不存在"),
                            ({"formula": "(" * 25 + "销售额" + ")" * 25}, "过深")]:
        with pytest.raises(ValueError, match=message):
            mc.normalize({**bad[1], **change}, ir)
    other = {**ir["metric_layers"]["atomic"][1], "id": "o", "table": "elsewhere"}
    ir["metric_layers"]["atomic"].append(other)
    with pytest.raises(ValueError, match="同表"):
        mc.normalize({**bad[1], "inputs": ["s", "o"], "formula": "销售额 - 成本"}, ir)
    with pytest.raises(ValueError, match="须为求和"):
        mc.normalize({**bad[1], "inputs": ["s", "p"], "formula": "销售额 - 毛利"}, ir)
    with pytest.raises(ValueError, match="图谱"):
        mc.normalize(bad[1])


@pytest.mark.parametrize("day,qty", [("output_date", "quantity"), ("stat_date", "qty_actual")])
def test_monthly_output_on_either_schema(tmp_path, day, qty):
    db = str(tmp_path / "output.db")
    with closing(sqlite3.connect(db)) as con:
        con.executescript(f"""
            CREATE TABLE fact_production_output({day} DATE, {qty} INT);
            INSERT INTO fact_production_output VALUES
            ('2025-02-04', 3), ('2025-02-05', 4), ('2025-03-06', NULL), ('2025-03-07', 5);
        """)
        output = {"id": "o", "name": "产量", "table": "fact_production_output", "measure": {"col": qty, "agg": "sum"},
                  "time": {"col": day, "grain": "day"}}
        ir = {"metric_layers": {"atomic": [output], "composite": [
            {"id": "x", "name": "产量合计", "layer": "composite", "measure": {"agg": "formula"},
             "inputs": ["o"], "formula": "产量"}]}}
        sql = mc.compile_sql(_contract(ir, "产量合计"), grain="month")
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
        monthly_sql = mc.compile_sql(_contract(_sales_metrics(), "毛利率"), grain="month", inputs=True)
        output = {"id": "o", "name": "产量", "table": "fact_production_output",
                  "measure": {"col": "quantity", "agg": "sum"}, "time": {"col": "output_date"}}
        output_ir = {"metric_layers": {"atomic": [output], "composite": [
            {"id": "x", "name": "产量合计", "layer": "composite", "measure": {"agg": "formula"},
             "inputs": ["o"], "formula": "产量"}]}}
        line_sql = lines.sql_for(lines.scope("各产品线全部订单销售额和实际毛利率"), True)
        assert con.execute(monthly_sql).fetchone() == ("2026-01", 200, None, None)
        assert con.execute(line_sql).fetchone()[2:] == (200, 1, None)
        assert con.execute(mc.compile_sql(_contract(output_ir, "产量合计"), grain="month")).fetchone()[1] is None
        con.execute("UPDATE fact_sales_order SET amount=? WHERE order_date='2026-01-01'", (invalid,))
        assert con.execute(monthly_sql).fetchone()[1:] == (None, None, None)
        assert con.execute(line_sql).fetchone()[2] is None


def test_formula_grammar_and_part_validation():
    term = {"a": "A", "b": "B"}.__getitem__
    assert mc.formula_sql("-(a) / 2", term) == "(-((A))) * 1.0 / NULLIF(2, 0)"
    for bad in ("", "   ", "a +" * 41, "(a + b", "a b", "a + ", "a ; b", "(" * 22 + "a" + ")" * 22):
        with pytest.raises(ValueError):
            mc.formula_sql(bad, term)
    ir = _sales_metrics()
    composite = ir["metric_layers"]["composite"]
    composite.append({"id": "x", "name": "坏", "measure": {"agg": "formula"}, "inputs": ["s"], "formula": "销售额 +"})
    assert [c["name"] for _raw, c in mc.registered(ir)] == ["销售额", "成本", "毛利", "毛利率"]
    margin = _contract(ir, "毛利率")
    resolved = {**margin, "measure": dict(margin["measure"])}
    assert mc.normalize(resolved)["measure"]["parts"] == margin["measure"]["parts"]
    for parts in ({"销售额": {"agg": "median", "col": "amount"}}, {"销售额": {"agg": "sum"}},
                  {"销售额": {"agg": "sum", "col": "a b;"}}, {"销售额": "amount"}):
        with pytest.raises(ValueError):
            mc.normalize({**margin, "measure": {"agg": "formula", "parts": parts}})
    with pytest.raises(ValueError, match="decimals"):
        mc.normalize({**margin, "decimals": 9})
    counted = {**margin, "formula": "订单数 + 客户数 + 销售额", "measure": {"agg": "formula", "parts": {
        "订单数": {"agg": "count"}, "客户数": {"agg": "count_distinct", "col": "customer_id"},
        "销售额": {"agg": "sum", "col": "amount"}}}}
    sql = mc.compile_sql(mc.normalize(counted))
    assert "COUNT(*)" in sql and 'COUNT(DISTINCT "customer_id")' in sql


def test_contract_status_reads_each_measure_once_and_skips_unverified():
    plan = {"analyses": [{"sql": "q1", "measures": {"销售额": "s"}}, {"sql": "q2", "measures": {"销售额": "s", "成本": "c"}}]}
    rows = [{"s": 1, "c": 2}]
    results = [{"sql": "q1", "data": {"rows": rows}}, {"sql": "q2", "data": {"rows": rows}},
               {"sql": "q2", "unverified": True, "data": {"rows": []}}, {"sql": "other", "data": {"rows": rows}}]
    status = server._contract_status("各月销售额与成本", plan, results, {})
    assert status["requested"] == ["销售额", "成本"] and status["state"] == "answered"
