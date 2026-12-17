"""问数口径校验的回归：月份识别、月份条件写法、主指标求和、记录计数、单位和行数说明。"""

import datetime as dt

import pytest

import answer_record as ar
import intent_check
import qa_measure as measure
from tests.unit.demo_metrics import SALES as SALES_SOURCE, with_metrics

TODAY = dt.date(2025, 4, 9)
IR = {
    "objects": [
        {"name": "sales", "cn": "销售订单", "table": "fact_sales_order"},
        {"name": "output", "cn": "产出记录", "table": "fact_production_output"},
        {"name": "monthly", "cn": "月销售汇总", "table": "dws_sales_monthly", "aliases": ["销售额"]},
        {"name": "daily", "cn": "生产日汇总", "table": "dws_production_daily", "aliases": ["产量", "生产日报"]},
    ]
}
IR = with_metrics(IR)
MARCH = "order_date >= '2025-03-01' AND order_date < '2025-04-01'"
SALES = "SELECT SUM(amount) FROM fact_sales_order WHERE " + MARCH
OUT = "SELECT SUM(quantity) FROM fact_production_output"


def check(question, sql, **kwargs):
    src = measure.source(question, IR)
    assert src, question
    return measure.problem(question, sql, src, measure.month(question, IR, None, today=TODAY), **kwargs)


@pytest.mark.parametrize(
    "question,expected",
    [
        ("销售额在100万元以上月份有哪些", None),
        ("销售额在100万元以上月度有哪些", None),
        ("产量在500吨之上月份", None),
        ("上月销售额", dt.date(2025, 3, 1)),
        ("上个月销售额", dt.date(2025, 3, 1)),
        ("本月销售额", dt.date(2025, 4, 1)),
        ("2025年3月销售额和毛利分别是多少", dt.date(2025, 3, 1)),
        ("本月上半月销售额", None),
        ("本月下半月销售额", None),
        ("本月销售额上旬情况", None),
        ("本月1-10日销售额", None),
        ("本月1~10号销售额", None),
        ("本月1至10日销售额", None),
        ("本月销售额前10天", None),
        ("本月销售额后三天", None),
        ("本月销售额，只看15日", None),
        ("本月3号产线销售额", dt.date(2025, 4, 1)),
        ("本月销售额占全年比例", None),
        ("2025年3月销售额占比", None),
        ("本月累计销售额", dt.date(2025, 4, 1)),             # 月内累计仍是这个月
        ("2025年3月累计销售额是多少", dt.date(2025, 3, 1)),
        ("上月销售额比较高的客户有哪些", dt.date(2025, 3, 1)),   # “比较”作程度副词
        ("2025年3月产量占比最高的产线", dt.date(2025, 3, 1)),    # 月内排名
        ("本月销售额环比", None),
        ("本月销售额和月销售汇总对比", None),
        ("2025年3月和4月销售额", None),
        ("本月和上月销售额", None),
    ],
)
def test_only_a_single_whole_month_is_constrained(question, expected):
    assert measure.month(question, IR, None, today=TODAY) == expected
    # 不传 today 时仍从图谱时钟或系统日期取值，签名保持兼容。
    assert measure.month("2025年3月销售额", IR, None) == dt.date(2025, 3, 1)


def test_threshold_question_is_not_read_as_last_month():
    assert measure.month("销售额在100万元以上月份有哪些", IR, None, today=TODAY) is None
    assert measure.source("上月销售额", IR) == SALES_SOURCE


CASES = [
    # 主指标已求和，同一明细上的其他聚合不受限制
    ("2025年3月销售额和毛利分别是多少", "SELECT SUM(amount) AS 销售额, SUM(gross_profit_actual) AS 毛利 FROM fact_sales_order WHERE " + MARCH, True),
    ("2025年3月销售额和毛利分别是多少", SALES.replace("SUM(amount)", "SUM(gross_profit_actual)"), True),
    ("2025年3月销售额和毛利分别是多少", SALES.replace("SUM(amount)", "SUM(amount)*10, SUM(gross_profit_actual)"), False),
    ("2025年3月销售额和毛利分别是多少", SALES.replace("SUM(amount)", "order_id"), False),
    ("2025年3月销售额和订单数", SALES.replace("SUM(amount)", "COUNT(*) AS n, SUM(s.amount) AS total").replace("order WHERE", "order s WHERE"), True),
    ("2025年3月销售额", SALES, True),
    ("2025年3月销售额", SALES.replace("SUM(amount)", "SUM(gross_profit_actual) AS 销售额"), False),
    ("2025年3月销售额", SALES.replace("SUM(amount)", "COUNT(*)"), False),
    ("2025年3月销售额", SALES.replace("SUM(amount)", "SUM(DISTINCT amount)"), False),
    ("2025年3月销售额", SALES.replace("SUM(amount)", "SUM(amount) * 1.0"), True),
    ("2025年3月销售额", SALES.replace("SUM(amount)", "SUM(amount) * 10"), False),
    # 月份错误或缺失
    ("2025年3月销售额", SALES.replace("2025-03-01", "2025-02-01"), False),
    ("2025年3月销售额", SALES.replace("2025-04-01", "2025-05-01"), False),
    ("2025年3月销售额", "SELECT SUM(amount) FROM fact_sales_order", False),
    ("上月销售额", "SELECT SUM(amount) FROM fact_sales_order WHERE order_date LIKE '2025-02%'", False),
    ("上月销售额", "SELECT SUM(amount) FROM fact_sales_order WHERE order_date LIKE '2025-03%'", True),
    # 等价的月份写法
    ("2025年3月销售额", "SELECT SUM(amount) FROM fact_sales_order WHERE order_date LIKE '2025-03-%'", True),
    ("2025年3月销售额", "SELECT SUM(amount) FROM fact_sales_order WHERE substr(order_date,1,7)='2025-03'", True),
    ("2025年3月销售额", "SELECT SUM(amount) FROM fact_sales_order WHERE strftime('%Y-%m',order_date)='2025-03'", True),
    ("2025年3月销售额", "SELECT SUM(amount) FROM fact_sales_order WHERE order_date BETWEEN '2025-03-01' AND '2025-03-31'", True),
    ("2025年3月销售额", "SELECT SUM(amount) FROM fact_sales_order WHERE order_date >= date('2025-03-01') AND order_date < date('2025-04-01')", True),
    ("2025年3月销售额", "SELECT SUM(amount) FROM fact_sales_order WHERE date(order_date) BETWEEN date('2025-03-01') AND date('2025-03-31')", True),
    ("2025年3月销售额", "SELECT SUM(amount) FROM fact_sales_order WHERE date(order_date) >= '2025-03-01' AND date(order_date) <= '2025-03-31'", True),
    ("2025年3月销售额", "SELECT SUM(amount) FROM fact_sales_order WHERE order_date >= '2025-03-01' AND order_date <= '2025-03-31 23:59:59'", True),
    ("2025年3月销售额", "SELECT SUM(amount) FROM fact_sales_order WHERE order_date >= '2025-03-01' AND order_date < date('2025-03-01','+2 month')", False),
    ("2025年3月销售额", "SELECT SUM(amount) FROM fact_sales_order WHERE date(order_date,'+1 day') BETWEEN '2025-03-01' AND '2025-03-31'", False),
    # 金额单位换算
    ("2025年3月销售额是多少万元", SALES.replace("SUM(amount)", "SUM(amount)/10000"), True),
    ("2025年3月销售额是多少万元", SALES.replace("SUM(amount)", "ROUND(SUM(amount)/1e4, 2)"), True),
    ("2025年3月销售额是多少万元", SALES.replace("SUM(amount)", "SUM(amount)*0.0001"), True),
    ("2025年3月销售额是多少万元", SALES.replace("SUM(amount)", "0.0001 * SUM(amount)"), True),
    ("2025年3月销售额是多少万元", SALES.replace("SUM(amount)", "SUM(amount/10000.0)"), True),
    ("2025年3月销售额是多少万元", SALES.replace("SUM(amount)", "CAST(SUM(amount) AS REAL)/(10000)"), True),
    ("2025年3月销售额是多少万元", SALES.replace("SUM(amount)", "SUM(amount)/100/100.0"), True),
    ("2025年3月销售额是多少万元", SALES.replace("SUM(amount)", "SUM(amount)/1000"), False),
    ("2025年3月销售额是多少万元", SALES.replace("SUM(amount)", "SUM(amount)/0x10"), False),
    ("2025年3月销售额是多少万元", SALES, False),
    ("2025年3月销售额（亿元）", SALES.replace("SUM(amount)", "SUM(amount)/100000000.0"), True),
    ("2025年3月销售额（亿元）", SALES.replace("SUM(amount)", "SUM(amount)/10000"), False),
    ("2025年3月销售额超过100万元的客户", "SELECT customer_id, SUM(amount) FROM fact_sales_order WHERE " + MARCH + " GROUP BY customer_id HAVING SUM(amount) > 1000000", True),
    # 公用表表达式、派生表仍读取带月份条件的明细
    ("2025年3月销售额", "WITH m AS (SELECT amount FROM fact_sales_order WHERE " + MARCH + ") SELECT SUM(amount) FROM m", True),
    ("2025年3月销售额", "WITH m AS (SELECT * FROM fact_sales_order WHERE " + MARCH + ") SELECT SUM(m.amount) FROM m", True),
    ("2025年3月销售额", "WITH m AS (SELECT SUM(amount) AS total FROM fact_sales_order WHERE " + MARCH + ") SELECT total FROM m", True),
    ("2025年3月销售额是多少万元", "SELECT ROUND(t.total/10000.0, 2) FROM (SELECT SUM(amount) AS total FROM fact_sales_order WHERE " + MARCH + ") t", True),
    ("2025年3月销售额", "SELECT (" + SALES + ") AS total", True),
    ("2025年3月销售额", "WITH m AS (SELECT amount FROM fact_sales_order) SELECT SUM(amount) FROM m", False),
    ("2025年3月销售额", "WITH m AS (SELECT gross_profit_actual AS amount FROM fact_sales_order WHERE " + MARCH + ") SELECT SUM(amount) FROM m", False),
    ("2025年3月销售额", "WITH m AS (SELECT other AS total FROM fact_sales_order WHERE " + MARCH + ") SELECT total FROM m", False),
    ("2025年3月销售额", "WITH m AS (SELECT sales_amount AS amount FROM dws_sales_monthly) SELECT SUM(amount) FROM m", False),
    ("2025年3月销售额", "SELECT SUM(amount) FROM m", False),
    ("2025年3月销售额", "SELECT SUM(x.amount) FROM fact_sales_order s JOIN other_table o ON 1=1 WHERE s." + MARCH.replace("AND ", "AND s."), False),
    ("2025年3月销售额", "SELECT SUM(amount) FROM fact_sales_order s JOIN other_table o ON 1=1 WHERE s." + MARCH.replace("AND ", "AND s."), False),
    ("2025年3月销售额", "SELECT SUM(a.amount) FROM fact_sales_order a JOIN fact_sales_order b ON a.order_id=b.order_id WHERE a." + MARCH.replace("AND ", "AND a."), False),
    ("2025年3月销售额", "SELECT (SELECT SUM(amount), 1 FROM fact_sales_order WHERE " + MARCH + ")", False),
    ("2025年3月销售额", "SELECT SUM(amount) FROM (" + SALES + " UNION ALL " + SALES + ") u", False),
    ("2025年3月销售额", "SELECT sum(sales_amount) FROM dws_sales_monthly WHERE 1 IN (SELECT 1 FROM fact_sales_order WHERE " + MARCH + ")", False),
    ("2025年3月销售额", SALES + " UNION ALL " + SALES, True),
    ("2025年3月销售额", SALES + " UNION ALL SELECT SUM(sales_amount) FROM dws_sales_monthly", False),
    # 求和之前截成整数会少算小数；求和之后取整只是展示
    ("2025年3月销售额", SALES.replace("SUM(amount)", "SUM(CAST(amount AS INTEGER))"), False),
    ("2025年3月销售额", SALES.replace("SUM(amount)", "SUM(CAST(amount AS REAL))"), True),
    ("2025年3月销售额", SALES.replace("SUM(amount)", "CAST(SUM(amount) AS INTEGER)"), True),
    # 多指标问题：只算另一个指标的 SQL 可以通过，但计数不得冒充销售额
    ("2025年3月销售额和订单数是多少", "SELECT COUNT(*) AS 订单数 FROM fact_sales_order WHERE " + MARCH, True),
    ("2025年3月销售额和订单数是多少", "SELECT COUNT(*) AS 销售额 FROM fact_sales_order WHERE " + MARCH, False),
    ("2025年3月销售额和毛利是多少", "SELECT COUNT(*) AS n FROM fact_sales_order WHERE " + MARCH, False),
    ("2025年3月销售额和毛利是多少", "SELECT SUM(gross_profit) AS 毛利 FROM fact_sales_order WHERE " + MARCH, True),
    # 只点名一个月的“累计”“占比最高”“比较高”仍限定这个月
    ("2025年3月累计销售额是多少", "SELECT SUM(amount) FROM fact_sales_order WHERE order_date LIKE '2025-04%'", False),
    # 多月对比、占比不限定月份
    ("2025年3月和4月销售额对比", SALES + " UNION ALL SELECT SUM(amount) FROM fact_sales_order WHERE order_date LIKE '2025-04%'", True),
    ("2025年3月和4月销售额对比", "SELECT (" + SALES + ") AS m3, (SELECT SUM(amount) FROM fact_sales_order WHERE order_date LIKE '2025-04%') AS m4", True),
    ("本月销售额占全年比例", "SELECT SUM(CASE WHEN order_date LIKE '2025-04%' THEN amount END) * 1.0 / SUM(amount) FROM fact_sales_order WHERE order_date LIKE '2025%'", True),
    ("本月销售额和月销售汇总对比", SALES + " UNION ALL SELECT SUM(sales_amount) FROM dws_sales_monthly", True),
    ("2025年3月和4月销售额对比", "SELECT SUM(sales_amount) FROM dws_sales_monthly", False),
    # 记录条数用计数，产量仍须求和
    ("报工记录数量是多少", "SELECT COUNT(*) FROM fact_production_output", True),
    ("产出记录的数量", "SELECT COUNT(*) FROM fact_production_output", True),
    ("报工记录有多少条", "SELECT COUNT(*) FROM fact_production_output", True),
    ("报工记录数量是多少", "SELECT COUNT(*) FROM dws_production_daily", False),
    ("报工记录数量和总产量", "SELECT COUNT(*), SUM(quantity) FROM fact_production_output", True),
    # 多部分问题:只计条数的查询回答的是「记录数量」这一部分;总产量缺失由作答完整性(partial)另行说明
    ("报工记录数量和总产量", "SELECT COUNT(*) FROM fact_production_output", True),
    ("产出记录的产出数量合计", "SELECT COUNT(*) FROM fact_production_output", False),
    ("全厂总产量", OUT, True),
    ("全厂总产量", "SELECT SUM(actual_quantity) FROM dws_production_daily", False),
    ("全厂总产量", OUT.replace("SUM(quantity)", "SUM(scrap_quantity)"), False),
    ("全厂总产量", OUT.replace("SUM(quantity)", "SUM(quantity), SUM(scrap_quantity), COUNT(*)"), True),
    ("全厂总产量", OUT + " UNION ALL " + OUT.replace("SUM(quantity)", "COUNT(*)"), False),
    ("全厂实际产量3月和4月相差多少", "SELECT (" + OUT + " WHERE output_date LIKE '2025-03%') - (" + OUT + " WHERE output_date LIKE '2025-04%')", True),
    ("全厂实际产量3月和4月相差多少", "SELECT (SELECT COUNT(*) FROM fact_production_output) - 1", False),
]


@pytest.mark.parametrize("question,sql,accepted", CASES)
def test_measure_conventions_accept_equivalent_sql_and_reject_wrong_sql(question, sql, accepted):
    assert (not check(question, sql)) is accepted, check(question, sql)


def test_closed_upper_bound_needs_a_date_comparison_when_the_column_has_time():
    q = "2025年3月销售额"
    head = "SELECT SUM(amount) FROM fact_sales_order WHERE "
    closed = [
        "order_date >= '2025-03-01' AND order_date <= '2025-03-31'",
        "order_date BETWEEN '2025-03-01' AND '2025-03-31'",
    ]
    for where in closed:
        assert not check(q, head + where)
        assert check(q, head + where, date_only=False)
    for where in [
        MARCH,
        "order_date LIKE '2025-03%'",
        "date(order_date) BETWEEN '2025-03-01' AND '2025-03-31'",
        "order_date >= '2025-03-01' AND date(order_date) <= '2025-03-31'",
        "order_date >= '2025-03-01' AND order_date <= '2025-03-31 23:59:59'",
    ]:
        assert not check(q, head + where, date_only=False), where


def test_unit_question_is_not_a_unit_requirement_and_empty_period_is_stated():
    for question in ("产量单位是吨还是件", "产量的单位是吨吗", "产量单位为吨？", "生产了多少吨或者件"):
        assert measure.requested_unit(question) == "", question
    assert measure.requested_unit("工厂一共生产了多少吨产品？") == "吨"
    assert measure.requested_unit("产量单位为吨，全厂总产量") == "吨"
    for rows in ([], [{"total": None}]):
        text = measure.unit_summary([{"data": {"rows": rows}}], "吨", measure.source("全厂总产量", IR))
        assert text == "所查范围内没有产量的明细记录，无法给出结果。"
    assert "1,234.5 吨" in measure.unit_summary([{"data": {"rows": [{"total": 1234.5}]}}], "吨")
    assert "见查询结果" in measure.unit_summary([{"data": {"rows": [{"total": 1}, {"total": None}]}}], "吨")
    assert "见查询结果" in measure.unit_summary([{"data": {"rows": [{"line": "甲线"}]}}], "吨")


def test_named_summary_table_stays_in_the_declared_scope():
    def tables(question):
        return {o["table"] for o in intent_check.declared_intent(question, IR)["objects"]}

    assert tables("本月销售额和月销售汇总对比") == {"fact_sales_order", "dws_sales_monthly"}
    assert tables("本月销售额和 DWS_SALES_MONTHLY 对比") == {"fact_sales_order", "dws_sales_monthly"}
    # 只靠“销售额”“产量”这类宽泛别名命中的汇总表仍然让位于明细。
    assert tables("本月销售额") == {"fact_sales_order"}
    assert tables("本月销售订单的销售额") == {"fact_sales_order"}
    assert tables("全厂总产量") == {"fact_production_output"}
    assert tables("全厂总产量和生产日报对比") == {"fact_production_output", "dws_production_daily"}
    sql = SALES + " UNION ALL SELECT SUM(sales_amount) FROM dws_sales_monthly"
    assert intent_check.cross_check("本月销售额和月销售汇总对比", sql, IR)["verdict"] == "aligned"
    assert intent_check.cross_check("本月销售额和月销售汇总对比", SALES, IR)["verdict"] == "partial"


def test_row_count_claims_are_checked_against_row_counts_only():
    results = [{"title": "月度产量趋势", "data": {"rows": [{"月份": "2025-01", "产量": 216}, {"月份": "2025-02", "产量": 300}]}}]
    for text in ("共 216 行。", "查询返回 216 条记录。", "结果有 216 条。"):
        wrong = ar.check_narrative(text, results)
        assert wrong["unverified"] == ["216"] and not wrong.get("matched"), text
        assert "月度产量趋势的行数为 2" in wrong["issues"][0]["detail"]
    # 单元格里的 216 仍可作为数值出处；“前 216 行”不是行数说明。
    assert not ar.check_narrative("1 月产量为 216。", results)["issues"]
    assert not ar.check_narrative("以下列出前 216 行。", results)["issues"]
    big = [{"title": "明细", "data": {"rows": [{"编号": i} for i in range(216)]}}, {"title": "汇总", "data": {"rows": [{"合计": 5}]}}]
    right = ar.check_narrative("共 216 行。", big)
    assert right["matched"] == [{"token": "216", "source": "明细的行数"}] and not right["unverified"]
    assert ar.check_narrative("共 217 条记录。", big)["unverified"] == ["217"]
    assert ar.check_narrative("共 216 行。", [])["unverified"] == ["216"]
