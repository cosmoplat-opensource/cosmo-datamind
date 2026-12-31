"""Exercise annotation requests against an isolated graph and inspect persisted evidence."""

import json
import sys
from types import SimpleNamespace

import pytest
import server
import srv_graph_store
from tests.patching import patch_everywhere
import asset_lifecycle


@pytest.fixture
def graph(tmp_path, monkeypatch):
    path = tmp_path / "graph.json"
    monkeypatch.setitem(srv_graph_store.IR_SOURCES, "draft", {"paths": [str(path)]})
    monkeypatch.setattr(
        asset_lifecycle, "base", lambda host, key: json.loads(path.read_text()) if path.exists() else None
    )
    return path


def submit(route="enrich", **payload):
    return server.app.test_client().post("/api/ont/" + route, json={"graph": "draft", **payload})


def test_annotations_never_replace_reviewed_or_out_of_batch_objects(graph, runtime_queue):
    objects = [
        {"name": "dept", "definition": "组织下设的管理单元"},
        {"id": "emp", "tables": ["employees"], "attrs": [{"col": "eid"}]},
        {"name": "post"},
    ]
    graph.write_text(json.dumps({"objects": objects}))
    _, calls = runtime_queue(
        {
            k: {"definition": " 雇用关系中的自然人 ", "example": "张某", "counterExample": "承包商"}
            for k in ("emp", "dept", "post", "extra")
        }
    )
    result = submit(limit=1).json
    assert result["targets"] == result["enriched"] == 1
    assert "employees" in calls[0][0] and "eid" in calls[0][0]
    dept, emp, post = json.loads(graph.read_text())["objects"]
    assert [dept, post] == [objects[0], objects[2]]
    assert emp["definition"] == "雇用关系中的自然人" and emp["isPrimitive"]
    assert emp["definition_status"] == "model_proposed_pending_review"
    assert emp["example"] == "" and emp["example_provenance"]["status"] == "withheld_no_source"
    assert emp["counterexample_status"] == "illustrative_pending_review"
    assert emp["maturity"] == "Provisional"


def test_force_retains_observed_evidence(graph, runtime_queue):
    graph.write_text(
        json.dumps(
            {
                "objects": [
                    {"name": "a", "definition": "旧定义", "example": "A", "example_provenance": {"status": "observed"}}
                ]
            }
        )
    )
    runtime_queue({"a": {"definition": "新定义", "counterExample": {}}})
    assert submit().json["enriched"] == 0
    assert submit(force=True).json["enriched"] == 1
    (item,) = json.loads(graph.read_text())["objects"]
    assert item["definition"] == "新定义" and item["example"] == "A"
    assert "counterexample_status" not in item


@pytest.mark.parametrize(
    "reply", ["invalid", (False, "failed"), {"a": []}, {"a": {"definition": 42}}, {"a": {"definition": " "}}]
)
def test_bad_annotation_does_not_write(graph, runtime_queue, reply):
    raw = '{"objects":[{"name":"a"}]}'
    graph.write_text(raw)
    runtime_queue(reply)
    assert submit().json["enriched"] == 0
    assert graph.read_text() == raw


@pytest.mark.parametrize(
    "key, edge", [("links", dict(source="a", target="b")), ("relations", dict(source_concept="a", target_concept="b"))]
)
def test_verb_validation_is_per_relation(graph, runtime_queue, key, edge):
    graph.write_text(json.dumps({"objects": [{"name": "a"}, {"id": "b"}], key: [edge, edge, edge]}))
    runtime_queue({"bad": "输出", "-1": "输出", "0": "包含", "1": "触发", "2": ["输入"], "4": "归属"})
    data = submit("reground").json
    assert data["annotated"] == 2 and data["mapped"] + data["unmapped"] == 3
    links = json.loads(graph.read_text())[key]
    assert [e.get("verb") for e in links] == ["包含", "触发", None]
    assert all(e["grounding_status"] for e in links)


@pytest.mark.parametrize("route", ["reground", "enrich"])
def test_engine_availability_and_graph_errors(monkeypatch, graph, route):
    patch_everywhere(monkeypatch, "load_ir", lambda key: None)
    for key, status in [("", 400), ("readonly", 400), ("draft", 404)]:
        assert submit(route, graph=key).status_code == status
    graph.write_text('{"version":1}')
    response = submit(route)
    if route == "reground":
        assert response.json["grounded"] == 0
    else:
        assert response.status_code == 404
    graph.write_text('{"objects":[{"name":"a"}],"links":[{"source":"a","target":"b"}]}')
    for engine in (None, SimpleNamespace(available=lambda: [])):
        monkeypatch.setitem(sys.modules, "agent_runtime", engine)
        assert submit(route).status_code == 503
    graph.write_text('{"links":[{"source":"a","target":"b","verb":"参与"}]}')
    assert submit("reground").json["targets"] == 0


@pytest.mark.parametrize("limit", [-1, "invalid", 0])
def test_bad_batch_limit(graph, limit):
    assert submit(limit=limit).status_code == 400
