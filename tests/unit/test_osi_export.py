# -*- coding: utf-8 -*-
"""Apache Ossie 导出(DR-055):形状对齐官方 schema、状态只走扩展、确定性发射。"""
import copy
import json
import sys

import pytest

import osi_export as OE
from tests.unit.test_concept_profile import IR as _BASE

IR: dict = copy.deepcopy(_BASE)
IR["links"][0]["evidence"] = {"child_key": "cust_id", "parent_key": "cust_id", "overlap": 100.0, "parent_unique": True}
IR["objects"][0]["bfo"] = "Process"
IR["objects"][0]["pk"] = "order_id"
IR["objects"][0]["attrs"].append({"col": "order_date", "cn": "下单日期", "type": "DATE"})
IR["metric_layers"]["atomic"][0].update({"filters": [{"col": "status", "op": "!=", "value": "cancelled"}],
                                         "time": {"col": "order_date", "grain": ["month"]},
                                         "evidence": {"compiled_sql": "SELECT 1", "executed": True, "match": True,
                                                      "reference": {"source": "gold:Q1", "match": True}}})
IR["metric_layers"]["atomic"].append({"name": "计划产量", "table": "t", "value_col": "p", "candidate": True})


def _ext(obj):
    return json.loads(obj["custom_extensions"][0]["data"])


def test_semantic_model_shape_matches_spec_and_hides_status_in_extensions():
    doc = OE.semantic_model(IR, "g")
    assert doc["version"] == "0.2.0.dev0" and isinstance(doc["semantic_model"], list)
    m = doc["semantic_model"][0]
    assert set(m) <= {"name", "description", "ai_context", "datasets", "relationships", "metrics", "custom_extensions"}
    ds = {d["name"]: d for d in m["datasets"]}
    assert ds["fact_sales_order"]["primary_key"] == ["order_id"]
    date_field = next(f for f in ds["fact_sales_order"]["fields"] if f["name"] == "order_date")
    assert date_field["datatype"] == "Date" and date_field["dimension"] == {"is_time": True}
    assert "status" not in m["relationships"][0]
    r = m["relationships"][0]
    assert r["from"] == "fact_sales_order" and r["to"] == "dim_customer" and r["from_columns"] == ["cust_id"]
    assert _ext(r)["status"] == "verified"
    # candidate 关系不成为 JOIN 路径,但不丢失
    assert _ext(m)["candidate_relations"][0]["source"] == "island"
    met = {x["name"]: x for x in m["metrics"]}
    assert met["销售金额"]["expression"]["dialects"][0]["expression"] == \
        "SUM(CASE WHEN fact_sales_order.status != 'cancelled' THEN fact_sales_order.amount END)"
    assert met["销售金额"]["datatype"] == "Decimal" and _ext(met["销售金额"])["status"] == "certified"
    assert "计划产量" not in met and _ext(m)["unbound_metrics"][0]["name"] == "计划产量"


def _walk(v, path="$"):
    if isinstance(v, dict):
        for k, x in v.items():
            assert x not in (None, "", [], {}), f"{path}.{k} 为空值,schema 不接受"
            _walk(x, f"{path}.{k}")
    elif isinstance(v, list):
        for i, x in enumerate(v):
            _walk(x, f"{path}[{i}]")


def test_no_null_or_empty_values_and_deterministic():
    for kind in ("semantic_model", "ontology"):
        doc = OE.ontology(IR, "g") if kind == "ontology" else OE.semantic_model(IR, "g")
        _walk(doc)
        assert OE.to_yaml(IR, "g", kind) == OE.to_yaml(IR, "g", kind)


def test_ontology_document_uses_upper_categories_and_verbalizes():
    doc = OE.ontology(IR, "g")
    names = [c["concept"] for c in doc["ontology"]]
    assert names[0] == "Process" and "order" in names
    order = next(c for c in doc["ontology"] if c["concept"] == "order")
    assert order["extends"] == ["Process"]
    rel = order["relationships"][0]
    assert rel["verbalizes"] == ["{order} 归属 {customer}"] and rel["multiplicity"] == "ManyToOne"
    assert rel["roles"] == [{"concept": "customer"}]
    island = next(c for c in doc["ontology"] if c["concept"] == "island")
    assert "relationships" not in island                       # candidate 边不进本体


def test_emitter_quotes_and_escapes():
    text = OE.emit({"a": 'x"y', "b": [1, "z\nw", {"c": True}]})
    assert 'a: "x\\"y"' in text and '- "z\\nw"' in text and "- c: true" in text


@pytest.mark.parametrize("kind", ["semantic_model", "ontology"])
def test_export_validates_against_snapshotted_official_schema(kind):
    """有 jsonschema 时按快照的官方 schema 校验;没有则跳过而不是假装通过。"""
    pytest.importorskip("jsonschema")
    doc = OE.ontology(IR, "g") if kind == "ontology" else OE.semantic_model(IR, "g")
    errors = OE.validate(doc, kind)
    assert errors == [], errors[:5]


def test_yaml_round_trips_through_pyyaml_when_available():
    yaml = pytest.importorskip("yaml")
    doc = OE.semantic_model(IR, "g")
    assert yaml.safe_load(OE.emit(doc) + "\n") == doc


def test_yaml_empty_containers_and_scalar():
    assert OE.emit({"map": {}, "items": []}) == "map: {}\nitems: []"
    assert OE.emit({}) == "{}" and OE.emit([]) == "[]"
    assert OE.emit(42) == "42"


def test_count_expressions_preserve_filter_semantics():
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(":memory:")) as con:
        con.executescript("create table t(k text,n int);insert into t values ('a',1),('a',2),('b',3),(null,4);")

        def count(agg, col=None, *filters):
            expr = OE._metric_expression({"table": "t", "measure": {"agg": agg, "col": col}, "filters": filters})
            return con.execute("SELECT " + expr + " FROM t").fetchone()[0]

        assert count("count") == 4
        assert count("count", "k") == 3
        assert count("count_distinct", "k") == 2
        assert count("count", None, {"col": "k", "op": "is_null"}) == 1
        assert count("count", "n", {"col": "k", "op": "not_null"}, {"col": "n", "op": "not_in", "value": [1]}) == 2
        assert count("count_distinct", "k", {"col": "k", "op": "in", "value": ["a", "o'neil"]}) == 1


def test_unbound_nodes_and_duplicate_field_names():
    doc = OE.semantic_model(
        {
            "objects": [{"id": "a"}, {"id": "b", "table": "orders", "attrs": [{}, {"col": "cost"}, {"col": "cost"}]}],
            "links": [{"source": "a", "target": "missing"}],
            "metric_layers": {"atomic": [None]},
        }
    )["semantic_model"][0]
    assert len(doc["datasets"]) == 1
    assert [f["name"] for f in doc["datasets"][0]["fields"]] == ["cost", "cost_2"]


@pytest.mark.parametrize("source,expected", [
    ("NVARCHAR(20)", "String"), ("CHARACTER VARYING(9)", "String"), ("LONGTEXT", "String"), ("MEDIUMINT", "Integer"), ("UINT32", "Integer"),
    ("TIMESTAMPTZ", "DateTime"), ("SMALLDATETIME", "DateTime"), ("FLOAT8", "Float"), ("DATETIME", "DateTime"), ("POINT", None), (None, None)])
def test_database_type_variants_map_to_standard_types(source, expected):
    assert OE._datatype(source) == expected


def test_validation_without_the_validator_is_not_reported_as_a_pass(monkeypatch):
    monkeypatch.setitem(sys.modules, "jsonschema", None)
    assert OE.validate({}) is None
