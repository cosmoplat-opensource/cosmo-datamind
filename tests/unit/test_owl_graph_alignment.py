# -*- coding: utf-8 -*-
"""画布与 RDF/OWL 导出取自同一份图谱,对象、字段、关系和连接键须一致(DR-240)。"""
import json

import pytest

import srv_graph_edits
import ontology_turtle
import graph_view

rdflib = pytest.importorskip("rdflib")
from rdflib.namespace import OWL, RDF, RDFS, XSD  # noqa: E402

DM = rdflib.Namespace("http://datamind.local/ont#")
OWN = rdflib.Namespace("http://datamind.local/ont/built_x#")


def _obj(oid, columns=(), **extra):
    return {"id": oid, "name": str(oid), "table": f"t_{oid}", "attrs": [{"col": c, "type": t} for c, t in columns], **extra}


def _rel(source, target, verb="属于", **extra):
    return {"source": source, "target": target, "verb": verb, "status": "verified",
            "evidence": {"child_key": "customer_id", "parent_key": "id"}, **extra}


def _read(ir):
    return rdflib.Graph().parse(data=ontology_turtle._ir_to_turtle("built_x", ir), format="turtle")


def _relations(g):
    return [p for p in g.subjects(RDF.type, OWL.ObjectProperty) if g.value(p, RDFS.domain)]


def test_shipped_graph_has_the_same_objects_fields_and_keys_in_both_views():
    ir = srv_graph_edits.load_ir_edited("demo")
    view, g = graph_view.ir_to_graph("demo", ir), rdflib.Graph().parse(data=ontology_turtle._ir_to_turtle("demo", ir), format="turtle")
    assert len(list(g.subject_objects(DM.expectedFieldCount))) == len(view["nodes"])
    assert len(list(g.subjects(RDF.type, OWL.DatatypeProperty))) == sum(len(o["attrs"]) for o in ir["objects"])

    def end(relation, side):
        return str(g.value(relation, side)).split("#")[1]
    exported = sorted((end(p, RDFS.domain), end(p, RDFS.range), str(g.value(p, DM.childKey)), str(g.value(p, DM.parentKey)))
                      for p in _relations(g))
    assert exported == sorted((e["s"], e["t"], e["child_key"], e["parent_key"]) for e in view["edges"] if e["usable"])


def test_relations_carry_keys_cardinality_and_role():
    g = _read({"objects": [_obj("order"), _obj("customer")],
               "links": [_rel("order", "customer", role="付款方", card="N:1"),
                         _rel("order", "customer", role="收货方", evidence={"child_key": ["org", "ship_to"], "parent_key": ["org", "id"]})]})
    found = {str(g.value(p, DM.businessRole)): (str(g.value(p, DM.childKey)), str(g.value(p, DM.parentKey)), g.value(p, DM.cardinality))
             for p in _relations(g)}
    assert found == {"付款方": ("customer_id", "id", rdflib.Literal("N:1")), "收货方": ("org, ship_to", "org, id", None)}


def test_unconfirmed_items_stay_marked():
    ir = {"objects": [_obj("order"), _obj("customer", candidate=True), _obj("shop", candidate=True, confirmed=True)],
          "links": [_rel("order", "customer", status="candidate")]}
    g = _read(ir)
    assert list(g.subjects(DM.candidate, rdflib.Literal(True))) == [OWN.customer]
    assert _relations(g) == [] and len(graph_view.ir_to_graph("built_x", ir)["edges"]) == 1
    (note,) = g.objects(None, DM.relationEvidence)
    assert json.loads(note)["child_key"] == "customer_id"


def test_an_object_named_like_another_identifier_keeps_its_own_table_and_columns():
    g = _read({"objects": [_obj("A", [("x", "text")]), {**_obj("B", [("y", "text")]), "name": "A"}], "links": []})
    assert [str(g.value(OWN[n], DM.sourceTable)) for n in "AB"] == ["t_A", "t_B"]
    assert {(str(g.value(p, RDFS.domain))[-1], str(g.value(p, DM.sourceColumn))) for p in g.subjects(RDF.type, OWL.DatatypeProperty)} \
        == {("A", "x"), ("B", "y")}


def test_a_column_never_shares_an_identifier_with_an_object():
    g = _read({"objects": [_obj("plant", [("line", "text")]), _obj("plant_line")], "links": []})
    assert set(g.subjects(RDF.type, OWL.DatatypeProperty)) == {OWN.plant__line}
    assert [str(x) for x in g.objects(OWN.plant_line, RDFS.label)] == ["plant_line"]


def test_numeric_or_missing_identifiers_lose_nothing():
    g = _read({"objects": [_obj(1), _obj(2), {"cn": "班组", "table": "team", "attrs": [{"col": "code"}]}], "links": [_rel(1, 2, None)]})
    (relation,) = _relations(g)
    assert g.value(relation, RDFS.label) == rdflib.Literal("关联", lang="zh")
    assert [str(x) for x in g.objects(None, DM.sourceColumn)] == ["code"]


@pytest.mark.parametrize("source,expected", [
    ("double precision", XSD.decimal), ("int8", XSD.integer), ("int unsigned", XSD.integer), ("number(10,2)", XSD.decimal),
    ("timestamp without time zone", XSD.dateTime), ("timestamptz", XSD.dateTime), ("character varying(9)", XSD.string),
    ("DATE", RDFS.Literal), ("REAL", XSD.decimal), ("", XSD.string)])
def test_database_types_become_standard_types(source, expected):
    g = _read({"objects": [_obj("a", [("c", source)])], "links": []})
    assert g.value(OWN.a_c, RDFS.range) == expected


def test_only_chinese_text_is_tagged_as_chinese():
    g = _read({"objects": [_obj("a", cn="Customer"), _obj("b", cn="客户")], "links": []})
    assert g.value(OWN.a, RDFS.label) == rdflib.Literal("Customer") and g.value(OWN.b, RDFS.label) == rdflib.Literal("客户", lang="zh")


def test_control_characters_do_not_break_the_xml_file():
    g = _read({"objects": [_obj("a", definition="甲\x01乙")], "links": []})
    again = rdflib.Graph().parse(data=g.serialize(format="xml"), format="xml")
    assert rdflib.Literal("甲乙", lang="zh") in set(again.objects())
