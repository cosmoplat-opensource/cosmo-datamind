# -*- coding: utf-8 -*-
"""关系裁决拆分(DR-260):不经过 server 直接裁决。"""
import ast
from pathlib import Path

import pytest

import relation_adjudication
from relation_adjudication import RelationAdjudicator

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("name", ["relation_adjudication", "key_values"])
def test_modules_do_not_import_server(name):
    tree = ast.parse((ROOT / f"{name}.py").read_text(encoding="utf-8"))
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert "server" not in imported


# ── 直接裁决 ────────────────────────────────────────────────────────
def _evidence(columns):
    return {"tab_cols": {t: [(c, "TEXT") for c in cols] for t, cols in columns.items()}, "n_docs": 0, "refs": []}


def _run(db, columns, relations, **kwargs):
    found = {"objects": [{"name": t, "table": t} for t in columns], "relations": relations}
    return RelationAdjudicator(db, found, _evidence(columns), **kwargs).run("t")


def test_without_reviewer_relations_are_marked_not_reviewed(make_sqlite):
    db = make_sqlite({"customer": ("customer_id TEXT", [("1",), ("2",), ("3",)]),
                      "orders": ("order_id TEXT, customer_id TEXT", [("a", "1"), ("b", "2"), ("c", "3")])})
    columns = {"customer": ["customer_id"], "orders": ["order_id", "customer_id"]}
    relation = {"source": "orders", "target": "customer", "verb": "属于", "role": "下单 客户"}
    out = _run(db, columns, [relation])["relations"][0]
    assert out["status"] == "verified" and out["semantic_status"] == "not_reviewed" and out["role"] == "下单客户"
    disputed = _run(db, columns, [relation], semantic_review=lambda items: {("orders", "customer"): False})
    assert disputed["relations"][0]["semantic_status"] == "disputed" and "人审" in disputed["relations"][0]["note"]


def test_unreadable_database_keeps_candidates_and_records_the_error(tmp_path):
    out = _run(str(tmp_path / "none" / "x.db"), {"a": ["a_id"], "b": ["a_id"]}, [{"source": "b", "target": "a"}])
    assert out["relations"][0]["status"] == "candidate"
    assert [e["operation"] for e in out["scenario"]["query_errors"]] == ["connect"]


def test_connection_is_closed_when_the_snapshot_cannot_start(monkeypatch):
    class Broken:
        closed = False

        def execute(self, sql):
            raise OSError("unavailable")

        def close(self):
            self.closed = True
    con = Broken()
    monkeypatch.setattr(relation_adjudication, "ro_connect", lambda db: con)
    out = _run("x.db", {"a": ["a_id"], "b": ["a_id"]}, [{"source": "b", "target": "a"}])
    assert con.closed and out["relations"][0]["status"] == "candidate"


def test_self_reference_needs_two_different_columns(make_sqlite):
    rows = [(f"E{i:03d}", f"E{i // 3:03d}") for i in range(1, 30)] + [("E000", None)]
    db = make_sqlite({"employee": ("emp_code TEXT, manager_code TEXT", rows)})
    columns = {"employee": ["emp_code", "manager_code"]}
    relation = {"source": "employee", "target": "employee", "verb": "上级"}
    out = _run(db, columns, [{**relation, "child_key": "manager_code", "parent_key": "emp_code"}])["relations"]
    assert out[0]["evidence"]["child_key"] == "manager_code" and out[0]["evidence"]["parent_key"] == "emp_code"
    same = _run(db, columns, [{**relation, "child_key": "emp_code,manager_code",
                               "parent_key": "emp_code, manager_code"}])["relations"]
    assert not any(str(r.get("evidence", {}).get("child_key")) == "emp_code,manager_code" for r in same)


def test_diagnosis_names_unbound_objects(make_sqlite):
    db = make_sqlite({"a": ("a_id TEXT", [("1",)]), "b": ("b_id TEXT", [("1",)])})
    found = {"objects": [{"name": "规程"}, {"name": "条款"}], "relations": [{"source": "规程", "target": "条款"}]}
    diag = RelationAdjudicator(db, found, _evidence({"a": ["a_id"], "b": ["b_id"]})).run("t")["scenario"][
        "adjudication_diagnostics"]
    assert diag["unadjudicable_both_unbound"] == 1 and "未绑定真实表" in diag["reason"]


def test_columns_without_values_are_reported_as_no_data(make_sqlite):
    db = make_sqlite({"factory": ("factory_id TEXT, area TEXT", []), "line": ("factory_id TEXT, area TEXT", [])})
    out = _run(db, {"factory": ["factory_id", "area"], "line": ["factory_id", "area"]},
               [{"source": "line", "target": "factory"}])
    assert out["scenario"]["adjudication_diagnostics"]["no_data_relations"] == 1
