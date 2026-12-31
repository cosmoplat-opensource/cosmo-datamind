"""子键是子表自己的主键时,不凭取值重合认定外键(DR-215)。

演示库 108 张表实测:两张表各自从 1 编号,fact_incident_inv.inv_id(事故调查编号)被 fact_inventory.inventory_id、
fact_invoice.invoice_id 全部含入,列名缩写又能对上,于是被认定为外键。同类的同名主键对主键早已送审(两侧均为独立同名主键),
不同名时漏过。子键不是本表主键的一对一引用(dim_factory.bu_id → dim_business_unit.bu_id)不受影响。"""
from __future__ import annotations

import json

import dao_core
import quick_build
import server
import build_evidence


def test_only_the_child_tables_own_primary_key_counts():
    assert dao_core.own_key_coincidence("inv_id", "inv_id")
    assert dao_core.own_key_coincidence("INV_ID", "inv_id")
    assert not dao_core.own_key_coincidence("bu_id", "factory_id")       # 一对一引用,子键不是主键
    assert not dao_core.own_key_coincidence("inv_id", None)              # 没有声明单列主键


def _db(make_sqlite):
    return make_sqlite({
        "fact_inventory": ("inventory_id INTEGER PRIMARY KEY, qty INTEGER", [(i, i * 3) for i in range(1, 41)]),
        "fact_incident_inv": ("inv_id INTEGER PRIMARY KEY, incident_id INTEGER", [(i, i + 100) for i in range(1, 22)]),
        "dim_business_unit": ("bu_id INTEGER PRIMARY KEY, name TEXT", [(i, f"bu{i}") for i in range(1, 9)]),
        "dim_factory": ("factory_id INTEGER PRIMARY KEY, bu_id INTEGER", [(i, i) for i in range(1, 7)]),
    })


def _status(relations, child, parent):
    return [r["status"] for r in relations if r["source_concept"] == child and r["target_concept"] == parent]


def test_quick_build_sends_an_own_key_match_to_review(make_sqlite, tmp_path):
    out = tmp_path / "g.json"
    quick_build.build(_db(make_sqlite), str(out), "t")
    rel = json.loads(out.read_text(encoding="utf-8"))["relations"]
    own = [r for r in rel if r["source_concept"] == "fact_incident_inv" and r["target_concept"] == "fact_inventory"]
    assert own and own[0]["status"] == "candidate"
    assert own[0]["evidence"]["identity_conflict"] == "子键是本表自己的主键"
    assert _status(rel, "dim_factory", "dim_business_unit") == ["verified"]


def test_the_evidence_pass_sends_an_own_key_match_to_review(make_sqlite):
    db = _db(make_sqlite)
    extracted = {"objects": [{"name": t, "table": t} for t in
                             ("fact_inventory", "fact_incident_inv", "dim_business_unit", "dim_factory")],
                 "relations": [
                     {"source": "fact_incident_inv", "target": "fact_inventory", "verb": "关联",
                      "child_key": "inv_id", "parent_key": "inventory_id"},
                     {"source": "dim_factory", "target": "dim_business_unit", "verb": "属于",
                      "child_key": "bu_id", "parent_key": "bu_id"}]}
    rel = server._adjudicate_ir(db, "t", extracted, build_evidence._gather_evidence(db))["relations"]
    own = [r for r in rel if r["source_concept"] == "fact_incident_inv"]
    assert own and own[0]["status"] != "verified"
    assert _status(rel, "dim_factory", "dim_business_unit") == ["verified"]
