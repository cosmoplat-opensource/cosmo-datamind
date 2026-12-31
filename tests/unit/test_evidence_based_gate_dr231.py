# -*- coding: utf-8 -*-
"""DR-231:重复计数按数据核对;两侧唯一的部分重合编码可以关联并注明覆盖率;标准差、方差有明确口径。"""
import json
import sqlite3
import statistics

import pytest

import fanout_proof
import output_columns
import runtime_join
import server
import srv_connections
from tests.patching import patch_everywhere
import sql_stats

VALUES = [1, 2, 4, 8, 16.5]


@pytest.fixture(autouse=True)
def shop(tmp_path, monkeypatch):
    path = tmp_path / "shop.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE term(code TEXT, year TEXT);
        CREATE TABLE course(id INTEGER PRIMARY KEY, starts TEXT, units REAL);
        CREATE TABLE loan(term_code TEXT, qty REAL);
        CREATE TABLE team(team_code TEXT, name TEXT);
        CREATE TABLE office(office_team_code TEXT, phone TEXT);
        CREATE TABLE badge(serial TEXT, colour TEXT);
    """)
    con.executemany("INSERT INTO term VALUES (?, ?)", [(f"T{i:02}", f"Y{i // 3}") for i in range(20)])
    # 有几门课的学期不在学期表里:包含率不到 90%,但每门课最多对上一个学期,不会重复
    con.executemany("INSERT INTO course(starts, units) VALUES (?, ?)", [(f"T{i:02}", i + 1) for i in range(12)] + [(f"X{i:02}", 1) for i in range(3)])
    con.executemany("INSERT INTO loan VALUES (?, ?)", [(f"T{i % 6:02}", 1) for i in range(24)])
    con.executemany("INSERT INTO team VALUES (?, ?)", [(f"D{i:02}", f"team {i}") for i in range(30)])
    con.executemany("INSERT INTO office VALUES (?, ?)", [(f"D{i:02}", "1") for i in range(12, 50)])
    con.executemany("INSERT INTO badge VALUES (?, ?)", [(f"D{i:02}", "red") for i in range(28, 60)])
    con.commit()
    con.close()
    monkeypatch.setattr(server, "_qa_db", lambda: str(path))
    runtime_join._CACHE.clear()
    return str(path)


def _ir(*links):
    return {"objects": [{"id": t, "table": t} for t in ("term", "course", "loan", "team", "office", "badge")],
            "links": [{"source": s, "target": t, "status": "verified", "evidence": {"child_key": c, "parent_key": p}} for s, c, t, p in links]}


TERMS = _ir(("course", "starts", "term", "code"), ("loan", "term_code", "term", "code"))


def _ok(sql, ir=TERMS):
    return server._validate_sql_ontology(sql, ir)


def test_a_total_whose_rows_do_not_repeat_in_the_data_passes():
    """GATE-DATA-01:键没有登记唯一约束,但数据里每行只对上一行。"""
    ok, why = _ok("SELECT AVG(t.year) FROM course c JOIN term t ON c.starts = t.code")
    assert ok, why
    ok, why = _ok("SELECT t.year, SUM(c.units), SUM(l.n) FROM term t JOIN course c ON c.starts = t.code "
                  "JOIN (SELECT term_code, COUNT(*) AS n FROM loan GROUP BY term_code) l ON l.term_code = t.code GROUP BY t.year")
    assert ok, why


@pytest.mark.parametrize("sql", [
    "SELECT SUM(c.units) FROM term t JOIN course c ON c.starts = t.code JOIN loan l ON l.term_code = t.code",
    "SELECT STDDEV(c.units) FROM term t JOIN course c ON c.starts = t.code JOIN loan l ON l.term_code = t.code",
    "SELECT COUNT(*) FROM term t JOIN course c ON c.starts = t.code JOIN loan l ON l.term_code = t.code",
    # 一个查询块没有重复,另一个有:整条仍然拦下
    "SELECT (SELECT AVG(t.year) FROM course c JOIN term t ON c.starts = t.code), (SELECT SUM(c.units) FROM course c JOIN loan l ON l.term_code = c.starts)",
])
def test_a_total_whose_rows_really_repeat_is_still_blocked(sql):
    """GATE-DATA-02"""
    ok, why = _ok(sql)
    assert not ok and "扇出风险" in why


@pytest.mark.parametrize("sql", [
    "SELECT SUM(a.units) FROM course a",                                                        # 没有连接,无从证明
    "SELECT SUM(c.units) FROM course c JOIN term t ON c.starts = t.code WHERE c.units > 999",   # 没有行
    "SELECT SUM(c.units) FROM course c JOIN nowhere t ON c.starts = t.code",
    "WITH x AS (SELECT 1 AS k) SELECT * FROM (WITH x AS (SELECT 1 AS k) SELECT SUM(a.k) FROM x a JOIN x b ON a.k = b.k)",
    "SELECT SUM(",
])
def test_what_cannot_be_counted_is_not_taken_as_proof(shop, sql):
    """GATE-DATA-03"""
    with sqlite3.connect(shop) as con:
        assert fanout_proof.no_repeats(con, sql) is False


def test_the_proof_covers_derived_tables_and_gives_up_in_time(shop):
    with sqlite3.connect(shop) as con:
        once = "WITH n AS (SELECT term_code, SUM(qty) AS q FROM loan GROUP BY term_code) SELECT SUM(n.q) FROM n JOIN term t ON t.code = n.term_code"
        assert fanout_proof.no_repeats(con, once)
        assert not fanout_proof.no_repeats(con, once.replace("JOIN term t ON t.code = n.term_code", "JOIN loan t ON t.term_code = n.term_code"))
        many = "SELECT SUM(a.qty) FROM loan a, loan b, loan c, loan d, loan e, loan f"
        assert not fanout_proof.no_repeats(con, many, limit=0.05)


def test_only_the_input_named_by_the_check_is_counted():
    """GATE-DATA-04:同一条查询里,别的查询块对另一张表取数时的重复不影响这一张。"""
    ok, why = _ok("SELECT (SELECT AVG(t.year) FROM course c JOIN term t ON c.starts = t.code), "
                  "(SELECT MAX(t2.year) || COUNT(l.qty) FROM loan l JOIN term t2 ON l.term_code = t2.code)")
    assert ok, why


def test_codes_unique_on_both_sides_may_join_when_enough_of_them_match():
    """JOIN-PART-01:两侧各自收录一部分编码,一对一;答案写明覆盖率。"""
    runtime_join.reset()
    sql = "SELECT t.name, o.phone FROM team t JOIN office o ON t.team_code = o.office_team_code"
    ok, why = _ok(sql, _ir())
    assert ok, why
    entry, = runtime_join.recorded()
    assert entry["how"] == "one_to_one" and entry["containment"] == 0.6
    assert "60%" in runtime_join.describe([entry])
    assert "60%" in runtime_join.partial_note([entry], [sql]) and "60%" in runtime_join.partial_note([entry], [sql], True)
    assert runtime_join.partial_note([entry], ["SELECT name FROM team"]) == ""


def test_a_small_or_unrelated_overlap_is_not_a_join_key():
    """JOIN-PART-02"""
    ok, why = _ok("SELECT t.name, b.colour FROM team t JOIN badge b ON t.team_code = b.serial", _ir())
    assert not ok and "未经数据验证" in why
    assert not runtime_join._points_to({"ok": True, "how": "one_to_one", "parent": ("Team", "Team_Code")}, ("team", "team_code"))


@pytest.mark.parametrize("dialect,population", [("mysql", True), ("doris", True), ("postgres", False), ("", False), (None, False)])
def test_plain_names_follow_the_source_database(dialect, population):
    """STATS-01"""
    con = sql_stats.install(sqlite3.connect(":memory:"), dialect)
    con.execute("CREATE TABLE v(x)")
    con.executemany("INSERT INTO v VALUES (?)", [(x,) for x in VALUES] + [(None,)])
    row = con.execute("SELECT STDDEV(x), STD(x), VARIANCE(x), STDDEV_POP(x), VAR_POP(x), STDDEV_SAMP(x), VAR_SAMP(x) FROM v").fetchone()
    sd, var = (statistics.pstdev, statistics.pvariance) if population else (statistics.stdev, statistics.variance)
    assert row == pytest.approx((sd(VALUES), sd(VALUES), var(VALUES), statistics.pstdev(VALUES), statistics.pvariance(VALUES),
                                 statistics.stdev(VALUES), statistics.variance(VALUES)))
    assert con.execute("SELECT STDDEV_SAMP(x), STDDEV_POP(x), VAR_POP('a') FROM (SELECT 3 AS x)").fetchone() == (None, 0.0, 0.0)
    assert con.execute("SELECT STDDEV(x) FROM v WHERE x > 99").fetchone() == (None,)


@pytest.mark.skipif(not hasattr(sqlite3.Connection, "create_window_function"), reason="Python 3.11 起才有窗口函数接口")
def test_moving_windows_match_a_direct_calculation():
    con = sql_stats.install(sqlite3.connect(":memory:"), "mysql")
    con.execute("CREATE TABLE v(i, x)")
    con.executemany("INSERT INTO v VALUES (?, ?)", list(enumerate([5, None, 9, 1, 1, 7])))
    got = [r[0] for r in con.execute("SELECT VARIANCE(x) OVER (ORDER BY i ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) FROM v")]
    assert got == pytest.approx([0, 0, 0, 16, 0, 9])


def test_guidance_is_added_only_when_the_question_asks_for_spread():
    """STATS-02:没问到时提示词不变。"""
    assert sql_stats.guidance("各车间上月产量") == "" and sql_stats.guidance("total units by department") == ""
    assert "总体口径" in sql_stats.guidance("各车间产量的标准差", "mysql")
    assert "样本口径" in sql_stats.guidance("the variance of enrolment")


def test_the_answer_says_which_formula_was_used(monkeypatch):
    """STATS-03"""
    patch_everywhere(monkeypatch, "_source_dialect", lambda path: "mysql")
    resp = {"narrative": "结果如下。", "results": [{"sql": "SELECT STDDEV(units) FROM course"}], "steps": []}
    server._qa_mark_method(resp)
    assert resp["narrative"].startswith("结果如下。") and "总体口径" in resp["narrative"]
    plain = {"narrative": "x", "results": [{"sql": "SELECT 'STDDEV(' FROM course"}], "steps": []}
    server._qa_mark_method(plain)
    assert plain["narrative"] == "x"
    assert "sample" in sql_stats.note(["SELECT VAR_SAMP(x) FROM t"], "mysql", True)
    assert "总体口径" in (both := sql_stats.note(["SELECT VAR_SAMP(x), VARIANCE(x) FROM t"], "mysql")) and "样本口径" in both


def test_trimming_columns_does_not_change_the_formula():
    """STATS-04:解析再写出会把 VAR_SAMP 变成 VARIANCE。"""
    sql = "SELECT g AS g, VAR_SAMP(x) AS v, COUNT(*) AS n FROM t GROUP BY g"
    assert "VAR_SAMP" in output_columns.keep(sql, output_columns.outputs(sql), [1, 2])


def test_the_source_database_is_recorded_with_the_connection(shop, tmp_path, monkeypatch):
    """STATS-05"""
    store = tmp_path / "conns.json"
    patch_everywhere(monkeypatch, "_BUILD_CONN_F", str(store))
    patch_everywhere(monkeypatch, "_sqlite_path_allowed", lambda p: True)
    client = server.app.test_client()
    post = lambda **kw: client.post("/api/build/connect", json={"kind": "sqlite", "name": "shop", "path": shop, **kw})     # noqa: E731
    assert post().status_code == 200 and srv_connections._source_dialect(shop) == ""
    assert post(dialect="MySQL").get_json()["deduped"] and srv_connections._source_dialect(shop) == "mysql"
    assert json.loads(store.read_text())[0]["dialect"] == "mysql"
    assert post(dialect="nosuch").status_code == 400
    with server.ro_connect(shop) as con:
        assert con.execute("SELECT VARIANCE(x) FROM (SELECT 1 AS x UNION ALL SELECT 3)").fetchone() == (1.0,)


def test_without_window_support_the_functions_still_work_as_aggregates():
    """Python 3.10 的连接没有 create_window_function。"""
    real = sqlite3.connect(":memory:")

    class Old:
        create_aggregate = real.create_aggregate

    sql_stats.install(Old(), "mysql")
    assert real.execute("SELECT VARIANCE(x) FROM (SELECT 1 AS x UNION ALL SELECT 3)").fetchone() == (1.0,)


def test_std_is_checked_like_the_other_statistics():
    """STD 不在语法库的函数表里,按名称识别;去重的统计不受重复行影响。"""
    joined = "FROM term t JOIN course c ON c.starts = t.code JOIN loan l ON l.term_code = t.code"
    ok, why = _ok(f"SELECT STD(c.units) {joined}")
    assert not ok and "扇出风险" in why
    assert _ok(f"SELECT COUNT(DISTINCT c.id) {joined}") == (True, "")


def test_the_check_reads_nothing_when_the_query_or_source_is_not_usable(monkeypatch):
    assert server._no_repeats("DELETE FROM course") is False
    monkeypatch.setattr(server, "_qa_db", lambda: "/nonexistent/x.db")
    assert server._no_repeats("SELECT AVG(t.year) FROM course c JOIN term t ON c.starts = t.code") is False


def test_a_window_that_empties_starts_over():
    s = sql_stats._function(False, True)()
    s.step(5)
    s.inverse(None)
    s.inverse(5)
    assert s.value() is None
    s.step(7)
    assert s.value() == 0.0


def test_a_row_count_over_joined_tables_passes_when_nothing_repeats(shop):
    """COUNT(*) 没有指明哪张表:每个来源都不重复才放行。"""
    ok, why = _ok("SELECT COUNT(*) FROM term t JOIN course c ON c.starts = t.code "
                  "JOIN (SELECT DISTINCT term_code FROM loan) l ON l.term_code = t.code")
    assert ok, why
    with sqlite3.connect(shop) as con:
        con.execute("DELETE FROM loan WHERE rowid > 6")
    ok, why = _ok("SELECT COUNT(*) FROM term t JOIN course c ON c.starts = t.code JOIN loan l ON l.term_code = t.code")
    assert ok, why
