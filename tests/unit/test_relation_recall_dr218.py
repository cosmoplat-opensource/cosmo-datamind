# -*- coding: utf-8 -*-
"""DR-218:模型提对、却被裁决规则否掉的关系(同名枢纽键、约束不完整的声明外键),以及自相矛盾证据的隔离。"""
import sqlite3

import build_quality
import dao_core
import declared_fk
import key_links
import key_values
import relation_adjudication
import relation_triage
import server
import build_evidence


def _adjudicate(db, names, child, parent, key):
    extracted = {"objects": [{"name": t, "table": t} for t in names],
                 "relations": [{"source": child, "target": parent, "verb": "属于", "child_key": key, "parent_key": key}]}
    ir = server._adjudicate_ir(db, "t", extracted, build_evidence._gather_evidence(db))
    return next(r for r in ir["relations"] if (r["source_concept"], r["target_concept"]) == (child, parent))


# ── 同名枢纽键 ──────────────────────────────────────────
def _toy(make_sqlite):
    """每张表都带 toy_ 前缀;Store_ID 是从 1 起的稠密编号,只有剥掉公共前缀后才看得出归 stores 所有。"""
    return make_sqlite({
        "toy_stores": ("Store_ID INTEGER, city TEXT", [(i, f"c{i}") for i in range(1, 21)]),
        "toy_sales": ("Sale_ID INTEGER, Store_ID INTEGER", [(i, i % 20 + 1) for i in range(1, 101)]),
        "toy_inventory": ("Store_ID INTEGER, qty INTEGER", [(i % 20 + 1, i) for i in range(1, 61)]),
        "toy_staff": ("Store_ID INTEGER, nm TEXT", [(i % 20 + 1, "n") for i in range(1, 61)])})


TOY = ("toy_stores", "toy_sales", "toy_inventory", "toy_staff")


def test_local_affixes_come_from_the_table_names_of_this_database():
    affixes = key_links.local_affixes(["toy_stores", "toy_sales", "toy_staff", "calendar"])
    assert affixes == ({"toy"}, set())
    assert key_links.local_core("toy_stores", affixes) == "store"
    assert key_links.local_core("toy", affixes) == "toy"                       # 剥完为空时保留原名
    assert key_links.local_affixes(["orders", "order_items"]) == (set(), set())   # 表太少不统计
    tail = key_links.local_affixes(["site_lu", "plot_lu", "crew_lu"])
    assert key_links.local_core("site_lu", tail) == "site"


def test_same_named_key_owned_by_the_parent_after_removing_the_common_prefix(make_sqlite):
    r = _adjudicate(_toy(make_sqlite), TOY, "toy_inventory", "toy_stores", "Store_ID")
    assert r["status"] == "verified", r["note"]
    assert build_quality.audit_verified_evidence({"relations": [r]})["valid"]


def _fund(make_sqlite, rival=()):
    """BULL 形态:inner_code 与父表名毫无关系,也没有声明主键,只能靠数据看出 archives 是它的登记表。"""
    codes = [f"F{i * 37:05d}" for i in range(1, 41)]
    tables = {"archives": ("inner_code TEXT, nm TEXT", [(c, "x") for c in codes])}
    for t in ("dividend", "netvalue", "holding"):
        tables[t] = ("inner_code TEXT, v INTEGER", [(codes[i % 30], i) for i in range(90)])
    if rival:
        tables["rival"] = ("inner_code TEXT, w TEXT", [(c, "y") for c in rival(codes)])
    return make_sqlite(tables)


FUND = ("archives", "dividend", "netvalue", "holding")


def test_hub_key_without_name_evidence_is_owned_by_the_table_that_registers_it(make_sqlite):
    r = _adjudicate(_fund(make_sqlite), FUND, "dividend", "archives", "inner_code")
    assert r["status"] == "verified", r["note"]
    assert r["evidence"]["key_owner"]["rule"] == "widest_unique"


def test_hub_key_with_two_equal_registries_is_left_to_a_person(make_sqlite):
    db = _fund(make_sqlite, rival=lambda codes: codes)
    r = _adjudicate(db, FUND + ("rival",), "dividend", "archives", "inner_code")
    assert r["status"] == "candidate" and r["evidence"]["owner_unclear"] is True
    ir = {"objects": [{"name": t, "table": t} for t in FUND], "relations": [r]}
    assert relation_triage.triage(ir)["review"] == 1 and "登记表" in r["review"]["reason"]


def test_a_narrower_unique_table_is_not_the_registry(make_sqlite):
    db = _fund(make_sqlite, rival=lambda codes: codes[:30])
    names = FUND + ("rival",)
    assert _adjudicate(db, names, "dividend", "rival", "inner_code")["status"] == "candidate"
    assert _adjudicate(db, names, "dividend", "archives", "inner_code")["status"] == "verified"


def test_dense_numbers_do_not_prove_ownership(make_sqlite):
    """seq_no 从 1 编号:值域天然互相包含,取值覆盖最全说明不了归属。"""
    tables = {"alpha": ("seq_no INTEGER, a TEXT", [(i, "a") for i in range(1, 41)])}
    for t in ("beta", "gamma", "delta"):
        tables[t] = ("seq_no INTEGER, b TEXT", [(i % 20 + 1, "b") for i in range(80)])
    r = _adjudicate(make_sqlite(tables), tuple(tables), "beta", "alpha", "seq_no")
    assert r["status"] == "candidate" and "owner_unclear" not in r["evidence"]


# ── 声明外键 ────────────────────────────────────────────
def _collect(script, table="child"):
    with sqlite3.connect(":memory:") as con:
        con.executescript(script)
        import data_catalog
        cols = data_catalog.schema(con)
        return declared_fk.collect(con, table, cols, {})[0]


NO_CONSTRAINT = "CREATE TABLE parent(code TEXT); CREATE TABLE child(ref TEXT REFERENCES parent(code));"


def test_declared_fk_without_a_parent_constraint_is_checked_on_the_data():
    r = _collect(NO_CONSTRAINT + "INSERT INTO parent VALUES('a'),('b'); INSERT INTO child VALUES('a'),('a'),('b');")
    ev = r["evidence"]
    assert r["status"] == "verified" and ev["schema_validated"] is False
    assert ev["data_validated"] is True and ev["orphan_count"] == 0
    assert build_quality.audit_verified_evidence({"relations": [r]})["valid"]


def test_declared_fk_data_check_still_refuses_orphans_and_duplicate_parents():
    orphan = _collect(NO_CONSTRAINT + "INSERT INTO parent VALUES('a'); INSERT INTO child VALUES('a'),('z');")
    dup = _collect(NO_CONSTRAINT + "INSERT INTO parent VALUES('a'),('a'); INSERT INTO child VALUES('a');")
    assert orphan["status"] == dup["status"] == "candidate"
    assert orphan["evidence"]["orphan_count"] == 1 and dup["evidence"]["data_validated"] is False
    forged = {**orphan, "status": "verified"}
    assert not build_quality.audit_verified_evidence({"relations": [forged]})["valid"]


def test_declared_fk_to_a_missing_parent_column_does_not_break_the_build():
    r = _collect("CREATE TABLE parent(code TEXT); CREATE TABLE child(ref TEXT REFERENCES parent(nope));"
                 "INSERT INTO parent VALUES('a'); INSERT INTO child VALUES('a');")
    assert r["status"] == "candidate" and r["evidence"]["data_validated"] is False


def test_unwitnessed_declared_fk_stays_in_the_graph_for_review():
    r = _collect("CREATE TABLE parent(id INTEGER PRIMARY KEY); CREATE TABLE child(ref INTEGER REFERENCES parent(id));")
    assert r["status"] == "candidate" and r["evidence"]["risk"] == "unwitnessed"
    ir = {"objects": [{"name": "child", "table": "child"}, {"name": "parent", "table": "parent"}], "relations": [r]}
    assert relation_triage.triage(ir) == {"rejected": 0, "deferred": 0, "review": 1}
    assert "声明" in ir["relations"][0]["review"]["reason"]


def test_a_failed_declaration_does_not_erase_a_relation_proved_by_data():
    with sqlite3.connect(":memory:") as con:
        con.executescript("CREATE TABLE parent(id INTEGER PRIMARY KEY); CREATE TABLE child(ref INTEGER REFERENCES parent(id), b INTEGER);")
        proven = {"source_concept": "c", "target_concept": "p", "status": "verified",
                  "evidence": {"child_key": "b", "parent_key": "id", "source": "key_overlap"}}
        ir = {"objects": [{"name": "c", "table": "child"}, {"name": "p", "table": "parent"}], "relations": [proven]}
        declared_fk.apply(con, ir)
    assert proven["status"] == "verified" and proven["evidence"]["child_key"] == "b"
    assert proven["declared_checks"][0]["child_key"] == "ref"


# ── 自相矛盾的证据 ──────────────────────────────────────
def test_scoped_key_evidence_does_not_inherit_the_failed_single_key_trial(make_sqlite):
    """编码只在类别内唯一,子表侧恰好唯一:单列尝试判「方向反了」,复合键成立后不能还带着这个结论。"""
    kinds, codes = ("dev", "line", "site"), [f"M{i}" for i in range(1, 13)]
    db = make_sqlite({
        "metric_def": ("obj_code TEXT, metric_code TEXT, nm TEXT", [(k, c, k + c) for k in kinds for c in codes]),
        "metric_use": ("meta_obj_type TEXT, metric_code TEXT", [(kinds[i % 3], c) for i, c in enumerate(codes)])})
    r = _adjudicate(db, ("metric_def", "metric_use"), "metric_use", "metric_def", "metric_code")
    assert r["status"] == "verified" and r["evidence"]["source"] == "scoped_key", r
    assert r["evidence"]["direction"] == "child_to_parent"
    assert build_quality.audit_verified_evidence({"relations": [r]})["valid"]
    ev = key_values._scoped_evidence({"scope": {}, "child_key": "a,b"})
    assert ev == {"scope": {}, "child_key": "a,b", "theta": dao_core.MIN_OVERLAP, "direction": "child_to_parent"}


def test_contradictory_relation_is_isolated_and_the_rest_of_the_graph_stays_usable():
    good = {"source_concept": "a", "target_concept": "b", "status": "verified", "note": "",
            "evidence": {"child_key": "b_id", "parent_key": "b_id", "overlap": 100.0, "parent_unique": True, "name_ok": True}}
    bad = {"source_concept": "c", "target_concept": "b", "status": "verified", "evidence_status": "verified", "note": "旧说明",
           "evidence": {**good["evidence"], "direction": "reverse"}}
    signed = {**bad, "status": "asserted"}
    ir = {"relations": [good, bad, signed]}
    assert build_quality.isolate_contradictions(ir) == 1
    assert [r["status"] for r in ir["relations"]] == ["verified", "candidate", "asserted"]
    assert bad["evidence_status"] == "candidate" and bad["evidence"]["isolated"] == ["verified_reverse_direction"]
    assert "旧说明" in bad["note"] and "降为候选" in bad["note"]
    assert build_quality.audit_verified_evidence(ir)["valid"]
    assert build_quality.isolate_contradictions(ir) == 0


# ── 归属判断的边界 ──────────────────────────────────────
def test_generic_stem_never_proves_ownership(make_sqlite):
    """id = id:取值再全也只是各表自己的编号,泛词不参与归属判断。"""
    codes = [f"K{i * 31}" for i in range(1, 41)]
    tables = {"alpha": ("id TEXT, a TEXT", [(c, "a") for c in codes])}
    for t in ("beta", "gamma", "delta"):
        tables[t] = ("id TEXT, b TEXT", [(codes[i % 20], "b") for i in range(60)])
    r = _adjudicate(make_sqlite(tables), tuple(tables), "beta", "alpha", "id")
    assert r["status"] == "candidate" and "key_owner" not in r["evidence"]


def test_failed_ownership_check_is_reported_and_proves_nothing(make_sqlite, monkeypatch):
    def broken(*_):
        raise sqlite3.OperationalError("interrupted")

    monkeypatch.setattr(server.runtime_join, "_dense_small_ints", broken)
    extracted = {"objects": [{"name": t, "table": t} for t in FUND],
                 "relations": [{"source": "dividend", "target": "archives", "verb": "属于",
                                "child_key": "inner_code", "parent_key": "inner_code"}]}
    db = _fund(make_sqlite)
    ir = server._adjudicate_ir(db, "t", extracted, build_evidence._gather_evidence(db))
    assert all(r["status"] != "verified" for r in ir["relations"])
    assert any(e["operation"] == "key_registry" for e in ir["scenario"]["query_errors"])


def test_interrupted_count_leaves_the_owner_unknown(make_sqlite, monkeypatch):
    """登记表的去重计数本身失败时,同样只记错误、不核实。"""
    monkeypatch.setattr(relation_adjudication, "qi", lambda name: '"missing' + str(name) + '"')
    extracted = {"objects": [{"name": t, "table": t} for t in FUND],
                 "relations": [{"source": "dividend", "target": "archives", "verb": "属于",
                                "child_key": "inner_code", "parent_key": "inner_code"}]}
    db = _fund(make_sqlite)
    ir = server._adjudicate_ir(db, "t", extracted, build_evidence._gather_evidence(db))
    assert all(r["status"] != "verified" for r in ir["relations"])
    assert any(e["operation"] == "key_registry" for e in ir["scenario"]["query_errors"])


def test_generic_word_counts_when_the_table_itself_is_named_after_it(make_sqlite):
    """order 在泛词表里(sort_order),但表剥掉前缀后就叫 orders 时,order_id 明确归它所有;取值不是泛化的理由。"""
    ids = [i * 7919 for i in range(1, 41)]
    tables = {"shop_orders": ("order_id INTEGER, d TEXT", [(i, "d") for i in ids])}
    for t in ("shop_items", "shop_feedback", "shop_delivery"):
        tables[t] = ("order_id INTEGER, x TEXT", [(ids[i % 40], "x") for i in range(80)])
    r = _adjudicate(make_sqlite(tables), tuple(tables), "shop_items", "shop_orders", "order_id")
    assert r["status"] == "verified" and r["evidence"]["key_owner"]["rule"] == "local_name"


# ── 关系变多以后的连接路径 ──────────────────────────────
def _rel(child, ck, parent, pk, status="verified"):
    return {"source_concept": child, "target_concept": parent, "verb": "关联", "status": status,
            "evidence": {"child_key": ck, "parent_key": pk, "overlap": 100.0, "parent_unique": True, "name_ok": True}}


def _claims(*extra):
    names = ("claim", "coverage", "claim_coverage", "asset")
    return {"objects": [{"name": t, "table": t} for t in names],
            "relations": [_rel("claim", "asset_id", "asset", "asset_id"), _rel("coverage", "asset_id", "asset", "asset_id"), *extra]}


def test_hint_names_the_association_table_when_siblings_share_a_parent():
    ir = _claims(_rel("claim_coverage", "claim_id", "claim", "claim_id"),
                 _rel("claim_coverage", "coverage_id,eff_date", "coverage", "coverage_id,eff_date"))
    hints = [h for h in server._join_hints(ir, ["claim", "coverage", "asset"]) if h.startswith("⚠")]
    assert len(hints) == 1 and "对应关系记录在 claim_coverage" in hints[0]
    assert "claim_coverage.coverage_id = coverage.coverage_id AND claim_coverage.eff_date = coverage.eff_date" in hints[0]
    assert "属于同一个 asset" in hints[0]


def test_no_association_hint_without_a_proven_association_table():
    unproven = _claims(_rel("claim_coverage", "claim_id", "claim", "claim_id"),
                       _rel("claim_coverage", "coverage_id", "coverage", "coverage_id", "candidate"))
    assert not server._association_hints(unproven, ["claim", "coverage"])
    assert not server._association_hints(_claims(), ["claim", "coverage"])
    proven = _claims(_rel("claim_coverage", "claim_id", "claim", "claim_id"),
                     _rel("claim_coverage", "coverage_id", "coverage", "coverage_id"))
    assert not server._association_hints(proven, ["asset"])          # 问题没涉及这两张表


def test_declared_fk_to_the_same_column_of_the_same_table_is_not_a_relation():
    r = _collect("CREATE TABLE child(ref TEXT REFERENCES child(ref)); INSERT INTO child VALUES('a'),('b');")
    assert r["status"] == "candidate"
