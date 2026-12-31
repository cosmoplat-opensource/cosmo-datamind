"""Regression cases for calendar scope, duplicate joins and production detail."""

import copy
import datetime as dt
import json
from pathlib import Path
import sqlite3
from unittest.mock import Mock

import pytest

import intent_check
import qa_measure as measure
import server
from tests.unit.demo_metrics import OUTPUT, SALES, SAMPLE_OUTPUT
from tests.patching import patch_everywhere

TOTAL = "SELECT SUM(quantity) AS total FROM fact_production_output"
DAILY = "SELECT SUM(actual_quantity) AS total FROM DWS_PRODUCTION_DAILY"
TOP = """SELECT l.line_name,SUM(o.quantity) AS total FROM fact_production_output o
 JOIN fact_production_order po ON po.order_id=o.order_id
 JOIN dim_production_line l ON l.line_id=po.line_id
 GROUP BY l.line_id,l.line_name ORDER BY total DESC LIMIT 1"""
QUESTION = "按生产产出明细记录累计，产量最高的产线叫什么名字？"
FANOUT = """SELECT SUM(o.actual_quantity) FROM fact_production_order o
 JOIN dim_warehouse w ON w.location=CASE o.line_id WHEN 1 THEN '一厂' ELSE '二厂' END"""


def ask(question, stream):
    path = "/api/chat/stream" if stream else "/api/chat"
    response = server.app.test_client().post(path, json={"q": question, "graphs": ["demo"], "nocache": 1})
    assert response.status_code == 200, response.get_json()
    if stream:
        events = [
            json.loads(line[5:]) for line in response.get_data(as_text=True).splitlines() if line.startswith("data:")
        ]
        assert events[-1]["type"] == "done", events[-1]
        assert all(
            "DWS_PRODUCTION_DAILY" not in event["result"]["sql"] for event in events if event["type"] == "result"
        )
        return events[-1]
    return response.get_json()


@pytest.fixture
def plant(make_sqlite, monkeypatch):
    db = make_sqlite(
        {
            "fact_sales_order": ("order_date TEXT,amount REAL", [("2026-12-01", 23), ("2026-12-31", 12)]),
            "fact_production_output": (
                "order_id INTEGER, quantity REAL, output_date TEXT",
                [(1, 4, "2026-11-02"), (1, 3, "2026-12-01"), (2, 5, "2026-11-12")],
            ),
            "fact_production_order": (
                "order_id INTEGER PRIMARY KEY,line_id INTEGER,actual_quantity REAL",
                [(1, 1, 7), (2, 2, 5)],
            ),
            "dim_production_line": ("line_id INTEGER PRIMARY KEY,line_name TEXT", [(1, "甲线"), (2, "乙线")]),
            "DWS_PRODUCTION_DAILY": ("line_name TEXT,actual_quantity REAL", [("甲线", 7), ("乙线", 5)]),
            "dim_warehouse": ("location TEXT", [("一厂",), ("一厂",), ("二厂",)]),
            "calendar": ("today TEXT", [("2027-01-08",)]),
        }
    )
    ir = server._qa_anchor_ir(["demo"])[0]
    ir["clock"] = {"table": "calendar"}
    for obj in ir["objects"]:
        if obj["table"].lower() == "dws_production_daily":
            obj["aliases"] = ["产量"]
    patch_everywhere(monkeypatch, "DB", db)
    monkeypatch.setattr(server, "_anchor_ir", lambda *args: (copy.deepcopy(ir), ["demo"], ""))
    monkeypatch.setattr(server, "_qa_route_assist_enabled", lambda: False)
    monkeypatch.setattr(server, "_match_qa_skill", lambda q: None)
    monkeypatch.setattr(server, "narrative_llm", lambda *a, **k: None)
    monkeypatch.setattr(server, "_repair_sql", lambda *a: None)
    return db, ir


def plan(*analyses):
    return Mock(return_value={"analyses": [{"title": title, "sql": sql} for title, sql in analyses]})


@pytest.mark.parametrize("stream", [False, True])
def test_no_records_uses_calendar_month_even_with_a_saved_query(plant, monkeypatch, stream):
    engine = plan(("本月", "SELECT SUM(amount) FROM fact_sales_order"))
    monkeypatch.setattr(server, "agent_sql_plan", engine)
    monkeypatch.setattr(server, "_match_qa_skill", engine)
    for q in ["本月销售收入是多少？", "请按当前自然月统计销售订单总金额", "2027年1月销售额是多少？"]:
        result = ask(q, stream)
        assert result["answer_status"]["state"] == "unanswered"
        assert "2027年01月" in result["narrative"] and "未覆盖" in result["narrative"]
        assert result["results"] == []
        assert not result["evidence_card"]["flags"]
    engine.assert_not_called()


@pytest.mark.parametrize("stream", [False, True])
def test_previous_month_crosses_year_and_repair_cannot_drop_dates(plant, monkeypatch, stream):
    wrong = "SELECT SUM(amount) AS amount FROM fact_sales_order WHERE order_date>='2026-11-01'"
    right = (
        "SELECT SUM(amount) AS amount FROM fact_sales_order WHERE order_date>='2026-12-01' AND order_date<'2027-01-01'"
    )
    monkeypatch.setattr(server, "agent_sql_plan", plan(("上月总额", wrong)))
    monkeypatch.setattr(server, "_repair_sql", lambda *args: wrong)
    assert not ask("上个月销售额", stream)["results"]
    monkeypatch.setattr(server, "_repair_sql", lambda *args: right)
    result = ask("上月销售额", stream)
    assert result["results"][0]["data"]["rows"] == [{"amount": 35}]
    assert result["answer_status"]["state"] == "answered"


@pytest.mark.parametrize(
    "where",
    [
        "substr(s.order_date,1,7)='2024-02'",
        "strftime('%Y-%m',s.order_date)='2024-02'",
        "s.order_date LIKE '2024-02-%'",
        "s.order_date BETWEEN '2024-02-01' AND '2024-02-29'",
        "s.order_date >= '2024-02-01' AND s.order_date <= '2024-02-29'",
        "s.order_date >= '2024-02-01' AND s.order_date < '2024-03-01'",
    ],
)
def test_month_filter_is_required_on_the_measured_table(where):
    first = dt.date(2024, 2, 1)
    sql = "SELECT SUM(amount) FROM fact_sales_order s WHERE " + where
    assert not measure.problem("本月销售额", sql, SALES, first)
    for invalid in [
        sql + " OR 1=1",
        sql.replace("s.order_date", "other.order_date"),
        sql.replace("2024-02", "2023-02"),
        sql.replace("order_date", "other_date"),
    ]:
        assert measure.problem("本月销售额", invalid, SALES, first)


@pytest.mark.parametrize("stream", [False, True])
def test_fresh_production_facts_defeat_stale_summary(plant, monkeypatch, stream):
    db, ir = plant
    assert intent_check.cross_check(QUESTION, TOP, ir)["verdict"] == "aligned"
    assert intent_check.cross_check(QUESTION, DAILY, ir)["verdict"] == "mismatch"
    monkeypatch.setattr(server, "agent_sql_plan", plan(("最高产线", DAILY)))
    monkeypatch.setattr(server, "_repair_sql", lambda *args: TOP)
    assert ask(QUESTION, stream)["results"][0]["data"]["rows"] == [{"line_name": "甲线", "total": 7}]
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO fact_production_output VALUES (2,4,'2026-12-10')")
        assert conn.execute(DAILY).fetchone()[0] == 12
    result = ask(QUESTION, stream)
    assert result["results"][0]["data"]["rows"] == [{"line_name": "乙线", "total": 9}]
    assert result["answer_status"]["state"] == "answered"
    assert "dws_production_daily" not in [t.lower() for t in result["anchor"]["used"]]


@pytest.mark.parametrize("stream", [False, True])
def test_duplicate_warehouse_names_are_not_join_keys(plant, monkeypatch, stream):
    db, ir = plant
    with sqlite3.connect(db) as conn:
        assert conn.execute(FANOUT).fetchone()[0] == 19
        assert conn.execute(TOTAL).fetchone()[0] == 12
    for sql in (
        FANOUT,
        FANOUT.replace("SUM(", "total("),
        FANOUT.replace("SUM(o.actual_quantity)", "COUNT(*)"),
        "SELECT sum(o.actual_quantity) FROM fact_production_order o CROSS JOIN dim_warehouse w",
    ):
        assert not server._validate_sql_ontology(sql, ir)[0]
    monkeypatch.setattr(server, "agent_sql_plan", plan(("全厂产量", FANOUT)))
    assert ask("工厂一共生产了多少件产品", stream)["results"] == []
    monkeypatch.setattr(server, "_repair_sql", lambda *a: TOTAL)
    result = ask("工厂一共生产了多少件产品", stream)
    assert result["results"][0]["data"]["rows"] == [{"total": 12}]


@pytest.mark.parametrize("stream", [False, True])
def test_trend_keeps_its_monthly_grain_and_does_not_repeat_first_place(plant, monkeypatch, stream):
    monthly = """SELECT substr(o.output_date,1,7) AS month,SUM(o.quantity) AS total
                 FROM fact_production_output o WHERE o.order_id=(
                 SELECT order_id FROM fact_production_output GROUP BY order_id ORDER BY SUM(quantity) DESC LIMIT 1)
                 GROUP BY month ORDER BY month"""
    monkeypatch.setattr(server, "agent_sql_plan", plan(("最高产线", TOP), ("按月产量", TOP)))
    invalid = ask(QUESTION, stream)
    assert len(invalid["results"]) == 1 and invalid["answer_status"]["state"] == "partial"
    assert any("1 条查询没有取到数据" in msg for msg in invalid["evidence_card"]["flags"])
    repair = Mock(return_value=monthly)
    monkeypatch.setattr(server, "_repair_sql", repair)
    result = ask(QUESTION, stream)
    assert "按月产量" in repair.call_args.args[0]
    assert any(step["step"] == "sql_repair" for step in result["steps"])
    assert not any("条查询没有取到数据" in msg for msg in result["evidence_card"]["flags"])
    assert result["results"][1]["data"]["rows"] == [{"month": "2026-11", "total": 4}, {"month": "2026-12", "total": 3}]


def test_filters_and_aliases_do_not_substitute_a_different_measure(plant):
    _, ir = plant
    for wrong in [
        DAILY + " /* fact_production_output */",
        "WITH unused AS (" + TOTAL + ") " + DAILY,
        "WITH fact_production_output AS (SELECT actual_quantity AS quantity FROM DWS_PRODUCTION_DAILY) " + TOTAL,
        TOP.replace("o.quantity", "po.actual_quantity"),
        TOP.replace("o.quantity", "DISTINCT o.quantity"),
        TOTAL + " UNION ALL " + DAILY,
        "SELECT 1 FROM fact_production_output",
    ]:
        assert measure.problem(QUESTION, wrong, OUTPUT, None)
    assert measure.source("按生产工单统计计划产量", ir) is None
    assert measure.source("查询生产日汇总表产量", ir) is None
    assert measure.source("全厂产量", {}) is None
    assert measure.source("报工明细", ir) == OUTPUT
    assert not server._direct_plan(QUESTION, ir, ["DWS_PRODUCTION_DAILY"])["analyses"]
    assert not measure.problem("报工明细", "SELECT quantity FROM fact_production_output", OUTPUT, None)
    assert measure.analysis_problem(TOP, "月度趋势", [], QUESTION, ir)


def test_calendar_scope_and_cache_change(monkeypatch):
    assert measure.month("2024 年 2 月销售额", {}, None) == dt.date(2024, 2, 1)
    assert measure.month("2024年2月到2024年4月销售额", {}, None) is None
    assert measure.month("上月与本月销售额", {}, None) is None
    assert measure.month("当月销售额", {}, None, today=dt.date(2026, 3, 9)) == dt.date(2026, 3, 1)
    assert measure.next_month(dt.date(2026, 12, 1)) == dt.date(2027, 1, 1)
    real = server.time.strftime
    monkeypatch.setattr(server.time, "strftime", lambda fmt, *a: "2026-12-31" if fmt == "%Y-%m-%d" else real(fmt, *a))
    old = server._qa_key("本月销售额", [])
    monkeypatch.setattr(server.time, "strftime", lambda fmt, *a: "2027-01-01" if fmt == "%Y-%m-%d" else real(fmt, *a))
    assert old != server._qa_key("本月销售额", [])


def test_repair_preserves_the_requested_result_grain(plant):
    _, ir = plant
    question = "工厂一共生产了多少件产品"
    assert measure.analysis_problem(TOP, "全厂产量", [], question, ir)
    assert not measure.analysis_problem(TOTAL, "全厂产量", [], question, ir)
    for group in ("1", "month", "strftime('%Y-%m',output_date)"):
        sql = f"SELECT strftime('%Y-%m',output_date) month, SUM(quantity) FROM fact_production_output GROUP BY {group}"
        assert not measure.analysis_problem(sql, "按月统计", [{"sql": TOTAL}], question, ir)
    sql = "SELECT SUM(quantity) FROM fact_production_output WHERE output_date IS NOT NULL GROUP BY order_id"
    assert measure.analysis_problem(sql, "按月统计", [{"sql": TOTAL}], question, ir)
    assert measure.analysis_problem(
        "SELECT count(*) FROM dim_equipment;",
        "按设备类型统计",
        [{"sql": "SELECT count(*) FROM dim_equipment"}],
        "有多少台设备",
        ir,
    )
    assert not measure.analysis_problem(
        "SELECT type_id, count(*) FROM dim_equipment GROUP BY type_id",
        "按设备类型统计",
        [{"sql": "SELECT count(*) FROM dim_equipment"}],
        "有多少台设备",
        ir,
    )


def test_month_requires_a_real_predicate_and_a_supported_date(plant, monkeypatch):
    _, ir = plant
    month = dt.date(2024, 2, 1)
    assert measure.month("2024年2月和3月", {}, None) is None
    assert measure.month("0000年2月", {}, None) is None
    assert measure.month("本月销售同比", {}, None) is None
    for clause in [
        "substr(order_date,1,4)='2024-02'",
        "strftime('%m',order_date)='2024-02'",
        "strftime('%Y-%m',date(order_date))='2024-02'",
        "order_date='2024-02'",
        "order_date >= '2024-02-01' AND order_date < '2024-04-01'",
    ]:
        assert measure.problem(
            "销售收入", "SELECT sum(amount) FROM fact_sales_order WHERE " + clause, SALES, month
        )
    assert measure.problem("销售收入", "SELECT )", SALES, month)
    monkeypatch.setattr(server, "q", Mock(side_effect=sqlite3.OperationalError("not available")))
    assert "无法核对" in server._direct_plan("本月销售收入", ir)["unavailable"]


def test_explicit_sales_detail_must_be_the_physical_input(plant):
    _, ir = plant
    q = "以销售订单明细为准，计算月均销售收入"
    assert measure.source(q, ir) == SALES
    assert measure.problem(q, "SELECT sum(sales_amount) FROM DWS_ORG_PERFORMANCE_DAILY", SALES, None)
    assert not measure.problem(q, "SELECT SUM(amount) FROM fact_sales_order", SALES, None)
    assert measure.analysis_problem(TOTAL, "按月产量", [], "按生产产出明细统计产量", ir)


def test_non_sqlite_date_formatter_cannot_prove_sales_period():
    sql = "SELECT SUM(amount) FROM fact_sales_order WHERE TIME_TO_STR(order_date,'%Y-%m')='2024-02'"
    assert measure.problem("2024年2月销售金额", sql, SALES, dt.date(2024, 2, 1))


def test_tutorial_source_has_different_production_columns(tmp_path, monkeypatch):
    from pathlib import Path

    db = tmp_path / "tutorial.db"
    with sqlite3.connect(db) as conn:
        conn.executescript((Path(__file__).parents[2] / "examples" / "sample_db.sql").read_text())
        expected = conn.execute("SELECT SUM(qty_actual) FROM fact_production_output").fetchone()[0]
    patch_everywhere(monkeypatch, "DB", str(db))
    q = "按生产产出明细记录汇总实际产量"
    ir = server._qa_anchor_ir(["demo"])[0]
    source = measure.source(q, ir, server._table_cols)
    assert source == SAMPLE_OUTPUT
    assert "qty_actual" in measure.guidance(source, None)
    assert not server._measure_problem(q, "SELECT SUM(qty_actual) FROM fact_production_output", ir)
    assert server._measure_problem(q, TOTAL, ir)
    sql = """SELECT substr(stat_date,1,7) AS month, SUM(qty_actual) AS actual
             FROM fact_production_output GROUP BY 1"""
    assert not measure.analysis_problem(sql, "各月产量", [], q, ir, server._table_cols)
    assert sum(x["actual"] for x in server.q(sql)["rows"]) == expected


@pytest.mark.parametrize("stream", [False, True])
def test_unit_of_measure_is_verified_before_reporting_production(plant, monkeypatch, stream):
    db, _ = plant
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE dim_product (prod_id INTEGER PRIMARY KEY, unit TEXT);
            INSERT INTO dim_product VALUES (1,'吨'), (2,'吨');
            ALTER TABLE fact_production_order ADD COLUMN prod_id INTEGER;
            UPDATE fact_production_order SET prod_id=order_id;
        """)
    monkeypatch.setattr(server, "agent_sql_plan", plan(("全厂产量", TOTAL)))
    monkeypatch.setattr(server, "narrative_llm", Mock(side_effect=AssertionError("单位不应由模型推测")))
    result = ask("工厂一共生产了多少件产品", stream)
    assert result["answer_status"]["state"] == "partial"
    assert "12 吨" in result["narrative"] and "无法按件统计" in result["narrative"]
    assert "12 件" not in result["narrative"]
    result = ask("全部生产产出的总产量是多少", stream)
    assert "12 吨" in result["narrative"] and result["answer_status"]["state"] == "answered"
    monkeypatch.setattr(server, "agent_sql_plan", plan(("工厂总产量(吨)", TOTAL)))
    result = ask("工厂一共生产了多少吨产品", stream)
    assert "12 吨" in result["narrative"] and result["answer_status"]["state"] == "answered"
    with sqlite3.connect(db) as con:
        con.execute("UPDATE dim_product SET unit='件' WHERE prod_id=2")
    result = ask("工厂一共生产了多少件产品", stream)
    assert not result["results"] and "计量单位不一致" in result["narrative"]
    result = ask("全厂总产量是多少", stream)
    assert not result["results"] and "计量单位不一致" in result["narrative"]
    with sqlite3.connect(db) as con:
        con.execute("DELETE FROM dim_product WHERE prod_id=2")
    monkeypatch.setattr(server, "agent_sql_plan", plan(("全厂产量", TOTAL)))
    assert not ask("工厂一共生产了多少吨产品", stream)["results"]


def test_unit_check_rejects_scaling_and_invented_labels(plant):
    _, ir = plant
    question = "工厂一共生产了多少件产品"
    for sql, title in [(TOTAL.replace(" AS", "*1000 AS"), "总产量"), (TOTAL, "产品件数")]:
        assert measure.analysis_problem(sql, title, [], question, ir)
    assert not measure.analysis_problem(TOTAL, "工厂总产量(吨)", [], question, ir, unit="吨")
    assert measure.analysis_problem(TOTAL, "工厂总产量（件）", [], question, ir, unit="吨")
    assert measure.requested_unit("工厂生产了几公斤产品") == "公斤"
    assert "12。" in measure.unit_summary([{"data": {"rows": [{"quantity": 12}]}}], "")
    for unit in ["吨", ""]:
        assert "查询结果" in measure.unit_summary([{"data": {"rows": [{"day": "Monday", "quantity": 1}]}}], unit)
        for rows in [[], [{"quantity": None}]]:
            text = measure.unit_summary([{"data": {"rows": rows}}], unit, OUTPUT)
            assert "没有产量的明细记录" in text and "查询结果" not in text and "吨" not in text


def test_part_of_month_and_comparisons_are_not_whole_months():
    for question in (
        "本月1日至10日销售收入",
        "上月末销售金额",
        "本月和去年12月销售额",
        "本月前十天销售额",
        "2024年2月上旬销售额",
        "上个月最后一天销售额",
        "2025年3月与上月销售额",
        "从上月到今天的销售额",
        "本月至今的销售收入",
        "2024年2月和去年同期相比",
    ):
        assert measure.month(question, {}, None) is None, question
    assert measure.month("2024年2月份销售额", {}, None) == dt.date(2024, 2, 1)
    assert measure.month("本月每日销售额", {}, None, today=dt.date(2026, 3, 9)) == dt.date(2026, 3, 1)


@pytest.mark.parametrize("stream", [False, True])
def test_sales_total_requires_order_amount_even_after_repair(plant, monkeypatch, stream):
    sql = "SELECT SUM(amount) FROM fact_sales_order WHERE order_date LIKE '2026-12-%'"
    wrong = sql.replace("SUM(amount)", "COUNT(*)")
    monkeypatch.setattr(server, "agent_sql_plan", plan(("上月销售额", wrong)))
    monkeypatch.setattr(server, "_repair_sql", lambda *a: wrong)
    assert not ask("上月销售额", stream)["results"]
    monkeypatch.setattr(server, "_repair_sql", lambda *a: sql)
    result = ask("上月销售额", stream)
    assert result["results"][0]["data"]["rows"] == [{"SUM(amount)": 35}]


def test_sales_total_and_order_count_have_different_measures():
    first = dt.date(2024, 2, 1)
    clause = " FROM fact_sales_order WHERE order_date LIKE '2024-02-%'"
    for expr in ("SUM(gross_profit_actual)", "SUM(DISTINCT amount)", "COUNT(*)", "SUM(amount)*10", "AVG(amount)"):
        assert measure.problem("上月销售收入", "SELECT " + expr + clause, SALES, first), expr
    for question, expression in (
        ("上月销售订单数", "COUNT(*)"),
        ("上月销售订单平均金额", "AVG(amount)"),
        ("上月销售额", "ROUND(COALESCE(SUM(amount), 0), 2)"),
        ("上月销售收入是多少万元", "ROUND(SUM(amount) / 10000.0, 2)"),
    ):
        assert not measure.problem(question, "SELECT " + expression + clause, SALES, first)
    assert measure.problem(
        "上月销售额", "SELECT SUM(amount)" + clause + " AND order_date<'2024-02-05'", SALES, first
    )
    assert measure.problem(
        "上月销售额", "SELECT SUM(amount)" + clause + " AND order_date LIKE '2024-01-%'", SALES, first
    )


def test_output_total_cannot_be_scaled_or_sourced_from_another_scope():
    for expr in ("SUM(quantity)*1000", "SUM(quantity) OVER ()", "COUNT(*)", "SUM(quantity) FILTER (WHERE quantity>5)"):
        assert measure.problem("全厂总产量", TOTAL.replace("SUM(quantity)", expr), OUTPUT, None), expr
    assert not measure.problem(
        "全厂总产量", TOTAL.replace("SUM(quantity)", "ROUND(SUM(quantity),2)"), OUTPUT, None
    )
    sql = (
        TOTAL
        + " WHERE output_date LIKE '2024-02-%' AND order_id IN (SELECT order_id FROM fact_production_output GROUP BY order_id ORDER BY SUM(quantity) DESC LIMIT 1)"
    )
    assert measure.problem("本月产量最高的产线", sql, OUTPUT, dt.date(2024, 2, 1))
    assert not measure.problem(
        "本月产量最高的产线",
        sql.replace(" GROUP", " WHERE output_date LIKE '2024-02-%' GROUP"),
        OUTPUT,
        dt.date(2024, 2, 1),
    )


def test_highest_line_name_can_rank_by_unprojected_total():
    rank = TOP.replace(",SUM(o.quantity) AS total", "").replace("ORDER BY total", "ORDER BY SUM(o.quantity)")
    assert not measure.problem(QUESTION, rank, OUTPUT, None)
    assert measure.problem(QUESTION, rank.replace("DESC", "ASC"), OUTPUT, None)
    assert measure.problem(QUESTION, rank.replace("SUM(o.quantity)", "COUNT(*)"), OUTPUT, None)
    assert measure.problem(QUESTION, rank.split(" ORDER BY")[0], OUTPUT, None)
    assert measure.problem(QUESTION, rank.replace("SELECT ", "SELECT SUM(o.quantity)*10,"), OUTPUT, None)
    assert measure.problem("全厂总产量", rank, OUTPUT, None)


def test_a_question_asking_for_output_and_sales_checks_each_query_against_its_own_detail_table(plant):
    _, ir = plant
    question = "2026年12月全厂总产量和销售额分别是多少"
    output = ("SELECT SUM(quantity) AS 产量 FROM fact_production_output "
              "WHERE output_date>='2026-12-01' AND output_date<'2027-01-01'")
    sales = "SELECT SUM(amount) AS 销售额 FROM fact_sales_order WHERE order_date>='2026-12-01' AND order_date<'2027-01-01'"
    assert server._measure_problem(question, output, ir) == ""
    assert server._measure_problem(question, sales, ir) == ""
    # 另一口径的查询照样按它自己的口径核对:月份不对仍然拒绝
    wrong = "SELECT SUM(amount) AS 销售额 FROM fact_sales_order WHERE order_date>='2026-11-01' AND order_date<'2026-12-01'"
    assert "2026年12月" in server._measure_problem(question, wrong, ir)
    # 只问产量时,改查销售表仍然拒绝
    assert "fact_production_output" in server._measure_problem("2026年12月全厂总产量是多少", sales, ir)


@pytest.mark.parametrize("where", [
    "order_date IS NOT NULL AND order_date>='2026-12-01' AND order_date<'2027-01-01'",
    "'2026-12-01' <= order_date AND '2027-01-01' > order_date",
])
def test_equivalent_single_month_filters_are_accepted(plant, where):
    _, ir = plant
    assert server._measure_problem("2026年12月销售额是多少", f"SELECT SUM(amount) AS 销售额 FROM fact_sales_order WHERE {where}", ir) == ""


def test_a_reversed_bound_for_another_month_is_still_rejected(plant):
    _, ir = plant
    sql = "SELECT SUM(amount) AS 销售额 FROM fact_sales_order WHERE '2026-11-01' <= order_date AND '2027-01-01' > order_date"
    assert server._measure_problem("2026年12月销售额是多少", sql, ir)


@pytest.mark.parametrize("stream", [False, True])
def test_a_question_asking_for_output_and_sales_returns_both_results(plant, monkeypatch, stream):
    output = ("SELECT SUM(quantity) AS 产量 FROM fact_production_output "
              "WHERE output_date>='2026-12-01' AND output_date<'2027-01-01'")
    sales = "SELECT SUM(amount) AS 销售额 FROM fact_sales_order WHERE order_date>='2026-12-01' AND order_date<'2027-01-01'"
    monkeypatch.setattr(server, "agent_sql_plan", plan(("产量", output), ("销售额", sales)))
    reply = ask("2026年12月全厂总产量和销售额分别是多少", stream)
    assert [r["title"] for r in reply["results"]] == ["产量", "销售额"]
    checks = [s for s in reply["steps"] if s["step"] == "intent_crosscheck"]
    assert len(checks) == 2 and all(s["ok"] for s in checks)


def test_only_one_measure_asked_still_flags_a_query_on_the_other_table(plant):
    import intent_check
    _, ir = plant
    sales = "SELECT SUM(amount) AS 销售额 FROM fact_sales_order"
    assert intent_check.cross_check("2026年12月全厂总产量是多少", sales, ir)["verdict"] == "mismatch"


def test_metric_synonym_inside_another_objects_name_is_not_that_metric():
    """「采购订单总金额」里含销售额的同义词「订单总金额」。命中从「采购订单」中间开始、且该对象不是销售额的来源表时,
    问的是采购订单的金额:按销售额口径要求读 fact_sales_order 会把正确的采购查询一直拦下来。"""
    ir = json.loads((Path(__file__).resolve().parents[2] / "workdir/demo_ir.json").read_text(encoding="utf-8"))
    names = lambda q: [s.label for s in measure.sources(q, ir)]           # noqa: E731
    assert names("2025年第一季度的采购订单总金额是多少万元?") == []
    assert names("采购订单总金额最高的供应商名称是什么?") == []
    # 同表的对象名在前、或没有对象名修饰时,仍按销售额核对
    assert names("销售订单总金额是多少?") == ["销售额"]
    assert names("订单总金额是多少?") == ["销售额"]
    assert names("以销售订单明细为准,2025年的月均销售收入是多少万元?") == ["销售额"]
