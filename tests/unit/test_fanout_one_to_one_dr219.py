# -*- coding: utf-8 -*-
"""DR-219:子表键受主键或唯一约束时是一对一关联,父侧合计不放大,不拦;真正的一对多照旧拦下。"""
import sqlite3

import pytest

import server


@pytest.fixture(autouse=True)
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "l.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE amount(id INTEGER PRIMARY KEY, v REAL);
        CREATE TABLE payment(aid INTEGER PRIMARY KEY, fee REAL);
        CREATE TABLE reserve(aid INTEGER UNIQUE, fee REAL);
        CREATE TABLE note(aid INTEGER, txt TEXT, w REAL);
        CREATE TABLE pair(aid INTEGER, k INTEGER, w REAL, PRIMARY KEY (aid, k));
        CREATE TABLE part(aid INTEGER, live INTEGER, w REAL);
        CREATE UNIQUE INDEX part_live ON part(aid) WHERE live = 1;
        INSERT INTO amount VALUES (1, 10), (2, 20), (3, 30);
        INSERT INTO payment VALUES (1, 1), (2, 2);
        INSERT INTO reserve VALUES (3, 3);
        INSERT INTO note VALUES (1, 'a', 1), (1, 'b', 1);
    """)
    con.commit()
    con.close()
    monkeypatch.setattr(server, "_qa_db", lambda: str(path))
    return path


KIDS = ("payment", "reserve", "note", "pair", "part")
IR = {"objects": [{"id": t, "table": t} for t in ("amount", *KIDS)],
      "links": [{"source": t, "target": "amount", "status": "verified",
                 "evidence": {"child_key": "aid", "parent_key": "id"}} for t in KIDS]}


def _v(sql, strict=True):
    return server._validate_sql_ontology(sql, IR, strict=strict)


@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize("kid", ["payment", "reserve"])
def test_a_parent_total_over_a_one_to_one_child_passes(kid, strict):
    assert _v(f"SELECT SUM(a.v) FROM amount a JOIN {kid} c ON c.aid = a.id", strict) == (True, "")


def test_several_one_to_one_children_pass_together():
    ok, why = _v("SELECT SUM(CASE WHEN p.aid IS NOT NULL THEN a.v END), SUM(CASE WHEN r.aid IS NOT NULL THEN a.v END), COUNT(*) "
                 "FROM amount a LEFT JOIN payment p ON p.aid = a.id LEFT JOIN reserve r ON r.aid = a.id")
    assert ok, why


@pytest.mark.parametrize("kid", ["note", "pair", "part"])
def test_children_without_a_single_column_constraint_are_still_blocked(kid):
    ok, why = _v(f"SELECT SUM(a.v) FROM amount a JOIN {kid} c ON c.aid = a.id")
    assert not ok and "扇出风险" in why


def test_a_one_to_one_child_is_still_multiplied_by_a_sibling():
    sql = "SELECT SUM({}) FROM amount a JOIN payment p ON p.aid = a.id JOIN note n ON n.aid = a.id"
    ok, why = _v(sql.format("p.fee"))
    assert not ok and "payment" in why and "note" in why
    assert not _v(sql.format("a.v"))[0]
    assert _v(sql.format("n.w"))[0]                       # 一对一的兄弟表不会放大明细行


def test_an_unreadable_schema_is_treated_as_one_to_many(monkeypatch, tmp_path):
    assert server._unique_columns("a b") == frozenset()
    monkeypatch.setattr(server, "_qa_db", lambda: str(tmp_path / "missing" / "x.db"))
    assert server._unique_columns("payment") == frozenset()


def test_children_joined_directly_are_only_multiplied_by_a_repeating_side():
    # 兄弟表直连没有关系证据时另有规则拦下;这里只看扇出理由是否属实
    sql = "SELECT SUM({}) FROM {} x JOIN {} y ON x.aid = y.aid"
    assert "多对多" not in _v(sql.format("x.fee", "payment", "reserve"))[1]
    assert "多对多" not in _v(sql.format("x.w", "note", "payment"))[1]
    assert "扇出风险" in _v(sql.format("y.fee", "note", "payment"))[1]
    assert "多对多" in _v(sql.format("x.w", "note", "pair"))[1]
