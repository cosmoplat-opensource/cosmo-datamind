"""Schema constraints, names and statistics must support the same relationship."""

import sqlite3
from contextlib import closing

import arithmetic_witness
import dao_core as dao
import declared_fk
import intent_check
import relation_triage as triage


def test_name_matching_and_approximate_key_rules():
    assert dao.unique_ratio([]) == 0
    assert dao.is_pk_like(["a", "b", "c"]) and not dao.is_pk_like(["a", "a"])
    assert dao.key_columns(None) == ()
    assert dao.name_score("", "sales", "id") == 0
    similar = {"buyer": {"party"}, "recipient": {"party"}}
    assert dao.name_score("buyer", "sales", "recipient", similar) == 1
    assert dao.name_score("other", "sales", "recipient", similar) == 0
    assert dao.singular("addresses") == "address"
    assert dao.name_ok("anal_obj_id", "analysis_object", "id")
    assert dao.classify(overlap=100, parent_unique=True, name_ok=True, child_distinct=True)["status"] == "drop"


def test_relations_without_a_matching_parent_are_not_confirmed():
    assert not triage._names_parent("", "key", "id")
    assert not triage._names_parent("customer", "id", "id")
    assert triage._names_parent("customer", "customer_id", "customer_id")

    def assess(note="", **changes):
        data = {"child_key": "sku", "parent_key": "code", "overlap": 100, **changes}
        return triage.classify({"note": note, "evidence": data}, {}, {})

    assert assess("同一子键已有明确归属")[0] == "reject"
    assert assess(parent_unique=False)[0] == "reject"
    assert assess(overlap=(triage.THETA + triage.WEAK) / 2)[0] == "reject"
    status, reason, priority = assess(direction="reverse", sample_limited={"child": True}, name_ok=True)
    assert status == "review" and "方向" in reason and "子表" in reason and priority == 0.5


def test_foreign_key_roles_keep_separate_verification_results():
    with closing(sqlite3.connect(":memory:")) as con:
        con.executescript("""CREATE TABLE party(id INTEGER PRIMARY KEY);
            CREATE TABLE orders(id INTEGER PRIMARY KEY,buyer INT REFERENCES party(id),
                         seller INT REFERENCES party(id),parent INT REFERENCES orders(id));
            INSERT INTO party VALUES (1);
            INSERT INTO orders VALUES (1,1,9,NULL),(2,1,9,1);""")
        orders = {"name": "订单", "table": "orders"}
        ir = {"objects": [orders]}
        declared_fk.apply(con, ir)
        assert len(ir["relations"]) == 1 and ir["relations"][0]["self_ref"]
        ir["objects"].append({"name": "客户", "table": "party"})
        declared_fk.apply(con, ir)
        edge = next(r for r in ir["relations"] if r["target_concept"] == "客户")
        assert edge["status"] == "verified"
        assert edge["evidence"]["child_key"] == "buyer"
        assert edge["evidence"]["role_candidates"][0]["child_key"] == "seller"
        con.set_authorizer(lambda op, *_: sqlite3.SQLITE_DENY if op == sqlite3.SQLITE_SELECT else sqlite3.SQLITE_OK)
        errors = []
        declared_fk.collect(con, "orders", {"orders": [], "party": []}, {}, lambda op, *_: errors.append(op))
        assert "referencing_rows" in errors
    assert declared_fk.collect(con, "orders", {}, {}) == []


def test_declared_metrics_and_string_literals_are_deduplicated():
    obj = {"name": "sales", "cn": "销售", "supported_metrics": ["金额", "金额", "值"]}
    result = intent_check.declared_intent("销售金额", {"objects": [obj, obj, {}]})
    assert len(result["objects"]) == 1 and result["metrics"] == ["金额"]
    tables, values = intent_check._query_references("SELECT * FROM sales WHERE '北部'=region AND id=4")
    assert tables == {"sales"} and values == {"北部"}


def test_arithmetic_requires_valid_schema_and_binary_terms():
    with closing(sqlite3.connect(":memory:")) as con:
        assert arithmetic_witness.discover(con, "bad table") == []
    assert not arithmetic_witness.discover(con, "sales")
    witness = {"table": "sales", "inputs": ["value", "cost"], "op": "-", "column": "profit"}
    assert arithmetic_witness.supports("((value-cost))", [witness]) == witness
