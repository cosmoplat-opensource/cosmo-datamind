"""问题写明小数位数时由程序取整(DR-237)。不调用模型。"""
import sqlite3

import pytest

import output_columns as O
import server
import step_text


@pytest.mark.parametrize("question, places", [
    ("各地区平均单价，保留两位小数", 2), ("精确到小数点后3位", 3), ("小数点后保留一位", 1), ("结果保留4位小数", 4),
    ("Give the percentage with three decimal places", 3), ("rounded to 2 decimals", 2), ("a two-decimal average", 2),
    ("round to the nearest hundredth", 2), ("保留两位小数，合计也是 2 位小数", 2),
    ("平均单价是多少", None), ("保留两位有效数字", None), ("one to 2 decimals and one to 3 decimals", None),
    ("the top 3 customers", None), ("", None), (None, None),
])
def test_places_are_read_from_the_question(question, places):
    assert O.decimals(question) == places


@pytest.fixture
def con():
    c = sqlite3.connect(":memory:")
    c.executescript("CREATE TABLE t (g TEXT, a REAL, n INT);"
                    "INSERT INTO t VALUES ('x', 1.23456, 1), ('x', 2, 2), ('y', 1.6173, 5), ('z', NULL, 0);")
    yield c
    c.close()


def test_only_computed_numbers_are_rounded(con):
    sql = "SELECT g, AVG(a) AS m, COUNT(*) AS c, SUM(a) / COUNT(a) AS r, MAX(a) AS top FROM t WHERE g <> 'z' GROUP BY g ORDER BY g"
    assert con.execute(O.rounded("保留两位小数", sql)).fetchall() == [("x", 1.62, 2, 1.62, 2.0), ("y", 1.62, 1, 1.62, 1.6173)]
    unnamed = "SELECT SUM(a) / COUNT(*) FROM t"
    assert con.execute(O.rounded("two decimals", unnamed)).description[0][0] == con.execute(unnamed).description[0][0]
    assert O.rounded("平均是多少", sql) == sql
    for same in ("SELECT a FROM t", "SELECT ROUND(AVG(a), 1) FROM t", "SELECT AVG(a), ROUND(AVG(a) / 2, 2) FROM t", "SELECT COUNT(*) FROM t", "SELECT g || '-' FROM t", "SELECT n - 1 FROM t"):
        assert O.rounded("保留两位小数", same) == same


def test_rows_groups_and_order_do_not_change(con):
    """x 的平均值 1.61728 与 y 的 1.6173 取整后相同,名次仍按取整前的值定。"""
    for order in ("m", "2", "AVG(a)"):
        sql = f"SELECT g, AVG(a) AS m FROM t WHERE a > 0 GROUP BY g ORDER BY {order} DESC LIMIT 1"
        assert con.execute(O.rounded("保留两位小数", sql)).fetchall() == [("y", 1.62)]
    having = "SELECT g, AVG(a) AS m FROM t GROUP BY g HAVING m > 1.6172 ORDER BY g"
    assert con.execute(O.rounded("保留一位小数", having)).fetchall() == [("x", 1.6), ("y", 1.6)]


@pytest.mark.parametrize("sql", [
    "SELECT DISTINCT a / 3 FROM t", "SELECT a / 3 AS r FROM t WHERE r > 0.5", "SELECT a / 3 AS r, COUNT(*) FROM t GROUP BY r",
    "SELECT a / 3, COUNT(*) FROM t GROUP BY 1", "SELECT a / 3 FROM t UNION SELECT a FROM t", "SELECT *, a / 3 FROM t",
    "SELECT VAR_SAMP(a) / 2 FROM t", "SELECT (("])
def test_uncertain_queries_are_left_alone(sql):
    assert O.rounded("保留两位小数", sql) == sql


def test_a_share_is_only_rounded_when_it_is_already_a_percentage():
    share = "SELECT SUM(a) / COUNT(*) AS p FROM t"
    assert O.rounded("占百分之几，保留两位小数", share) == share
    assert "ROUND(100.0 * SUM(a) / COUNT(*), 2)" in O.rounded("占百分之几，保留两位小数", share.replace("SUM", "100.0 * SUM"))


def test_plan_is_rounded_without_calling_a_model(monkeypatch):
    plan = {"analyses": [{"sql": "SELECT AVG(a) AS m FROM t"}, {"sql": "SELECT AVG(a) AS m FROM t", "contracts": ["m1"]}, {"title": "x"}]}
    monkeypatch.setattr(server, "_checked_plan", lambda *a, **k: plan)
    monkeypatch.setattr(server, "_plan_once", lambda *a, **k: pytest.fail("不应调用模型"))
    steps = []
    done = server._grounded_plan("平均值保留两位小数", "", steps)["analyses"]
    assert done[0]["sql"] == 'SELECT ROUND(AVG(a), 2) AS "m" FROM t' and done[1]["sql"] == "SELECT AVG(a) AS m FROM t"
    assert [(s["step"], s["info"]) for s in steps] == [("decimals", "按问题要求保留 2 位小数")]
    assert step_text.english(steps[0]["info"]) == "Rounded to the number of decimal places in the question: 2"
