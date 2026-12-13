"""Cleaning rules, standards and audit evidence at the build boundary."""

import json
import sqlite3
from contextlib import closing

import pytest

import build_cleaning as clean
import build_quality
import standard_assets as standards


def test_temporary_recode_respects_condition_and_retains_source():
    rule = {
        "kind": "outlier_code",
        "table": "sales",
        "column": "code",
        "category": {"column": "team", "condition": {"column": "active", "value": 1}},
        "groups": [{"category": "A", "expected": "new"}],
    }
    obsolete = {"kind": "empty_shell", "table": "archive", "empty": ["archive"], "populated": ["sales"]}
    rules = clean.rules_by_table({"objects": [{"evidence": {"cleaning": [False, {}, rule, rule, obsolete]}}]})
    assert rules == {"sales": [rule], "archive": [obsolete]}
    assert "sales" in clean.notes_for_sql(rules, "SELECT * FROM archive")[0]
    assert "sales" in clean.context_text(rules, ["archive"])
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(
            "create table sales(code text, team text, active integer); insert into sales values ('old','A',1),('old','A',0);"
        )
        query = "SELECT code FROM sales ORDER BY active"
        for category in (
            {"column": "bad"},
            {"column": "team", "condition": {"column": "bad"}},
            {"table": "archive", "via": {"parent_key": "id", "child_key": "id"}},
        ):
            assert not clean.apply_views(db, {"sales": [dict(rule, category=category)]}, query)[1]
        assert not clean.apply_views(db, {"missing": [rule]}, "SELECT * FROM missing")[1]
        sql, notes = clean.apply_views(db, rules, query)
        assert notes and db.execute(sql).fetchall() == [("old",), ("new",)]
        assert db.execute("SELECT DISTINCT code FROM main.sales").fetchall() == [("old",)]
        assert not clean.apply_views(db, rules, query)[1]


def test_build_audit_rejects_inconsistent_evidence():
    def relation(**proof):
        return {
            "source": "a",
            "target": "b",
            "status": "verified",
            "evidence": {"child_key": "id", "parent_key": "id", **proof},
        }

    audit = build_quality.audit_verified_evidence(
        {"links": [relation(source="declared_fk", orphan_count=1), relation(direction="reverse")]}
    )
    assert {"verified_invalid_declared_fk", "verified_reverse_direction"} <= {i["type"] for i in audit["issues"]}
    report = build_quality.evaluate(
        {
            "build_manifest": {"references": {"industry": "unknown"}},
            "metric_layers": {"atomic": [{"name": "金额", "status": "certified"}]},
        }
    )
    assert not report["blocking_pass"]
    assert any(i["type"] == "empty_ontology" for i in report["blocking_issues"])
    assert len(report["blocking_issues"]) > 1


@pytest.fixture
def manifest(tmp_path, monkeypatch):
    path = tmp_path / "standards.json"
    monkeypatch.setattr(standards, "STANDARD_ROOT", str(tmp_path))
    monkeypatch.setattr(standards, "MANIFEST_PATH", str(path))
    monkeypatch.setattr(standards, "_CACHE", {})

    def write(**spec):
        path.write_text(json.dumps({"schema_version": 1, "assets": {"sample": spec}}))

    return path, write


def test_manifest_change_invalidates_cache_and_every_pattern_is_required(manifest, tmp_path):
    _, write = manifest
    for name in ("a.xsd", "b.xsd"):
        (tmp_path / name).write_text(
            '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:element name="Name" type="xs:string"/></xs:schema>'
        )
    write(files=["*.xsd"], format="xsd", version="1")
    assert standards.status("sample")["ready"]
    write(files=["*.xsd", "missing.xsd"], format="xsd", version="2")
    status = standards.status("sample")
    assert status["version"] == "2" and not status["ready"]
    assert status["errors"]
    write(files=["*.xsd", "a.xsd"], format="xsd")
    assert standards.status("sample")["ready"]


def test_invalid_standard_files_are_not_available(manifest, tmp_path):
    path, write = manifest
    for data in ("{}", "[]"):
        path.write_text(data)
        assert "_error" in standards.catalog_status()
    for fmt in ("xsd", "ttl"):
        name = "broken." + fmt
        (tmp_path / name).write_text("<incomplete")
        write(files=[name], format=fmt)
        with pytest.raises(KeyError):
            standards.status("other")
        assert not standards.status("sample")["ready"]
        assert standards.prompt_context("sample")
