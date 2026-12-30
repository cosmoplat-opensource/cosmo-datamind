"""DR-252:用条件求和、两个合计相减写的「比上期」查询,与分期筛选再求和是同一口径。"""
import pytest
import qa_measure

SRC = qa_measure.Source(table="orders", date="day", value="amount", label="成交额", words=("成交额",))
ASK = "二季度哪个销售的成交额比一季度下降最多？"
Q1 = "SUM(CASE WHEN day < '2026-04-01' THEN amount ELSE 0 END)"
Q2 = "SUM(CASE WHEN day >= '2026-04-01' THEN amount END)"


def check(sql, question=ASK):
    return qa_measure.problem(question, sql, SRC, None)


@pytest.mark.parametrize("columns", [
    f"{Q1} AS a, {Q2} AS b", f"ROUND({Q1}, 2) AS a", f"{Q2} - {Q1} AS d", f"ROUND(({Q2}) - ({Q1}), 2) AS d",
    "SUM(CASE WHEN day < '2026-04-01' THEN amount ELSE NULL END) AS a",
])
def test_conditional_sums_of_the_registered_column_are_accepted(columns):
    assert check(f"SELECT seller, {columns} FROM orders GROUP BY seller") == ""


def test_conditional_sums_are_followed_through_a_cte():
    assert check(f"WITH t AS (SELECT seller, {Q1} AS a, {Q2} AS b FROM orders GROUP BY seller) "
                 "SELECT t.seller, t.a, t.b, t.b - t.a AS d FROM t ORDER BY d LIMIT 1") == ""


@pytest.mark.parametrize("columns", [
    "AVG(CASE WHEN day < '2026-04-01' THEN amount END) AS a",
    "SUM(CASE WHEN day < '2026-04-01' THEN qty ELSE 0 END) AS a",
    "SUM(CASE WHEN day < '2026-04-01' THEN amount ELSE qty END) AS a",
    "SUM(CASE WHEN day < '2026-04-01' THEN amount ELSE 1 END) AS a",
    "SUM(CASE WHEN day < '2026-04-01' THEN amount ELSE amount / 10000 END) AS a",
    "SUM(CASE WHEN day < '2026-04-01' THEN 1 ELSE 0 END) AS a",
    "SUM(amount) - SUM(qty) AS a",
])
def test_other_measures_inside_the_condition_are_still_rejected(columns):
    assert "求和" in check(f"SELECT seller, {columns} FROM orders GROUP BY seller")


def test_a_difference_answers_only_a_question_about_change():
    sql = f"SELECT seller, {Q2} - {Q1} AS d FROM orders GROUP BY seller"
    assert check(sql) == "" and "求和" in check(sql, "各销售的成交额是多少？")


def test_a_difference_cannot_carry_the_metric_name():
    sql = f'SELECT seller, {Q2} - {Q1} AS "成交额" FROM orders GROUP BY seller'
    assert "成交额" in check(sql)
