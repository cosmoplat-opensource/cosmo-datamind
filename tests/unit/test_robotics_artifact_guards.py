"""Invalid RDF, port metadata and generated artifacts are rejected before publication."""

from unittest.mock import Mock

import pytest
from rdflib import Graph, Literal, OWL

from domains.robotics import generation, publisher
from domains.robotics._application_rdf import parse_rdf
from ontology_assets.payloads import validate_payload
from tests.robotics_generation_support import assert_no_candidate, context, task
from tests.robotics_support import S


@pytest.mark.parametrize("raw", [None, b"", b"<!DOCTYPE system>", b"<invalid>", b"\xff"])
def test_invalid_document_is_never_a_robotics_payload(raw):
    with pytest.raises(ValueError):
        parse_rdf(raw)
    with pytest.raises(ValueError):
        validate_payload("robotics", "robotics_rdf", raw)


def test_payload_kinds_and_embedded_imports():
    with pytest.raises(ValueError):
        validate_payload("data", "datamind_ir", b'{"objects":[],"links":[null]}')
    graph = Graph()
    graph.add((S.Entry, OWL.imports, S.Import))
    with pytest.raises(ValueError, match="import"):
        parse_rdf(graph.serialize(format="xml", encoding="utf-8"))


def test_publisher_rejects_ambiguous_port_metadata(tmp_path):
    graph = Graph()
    graph.add((S.Parameter, S.mapsToPort, S.Left))
    graph.add((S.Parameter, S.mapsToPort, S.Right))
    with pytest.raises(ValueError, match="唯一"):
        publisher._normalize_port_metadata(graph)
    graph.remove((S.Parameter, S.mapsToPort, S.Right))
    graph.add((S.Left, S.parameterName, Literal("left")))
    graph.add((S.Parameter, S.parameterName, Literal("right")))
    with pytest.raises(ValueError, match="冲突"):
        publisher._normalize_port_metadata(graph)
    with pytest.raises(ValueError, match="owl"):
        publisher.publish_ontology(graph, tmp_path / "unknown.rdf")


def test_rejected_or_failed_generation_creates_no_file(tmp_path, monkeypatch):
    ctx = context()

    def check(code, purpose="strict"):
        result = generation.generate_task(ctx, task(), mode="demo", output_dir=tmp_path, purpose=purpose)
        assert_no_candidate(result, tmp_path, "needs_information" if code == "missing_configuration" else "error")
        assert result["issues"][0]["code"] == code

    check("invalid_purpose", "missing")
    with monkeypatch.context() as patch:
        patch.setattr(generation, "resolve_request", lambda *a, **kw: {"config": None, "issues": []})
        check("missing_configuration")
    monkeypatch.setattr(generation, "validate_graph", lambda *a, **kw: ({}, None))
    with monkeypatch.context() as patch:
        patch.setattr(generation, "simulate", lambda *a, **kw: {"valid": False, "errors": ["invalid state"]})
        check("validation_error")
    monkeypatch.setattr(generation, "_write_xml", Mock(side_effect=OSError("unavailable")))
    check("artifact_write")


@pytest.mark.parametrize(
    ("role", "raw"),
    [("unknown", b"<root/>"), ("behavior_tree", b"<xml/>"), ("node_models", b"<root><BehaviorTree/></root>")],
)
def test_uploaded_xml_must_match_requested_role(role, raw):
    from domains.robotics.source_admission import validate_source, SourceValidationError

    with pytest.raises(SourceValidationError):
        validate_source(raw, role=role)


def test_projection_checks_immutable_bytes_before_parsing_xml():
    from ontology_assets.detail_view import project
    from ontology_assets.storage import digest

    body = b"<!DOCTYPE xml>"
    with pytest.raises(ValueError, match="版本"):
        project({"payload_kind": "robotics_rdf", "payload_sha256": "bad"}, body)
    with pytest.raises(ValueError, match="声明"):
        project({"payload_kind": "robotics_rdf", "payload_sha256": digest(body)}, body)
