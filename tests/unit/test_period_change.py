"""同比、环比和两期比较(DR-269):差额和百分比与直接写的 SQL 一致;不能比的不给数。"""
import datetime
import sqlite3

import pytest

import period_change
import server

TODAY = datetime.date(2026, 7, 2)


def total(where, column="sum(amount)", table="fact_sales_order JOIN dim_customer USING(cust_id)"):
    with sqlite3.connect("file:examples/demo_metrics.db?mode=ro", uri=True) as con:
        return con.execute(f"SELECT {column} FROM {table} WHERE {where}").fetchone()[0]


def ask(question):
    reply = server.app.test_client().post("/api/chat", json={"q": question, "nocache": True}).json
    return reply["answer_status"]["state"], reply.get("narrative") or "", reply.get("results") or []


@pytest.mark.parametrize("question,now,before", [
    ("2026年6月的销售订单总金额比2026年5月增长了百分之几?", "order_date LIKE '2026-06%'", "order_date LIKE '2026-05%'"),
    ("2026年上半年的销售订单总金额比2025年上半年增长了百分之几?", "order_date >= '2026-01' AND order_date < '2026-07'", "order_date >= '2025-01' AND order_date < '2025-07'"),
    ("2026年6月销售额同比", "order_date LIKE '2026-06%'", "order_date LIKE '2025-06%'"),
    ("2026年6月广东客户的销售额环比增长多少", "province='广东' AND order_date LIKE '2026-06%'", "province='广东' AND order_date LIKE '2026-05%'"),
    ("2026年2月销售额环比", "order_date LIKE '2026-02%'", "order_date LIKE '2026-01%'"),
    ("2026年一季度销售额环比", "order_date >= '2026-01' AND order_date < '2026-04'", "order_date >= '2025-10' AND order_date < '2026-01'"),
])
def test_changes_match_the_detail_rows(question, now, before):
    state, said, results = ask(question)
    a, b = total(now), total(before)
    assert state == "answered" and results[0]["data"]["columns"][0] == "变化率_pct"
    row = results[0]["data"]["rows"][0]                                              # 百分比和两个期间的数都在结果表里,可以导出
    assert [row[c] for c in results[0]["data"]["columns"]] == [pytest.approx(100 * (a - b) / b, abs=0.006), pytest.approx(a), pytest.approx(b)]
    assert " 的销售额" not in said                                                    # 变化率不能被当成分组名读出来
    line = said.splitlines()[-1]
    assert f"{'增长' if a > b else '下降'} {abs(100 * (a - b) / b):.2f}%" in line and f"{abs(a - b):,.2f}".rstrip("0").rstrip(".") in line, line


@pytest.mark.parametrize("question", ["2026年上半年销售额比2025年增长多少", "销售额同比", "2026年6月各客户销售额环比", "2026年6月销售额比火星增长多少"])
def test_unclear_comparisons_are_not_answered(question):
    state, _said, results = ask(question)
    assert state != "answered" and not results


def test_a_change_can_be_asked_in_another_unit():
    _state, said, results = ask("2026年6月销售额比2026年5月增长了多少万元")
    a, b = total("order_date LIKE '2026-06%'"), total("order_date LIKE '2026-05%'")
    assert results[0]["data"]["rows"][0]["销售额_万元"] == pytest.approx(a / 10000, abs=1e-3)
    assert f"{(a - b) / 10000:,.2f}" in said.splitlines()[-1] and "万元" in said.splitlines()[-1]


def test_a_period_without_data_gives_no_percentage():
    _state, said, _results = ask("2025年销售额同比增长多少")
    assert said.splitlines()[-1] == "2024 没有数据，不能计算变化。" and "%" not in said


def _text(now, before, unit="元", english=False):
    change = {"spans": [["2026-06"] * 2, ["2026-05"] * 2], "columns": {"now": "a", "before": "b"}, "name": "X", "unit": unit}
    return period_change.text(change, [{"data": {"rows": [{"a": now, "b": before}]}}], english)


def test_the_combined_query_leaves_meaningless_rates_empty():
    with sqlite3.connect(":memory:") as con:
        def run(now, before, unit="元"):
            return con.execute(period_change.combine([f"SELECT {now} AS \"v\"", f"SELECT {before} AS \"v\""], "v", unit, False)[0]).fetchone()[0]
        assert run(120, 100) == 20 and run(5, 0) is None and run(5, -10) is None and run("NULL", 5) is None and run(20.5, 18, "pct") == 2.5


def test_ratios_and_odd_bases():
    assert _text(20.5, 18.0, "%") == "X：2026-06 比 2026-05 高 2.50 个百分点。" and "不到 0.01" in _text(18.001, 18.0, "%")
    assert _text(5, 0) == "X：2026-06 比 2026-05 增加 5 元。" and "%" not in _text(5, -10)           # 基数为零或负数时不给百分比
    assert _text(5, 5) == "X：2026-06 与 2026-05 相同。" and _text(None, 5) == "2026-06 没有数据，不能计算变化。"
    assert _text(80, 100, english=True) == "X: 2026-06 is down 20.00% (20 元) from 2026-05."


def test_periods_are_shifted_by_their_own_length():
    for asked, span, want in (("yoy", ["2026-04", "2026-06"], ["2025-04", "2025-06"]), ("prior", ["2026-04", "2026-06"], ["2026-01", "2026-03"]), ("prior", ["2026", "2026"], ["2025", "2025"]), ("prior", ["2026-01"] * 2, ["2025-12"] * 2)):
        assert period_change.other_period({"other": None, "kind": asked}, span) == want
    assert period_change.parse("2026年6月销售额占比", TODAY) is None and period_change.parse("销售额", TODAY) is None
