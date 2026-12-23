# -*- coding: utf-8 -*-
"""DR-219:查询修正时给模型的线索要与事实一致——字段在但位置取不到、条件值写错了列。"""
import sqlite3

import pytest

import qa_submit_checks as C
import server


@pytest.fixture
def library(tmp_path, monkeypatch):
    path = tmp_path / "lib.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE holding(fund_abbr TEXT, bond_abbr TEXT, amount INTEGER);
        INSERT INTO holding VALUES ('稳健一号', '20国开08', 5), ('稳健二号', '21国债01', 7);
        CREATE TABLE city(city_name VARCHAR(20), n INTEGER); INSERT INTO city VALUES ('Toronto', 1);
        CREATE VIEW v AS SELECT * FROM city;
        CREATE TABLE norow(k TEXT PRIMARY KEY) WITHOUT ROWID;
    """)
    con.commit()
    con.close()
    monkeypatch.setattr(server, "_qa_db", lambda: str(path))
    return path


IR = {"objects": [
    {"name": "h", "table": "holding", "attrs": [{"col": "fund_abbr", "type": "TEXT"}, {"col": "bond_abbr", "type": "TEXT"},
                                                {"col": "amount", "type": "INTEGER"}]},
    {"name": "c", "table": "city", "attrs": [{"col": "city_name", "type": "VARCHAR(20)"}, {"col": "n", "type": "INTEGER"}]},
    {"name": "v", "table": "v", "attrs": [{"col": "city_name", "type": "TEXT"}]},
    {"name": "norow", "table": "norow", "attrs": [{"col": "k", "type": "TEXT"}]},
    {"name": "bad", "table": "x;drop", "attrs": []}, {"name": "无表"}]}


def test_a_field_that_exists_but_is_out_of_reach_is_described_as_such(library):
    sql = "SELECT t.amount FROM (SELECT fund_abbr FROM holding) t"
    ok, reason = server._qa_prepare_check(sql)
    assert not ok and "amount" in reason and "取不到" in reason
    assert "不存在" not in reason and "最接近" not in reason


def test_a_truly_missing_field_keeps_the_closest_names(library):
    assert server._qa_prepare_check("SELECT amout FROM holding") == (False, "查询引用的字段“amout”不存在。最接近的有:amount。")


def test_a_wrong_alias_is_reported_with_its_table_and_the_owner(library):
    ok, reason = server._qa_prepare_check("SELECT c.bond_abbr FROM holding h JOIN city c ON c.n = h.amount")
    assert not ok and "“c.bond_abbr”" in reason and "表 city 没有字段“bond_abbr”" in reason
    assert "city_name、n" in reason and "holding 有这个字段" in reason


def test_an_invented_column_is_reported_with_the_columns_of_that_table(library):
    reason = server._qa_prepare_check("SELECT h.bond_abr, c.n FROM holding h JOIN city c ON c.n = h.amount")[1]
    assert "表 holding 没有字段“bond_abr”" in reason and "最接近的字段是:bond_abbr" in reason
    reason = server._qa_prepare_check("SELECT holding.zzz FROM holding")[1]
    assert "fund_abbr、bond_abbr、amount" in reason and "最接近" not in reason


def test_columns_of_tables_outside_the_selection_are_not_listed(library):
    ok, reason = server._qa_scope_check("SELECT h.nope FROM holding h JOIN city c ON c.n = h.amount", {"objects": []}, ["city"], False)
    assert not ok and "fund_abbr" not in reason


def test_an_unparsable_statement_gets_the_general_message():
    assert C.missing_column("select ((", "a.b", {"t": ["b"]}) == ""


def test_an_empty_filter_points_to_the_column_that_holds_the_value(library):
    found = server._filter_probe("SELECT amount FROM holding WHERE fund_abbr = '20国开08'", ir=IR)
    assert len(found) == 1 and "holding.bond_abbr = '20国开08'" in found[0]


def test_the_value_is_also_looked_up_in_other_tables_of_the_ontology(library):
    found = server._filter_probe("SELECT amount FROM holding WHERE fund_abbr LIKE '%toronto%'", ir=IR)
    assert "city.city_name" in found[0] and "已核实的关系" in found[0]


def test_the_lookup_stays_inside_the_selected_tables(library):
    scope = lambda sql: ("city" not in sql, "")            # noqa: E731
    found = server._filter_probe("SELECT amount FROM holding WHERE fund_abbr = 'Toronto'", scope=scope, ir=IR)
    assert "city" not in found[0]


def test_large_tables_views_and_unreadable_databases_are_not_scanned(library, monkeypatch):
    assert server._text_columns(IR) == [("holding", "fund_abbr"), ("holding", "bond_abbr"), ("city", "city_name")]
    monkeypatch.setattr(server, "_VALUE_LOOKUP_ROWS", 1)
    assert server._text_columns(IR) == [("city", "city_name")]
    monkeypatch.setattr(server, "_qa_db", lambda: str(library.parent / "missing" / "x.db"))
    assert server._text_columns(IR) == [] and server._text_columns(None) == []


def test_short_numeric_and_wildcard_values_are_not_looked_up():
    calls = []

    def run(sql):
        calls.append(sql)
        return [{"n": 0}] if "COUNT" in sql else []
    for cond in ("a = '王'", "a = 5", "a LIKE '%x%y%'", "a IN ('aa', 'bb')"):
        C.probe_empty_filters(f"SELECT * FROM t WHERE {cond}", run, columns=[("t", "b")])
    assert not [c for c in calls if "EXISTS" in c]


def test_the_lookup_is_bounded():
    calls = []

    def run(sql):
        calls.append(sql)
        return [{"i": i} for i in range(9) if f"SELECT {i} AS i" in sql]
    columns = [("t", f"c{i}") for i in range(9)]
    assert C.locate_value("甲乙", columns, run) == ["t.c0", "t.c1", "t.c2"]
    assert len(calls) == 1                                    # 各列一次查完
    assert C.locate_value("甲乙", columns, run, budget=2) == ["t.c0", "t.c1"]
    assert C.locate_value("甲乙", [], run) == []


def test_tables_that_may_not_be_read_are_skipped_in_the_lookup():
    def run(sql):
        return None if "secret" in sql else [{"i": i} for i in range(3) if f"SELECT {i} AS i" in sql]
    assert C.locate_value("甲乙", [("secret", "a"), ("t", "b"), ("t", "c")], run) == ["t.b", "t.c"]


def test_unselected_tables_are_listed_with_their_real_columns(library, monkeypatch):
    others = {o["table"].lower(): o for o in ({"name": "c", "table": "city", "attrs": [{"col": "n"}]},
                                               {"name": "h", "cn": "持仓", "table": "holding", "attrs": []},
                                               {"name": "g", "table": "gone", "attrs": []})}
    ir = {"relations": [{"source_concept": "h", "target_concept": "main"}, {"source_concept": "x", "target_concept": "y"}]}
    named, rest = server._column_name_lines(others, ir, {"main"})
    # 与已选表有关系的排在前面;列以库中实际为准(属性里只登记了 n);读不到列的只列表名
    assert named == ["holding(持仓): fund_abbr, bond_abbr, amount", "city: city_name, n"] and rest == ["gone"]
    monkeypatch.setattr(server, "_REST_COLUMNS_CHARS", 45)
    named, rest = server._column_name_lines(others, ir, {"main"})
    assert len(named) == 1 and named[0].startswith("holding") and rest == ["city", "gone"]
