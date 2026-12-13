# -*- coding: utf-8 -*-
"""多通道交叉复核与数据清洗技能:取值重叠之外的独立证据,以及把编码冲突、标错、悬空引用
变成带证据的清洗规则(源库只读)。

规则来自能碳实库抽样的复核:240 条已验证关系中 62 条是租户键、8 条是自增 id 碰撞;
计量关系指向设备的一侧大量悬空(重叠率只有约 11%),但设备类别仍决定能源类型,
其中电能表有若干行被标成了别的能源。
"""
import importlib.util
import json
import os
import sqlite3
import subprocess

import pytest

import skill_registry

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SKILL = os.path.join(ROOT, "skills_seed", "ontology-cross-check")


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(SKILL, "scripts", name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cc = _load("cross_check")


def test_actual_declared_fk_is_not_refuted_by_name_guessing(make_sqlite):
    import declared_fk
    db = make_sqlite({'lookup': ('id INTEGER PRIMARY KEY, name TEXT', [(1, 'A'), (2, 'B')]),
                      'record': ('id INTEGER, first_ref INTEGER REFERENCES lookup(id)', [(10, 1), (11, 2)])})
    ir = {'objects': [{'name': 'record', 'table': 'record'}, {'name': 'lookup', 'table': 'lookup'}], 'relations': []}
    with sqlite3.connect(db) as con:
        declared_fk.apply(con, ir)
    handle = cc.Db(db)
    try:
        rows, _ = cc.check(ir, handle)
        cc.apply(ir, rows)
        assert ir['relations'][0]['status'] == 'verified'
        assert rows[0]['channels']['declared_fk']['state'] == 'support'
    finally:
        handle.con.close()


def _fixture(make_sqlite):
    ent = [(i, f"E{i}", f"企业{i}", "2024-01-01 00:00:00") for i in range(1, 31)]
    devices = [(f"D{i}", "EMTR") for i in range(40)] + [(f"F{i}", "FMT") for i in range(12)]
    measure = ([(i, 0, f"D{i}", 3 if i < 3 else 2) for i in range(40)]
               + [(100 + i, 0, f"F{i}", 1) for i in range(12)]
               + [(200 + i, 0, f"GONE{i}", 2) for i in range(160)]
               + [(500 + i, 1, f"S{i}", 2) for i in range(10)])  # 指向系统的一侧:多态引用
    tables = {
        "ent": ("id INTEGER PRIMARY KEY, ent_no TEXT, ent_name TEXT, create_at TEXT", ent),
        "order_a": ("id INTEGER PRIMARY KEY, ent_no TEXT, ent_name TEXT, create_at TEXT",
                    [(i, f"E{i}", f"企业{i}", "2024-02-01 00:00:00") for i in range(1, 31)]),
        "bad_name": ("id INTEGER PRIMARY KEY, ent_id INTEGER, ent_name TEXT",
                     [(i, i, f"别家{i}") for i in range(1, 31)]),
        "stale_name": ("id INTEGER PRIMARY KEY, ent_no TEXT, ent_name TEXT",
                       [(i, f"E{i}", f"旧名{i}") for i in range(1, 31)]),
        "cfg": ("id INTEGER PRIMARY KEY, title TEXT", [(i, "c") for i in range(1, 31)]),
        "log_x": ("id INTEGER PRIMARY KEY, msg TEXT", [(i, "m") for i in range(1, 31)]),
        "sys_dict_item": ("dict_code TEXT, value TEXT, label TEXT",
                          [("energy_type", "1", "水"), ("energy_type", "2", "电"), ("energy_type", "3", "风"),
                           ("energy_type", "4", "蒸汽")]),
        "device": ("dev_no TEXT PRIMARY KEY, dev_type_code TEXT", devices),
        "measure": ("id INTEGER PRIMARY KEY, rel_obj_type INTEGER, rel_obj_no TEXT, energy_type TEXT", measure),
        "price": ("id INTEGER PRIMARY KEY, energy_type TEXT", [(i, str(1 + i % 4)) for i in range(40)]),
        "a__shell": ("id INTEGER", []),
        "b__shell": ("id INTEGER", [(1,)]),
        "_dm_columns": ("table_name TEXT, column_name TEXT, type TEXT, comment TEXT",
                        [("price", "energy_type", "text", "能源类型:1 电、2 水")]),
    }
    for k in range(8):  # 企业编号成为枢纽键
        tables[f"t{k}"] = ("id INTEGER PRIMARY KEY, ent_no TEXT", [(1, "E1")])
    return make_sqlite(tables)


def _rel(src, dst, ck, pk, status="verified", overlap=100.0, matched=30):
    return {"source_concept": src, "target_concept": dst, "verb": "归属", "status": status,
            "evidence": {"child_key": ck, "parent_key": pk, "overlap": overlap, "matched_distinct": matched}}


def _ir():
    names = ["ent", "order_a", "bad_name", "stale_name", "cfg", "log_x", "device", "measure", "a__shell"]
    return {"objects": [{"name": n, "table": n} for n in names], "relations": [
        _rel("order_a", "ent", "ent_no", "ent_no"),
        _rel("bad_name", "ent", "ent_id", "id"),
        _rel("stale_name", "ent", "ent_no", "ent_no"),
        _rel("log_x", "cfg", "id", "id"),
        _rel("cfg", "log_x", "id", "id"),
        _rel("measure", "device", "rel_obj_no", "dev_no", status="candidate", overlap=23.4, matched=52),
    ]}


def _by(rows):
    return {(r["source"], r["target"]): r for r in rows}


class TestSkillPackage:
    def test_discoverable_runnable_and_bounded(self):
        items = {i["name"]: i for i in skill_registry.discover([os.path.join(ROOT, "skills_seed")])}
        it = items["ontology-cross-check"]
        assert it["runnable"] and it["meta"]["license"] == "Apache-2.0"
        body = skill_registry.skill_body(open(it["skill_md"], encoding="utf-8").read())
        assert len(body) <= 3500
        for rule in ("不提 id 对 id 的关系", "租户键不逐表提议", "同一对表只提一个方向", "码表判定",
                     "离群编码", "悬空但语义成立", "源库一律不改"):
            assert rule in body, rule

    def test_method_skill_maps_the_pipeline_onto_skills(self):
        """构建流程写在通用方法技能里,领域技能只引用它。"""
        items = {i["name"]: i for i in skill_registry.discover([os.path.join(ROOT, "skills_seed")])}
        body = skill_registry.skill_body(open(items["ontology-build-method"]["skill_md"], encoding="utf-8").read())
        for step in ("检查", "画像与参照", "概念层", "分轮映射", "裁决", "交叉复核与清洗", "验收"):
            assert step in body, step
        energy = skill_registry.skill_body(open(items["energy-carbon-ontology"]["skill_md"], encoding="utf-8").read())
        assert "ontology-build-method" in energy and "ontology-cross-check" in energy


class TestChannels:
    def test_name_support_and_hub_key(self, make_sqlite):
        rows, hubs = cc.check(_ir(), cc.Db(_fixture(make_sqlite)))
        r = _by(rows)[("order_a", "ent")]
        assert "ent_no" in hubs and "tenant_or_hub_key" in r["tags"]
        assert r["channels"]["name"]["state"] == "support" and r["verdict"] == "corroborated"

    def test_name_mismatch_on_surrogate_id_refutes(self, make_sqlite):
        """父键是自增 id、名称又对不上:两边编号体系不同,关系不成立。"""
        r = _by(cc.check(_ir(), cc.Db(_fixture(make_sqlite)))[0])[("bad_name", "ent")]
        assert r["verdict"] == "refuted" and r["conflicts"] == ["name"]

    def test_name_mismatch_on_business_key_is_only_stale(self, make_sqlite):
        """父键是业务编码:更可能是子表冗余存的名称过期,关系保留、送复核。"""
        r = _by(cc.check(_ir(), cc.Db(_fixture(make_sqlite)))[0])[("stale_name", "ent")]
        assert r["verdict"] == "review" and r["weak_conflicts"] == ["name"]
        assert r["channels"]["name"]["stale"] is True

    def test_id_collision_is_strong_and_bidirectional_is_weak(self, make_sqlite):
        r = _by(cc.check(_ir(), cc.Db(_fixture(make_sqlite)))[0])[("log_x", "cfg")]
        assert "id_collision" in r["conflicts"] and "bidirectional" in r["weak_conflicts"]
        assert r["verdict"] == "refuted"

    def test_apply_downgrades_only_strong_conflicts_and_keeps_history(self, make_sqlite):
        ir = _ir()
        rows, _ = cc.check(ir, cc.Db(_fixture(make_sqlite)))
        out = cc.apply(json.loads(json.dumps(ir)), rows)
        bad = out["relations"][1]
        assert bad["status"] == "candidate" and bad["evidence"]["cross_check"]["prev_status"] == "verified"
        assert out["relations"][0]["status"] == "verified"


class TestCleaning:
    def _clean(self, make_sqlite):
        db = cc.Db(_fixture(make_sqlite))
        ir = _ir()
        rows, _ = cc.check(ir, db)
        import data_clean  # cross_check 已把脚本目录加入 sys.path
        return data_clean.clean(db, db.con, cc.usable_relations(ir, rows, db), {"a__shell"})

    def test_dangling_but_coherent_relation_is_kept_with_orphans_reported(self, make_sqlite):
        rules = self._clean(make_sqlite)["rules"]
        coh = [r for r in rules if r["kind"] == "coherent_dangling_relation"]
        assert coh and coh[0]["table"] == "measure" and "rel_obj_type" in coh[0]["condition"]
        # 条件是 rel_obj_type=0:指向系统的 10 行不算悬空
        orph = next(r for r in rules if r["kind"] == "orphan_reference" and r["table"] == "measure")
        assert orph["orphan_rows"] == 160 and orph["severity"] == "high"

    def test_mislabelled_codes_are_found_through_the_parent_category(self, make_sqlite):
        rules = self._clean(make_sqlite)["rules"]
        out = next(r for r in rules if r["kind"] == "outlier_code" and r["column"] == "energy_type")
        mete = next(g for g in out["groups"] if g["category"] == "EMTR")
        assert mete["expected"] == "2" and mete["outliers"] == {"3": 3}
        assert "CASE" in out["sql"] and "device" in out["determined_by"]

    def test_codebook_from_data_beats_a_wrong_comment(self, make_sqlite):
        res = self._clean(make_sqlite)
        assert res["assigned"]["price.energy_type"]["book"] == "sys_dict_item:energy_type"
        mis = next(r for r in res["rules"] if r["kind"] == "comment_code_mismatch" and r["table"] == "price")
        assert mis["explained_by"] == "sys_dict_item:energy_type"

    def test_empty_shell_bound_object_is_flagged(self, make_sqlite):
        shell = next(r for r in self._clean(make_sqlite)["rules"] if r["kind"] == "empty_shell")
        assert shell["populated"] == ["b__shell"] and shell["bound_to_empty"] == ["a__shell"]


def test_run_sh_end_to_end_is_read_only(make_sqlite, tmp_path):
    db = _fixture(make_sqlite)
    before = os.path.getmtime(db)
    irf, rep, out = tmp_path / "ir.json", tmp_path / "rep.json", tmp_path / "out.json"
    irf.write_text(json.dumps(_ir(), ensure_ascii=False), encoding="utf-8")
    p = subprocess.run(["bash", os.path.join(SKILL, "run.sh"), "--ir", str(irf), "--db", str(db),
                        "--report", str(rep), "--clean", "--apply", str(out)], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    summary = json.loads(rep.read_text(encoding="utf-8"))["summary"]
    assert summary["verdicts"]["refuted"] == 3 and summary["cleaning"]["outlier_code"] >= 1
    applied = json.loads(out.read_text(encoding="utf-8"))
    assert any(o.get("evidence", {}).get("cleaning") for o in applied["objects"] if o["name"] == "measure")
    assert os.path.getmtime(db) == before
    with sqlite3.connect(db) as con:
        assert con.execute("SELECT COUNT(*) FROM measure WHERE energy_type='3'").fetchone()[0] == 3


def test_db_opens_readonly_even_with_uri_characters_in_filename(make_sqlite):
    db = make_sqlite({"t": ("id INTEGER", [(1,)])}, fname="x#y?z.db")
    h = cc.Db(db)
    try:
        assert h.tables == ["t"]
        with pytest.raises(sqlite3.OperationalError):
            h.con.execute("INSERT INTO t VALUES (2)")
    finally:
        h.con.close()


def _comment_fixture(make_sqlite):
    # 两张父表的主键同名(order_id),整数区间重合;付款表自己的主键 payment_id 与回款表主键同名
    sales = [(i, f"SO{i}") for i in range(1, 61)]
    prod = [(i, f"WO{i}") for i in range(1, 61)]
    cons = [(i, (i % 50) + 1, 1.0) for i in range(1, 121)]
    pay = [(i, i * 10.0) for i in range(1, 61)]
    pay_out = [(i, i * 5.0) for i in range(1, 41)]
    meta = [("fact_consumption", "order_id", "工单ID", "外键,关联fact_production_order"),
            ("fact_payment_out", "payment_id", "付款ID", "主键,自增")]
    return make_sqlite({
        "fact_sales_order": ("order_id INTEGER PRIMARY KEY, order_no TEXT", sales),
        "fact_production_order": ("order_id INTEGER PRIMARY KEY, order_no TEXT", prod),
        "fact_consumption": ("consumption_id INTEGER PRIMARY KEY, order_id INTEGER, qty REAL", cons),
        "fact_payment": ("payment_id INTEGER PRIMARY KEY, amount REAL", pay),
        "fact_payment_out": ("payment_id INTEGER PRIMARY KEY, amount REAL", pay_out),
        "dim_column_metadata": ("table_name TEXT, column_name TEXT, column_name_cn TEXT, column_desc TEXT", meta),
    })


def _verified(src, dst, ck, pk):
    return {"source_concept": src, "target_concept": dst, "status": "verified",
            "evidence": {"child_key": ck, "parent_key": pk, "overlap": 100.0}}


def test_comment_naming_another_parent_or_own_primary_key_refutes_link(make_sqlite):
    db = _comment_fixture(make_sqlite)
    names = ("fact_sales_order", "fact_production_order", "fact_consumption", "fact_payment", "fact_payment_out")
    ir = {"objects": [{"name": t, "table": t} for t in names],
          "relations": [_verified("fact_consumption", "fact_sales_order", "order_id", "order_id"),        # 注释点名的是生产工单
                        _verified("fact_consumption", "fact_production_order", "order_id", "order_id"),
                        _verified("fact_payment_out", "fact_payment", "payment_id", "payment_id")]}     # 注释说是本表主键
    handle = cc.Db(db)
    rows, _hubs = cc.check(ir, handle)
    verdict = {(r["source"], r["target"]): r for r in rows}
    wrong = verdict[("fact_consumption", "fact_sales_order")]
    assert wrong["verdict"] == "refuted" and "comment" in wrong["conflicts"]
    right = verdict[("fact_consumption", "fact_production_order")]
    assert right["verdict"] != "refuted" and "comment" in right["supports"]
    own_pk = verdict[("fact_payment_out", "fact_payment")]
    assert own_pk["verdict"] == "refuted" and "comment" in own_pk["conflicts"]
    cc.apply(ir, rows)
    assert [r["status"] for r in ir["relations"]] == ["candidate", "verified", "candidate"]


def test_comment_reference_forms_recognised(make_sqlite):
    db = make_sqlite({"dim_production_line": ("line_id INTEGER PRIMARY KEY", [(1,)]),
                      "dim_column_metadata": ("table_name TEXT, column_name TEXT, column_name_cn TEXT, column_desc TEXT",
                                              [("t", "a", "产线ID", "引用产线(dim_production_line.line_id)"),
                                               ("t", "b", "原因ID", "外键,关联dim_production_line.line_id(说明)")])})
    handle = cc.Db(db)
    for col in ("a", "b"):
        assert cc.comment_channel(handle, "t", col, "dim_production_line")["state"] == "support"


def test_id_collision_accepts_camel_case_and_plural_parent_tables():
    """UserId → users.Id、OwnerUserId → users.Id 的键名指向父表,不是自增 id 碰撞;
    UserId → posts.Id 才是(DR-079,BIRD codebase_community 中 9 条真外键曾被误降为候选)。"""
    for ck, pt in (("UserId", "users"), ("OwnerUserId", "users"), ("PostId", "posts"), ("category_id", "categories")):
        assert cc.id_collision(None, "t", ck, pt, "Id", "none")["state"] == "na", (ck, pt)
    for ck, pt in (("UserId", "posts"), ("ViewCount", "users")):
        assert cc.id_collision(None, "t", ck, pt, "Id", "none")["state"] == "conflict", (ck, pt)


def test_cli_outputs_only_requested_reports(tmp_path, make_sqlite, capsys, monkeypatch):
    import sys

    db = _fixture(make_sqlite)
    ir = _ir()
    ir["scenario"] = "归属分析"
    src = tmp_path / "source.json"
    src.write_text(json.dumps(ir))
    dest, report = tmp_path / "out.json", tmp_path / "report.json"
    args = ["--ir", str(src), "--db", db]
    monkeypatch.setitem(sys.modules, "data_clean", _load("data_clean"))
    assert cc.main(args) == 0
    basic = json.loads(capsys.readouterr().out)
    assert "cleaning" not in basic
    assert cc.main(args + ["--apply", str(dest)]) == 0
    assert "cross_check" in json.loads(dest.read_text())["relations"][0]["evidence"]
    assert cc.main(args + ["--clean", "--comments", db, "--report", str(report), "--apply", str(dest)]) == 0
    assert json.loads(report.read_text())["cleaning"]["rules"]
    assert json.loads(src.read_text()) == ir


def test_temporal_and_soft_delete_evidence_require_enough_matched_pairs(make_sqlite):
    rows = [(n, "2026-01-%02d" % n) for n in range(1, 26)]
    db = cc.Db(
        make_sqlite(
            {
                "purchase": (
                    "id int, created_at text, deleted integer",
                    [(n, "2026-02-%02d" % n, int(n > 5)) for n, _ in rows],
                ),
                "line": ("purchase_id int, created_at text, purchase_name text", [(n, t, "P") for n, t in rows]),
                "short": ("purchase_id int, created_at text, purchase_name text", [(n, t, "P") for n, t in rows[:5]]),
                "empty": ("purchase_id int", []),
                "account": ("id int,name text", [(1, "P")]),
            }
        )
    )
    try:
        pair = ("line", "purchase_id", "purchase", "id")
        assert cc.temporal_channel(db, *pair)["state"] == "conflict"
        assert cc.temporal_channel(db, "short", *pair[1:])["state"] == "na"
        assert cc.soft_delete_channel(db, *pair, 100)["state"] == "conflict"
        assert cc.soft_delete_channel(db, "empty", *pair[1:], 100)["state"] == "na"
        assert cc.name_channel(db, *pair)["state"] == "na"
        assert cc.name_channel(db, *pair[:2], "account", "id")["state"] == "na"
        assert cc._singular("addresses") == "address"
    finally:
        db.con.close()


def test_scoped_dictionary_combines_tenant_and_code(make_sqlite):
    db = cc.Db(
        make_sqlite(
            {
                "sales": ("tenant_id int, code text", [(1, "a"), (2, "a")]),
                "dictionary": (
                    "tenant_id int, id text, kind text",
                    [(1, "a", "x"), (2, "a", "x"), (1, "a", "y"), (1, "a", "y")],
                ),
                "none_set": ("id text", []),
            }
        )
    )
    try:
        scope = {"table": "sales", "dictionary": "dictionary", "column": "code", "group": "x", "group_column": "kind"}
        ev = {"parent_unique": False, "overlap": 100}
        pair = ("sales", "code", "dictionary", "id")
        rule = cc.valid_rows_channel(
            db, *pair, ev, [{}, dict(scope, group_column="missing"), dict(scope, group="y"), scope]
        )
        assert rule["rule"] == "scoped_tenant" and rule["overlap"] == 100
        assert cc.valid_rows_channel(db, "sales", "code", "none_set", "id", ev)["state"] == "na"
        assert cc._tenant_scoped(db, *pair) is None
    finally:
        db.con.close()


@pytest.mark.parametrize("metadata", ["_dm_columns", "dim_column_metadata"])
def test_missing_metadata_fields_and_closed_connection(make_sqlite, metadata):
    db = cc.Db(make_sqlite({metadata: ("id int", [(1,)])}))
    assert not db.comment("t", "id")
    db.con.close()
    assert db.cols("missing") == []
    assert db.one("SELECT 1") is None
    assert cc._markers(db, "t", "flag") == ([], [])
    assert cc.declared_channel(db, "t", "ref", "d", "id")["state"] == "none"
    assert _load("data_clean")._rows(db, "SELECT 1") == []


def test_foreign_key_without_explicit_target_and_incomplete_proposals(make_sqlite):
    db = cc.Db(
        make_sqlite(
            {
                "dept": ("id integer primary key", [(1,)]),
                "emp": ("dept_id integer references dept,dept_type text", [(1, "A"), (None, "B")]),
                "vacant": ("dept_id integer references dept", [(None,)]),
                "_dm_columns": ("table_name text,column_name text,comment text", [("emp", "dept_id", "所在部门")]),
            }
        )
    )
    try:
        pair = ("emp", "dept_id", "dept", "id")
        assert cc.declared_channel(db, *pair)["state"] == "support"
        assert cc.declared_channel(db, "vacant", *pair[1:])["state"] == "none"
        assert cc.declared_channel(db, *pair[:3], "missing")["state"] == "none"
        assert cc.conditional_channel(db, *pair)["state"] == "na"
        assert cc.comment_channel(db, *pair[:3])["state"] == "none"
        relation = _rel("emp", "dept", "dept_id", "id")
        relation["evidence"]["contract"] = {"code": "join", "file": "orders.sql"}
        ir = {
            "relations": [
                relation,
                {
                    "source_concept": "emp",
                    "target_concept": "dept",
                    "proposal": {"child_key_hint": "unknown", "parent_key_hint": "id"},
                },
            ]
        }
        rows, _ = cc.check(ir, db)
        assert rows[0]["channels"]["contract"]["state"] == "support"
        assert rows[1]["verdict"] == "not_checkable"
        assert not cc.usable_relations(ir, [dict(rows[1], verdict="review")], db)
    finally:
        db.con.close()


def test_conflicting_codebooks_offer_only_matching_meanings():
    clean = _load("data_clean")
    usage = {(t, c): {"book": b} for c in ("energy_type", "status") for t, b in (("a", "old"), ("b", "new"))}
    books = {"old": {"1": "热水", "2": "电力", "3": "天然气"}, "new": {"1": "电力", "2": "热水", "3": "天然气"}}
    (conflict,) = clean.encoding_conflicts(usage, books, {})
    (clash,) = conflict["clashes"]
    assert clash["same_code_different_meaning"] == ["1", "2"]
    assert clash["crosswalk"] == {"1": "2", "2": "1", "3": "3"}
    assert not clean.encoding_conflicts(usage, {"old": books["old"], "new": books["old"]}, {})


def test_incomplete_dictionary_and_unknown_codes(make_sqlite):
    clean = _load("data_clean")
    db = cc.Db(
        make_sqlite(
            {
                "dictionary": (
                    "dict_type text,value text,label text",
                    [("g", "1", "one"), ("g", "2", "two"), (None, "3", "three")],
                ),
                "empty_dict": ("id int", []),
                "other": ("model_type text", []),
                "fact": ("gas_type text", [("1",), ("2",)]),
                "_dm_columns": ("table_name text,column_name text,comment text", [("t", "c", "无编码")]),
            }
        )
    )
    try:
        assert not clean.comment_books(db.con)
        assert not clean.unknown_codes(db, {("other", "bad"): {}, ("fact", "gas_type"): {"1": "a", "2": "b"}}, {})
        assert not clean.assign_books(db, {}, {"dictionary:foo": {"1": "a", "2": "b"}})
        assert clean.dict_books(db) == {"dictionary:g": {"1": "one", "2": "two"}}
    finally:
        db.con.close()


@pytest.mark.parametrize("distribution", ["weak", "consistent", "outlier"])
def test_category_determines_code_only_with_sufficient_support(make_sqlite, distribution):
    clean = _load("data_clean")
    records = [(i % 3, str((i % 2) if distribution == "weak" else i % 3)) for i in range(60)]
    if distribution == "outlier":
        records[-1] = (2, "1")
    db = cc.Db(
        make_sqlite(
            {
                "supplies": ("category int,energy_type text", records),
                "groups_by_id": ("id int, category int", [(0, 0), (1, 1), (2, 2)]),
            }
        )
    )
    try:
        entry = {"book": "types", "values": ["0", "1", "2"]}
        coherent = []
        rel = {
            "child": "supplies",
            "parent": "groups_by_id",
            "child_key": "category",
            "parent_key": "id",
            "probe": True,
        }
        rules = clean.outlier_codes(
            db, {("supplies", "status"): entry, ("supplies", "energy_type"): entry}, [rel], coherent
        )
        assert bool(coherent) == (distribution == "consistent")
        assert bool(rules) == (distribution == "outlier")
        if rules:
            assert rules[0]["outlier_rows"] == 1
            sql = clean.recode_expression(rules[0])
            assert db.one(f"SELECT {sql} FROM supplies WHERE rowid=60")[0] == "2"
        assert clean._fd([(None, None, 5)]) == (0.0, [])
    finally:
        db.con.close()


def test_instance_discriminator_counts_distinct_pairs_without_concatenation(make_sqlite):
    rows = [("A\x1fB", "C"), ("A", "B\x1fC"), ("L\x1fM", "N"), ("L", "M\x1fN")]
    rows += [("X", str(i)) for i in range(16)]
    db = cc.Db(make_sqlite({"devices": ("code TEXT,serial_no TEXT", rows)}))
    try:
        assert cc._instance_split(db, "devices", "code")
    finally:
        db.con.close()


def test_tenant_scoping_uses_each_column_and_requires_overlap(make_sqlite):
    rows = [("A\x1fB", "C"), ("A", "B\x1fC"), ("D", "E")]
    tables = {
        t: ("tenant TEXT, code TEXT", pairs)
        for t, pairs in (("parent", rows), ("child", rows), ("other", [("unknown", "C")]), ("nullable", [(None, "X")]))
    }
    db = cc.Db(make_sqlite(tables))
    try:
        assert cc._tenant_scoped(db, "child", "code", "parent", "code") == {"column": "tenant", "overlap": 100}
        for child, parent in [("other", "parent"), ("child", "nullable")]:
            assert not cc._tenant_scoped(db, child, "code", parent, "code")
    finally:
        db.con.close()


def test_independent_skill_uses_same_identifier_inflection_as_the_service():
    import dao_core

    for plural, singular in [
        ("addresses", "address"),
        ("Departments", "department"),
        ("policies", "policy"),
        ("status", "status"),
        ("axis", "axis"),
        ("class", "class"),
        ("box", "box"),
    ]:
        assert cc._singular(plural) == dao_core.singular(plural) == singular
