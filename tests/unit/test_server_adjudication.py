# -*- coding: utf-8 -*-
"""会话式 LLM 构建分支必须与 quick_build 共用同一数据裁决规则。"""
import relation_adjudication
import server
from tests.patching import patch_everywhere
import cq_check
import pytest


def _evidence(columns):
    return {"tab_cols": {table: [(col, "INTEGER") for col in cols] for table, cols in columns.items()},
            "schema": "", "docs": "", "n_docs": 0, "refs": []}


def _proposal(child_key, parent_key):
    return {
        "objects": [
            {"name": "orders", "cn": "订单", "table": "orders", "kind": "ice"},
            {"name": "customers", "cn": "客户", "table": "customers", "kind": "object"},
        ],
        "relations": [{"source": "orders", "target": "customers", "verb": "属于",
                       "rationale": "schema 候选", "child_key": child_key, "parent_key": parent_key}],
    }


def test_llm_branch_verifies_with_replayable_core_signals(make_sqlite, monkeypatch):
    db = make_sqlite({
        "customers": ("id INTEGER PRIMARY KEY", [(1,), (2,), (3,)]),
        "orders": ("order_id INTEGER PRIMARY KEY, customer_id INTEGER", [(10, 1), (11, 1), (12, 2)]),
    })
    patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
    ir = server._adjudicate_ir(db, "test", _proposal("customer_id", "id"),
                               _evidence({"customers": ["id"], "orders": ["order_id", "customer_id"]}))
    relation = ir["relations"][0]
    assert relation["status"] == "verified"
    assert relation["evidence"]["parent_unique"] is True
    assert relation["evidence"]["name_ok"] is True
    assert relation["evidence"]["direction"] == "child_to_parent"
    assert relation["proposal"]["child_key_hint"] == "customer_id"
    assert relation["evidence_status"] == "verified"
    assert relation["semantic_status"] == "not_reviewed"


def test_semantic_rejection_is_separate_from_data_verification_and_blocks_cq(make_sqlite, monkeypatch):
    db = make_sqlite({
        "customers": ("id INTEGER PRIMARY KEY", [(1,), (2,), (3,)]),
        "orders": ("order_id INTEGER PRIMARY KEY, customer_id INTEGER", [(10, 1), (11, 2)]),
    })
    patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: {("orders", "customers"): False})
    ir = server._adjudicate_ir(db, "test", _proposal("customer_id", "id"),
                               _evidence({"customers": ["id"], "orders": ["order_id", "customer_id"]}))
    relation = ir["relations"][0]
    assert relation["status"] == "verified"
    assert relation["evidence_status"] == "verified"
    assert relation["semantic"] == "fail"
    assert relation["semantic_status"] == "disputed"
    assert cq_check.check_one("订单属于哪个客户", ir, ["orders", "customers"])["verdict"] == "partial"


def test_llm_action_kind_is_preserved_but_not_made_invocable_without_registry_binding(make_sqlite, monkeypatch):
    db = make_sqlite({"equipment": ("id INTEGER PRIMARY KEY", [(1,)])})
    patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
    extracted = {"objects": [
        {"name": "equipment", "cn": "设备", "kind": "object", "table": "equipment"},
        {"name": "request_repair", "cn": "申请维修", "kind": "action", "action_id": "fabricated",
         "evidence": "维修规程第3条"},
    ], "relations": [{"source": "request_repair", "target": "equipment", "verb": "作用于"}]}
    ir = server._adjudicate_ir(db, "test", extracted, _evidence({"equipment": ["id"]}))
    action = next(obj for obj in ir["objects"] if obj["kind"] == "action")
    assert action["bfo"] == "PlannedProcess"
    assert action["action_id"] == ""
    assert action["action_spec"]["invocable"] is False
    assert action["candidate"] is True


def test_llm_branch_normalizes_record_kind_and_rejects_synthetic_example(make_sqlite, monkeypatch):
    db = make_sqlite({"maintenance_record": ("id INTEGER PRIMARY KEY", [(1,)])})
    patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
    extracted = {"objects": [{
        "name": "maintenance_record", "cn": "维修记录", "kind": "event",
        "table": "maintenance_record", "definition": "设备修复过程中发生的活动",
        "example": "2026-01-03 完成设备 A-100 维修", "counterExample": "维修计划",
    }], "relations": []}
    ir = server._adjudicate_ir(
        db, "test", extracted,
        _evidence({"maintenance_record": ["id"]}),
    )
    obj = ir["objects"][0]
    assert obj["kind"] == "ice"
    assert obj["definition"] == ""
    assert obj["example"] == ""
    assert obj["example_provenance"]["status"] == "withheld_no_source"


def test_llm_branch_keeps_only_example_found_in_uploaded_evidence(make_sqlite, monkeypatch):
    db = make_sqlite({"orders": ("id INTEGER PRIMARY KEY", [(1,)])})
    patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
    evidence = _evidence({"orders": ["id"]})
    evidence["docs"] = "业务记录：订单 SO-17 已下达。"
    extracted = {"objects": [{"name": "orders", "cn": "销售订单", "kind": "ice",
                               "table": "orders", "example": "订单 SO-17"}], "relations": []}
    obj = server._adjudicate_ir(db, "test", extracted, evidence)["objects"][0]
    assert obj["example"] == "订单 SO-17"
    assert obj["example_provenance"]["status"] == "observed"
    assert obj["example_provenance"]["source"] == "uploaded_documents"


def test_llm_branch_suppresses_reverse_direction(make_sqlite, monkeypatch):
    db = make_sqlite({
        "customers": ("id INTEGER", [(1,), (1,), (2,)]),
        "orders": ("order_id INTEGER PRIMARY KEY", [(1,), (2,), (3,)]),
    })
    patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
    ir = server._adjudicate_ir(db, "test", _proposal("order_id", "id"),
                               _evidence({"customers": ["id"], "orders": ["order_id"]}))
    relation = ir["relations"][0]
    assert relation["status"] == "candidate"
    assert relation["evidence"]["direction"] == "reverse"
    assert "方向反证" in relation["note"]


def test_generic_id_does_not_turn_unrelated_key_into_verified(make_sqlite, monkeypatch):
    db = make_sqlite({
        "customers": ("id INTEGER PRIMARY KEY", [(1,), (2,), (3,)]),
        "orders": ("order_id INTEGER PRIMARY KEY", [(1,), (2,), (3,)]),
    })
    patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
    ir = server._adjudicate_ir(db, "test", _proposal("order_id", "id"),
                               _evidence({"customers": ["id"], "orders": ["order_id"]}))
    relation = ir["relations"][0]
    assert relation["status"] == "candidate"
    assert relation["evidence"]["name_ok"] is False


def test_three_column_composite_key_is_adjudicated_as_a_tuple(make_sqlite, monkeypatch):
    db = make_sqlite({
        "customers": (
            "country TEXT, region TEXT, number INTEGER, name TEXT, "
            "PRIMARY KEY(country, region, number)",
            [("CN", "E", 1, "A"), ("CN", "E", 2, "B"), ("JP", "K", 1, "C")],
        ),
        "orders": (
            "order_id INTEGER PRIMARY KEY, country TEXT, region TEXT, number INTEGER",
            [(10, "CN", "E", 1), (11, "CN", "E", 1), (12, "JP", "K", 1)],
        ),
    })
    patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
    ir = server._adjudicate_ir(
        db,
        "test",
        _proposal("country,region,number", "country,region,number"),
        _evidence({
            "customers": ["country", "region", "number", "name"],
            "orders": ["order_id", "country", "region", "number"],
        }),
    )
    relation = ir["relations"][0]
    assert relation["status"] == "verified"
    assert relation["evidence"]["source"] == "composite_key"
    assert relation["evidence"]["parent_unique"] is True
    assert relation["evidence"]["child_key"] == "country,region,number"


def test_composite_uniqueness_does_not_use_delimiter_concatenation(make_sqlite, monkeypatch):
    separator = "\x1f"
    db = make_sqlite({
        "customers": (
            "left_key TEXT, right_key TEXT, PRIMARY KEY(left_key, right_key)",
            [(f"a{separator}b", "c"), ("a", f"b{separator}c")],
        ),
        "orders": (
            "order_id INTEGER PRIMARY KEY, left_key TEXT, right_key TEXT",
            [(1, f"a{separator}b", "c"), (2, "a", f"b{separator}c")],
        ),
    })
    patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
    ir = server._adjudicate_ir(
        db,
        "test",
        _proposal("left_key,right_key", "left_key,right_key"),
        _evidence({
            "customers": ["left_key", "right_key"],
            "orders": ["order_id", "left_key", "right_key"],
        }),
    )
    assert ir["relations"][0]["status"] == "verified"


def test_overlap_uses_entire_domain_not_first_8000_values(make_sqlite, monkeypatch):
    db = make_sqlite({
        "customers": ("id INTEGER PRIMARY KEY", [(i,) for i in range(8000)]),
        "orders": ("order_id INTEGER PRIMARY KEY, customer_id INTEGER",
                   [(i, i) for i in range(20000)]),
    })
    patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
    ir = server._adjudicate_ir(db, "test", _proposal("customer_id", "id"),
                               _evidence({"customers": ["id"], "orders": ["order_id", "customer_id"]}))
    relation = ir["relations"][0]
    # 全域重叠 40%(不是前 8000 个值的 100%);子键名直指父表,孤儿比例 60% 写入证据,交人工判断(DR-100)
    assert relation["status"] == "candidate"
    assert relation["evidence"]["orphans"]["orphan_rate"] == 0.6
    assert relation["evidence"]["overlap"] == 40.0
    assert relation["evidence"]["child_distinct"] == 20000
    assert relation["evidence"]["evidence_complete"] is True


def test_overlap_is_independent_of_parent_row_order(make_sqlite, monkeypatch):
    db = make_sqlite({
        "customers": ("id INTEGER PRIMARY KEY", [(i,) for i in range(12000)]),
        "orders": ("order_id INTEGER PRIMARY KEY, customer_id INTEGER",
                   [(i, i + 9000) for i in range(1000)]),
    })
    patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
    ir = server._adjudicate_ir(db, "test", _proposal("customer_id", "id"),
                               _evidence({"customers": ["id"], "orders": ["order_id", "customer_id"]}))
    assert ir["relations"][0]["status"] == "verified"
    assert ir["relations"][0]["evidence"]["matched_distinct"] == 1000


def test_failed_grounding_releases_read_snapshot(make_sqlite, monkeypatch):
    import sqlite3
    db = make_sqlite({"customers": ("id INTEGER PRIMARY KEY", [(1,)]),
                      "orders": ("customer_id INTEGER", [(1,)])})
    con = server.ro_connect(db)
    monkeypatch.setattr(relation_adjudication, "ro_connect", lambda _db: con)
    patch_everywhere(monkeypatch, "_llm_semantic_review", lambda *_: None)

    def broken(*_args):
        raise ValueError("invalid model annotation")

    monkeypatch.setattr(relation_adjudication.ontology_grounding, "normalize", broken)
    with pytest.raises(ValueError, match="annotation"):
        server._adjudicate_ir(db, "test", _proposal("customer_id", "id"),
                             _evidence({"customers": ["id"], "orders": ["customer_id"]}))
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        con.execute("SELECT 1")


def test_wide_explicit_pk_does_not_expand_automatic_combination_search(make_sqlite, monkeypatch):
    columns = [f"c{i}" for i in range(8)]
    ddl = ",".join(f"{c} INTEGER" for c in columns)
    db = make_sqlite({"customers": (ddl + ", PRIMARY KEY(" + ",".join(columns) + ")", [tuple([1] * 8)]),
                      "orders": (ddl, [tuple([2] * 8)])})
    original = relation_adjudication.combinations

    def bounded(values, width):
        assert len(values) <= 4
        return original(values, width)

    monkeypatch.setattr(relation_adjudication, "combinations", bounded)
    patch_everywhere(monkeypatch, "_llm_semantic_review", lambda *_: None)
    result = server._adjudicate_ir(db, "wide", _proposal("", ""),
                                   _evidence({"customers": columns, "orders": columns}))
    assert result["relations"][0]["status"] == "candidate"


class TestIterativeEndpoints:
    """继续构建时,关系可以指向基础本体中已有的对象。

    回归背景:提示词把已有本体交给模型并要求「沿用其原 name」,模型照做后,
    _adjudicate_ir 却只承认本轮新抽出的对象作为端点——指向基础本体对象的关系在合并前
    被静默丢弃。能碳 8 轮分域构建里,跨库关系 269 条中只剩 1 条。
    """

    def _base(self):
        return {"objects": [{"name": "customers", "cn": "客户", "table": "customers",
                             "kind": "object", "bfo": "MaterialEntity"}],
                "relations": []}

    def _new_round(self):
        return {"objects": [{"name": "orders", "cn": "订单", "table": "orders", "kind": "ice"}],
                "relations": [{"source": "orders", "target": "customers", "verb": "属于",
                               "child_key": "customer_id", "parent_key": "id"},
                              {"source": "orders", "target": "nowhere", "verb": "关联"}]}

    def test_relation_to_base_object_is_kept_and_verified_when_table_present(self, make_sqlite, monkeypatch):
        db = make_sqlite({
            "customers": ("id INTEGER PRIMARY KEY", [(1,), (2,), (3,)]),
            "orders": ("order_id INTEGER PRIMARY KEY, customer_id INTEGER", [(10, 1), (11, 2)]),
        })
        patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
        ir = server._adjudicate_ir(db, "t", self._new_round(),
                                   _evidence({"customers": ["id"], "orders": ["order_id", "customer_id"]}),
                                   base_ir=self._base())
        rels = {(r["source_concept"], r["target_concept"]): r for r in ir["relations"]}
        assert rels[("orders", "customers")]["status"] == "verified"
        # 基础本体对象不重复产出——它已在基础本体里,合并时保留
        assert [o["name"] for o in ir["objects"]] == ["orders"]

    def test_relation_to_base_object_outside_this_source_stays_candidate_with_reason(self, make_sqlite, monkeypatch):
        db = make_sqlite({"orders": ("order_id INTEGER PRIMARY KEY, customer_id INTEGER", [(10, 1)])})
        patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
        ir = server._adjudicate_ir(db, "t", self._new_round(),
                                   _evidence({"orders": ["order_id", "customer_id"]}), base_ir=self._base())
        rel = next(r for r in ir["relations"] if r["target_concept"] == "customers")
        assert rel["status"] == "candidate"
        assert "已有本体" in rel["note"] and "本轮数据源" in rel["note"]
        assert ir["scenario"]["adjudication_diagnostics"]["cross_source_endpoints"] == 1

    def test_unknown_endpoints_are_counted_not_silently_dropped(self, make_sqlite, monkeypatch):
        db = make_sqlite({"orders": ("order_id INTEGER PRIMARY KEY, customer_id INTEGER", [(10, 1)])})
        patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
        ir = server._adjudicate_ir(db, "t", self._new_round(),
                                   _evidence({"orders": ["order_id", "customer_id"]}), base_ir=self._base())
        diag = ir["scenario"]["adjudication_diagnostics"]
        assert diag["dropped_unknown_endpoint"] == 1
        assert diag["dropped_samples"] == ["orders→nowhere"]

    def test_without_base_behaviour_is_unchanged(self, make_sqlite, monkeypatch):
        db = make_sqlite({"orders": ("order_id INTEGER PRIMARY KEY, customer_id INTEGER", [(10, 1)])})
        patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
        ir = server._adjudicate_ir(db, "t", self._new_round(), _evidence({"orders": ["order_id", "customer_id"]}))
        assert ir["relations"] == []
        assert ir["scenario"]["adjudication_diagnostics"]["dropped_unknown_endpoint"] == 2


def test_empty_tables_are_diagnosed_as_no_data_not_as_failed_criteria(make_sqlite, monkeypatch):
    """只有表结构、没有数据行时,诊断必须说「无数据可取证」,而不是「重叠未达阈值」。"""
    db = make_sqlite({
        "customers": ("id INTEGER PRIMARY KEY", []),
        "orders": ("order_id INTEGER PRIMARY KEY, customer_id INTEGER", []),
    })
    patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
    ir = server._adjudicate_ir(db, "t", _proposal("customer_id", "id"),
                               _evidence({"customers": ["id"], "orders": ["order_id", "customer_id"]}))
    diag = ir["scenario"]["adjudication_diagnostics"]
    assert ir["relations"][0]["status"] == "candidate"
    assert diag["no_data_relations"] == 1
    assert "无数据" in diag["reason"]
    assert "无数据" in ir["relations"][0]["note"]


def test_no_candidate_keys_is_not_reported_as_empty_tables(make_sqlite, monkeypatch):
    """两端有数据但找不到任何候选键列时,不能诊断为「表中无数据」。"""
    db = make_sqlite({
        "customers": ("title TEXT", [("A",)]),
        "orders": ("amount REAL", [(1.0,)]),
    })
    patch_everywhere(monkeypatch, "_llm_semantic_review", lambda relations, ev: None)
    ir = server._adjudicate_ir(db, "t", _proposal("", ""),
                               _evidence({"customers": ["title"], "orders": ["amount"]}))
    assert ir["scenario"]["adjudication_diagnostics"]["no_data_relations"] == 0
    assert "无数据" not in ir["relations"][0]["note"]
