"""DR-224:存成文本的数值、空结果的逐列说明与再次核对、查询准备失败的原因。"""
import sqlite3

import pytest

import qa_submit_checks as C
import server
import text_numbers as T


@pytest.mark.parametrize("values, marks, units, mixed", [
    (["$140", "$1,200", "-$9.5"], ["$", ","], [], False),
    (["₹5", "€7"], ["€", "₹"], [], False),
    (["1000万", "10亿"], [], ["万", "亿"], True),
    (["19M", "2.8M", "300k"], [], ["M", "k"], True),
    (["22.7%", "3%"], [], ["%"], False),
    (["9", "10"], [], [], False),
])
def test_kinds_of_stored_numbers_are_read_from_the_values(values, marks, units, mixed):
    found = T.describe(values)
    assert (found["marks"], found["units"], found["mixed"]) == (marks, units, mixed)
    assert bool(T.column_hint(found)) is bool(marks or "2.8M" in values)     # 整数带不同后缀,可能是编号


@pytest.mark.parametrize("values", [
    ["2021-01-02", "2022-01-02"], ["19:20", "10:00"], ["A12", "A13"], ["1.2.3", "2.0.1"], ["alpha", "beta"], ["$5"], [None, 3, ""],
    [f"{i} unit{chr(97 + i)}" for i in range(9)],
])
def test_dates_codes_and_words_are_not_numbers(values):
    assert T.describe(values) is None and T.column_hint(None) == ""


CODES = [["1", "2", "2a", "3"], ["1995JA", "1995FA", "1996SP"], ["42 Foobar Lane", "7 Snafu Drive"], ["9 June", "10"], ["1st", "2nd"], ["6.01", "6.041", "18.03", "1.27J"]]


@pytest.mark.parametrize("values", CODES)
def test_codes_grades_and_addresses_are_not_announced_as_quantities(values):
    found = T.describe(values)
    assert found["mixed"] and not found["measured"] and T.column_hint(found) == ""
    look = lambda t, c: found                                        # noqa: E731
    assert T.problems("SELECT MAX(code) FROM t ORDER BY code", look) == []
    assert "是等级或编号时不要换算" in T.problems("SELECT SUM(code) FROM t", look)[0]


PROFILE = {("t", "price"): T.describe(["$140", "$20"]), ("t", "size"): T.describe(["1000万", "10亿"]),
           ("t", "votes"): T.describe(["9", "10"]), ("t", "year"): T.describe(["2020", "2021"]), ("t", "rate"): T.describe(["22.7%", "3%"])}


def _problems(sql):
    return T.problems(sql, lambda t, c: PROFILE.get((t.lower(), c.lower())))


@pytest.mark.parametrize("sql, column", [
    ("SELECT SUM(price) FROM t", "t.price"),
    ("SELECT a.price * 2 FROM t a JOIN u ON u.id = a.id", "t.price"),
    ("SELECT id FROM t WHERE CAST(price AS REAL) > (SELECT AVG(x) FROM u)", "t.price"),
    ("SELECT id FROM t WHERE size > 1000000000", "t.size"),
    ("SELECT id FROM t WHERE votes BETWEEN 5 AND 20", "t.votes"),
    ("SELECT id FROM t ORDER BY COALESCE((votes), 0) DESC", "t.votes"),
    ("SELECT MAX(rate) FROM t", "t.rate"),
])
def test_a_query_using_the_raw_text_is_reported(sql, column):
    found = _problems(sql)
    assert len(found) == 1 and column in found[0] and "CAST 成 REAL" in found[0]


@pytest.mark.parametrize("sql", [
    "SELECT SUM(CAST(REPLACE(price, '$', '') AS REAL)) FROM t",
    "SELECT id FROM t WHERE CAST(votes AS INTEGER) > 5 ORDER BY CAST(votes AS INTEGER)",
    "SELECT id FROM t WHERE year >= 2020 ORDER BY year",
    "SELECT AVG(rate) FROM t",
    "SELECT id FROM t WHERE price = '$140' AND votes > other AND lower(size) = 'x'",
    "SELECT COUNT(price), unknown + 1 FROM t",
    "SELECT price + 1 FROM t JOIN u ON u.id = t.id",                 # 没写表名又有关联:分不清是哪张表的列
    "WITH t AS (SELECT 1 AS price) SELECT SUM(price) FROM t",
    "not sql (((",
])
def test_converted_or_unclear_uses_are_left_alone(sql):
    assert _problems(sql) == []


@pytest.fixture
def library(make_sqlite):
    path = make_sqlite({"goods": ("name TEXT, price TEXT", [("a", "$9"), ("b", "$1,200")]),
                        "city": ("code TEXT, city_name TEXT", [("M", "MONTREAL"), ("T", "TORONTO")]),
                        "airport": ("code TEXT, city TEXT, location TEXT", [("YUL", "M", "MONTREAL, QUEBEC"), ("YYZ", "T", "TORONTO, ONTARIO")])},
                       fname="dr224.db")
    token = server._QA_DB.set(path)
    yield path
    server._QA_DB.reset(token)


def test_the_column_description_warns_about_text_amounts(library):
    text = server._obj_cols_text({"table": "goods", "attrs": [{"col": "name"}, {"col": "price"}]})
    assert "数值存成了文本" in text and "REPLACE 去掉 '$'、','" in text
    assert server._text_number("goods", "name") is None
    assert server._text_number("goods; drop", "price") is None and server._text_number("nope", "price") is None


def test_the_profile_cache_is_bounded(library, monkeypatch):
    monkeypatch.setattr(server, "_COLUMN_CACHE_MAX", 0)
    monkeypatch.setattr(server, "_TEXT_NUMBER_CACHE", {"old": None})
    assert server._text_number("goods", "price")["marks"] == ["$", ","]
    server._text_number("goods", "name")
    assert "old" not in server._TEXT_NUMBER_CACHE and len(server._TEXT_NUMBER_CACHE) == 1


IR = {"objects": [{"table": "city", "attrs": [{"col": "city_name", "type": "TEXT"}]},
                  {"table": "airport", "attrs": [{"col": "location", "type": "TEXT"}]}]}


def test_values_of_the_original_column_are_not_mistaken_for_the_suggested_one(library):
    note, = server._filter_probe("SELECT code FROM airport WHERE location = 'MONTREAL'", ir=IR)
    assert "把条件改成 city.city_name = 'MONTREAL'" in note
    assert "airport.location 里与它相近的取值:'MONTREAL, QUEBEC'(只适用于 airport.location" in note
    assert "TORONTO" not in note and "该列" not in note


def test_an_unqualified_column_is_attributed_to_its_own_level():
    def filters(sql):
        return [(t.name, c) for t, c, _p in C._filters(C._parse(sql))]
    assert filters("SELECT 1 FROM a JOIN b ON a.i = b.i WHERE a.n > (SELECT SUM(n) FROM c WHERE d = 'x')") == [("c", "d")]
    assert filters("SELECT 1 FROM a JOIN b ON a.i = b.i WHERE d = 'x'") == []
    assert filters("SELECT 1 FROM (SELECT * FROM a) WHERE d = 'x'") == []


@pytest.mark.parametrize("sql, part", [
    ("SELECT name FROM goods ORDER BY name LIMIT 1 UNION ALL SELECT name FROM goods", "ORDER BY clause should come after UNION ALL"),
    ("SELECT code FROM city JOIN airport ON city.code = airport.city", "ambiguous column name: code"),
    ("SELECT nosuch(name) FROM goods", "no such function: nosuch"),
])
def test_the_reason_a_query_cannot_be_prepared_is_passed_on(library, sql, part):
    ok, reason = server._qa_scope_check(sql, {"objects": []}, focus_tables=["goods", "city", "airport"])
    assert not ok and "原因是" in reason and part in reason


@pytest.mark.parametrize("error", ["", "x" * 200, "malformed view: hidden_view", 'near "secret": syntax error'])
def test_names_outside_the_query_are_not_revealed(error):
    assert server._qa_prepare_reason("SELECT 1", error).startswith("无法在所选表范围内准备查询")


def _ask(monkeypatch, first, rewrites, q="工单有多少"):
    monkeypatch.setattr(server, "agent_sql_plan", lambda *a, **k: {"analyses": [{"title": "答", "sql": first}]})
    seen, left = [], list(rewrites)

    def verify(question, ctx, sql, data):
        seen.append(data.get("hints") or [])
        return left.pop(0) if left else None
    monkeypatch.setattr(server, "_verify_answer", verify)
    reply = server.app.test_client().post("/api/chat", json={"q": q, "nocache": 1, "answer_style": "exact"}).get_json()
    return reply, seen


COUNT = "SELECT COUNT(*) AS n FROM fact_production_order WHERE status = '{}'"


def test_a_rewrite_with_new_findings_is_revised_again(monkeypatch):
    reply, seen = _ask(monkeypatch, COUNT.format("done"), [COUNT.format("finished"), COUNT.format("已完成")])
    assert len(seen) == 2 and "'done'" in seen[0][0] and "'finished'" in seen[1][0]
    assert reply["results"][0]["data"]["rows"][0]["n"] > 0


def test_repeated_findings_or_the_limit_end_the_revisions(monkeypatch):
    _, seen = _ask(monkeypatch, COUNT.format("done"), [COUNT.format("done") + " AND 1 = 1"] * 5)
    assert len(seen) == 1
    _, seen = _ask(monkeypatch, COUNT.format("a1"), [COUNT.format(x) for x in ("b2", "c3", "d4", "e5")])
    assert len(seen) == server._MAX_REPAIRS


@pytest.mark.parametrize("before, after, found", [
    ("n LIKE '%天弘恒祥%'", "n LIKE '%恒祥%'", [("天弘恒祥", "恒祥")]),
    ("n LIKE '%天弘恒祥%'", "n LIKE '%天弘恒祥%' OR m LIKE '%恒祥%'", [("天弘恒祥", "恒祥")]),
    ("n = '浙江'", "n = '浙江省'", []),
    ("n = 'boeing'", "n = 'BOEING'", []),
    ("n = '甲乙'", "((", []),
])
def test_a_shortened_name_is_noticed(before, after, found):
    assert C.shortened_texts("SELECT * FROM t WHERE " + before, "SELECT * FROM t WHERE " + after) == found


def test_the_answer_says_when_a_shorter_name_was_used(monkeypatch):
    reply, _ = _ask(monkeypatch, COUNT.format("已完成工单"), [COUNT.format("已完成")])
    assert "没有查到「已完成工单」,以下结果按「已完成」查询" in reply["narrative"]
    reply, _ = _ask(monkeypatch, COUNT.format("done"), [COUNT.format("已完成")])
    assert "没有查到" not in reply["narrative"]


@pytest.mark.parametrize("question, before, after, found", [
    ("名称为“罗超的简历”的文档", "n = '罗超的简历'", "n = 'Robbin CV'", [("罗超的简历", "Robbin CV")]),
    ("名字含计算机的学院", "n LIKE '%计算机%'", "n LIKE '%computer%'", [("计算机", "computer")]),
    ("已完成的工单", "n = 'done'", "n = 'COMPLETED'", []),                     # 原来的取值是模型选的,不是问题写明的
    ("robbin-cv 这份文档", "n = 'robbin-cv'", "n = 'Robbin CV'", []),          # 只差大小写和标点
    ("北京的客户", "n = '北京'", "n = '北京市'", []),
    ("上海机场的客户", "n = '上海机场'", "n = '上海'", []),                     # 改短的另有说明
    ("2023年5月的订单", "n = '2023年5月'", "n LIKE '2023-05%'", []),           # 日期换写法
    ("罗超的简历", "n = '罗超的简历'", "n = 'Robbin CV' OR n = '罗超的简历'", []),
    ("罗超的简历", "n = '罗超的简历'", "m = '罗超的简历'", []),                 # 换了列,取值没变
])
def test_a_value_given_in_the_question_was_replaced(question, before, after, found):
    a, b = ("SELECT * FROM t WHERE " + x for x in (before, after))
    assert C.replaced_texts(question, a, b) == found


def test_the_answer_says_when_another_value_was_used(monkeypatch):
    """换成完全不同的取值才查到时,答案里写明原文和实际使用的取值(DR-229)。"""
    reply, _ = _ask(monkeypatch, COUNT.format("ASKED"), [COUNT.format("已完成")], q="ASKED 的工单有多少")
    assert "没有查到「ASKED」,以下结果按「已完成」查询" in reply["narrative"]


def test_an_abbreviation_is_not_matched_inside_a_word():
    """VA 是 Virginia 的缩写,与 Pennsylvania 中间的 va 无关;字面相近的取值也不能挡住其他候选(DR-229)。"""
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE t (n TEXT)")
    con.executemany("INSERT INTO t VALUES (?)", [(v,) for v in ("Pennsylvania", "Virginia", "Vermont", "Acme West", "AcmeCorp", "BigAcme", "南方恒祥债券")])

    def note(value):
        return C.probe_empty_filters(f"SELECT * FROM t WHERE n = '{value}'", lambda s: [dict(r) for r in con.execute(s)])[0]
    assert "相近" not in note("VA") and "'Virginia'" in note("VA")
    near, other = note("Acme").split("其他常见的取值")
    assert all(repr(v) in near for v in ("Acme West", "AcmeCorp", "BigAcme")) and "'Virginia'" in other
    assert "与它相近的取值:'南方恒祥债券'" in note("恒祥")                    # 中文没有词边界,照旧按包含判断


def test_a_fragment_of_other_names_is_not_an_answer(monkeypatch):
    """短名只是别的取值里的一段:保留空结果,列出库里的名称(DR-229)。"""
    reply, _ = _ask(monkeypatch, COUNT.format("未完成工单"), ["SELECT COUNT(*) AS n FROM fact_production_order WHERE status LIKE '%完成%' HAVING n > 0"])
    assert "没有查到「未完成工单」" in reply["narrative"] and "已完成" in reply["narrative"]
    assert "以下结果按" not in reply["narrative"]
    assert "未完成工单" in reply["results"][0]["sql"]


@pytest.mark.parametrize("before, after, names", [
    ("n LIKE '%天弘恒祥%'", "n LIKE '%恒祥%'", ["南方恒祥债券", "易方达恒祥"]),
    ("n = '上海机场'", "n LIKE '%上海%'", []),                       # 库里就有「上海」这个取值
    ("n = '上海机场'", "n = '上海'", []),
    ("n LIKE '%张立中%'", "n LIKE '%张立中%' OR n LIKE '%张立%'", ["张立新"]),
    ("n LIKE '%Acme East%'", "n LIKE '%ACME%'", ["Acme West"]),
])
def test_a_shorter_name_must_be_a_stored_value(before, after, names):
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE t (n TEXT)")
    con.executemany("INSERT INTO t VALUES (?)", [(v,) for v in ("南方恒祥债券", "易方达恒祥", "上海", "上海浦东", "张立新", "Acme West")])
    a, b = ("SELECT * FROM t WHERE " + x for x in (before, after))
    found = C.other_names(C.shortened_texts(a, b), b, lambda s: [dict(r) for r in con.execute(s)])
    assert [x[2] for x in found] == ([names] if names else [])
    assert C.other_names(C.shortened_texts(a, b), b, lambda s: None) == []


@pytest.mark.parametrize("before, after, changed", [
    ("p = 80000", "p = 78000", True),
    ("p = '80000'", "p IN (78000, 79000)", True),
    ("p = 80000", "p = '80000'", False),
    ("p = 80000", "p = '8万'", False),
    ("p = 80000", "p LIKE '80,000%'", False),
    ("p = 80000 AND s = 1", "p = 80000 AND s = 3", False),            # 问题里没有 1:编码选错了,可以改
    ("p = 80000", "q = 78000", False),
    ("p = 80000", "((", False),
])
def test_a_number_given_in_the_question_is_not_replaced(before, after, changed):
    a, b = ("SELECT * FROM t WHERE " + x for x in (before, after))
    assert bool(C.changed_numbers("人口 80,000 的国家", a, b)) is changed


@pytest.mark.parametrize("question, before, after, changed", [
    ("年营业额刚好是200万的公司", "p = '200万'", "p = '2000万'", True),
    ("年营业额刚好是200万的公司", "p = '200万'", "p = 2000000", False),                  # 换算单位
    ("年营业额刚好是200万的公司", "p = '200万'", "p = '200.0万'", False),
    ("12年成立的公司", "p = '12年'", "p = '2012年'", False),
    ("重量 5kg 的货物", "p = '5kg'", "p = '15kg' OR p = '5kg'", False),
    ("摄入量为5的国家", "p = 5", "p = '0.05千克'", True),                              # 光秃秃的 5 不是 0.05
    ("摄入量为5？", "p = '5'", "p = '5千克'", False),
    ("份额为20%的品牌", "p = 20", "p = 0.2", False),
    ("revenue of 5 million", "p = 5", "p = 5000000", False),
    ("人口 80000 的国家", "p = 80000", "p = '8万'", False),
    ("人口 80000 的国家", "p = 80000", "p = '80万'", True),
    ("最大的公司", "p = '200万'", "p = '2000万'", False),                                # 问题里没有这个数
])
def test_a_quantity_with_a_unit_is_not_replaced(question, before, after, changed):
    a, b = ("SELECT * FROM t WHERE " + x for x in (before, after))
    assert bool(C.changed_numbers(question, a, b)) is changed


@pytest.mark.parametrize("question, where, partial", [
    ("摄入量为5的国家", "p LIKE '%5千克%'", True),                 # 只命中 0.05千克、15千克
    ("摄入量为8的国家", "p LIKE '%8千克%'", False),                # 命中 8千克
    ("2023年的订单", "p LIKE '2023%'", False),
    ("编号 498 的课程", "p LIKE '%498'", False),
    ("摄入量最大的国家", "p LIKE '%5千克%'", False),
])
def test_a_number_inside_a_longer_number_is_not_a_match(question, where, partial):
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE t (p TEXT)")
    con.executemany("INSERT INTO t VALUES (?)", [(v,) for v in ("0.05千克", "15千克", "8千克", "18千克", "20230501", "EECS498")])
    sql = "SELECT * FROM t WHERE " + where
    assert bool(C.partial_numbers(question, sql, lambda s: [dict(r) for r in con.execute(s)])) is partial
    assert C.partial_numbers(question, sql, lambda s: None) == []


def test_an_empty_result_is_kept_when_the_number_was_replaced(monkeypatch):
    cols = server._table_cols("fact_production_order")
    col = next(c for c in cols if isinstance(server.q(f"SELECT {c} AS v FROM fact_production_order WHERE {c} IS NOT NULL LIMIT 1")["rows"][0]["v"], int))
    sql = f"SELECT COUNT(*) AS n FROM fact_production_order WHERE {col} = {{}} HAVING n > 0"
    qty = server.q(f"SELECT {col} AS v FROM fact_production_order WHERE {col} <> 987654 LIMIT 1")["rows"][0]["v"]
    reply, _ = _ask(monkeypatch, sql.format(987654), [sql.format(qty)], q="数量 987654 的工单有多少")
    assert "987654" in reply["results"][0]["sql"] and not reply["results"][0]["data"]["rows"]


@pytest.mark.parametrize("question, answered", [
    ("Completed orders by month", True), ("How many completed orders per month?", True), ("monthly COMPLETED ORDERS", True),
    ("按月统计Completed orders", True), ("Completed orders by month in Berlin", False), ("Completed orders by customer", False),
])
def test_a_metric_with_spaces_in_its_name_is_answered_without_a_model(make_sqlite, question, answered):
    path = make_sqlite({"orders": ("order_id INTEGER, order_date TEXT, status TEXT",
                                   [(1, "2026-01-03", "completed"), (2, "2026-01-09", "cancelled"), (3, "2026-02-01", "completed")])}, fname="shop.db")
    ir = {"objects": [{"name": "orders", "table": "orders", "attrs": []}], "metric_layers": {"atomic": [
        {"id": "m", "name": "Completed orders", "table": "orders", "measure": {"col": "order_id", "agg": "count"},
         "filters": [{"col": "status", "op": "=", "value": "completed"}], "time": {"col": "order_date", "grain": "month"}}]}}
    token = server._QA_DB.set(path)
    try:
        plan = server.fallback_plan(question, ir)
    finally:
        server._QA_DB.reset(token)
    assert bool(plan["analyses"]) is answered
    if answered:
        title = "月度Completed orders" if question.startswith("按月") else "Completed orders by month"      # 标题跟随提问语言
        assert "completed" in plan["analyses"][0]["sql"] and plan["analyses"][0]["title"] == title


@pytest.mark.parametrize("values, complete, sql, kind", [
    (["95500", "121000"], True, "SELECT MIN(code) FROM t", "INTEGER"),                    # 编码仍按原样显示,不带「.0」
    (["95500", "121000"], True, "SELECT code FROM t ORDER BY code", "INTEGER"),
    (["95500", "121000"], False, "SELECT MIN(code) FROM t", "REAL"),                      # 没看全,可能还有小数
    (["95500.5", "121000"], True, "SELECT MIN(code) FROM t", "REAL"),
    (["95500", "121000"], True, "SELECT MAX(code) / 7 FROM t", "REAL"),                   # 整数相除会舍去小数
    (["95500", "121000"], True, "SELECT code FROM t WHERE code > 99999", "REAL"),
])
def test_whole_numbers_are_ordered_without_gaining_decimals(values, complete, sql, kind):
    found = T.describe(values, complete=complete)
    assert f"CAST 成 {kind}" in "".join(T.problems(sql, lambda _t, _c: found))


@pytest.mark.parametrize("extra, whole", [("", True), ("INSERT INTO t VALUES (7.5)", False),
                                          ("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 5001) INSERT INTO t SELECT '9' FROM n", False)])
def test_a_column_counts_as_fully_read_only_when_every_value_was_seen(tmp_path, monkeypatch, extra, whole):
    db = tmp_path / "w.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (code)")
    con.execute("INSERT INTO t VALUES ('95500'), ('121000'), (NULL)")
    if extra: con.execute(extra)
    con.commit(); con.close()
    monkeypatch.setattr(server, "_qa_db", lambda: str(db))
    server._TEXT_NUMBER_CACHE.clear()
    assert server._text_number("t", "code")["whole"] is whole


@pytest.mark.parametrize("before, after, kept", [
    ("SELECT * FROM t WHERE name LIKE '00%'", "SELECT * FROM t WHERE code LIKE '00%'", True),          # 问「00 开头的」,只是换到正确的列
    ("SELECT * FROM t WHERE name LIKE '%01'", "SELECT * FROM t WHERE code LIKE '%01'", True),
    ("SELECT * FROM t WHERE name = '00'", "SELECT * FROM t WHERE code LIKE '00%'", False),              # 原来不是按开头找
    ("SELECT * FROM t WHERE name LIKE '%00%'", "SELECT * FROM t WHERE code LIKE '%00%'", False),        # 「包含」分不出是不是同一个数
])
def test_a_prefix_asked_for_from_the_start_may_match_longer_numbers(before, after, kept):
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("CREATE TABLE t (name TEXT, code TEXT); INSERT INTO t VALUES ('甲', '000001'), ('乙', '600101')")
    found = C.partial_numbers("00 开头、01 结尾的公司", after, lambda sql: [dict(r) for r in con.execute(sql)], before)
    assert bool(found) is not kept
