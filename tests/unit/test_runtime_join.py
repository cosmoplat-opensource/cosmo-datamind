# -*- coding: utf-8 -*-
"""DR-217 连接键运行时核验:本体里没有的连接键对,在数据上核验通过才放行,编号碰撞与多对多照旧拦下。"""
import pytest

import runtime_join
import server
from tests.patching import patch_everywhere


def _db(make_sqlite, extra=None):
    heroes = [(i, f"hero{i}") for i in range(1, 41)]
    tables = {
        "superhero": ("id INTEGER PRIMARY KEY, name TEXT", heroes),
        "hero_power": ("hero_id INTEGER, power TEXT", [(i % 40 + 1, f"p{i % 7}") for i in range(120)]),
        "colour": ("id INTEGER PRIMARY KEY, colour TEXT", [(i, f"c{i}") for i in range(1, 41)]),
        "sets": ("code TEXT PRIMARY KEY, name TEXT", [(f"S{i:02d}", f"set{i}") for i in range(30)]),
        "set_translations": ("setCode TEXT, language TEXT", [(f"S{i % 30:02d}", "fr") for i in range(60)]),
        "orphans": ("setCode TEXT, language TEXT", [(f"X{i % 15:02d}", "de") for i in range(30)] + [("S01", "de"), ("S02", "de")] * 2),
        "a": ("grp INTEGER, v REAL", [(i % 5, 1.0) for i in range(50)]),
        "b": ("grp INTEGER, w REAL", [(i % 5, 2.0) for i in range(50)]),
        "mixed": ("code INTEGER, x TEXT", [(i, "x") for i in range(30)]),
        "decl_child": ("anything INTEGER REFERENCES colour(id), x TEXT", [(i % 40 + 1, "x") for i in range(80)]),
    }
    tables.update(extra or {})
    return make_sqlite(tables)


def test_name_related_follows_key_tokens():
    assert runtime_join.name_related("hero_id", "superhero", "id")
    assert runtime_join.name_related("setCode", "sets", "code")
    assert runtime_join.name_related("PostId", "posts", "Id")
    assert not runtime_join.name_related("id", "superhero", "id")
    assert not runtime_join.name_related("qty", "superhero", "id")


def test_foreign_key_like_join_passes_with_containment_and_unique_parent(make_sqlite):
    db = _db(make_sqlite)
    res = runtime_join.check_pair(db, "hero_power", "hero_id", "superhero", "id")
    assert res["ok"] and res["child"] == ("hero_power", "hero_id") and res["parent"] == ("superhero", "id")
    text = runtime_join.check_pair(db, "set_translations", "setcode", "sets", "code")
    assert text["ok"] and text["containment"] == 1.0


def test_autoincrement_id_collision_and_unrelated_key_names_are_refused(make_sqlite):
    db = _db(make_sqlite)
    same = runtime_join.check_pair(db, "superhero", "id", "colour", "id")
    assert not same["ok"]
    unrelated = runtime_join.check_pair(db, "hero_power", "hero_id", "colour", "id")
    assert not unrelated["ok"] and "编号碰撞" in unrelated["reason"]


def test_orphans_many_to_many_and_type_mismatch_are_refused(make_sqlite):
    db = _db(make_sqlite)
    orphan = runtime_join.check_pair(db, "orphans", "setcode", "sets", "code")
    assert not orphan["ok"] and "%" in orphan["reason"]
    m2m = runtime_join.check_pair(db, "a", "grp", "b", "grp")
    assert not m2m["ok"] and "多对多" in m2m["reason"]
    kinds = runtime_join.check_pair(db, "mixed", "code", "sets", "code")
    assert not kinds["ok"] and "类型" in kinds["reason"]


def test_declared_foreign_key_passes_even_when_the_name_says_nothing(make_sqlite):
    db = _db(make_sqlite)
    res = runtime_join.check_pair(db, "decl_child", "anything", "colour", "id")
    assert res["ok"] and res["how"] == "declared_fk"


def test_unreadable_database_and_disabled_switch_do_not_let_joins_through(make_sqlite, monkeypatch):
    assert not runtime_join.check_pair("/nonexistent/x.db", "a", "grp", "b", "grp")["ok"]
    db = _db(make_sqlite)
    monkeypatch.setenv("DATAMIND_RUNTIME_JOIN", "0")
    keys: set = set()
    assert runtime_join.augment([("hero_power", "hero_id", "superhero", "id")], keys, {}, db, {"hero_power", "superhero"}) == []
    assert keys == set()


def _ir(*tables):
    return {"objects": [{"id": t, "cn": t, "table": t} for t in tables], "relations": []}


@pytest.mark.parametrize("strict", [False, True])
def test_gate_lets_a_runtime_verified_join_through_and_records_it(make_sqlite, monkeypatch, strict):
    db = _db(make_sqlite)
    patch_everywhere(monkeypatch, "DB", db)
    sql = "SELECT s.name, COUNT(*) FROM hero_power hp JOIN superhero s ON hp.hero_id = s.id GROUP BY s.name"
    runtime_join.reset()
    ok, why = server._validate_sql_ontology(sql, _ir("hero_power", "superhero"), strict=strict)
    assert ok, why
    assert runtime_join.recorded() == [{"child": "hero_power.hero_id", "parent": "superhero.id",
                                         "how": "data", "containment": 1.0}]
    assert "运行时核验的连接" in runtime_join.describe(runtime_join.recorded())


def test_gate_still_refuses_collisions_and_respects_the_switch(make_sqlite, monkeypatch):
    db = _db(make_sqlite)
    patch_everywhere(monkeypatch, "DB", db)
    bad = "SELECT c.colour, COUNT(*) FROM hero_power hp JOIN colour c ON hp.hero_id = c.id GROUP BY c.colour"
    ok, why = server._validate_sql_ontology(bad, _ir("hero_power", "colour"), strict=True)
    assert not ok and "JOIN" in why
    monkeypatch.setenv("DATAMIND_RUNTIME_JOIN", "0")
    good = "SELECT s.name, COUNT(*) FROM hero_power hp JOIN superhero s ON hp.hero_id = s.id GROUP BY s.name"
    assert not server._validate_sql_ontology(good, _ir("hero_power", "superhero"), strict=True)[0]


def test_candidates_are_logged_for_review_and_write_errors_are_ignored(tmp_path):
    entries = [{"child": "a.x", "parent": "b.y", "how": "data", "containment": 0.95}]
    runtime_join.log_candidates(entries, ["g1"], str(tmp_path))
    line = (tmp_path / "runtime_join_candidates.jsonl").read_text(encoding="utf-8")
    assert '"graphs": ["g1"]' in line and '"child": "a.x"' in line
    runtime_join.log_candidates(entries, ["g1"], str(tmp_path / "missing" / "dir"))
    runtime_join.log_candidates([], ["g1"], str(tmp_path))


def test_join_through_a_single_source_cte_is_verified_on_the_physical_columns(make_sqlite, monkeypatch):
    db = _db(make_sqlite)
    patch_everywhere(monkeypatch, "DB", db)
    sql = ("WITH hp AS (SELECT hero_id, power FROM hero_power) "
           "SELECT s.name, COUNT(*) FROM hp JOIN superhero s ON hp.hero_id = s.id GROUP BY s.name")
    runtime_join.reset()
    ok, why = server._validate_sql_ontology(sql, _ir("hero_power", "superhero"), strict=True)
    assert ok, why
    assert [e["child"] for e in runtime_join.recorded()] == ["hero_power.hero_id"]


def _balls():
    rows = [(m, o, b) for m in range(1, 6) for o in range(1, 4) for b in range(1, 4)]
    return {"ball": ("match_id INTEGER, over_id INTEGER, ball_id INTEGER, bowler INTEGER", [r + (7,) for r in rows]),
            "scored": ("match_id INTEGER, over_id INTEGER, ball_id INTEGER, runs INTEGER", [r + (1,) for r in rows[:30]])}


def test_composite_key_is_verified_as_a_tuple_and_must_be_written_in_full(make_sqlite, monkeypatch):
    db = _db(make_sqlite, _balls())
    res = runtime_join.check_composite(db, "scored", ["match_id", "over_id", "ball_id"], "ball", ["match_id", "over_id", "ball_id"])
    assert res["ok"] and res["parent"][0] == "ball"
    assert not runtime_join.check_composite(db, "scored", ["match_id", "over_id"], "ball", ["match_id", "over_id"])["ok"]
    patch_everywhere(monkeypatch, "DB", db)
    full = ("SELECT b.bowler, SUM(s.runs) FROM scored s JOIN ball b ON s.match_id = b.match_id AND s.over_id = b.over_id "
            "AND s.ball_id = b.ball_id GROUP BY b.bowler")
    runtime_join.reset()
    ok, why = server._validate_sql_ontology(full, _ir("scored", "ball"), strict=True)
    assert ok, why
    assert runtime_join.recorded()[0]["child"] == "scored.(match_id, over_id, ball_id)"
    partial = "SELECT b.bowler, SUM(s.runs) FROM scored s JOIN ball b ON s.match_id = b.match_id AND s.over_id = b.over_id GROUP BY 1"
    assert not server._validate_sql_ontology(partial, _ir("scored", "ball"), strict=True)[0]


def test_edge_cases_refuse_instead_of_guessing(make_sqlite, monkeypatch, tmp_path):
    db = _db(make_sqlite, {
        "kinds": ("v, w TEXT", [(i, "x") for i in range(10)] + [(f"t{i}", "x") for i in range(10)]),
        "empty_child": ("code TEXT", [(None,), ("",), ("",)]),
        "one_miss": ("code TEXT", [("Z99",)]),
        "sku_a": ("sku TEXT PRIMARY KEY", [(f"K{i}",) for i in range(10)]),
        "sku_b": ("sku TEXT", [(f"K{i % 10}",) for i in range(30)]),
        **_balls(),
        "strays": ("match_id INTEGER, over_id INTEGER", [(m + 50, o) for m in range(5) for o in range(3)]),
        "pairs": ("m INTEGER, o INTEGER", [(m, o) for m in range(1, 6) for o in range(1, 4)]),
        "pair_ref": ("x INTEGER, y INTEGER", [(m, o) for m in range(1, 6) for o in range(1, 4)] * 2),
        "txt": ("match_id TEXT, over_id INTEGER", [("a", 1), ("b", 2)]),
    })
    assert runtime_join.name_related("sku", "items", "sku")
    assert runtime_join.check_pair(db, "sets", "code", "sets", "code")["reason"] == "两侧是同一列"
    assert "类型" in runtime_join.check_pair(db, "kinds", "v", "sets", "code")["reason"]
    assert "没有可比对的取值" in runtime_join.check_pair(db, "empty_child", "code", "sets", "code")["reason"]
    assert "只有 0 个取值" in runtime_join.check_pair(db, "one_miss", "code", "sets", "code")["reason"]
    con = __import__("sqlite3").connect(db)
    assert runtime_join._dense_small_ints(con, "sets", "code") is False
    con.close()
    monkeypatch.setattr(runtime_join, "_CACHE", {i: None for i in range(4097)})
    assert runtime_join.check_pair(db, "sku_b", "sku", "sku_a", "sku")["ok"]
    assert len(runtime_join._CACHE) == 1
    # 组合键:类型不一致 / 包含率不足 / 编号碰撞 / 数据源不可读 / 不是 SQLite 文件
    balls = db
    assert "类型" in runtime_join.check_composite(balls, "txt", ["match_id", "over_id"], "ball", ["match_id", "over_id"])["reason"]
    assert "%" in runtime_join.check_composite(balls, "strays", ["match_id", "over_id"], "pairs", ["m", "o"])["reason"]
    assert "编号碰撞" in runtime_join.check_composite(balls, "pair_ref", ["x", "y"], "pairs", ["m", "o"])["reason"]
    assert "不可读" in runtime_join.check_composite("/nonexistent/x.db", "a", ["x"], "b", ["y"])["reason"]
    bogus = tmp_path / "not_sqlite.db"
    bogus.write_text("not a database")
    assert "超时或出错" in runtime_join.check_composite(str(bogus), "a", ["x", "y"], "b", ["x", "y"])["reason"]


def test_augment_without_recording_or_companions_still_extends_the_keys(make_sqlite):
    db = _db(make_sqlite, _balls())
    runtime_join.RECORDED.set(None)
    keys: set = set()
    parents: dict = {}
    added = runtime_join.augment([("decl_child", "anything", "colour", "id"),
                                  ("scored", "match_id", "ball", "match_id"), ("scored", "over_id", "ball", "over_id"),
                                  ("scored", "ball_id", "ball", "ball_id")],
                                 keys, parents, db, {"decl_child", "colour", "scored", "ball"})
    assert added[0] == {"child": "decl_child.anything", "parent": "colour.id", "how": "declared_fk"}
    assert ("scored", "over_id", "ball", "over_id") in keys and parents[("scored", "ball_id", "ball", "ball_id")] == "ball"
    assert runtime_join.recorded() == []


def test_small_helpers_cover_plural_names_using_columns_and_skipped_pairs(make_sqlite, tmp_path):
    assert runtime_join.name_related("category_id", "categories", "id")
    db = _db(make_sqlite, {"kinds": ("v", [(1,), ("a",)] * 5), "nulls": ("v", [(None,)])})
    con = __import__("sqlite3").connect(db)
    assert runtime_join._kind(con, "kinds", "v") is None and runtime_join._kind(con, "nulls", "v") is None
    assert runtime_join._declared(con, "decl_child", "anything", "superhero", "id") is None
    con.close()
    bogus = tmp_path / "not_sqlite.db"
    bogus.write_text("not a database")
    assert "超时或出错" in runtime_join.check_pair(str(bogus), "a", "x", "b", "y")["reason"]
    parsed = {"pairs": [{"ta": "a", "ca": "k", "tb": "a", "cb": "k"}, {"ta": "a", "ca": "k", "tb": "b", "cb": "k"}],
              "usings": [{"table": "c", "cols": ["k"], "earlier": [("a", "a")]}]}
    assert runtime_join.sql_pairs(parsed) == [("a", "k", "b", "k"), ("c", "k", "a", "k")]
    keys = {("hero_power", "hero_id", "superhero", "id")}
    assert runtime_join.augment([("hero_power", "hero_id", "superhero", "id"), ("x", "k", "superhero", "id")],
                                keys, {}, db, {"hero_power", "superhero"}) == []
