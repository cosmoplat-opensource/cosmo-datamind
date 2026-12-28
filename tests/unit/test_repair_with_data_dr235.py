# -*- coding: utf-8 -*-
"""DR-235:被拦下的查询带着数据核对的结果去修改;漏写的标识符引号自动补上;WITH 名称不算范围外的表。"""
import sqlite3
from contextlib import closing

import pytest

import fanout_proof
import join_facts
import runtime_join
import server
import sql_identifiers


@pytest.fixture(autouse=True)
def shop(tmp_path, monkeypatch):
    path = tmp_path / "shop.db"
    with closing(sqlite3.connect(path)) as con:
        con.executescript("""
            CREATE TABLE maker(id INTEGER PRIMARY KEY, name TEXT, "2018年利润" REAL, "收入(亿)" REAL, rating REAL);
            CREATE TABLE item(id INTEGER PRIMARY KEY, maker_id INTEGER, maker_name TEXT, price REAL);
            CREATE TABLE review(item_id INTEGER, legacy_code TEXT, stars REAL);
            CREATE TABLE secret(id INTEGER);
        """)
        con.executemany("INSERT INTO maker VALUES (?, ?, ?, ?, ?)", [(i, f"m{i}", i * 10.0, i * 2.0, i) for i in range(1, 31)])
        con.executemany("INSERT INTO item VALUES (?, ?, ?, ?)", [(100 + i, i % 30 + 1, f"m{i % 30 + 1}", i) for i in range(90)])
        con.executemany("INSERT INTO review VALUES (?, ?, ?)", [(100 + i * i % 40, f"old{i}", i % 5) for i in range(200)])
        con.commit()
    monkeypatch.setattr(server, "_qa_db", lambda: str(path))
    runtime_join._CACHE.clear()
    server._table_cols.cache_clear() if hasattr(server._table_cols, "cache_clear") else None
    return str(path)


def _columns(path):
    con = sqlite3.connect(path)
    return lambda t: [r[1] for r in con.execute(f'PRAGMA table_info("{t}")')]


# ── 补引号 ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("sql", [
    "SELECT MIN(2018年利润) FROM maker",
    "SELECT name FROM maker WHERE 收入(亿) - 2018年利润 < 0 -- 收入(亿) 较低",
    "SELECT m.收入(亿) FROM maker m",
])
def test_names_that_need_quotes_are_quoted(shop, sql):
    with closing(sqlite3.connect(shop)) as con:
        fixed = sql_identifiers.repair(con, sql)
        con.execute(fixed).fetchall()
    assert fixed != sql
    assert fixed.partition("--")[2] == sql.partition("--")[2]           # 注释不动


@pytest.mark.parametrize("sql", [
    'SELECT "2018年利润", \'2018年利润\' FROM maker',                      # 能运行的不动
    "SELECT nothing FROM maker",                                         # 不是引号的问题
    "SELECT 2018年利润 FROM nowhere",                                    # 补了也不行,保持原样
    "", None,
])
def test_other_statements_stay_as_written(shop, sql):
    with closing(sqlite3.connect(shop)) as con:
        assert sql_identifiers.repair(con, sql) == sql
        assert sql_identifiers.quote_names("SELECT 1", set()) == "SELECT 1"


def test_planned_queries_and_probes_are_repaired(monkeypatch):
    reply = {"sql": "SELECT 2018年利润 FROM maker", "analyses": [{"sql": "SELECT 收入(亿) FROM maker"}, "x"],
             "probes": [{"sql": "DROP TABLE maker"}, {"why": "没有 sql"}]}
    monkeypatch.setattr(server, "_ask_plan", lambda *a: reply)
    plan = server._plan_once("q", [])
    assert plan["sql"] == 'SELECT "2018年利润" FROM maker'
    assert plan["analyses"][0]["sql"] == 'SELECT "收入(亿)" FROM maker'
    assert plan["probes"][0]["sql"] == "DROP TABLE maker"
    monkeypatch.setattr(server, "_ask_plan", lambda *a: None)
    assert server._plan_once("q", []) is None
    monkeypatch.setattr(server, "_qa_db", lambda: "/nonexistent/x.db")
    assert server._quote_plan_names({"sql": "SELECT 2018年利润 FROM maker"})["sql"] == "SELECT 2018年利润 FROM maker"


# ── WITH 名称与查询范围 ──────────────────────────────────────────────────────
IR = {"objects": [{"id": t, "table": t} for t in ("maker", "item", "review")]}


def test_counting_a_with_query_stays_in_scope():
    sql = "WITH pricey AS (SELECT id FROM item WHERE price > 5) SELECT (SELECT COUNT(*) FROM pricey), COUNT(*) FROM maker"
    assert server._qa_scope_check(sql, IR, strict=True) == (True, "")


@pytest.mark.parametrize("sql", [
    "WITH x AS (SELECT COUNT(*) AS n FROM secret) SELECT (SELECT COUNT(*) FROM x) FROM maker",       # 定义里读了范围外的表
    "SELECT (WITH secret AS (SELECT 1) SELECT COUNT(*) FROM secret), (SELECT COUNT(*) FROM main.secret) FROM maker",    # 与真实表同名
    "WITH sqlite_master AS (SELECT 1) SELECT COUNT(*) FROM main.sqlite_master",
])
def test_with_names_do_not_open_other_tables(sql):
    ok, why = server._qa_scope_check(sql, IR, strict=True)
    assert not ok and "范围内" in why


def test_with_names_are_empty_when_the_statement_cannot_be_parsed(shop):
    with closing(sqlite3.connect(shop)) as con:
        assert server._query_names(con, "WITH x AS (") == set()
        assert server._query_names(con, "SELECT 1") == set()


# ── 重复但不影响平均值 ────────────────────────────────────────────────────────
def _proved(path, sql, alias):
    with closing(sqlite3.connect(path)) as con:
        return fanout_proof.no_repeats(con, sql, alias)


@pytest.mark.parametrize("sql", [
    "SELECT m.id, AVG(m.rating) FROM maker m JOIN item i ON i.maker_id = m.id GROUP BY m.id",
    "SELECT i.price, AVG(m.rating) OVER (PARTITION BY m.id) FROM maker m JOIN item i ON i.maker_id = m.id",
    "SELECT AVG(m.rating) FROM maker m JOIN item i ON i.maker_id = m.id",                              # 每个厂商恰好三件
    "SELECT AVG(m.rating), COUNT(i.id) FROM maker m LEFT JOIN item i ON i.maker_id = m.id",             # 计数的是另一侧
    "WITH m AS (SELECT * FROM maker) SELECT AVG(m.rating) FROM m JOIN item i ON i.maker_id = m.id",
])
def test_an_average_over_evenly_repeated_rows_is_unchanged(shop, sql):
    assert _proved(shop, sql, "m")


@pytest.mark.parametrize("sql,alias", [
    ("SELECT SUM(m.rating) FROM maker m JOIN item i ON i.maker_id = m.id", "m"),
    ("SELECT AVG(m.rating), SUM(m.rating) FROM maker m JOIN item i ON i.maker_id = m.id", "m"),
    ("SELECT STDDEV(m.rating) FROM maker m JOIN item i ON i.maker_id = m.id", "m"),
    ("SELECT AVG(m.rating * i.price) FROM maker m JOIN item i ON i.maker_id = m.id", "m"),
    ("SELECT AVG(m.rating) FROM maker m JOIN item i ON i.maker_id = m.id WHERE i.price < 40", "m"),      # 重复次数不同
    ("SELECT AVG(m.rating) OVER (ORDER BY m.id) FROM maker m JOIN item i ON i.maker_id = m.id", "m"),
    ("SELECT m.name AS n, AVG(m.rating) FROM maker m JOIN item i ON i.maker_id = m.id GROUP BY 1", "m"),
    ("SELECT AVG(i.price) FROM item i JOIN review r ON r.item_id = i.id JOIN maker m ON m.id = i.maker_id WHERE r.stars > 1", "i"),
    ("SELECT AVG(m.rating) FROM maker m JOIN item i ON i.maker_id = m.id GROUP BY ROLLUP(m.id)", "m"),
])
def test_other_totals_over_repeated_rows_are_not_proved(shop, sql, alias):
    assert not _proved(shop, sql, alias)


def test_the_average_that_passes_equals_the_one_without_repeats(shop):
    with closing(sqlite3.connect(shop)) as con:
        joined = con.execute("SELECT AVG(m.rating) FROM maker m JOIN item i ON i.maker_id = m.id").fetchone()
        assert joined == con.execute("SELECT AVG(rating) FROM maker").fetchone()


# ── 修改依据 ──────────────────────────────────────────────────────────────
def test_facts_name_the_real_columns_and_the_keys_that_work(shop):
    sql = ("WITH r AS (SELECT legacy_code AS c, stars FROM review), i AS (SELECT * FROM item) "
           "SELECT m.name, AVG(r.stars) FROM i JOIN r ON r.c = i.maker_name JOIN maker m ON m.name = i.maker_name GROUP BY m.name")
    text = "\n".join(join_facts.describe(sql, shop, _columns(shop)))
    assert "review.legacy_code = item.maker_name 不能用" in text or "item.maker_name = review.legacy_code 不能用" in text
    assert "item.id = review.item_id" in text


def test_facts_point_out_columns_one_side_already_has(shop):
    sql = "SELECT m.id, i.price FROM item i JOIN maker m ON m.name = i.price"
    text = "\n".join(join_facts.describe(sql, shop, _columns(shop)))
    assert "maker.id = item.maker_id" in text or "item.maker_id = maker.id" in text
    assert "自己就有这些列" in text


def test_facts_when_no_key_works_or_none_was_written(shop):
    assert "没有找到" in "\n".join(join_facts.describe("SELECT 1 FROM secret s JOIN review r ON r.legacy_code = s.id", shop, _columns(shop)))
    text = "\n".join(join_facts.describe("SELECT 1 FROM maker m CROSS JOIN review r", shop, _columns(shop)))
    assert "没有写出关联条件" in text


def test_facts_skip_verified_keys_and_unreadable_statements(shop):
    sql = "SELECT 1 FROM review r JOIN maker m ON m.name = r.legacy_code"
    assert join_facts.describe(sql, shop, _columns(shop), verified=lambda pair: True) == []
    assert join_facts.describe("SELECT 1 FROM maker m JOIN item i USING (id)", shop, _columns(shop)) == []
    assert join_facts.describe("SELEC 1 FRM", shop, _columns(shop)) == []
    assert join_facts.describe(sql, shop, _columns(shop), limit=-1) == []


def test_facts_stop_at_the_time_limit(shop, monkeypatch):
    ticks = iter([0, 0, 99, 99, 99])
    monkeypatch.setattr(join_facts.time, "monotonic", lambda: next(ticks))
    lines = join_facts.describe("SELECT 1 FROM review r JOIN maker m ON m.name = r.legacy_code", shop, _columns(shop), limit=5)
    assert len(lines) == 1 and "不能用" in lines[0]


def test_repair_gets_the_facts_and_may_look_at_data(monkeypatch):
    asked = {}

    def plan(question, context, steps, probe_runner=None):
        asked.update(question=question, probe=probe_runner)
        return {"analyses": [{"sql": "SELECT 1 FROM maker"}]}
    monkeypatch.setattr(server, "agent_sql_plan", plan)
    ir = {**IR, "links": [{"source": "item", "target": "maker", "status": "verified", "evidence": {"child_key": "maker_id", "parent_key": "id"}}]}
    sql = "SELECT 1 FROM review r JOIN maker m ON m.name = r.legacy_code"
    facts = server._repair_facts(sql, "JOIN 键不在本体已验证关系上", ir)
    assert "legacy_code" in facts
    assert server._repair_sql("q", "ctx", sql, "原因", 5, facts, len) == "SELECT 1 FROM maker"
    assert "数据核对的结果" in asked["question"] and asked["probe"] is len
    assert server._repair_facts(sql, "扇出风险", ir) == ""
    monkeypatch.setenv("DATAMIND_RUNTIME_JOIN", "0")
    assert server._repair_facts(sql, "JOIN 键不在本体已验证关系上", ir) == ""


def test_facts_ignore_conditions_that_do_not_link_two_tables(shop):
    same_side = "SELECT 1 FROM maker m JOIN review r ON m.id = m.rating AND r.stars > 3"
    assert "没有写出关联条件" in "\n".join(join_facts.describe(same_side, shop, _columns(shop)))
    same_column = "SELECT 1 FROM review a JOIN review b ON a.stars = b.stars"
    assert join_facts.describe(same_column, shop, _columns(shop)) == []
    one_table = join_facts.describe("SELECT 1 FROM review a JOIN review b ON a.legacy_code = b.stars", shop, _columns(shop))
    assert len(one_table) == 1 and "不能用" in one_table[0]


def test_an_average_beside_a_distinct_count_is_still_checked(shop):
    sql = "SELECT AVG(m.rating), COUNT(DISTINCT m.id), IIF2(1) FROM maker m JOIN item i ON i.maker_id = m.id"
    assert _proved(shop, sql, "m")
