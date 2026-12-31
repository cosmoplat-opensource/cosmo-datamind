# -*- coding: utf-8 -*-
"""导出 Turtle 时每个对象有自己的 IRI(DR-100)。此前非 ASCII 字符一律替换成下划线,
中文命名的对象全部落到同一个类上。"""
import pytest

import ontology_shacl
import ontology_turtle

rdflib = pytest.importorskip("rdflib")
OWL_CLASS = rdflib.URIRef("http://www.w3.org/2002/07/owl#Class")
RDF_TYPE = rdflib.RDF.type


def _graph(ir):
    g = rdflib.Graph()
    g.parse(data=ontology_turtle._ir_to_turtle("demo", ir), format="turtle")
    return g


def _classes(g):
    return {str(s) for s in g.subjects(RDF_TYPE, OWL_CLASS) if str(s).startswith("http://datamind.local/ont#")}


def test_chinese_named_objects_keep_distinct_class_iris():
    ir = {"objects": [{"name": "客户", "table": "t_customer", "kind": "object"}, {"name": "订单", "table": "t_order"},
                      {"name": "部门", "table": "t_dept"}],
          "relations": [{"source_concept": "订单", "target_concept": "客户", "verb": "属于", "status": "verified"}]}
    g = _graph(ir)
    classes = _classes(g)
    assert len(classes) == 3 and any(c.endswith("#客户") for c in classes)
    domains = {str(o) for o in g.objects(None, rdflib.RDFS.domain)}
    ranges = {str(o) for o in g.objects(None, rdflib.RDFS.range)}
    assert any(d.endswith("#订单") for d in domains) and any(r.endswith("#客户") for r in ranges)


def test_names_that_differ_only_in_punctuation_do_not_share_an_iri():
    ir = {"objects": [{"name": "order.item", "table": "a", "kind": "object"}, {"name": "order_item", "table": "b"},
                      {"name": "order-item", "table": "c"}, {"name": "（）", "table": "d"}, {"name": "【】", "table": "e"}],
          "relations": []}
    assert len(_classes(_graph(ir))) == 5


def test_ascii_names_keep_their_previous_iris():
    ir = {"objects": [{"name": "fact_sales_order", "table": "fact_sales_order", "kind": "object"}, {"name": "2023plan", "table": "p"}],
          "relations": []}
    classes = _classes(_graph(ir))
    assert "http://datamind.local/ont#fact_sales_order" in classes and "http://datamind.local/ont#_2023plan" in classes


def test_export_scopes_equivalent_names_and_separates_candidate_evidence():
    from rdflib.namespace import OWL, RDFS, SKOS
    from tests.unit.test_governance import sales_ir

    ir = sales_ir()
    ir["links"][0]["status"] = "candidate"
    ir["links"][1]["semantic_status"] = "disputed"
    def read(key):
        return rdflib.Graph().parse(data=ontology_turtle._ir_to_turtle(key, ir), format="turtle")
    a, b = read("built_orders"), read("built_stock")
    def orders(graph):
        return graph.value(predicate=RDFS.label, object=rdflib.Literal("orders"))
    assert orders(a) and orders(a) != orders(b)
    assert not list(a.subjects(RDF_TYPE, OWL.ObjectProperty))
    assert len(list(a.subjects(RDF_TYPE, SKOS.Concept))) == 1
    assert next(a.objects(None, OWL.versionIRI))
    ir["links"][0]["status"] = "verified"
    new = read("built_orders")
    assert orders(new) == orders(a)
    assert next(new.objects(None, OWL.versionIRI)) != next(a.objects(None, OWL.versionIRI))
    assert list(new.subjects(RDFS.domain, orders(new)))


def test_local_definition_and_structured_diagnostics():
    pytest.importorskip("pyshacl")
    ir = {"objects":[{"name":"客户","definition":"与企业订立销售合同的组织或个人"}],
          "build_manifest":{"references":{"unsupported":True}}}
    report = ontology_shacl._shacl_report("built_local", ir)
    assert report["status"] == "conforms" and report["targets"] == 1
    ir["objects"][0]["definition"] = ""
    report = ontology_shacl._shacl_report("built_local", ir)
    assert report["status"] == "violations" and report["violations"] == 1
    assert report["results"][0]["focus"].endswith("#客户")
    assert report["results"][0]["severity"].endswith("Violation")
    assert report["results"][0]["component"]
    assert ontology_shacl._validate_shacl(rdflib.Graph())["status"] == "uncovered"


def test_quick_build_freezes_physical_fields_and_unreviewed_definitions(tmp_path):
    import quick_build
    import ir_relational
    import sqlite3
    from pathlib import Path
    from rdflib.namespace import OWL

    db = tmp_path / "source.db"
    with sqlite3.connect(db) as con:
        con.executescript(Path("examples/sample_db.sql").read_text())
    ir = quick_build.build(str(db), str(tmp_path/"model.json"), "样例")
    assert len(ir["objects"]) == 6 and len(ir["relations"]) == 6
    assert not any(o.get("isPrimitive") for o in ir["objects"])
    with sqlite3.connect(":memory:") as con:
        result = ir_relational.project(ir, con)
        assert result["ont_attribute"] == 30
        assert con.execute("SELECT COUNT(bound_table) FROM ont_object").fetchone() == (6,)
        assert result["ont_relation"] == 6
    g = _graph(ir)
    assert len(list(g.subjects(RDF_TYPE, OWL.DatatypeProperty))) == 30
    assert ontology_shacl._validate_shacl(g)["targets"] == 6


@pytest.mark.parametrize("table,kind", [("dim_production_line","object"),("dim_downtime_reason","ice"),
                                        ("dws_production_daily","ice"),("fact_downtime","event")])
def test_english_industrial_noun_head(table,kind):
    import content_quality
    assert content_quality.normalize_kind("object",name=table,table=table)[0] == kind
