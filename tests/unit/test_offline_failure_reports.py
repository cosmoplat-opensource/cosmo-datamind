"""Offline demonstrations must report inconsistent artifacts and release failed reservations."""

from threading import BoundedSemaphore
from unittest.mock import Mock

import pytest
from rdflib import Graph

from domain_runs import offline_demo as storage_demo
from domain_runs import robotics_task_demo as dialogue
from domains.robotics import offline_demo as demo
from tests.robotics_support import SOURCE, MODELS, FIXTURES


@pytest.mark.parametrize(
    ("fault", "expected"),
    [
        ("source", "构建期间"),
        ("modified", "运行期间"),
        ("xml", "生成 XML"),
        ("empty", "实际缺口"),
        ("accepted", "unexpected_acceptance"),
        ("status", "unexpected_status"),
    ],
)
def test_offline_report_detects_unexpected_success(tmp_path, monkeypatch, fault, expected):
    supplement = tmp_path / "supplement.json"
    supplement.write_bytes((FIXTURES / "demo_supplement.json").read_bytes())
    graph = demo.importer.build_graph(SOURCE, MODELS)
    monkeypatch.setattr(demo.importer, "build_graph", lambda *a: graph)
    if fault == "source":
        monkeypatch.setattr(demo, "value", lambda *a: "changed")

    def publish(graph, path, mode):
        path.write_bytes(b"snapshot")

    def load(path, mode):
        return {"graph": Graph(), "validation": {"ontology_sha256": demo.digest(path)}}

    def generate(loaded, task, mode, output_dir):
        if fault == "modified":
            supplement.write_text("{}")
        if fault == "xml":
            (output_dir / "unexpected.xml").touch()
        return {
            "status": "generated" if fault == "status" else "needs_information",
            "issues": [] if fault in {"empty", "status"} else [{"code": "missing"}],
        }

    monkeypatch.setattr(demo.publisher, "publish_ontology", publish)
    monkeypatch.setattr(demo.consumer, "load_ontology", load)
    monkeypatch.setattr(demo.generation, "generate_task", generate)
    case = "invalid-contract" if fault == "accepted" else "real-missing-evidence"
    row = demo.run_case(case, tmp_path / "case", source=SOURCE, models=MODELS, supplement=supplement)
    (issue,) = row["issues"]
    assert not row["passed"] and (expected == issue["code"] or expected in issue["message"])


@pytest.mark.parametrize(
    ("fault", "expected"),
    [("count", "唯一候选"), ("issues", "缺少问题报告"), ("payload", "改写"), ("status", "unexpected_status")],
)
def test_storage_report_checks_candidate_and_immutable_version(tmp_path, monkeypatch, fault, expected):
    assets, runs = Mock(), Mock()
    original = Graph().serialize(format="xml", encoding="utf-8")
    assets.read_payload.side_effect = [original, b"new" if fault == "payload" else original]
    assets.add_version.return_value = {"version_id": "later"}
    runs.artifacts.return_value = []
    case = "real-missing-evidence" if fault in ("issues", "payload") else "demo-success"
    run = {
        "run_id": "run",
        "result": {
            "status": "generated" if fault == "count" else "needs_information",
            "issues": [{"code": "missing"}] if fault == "payload" else [],
        },
    }
    version = {"version_id": "initial", "source_asset_ids": [], "metadata": {}}
    monkeypatch.setattr(storage_demo, "AssetStore", lambda root: assets)
    monkeypatch.setattr(storage_demo, "RunStore", lambda root: runs)
    monkeypatch.setattr(
        storage_demo, "_build_version", lambda *a, **kw: ({"ontology_id": "a"}, version, {}, "demo", {})
    )
    monkeypatch.setattr(storage_demo, "generate_from_version", lambda *a, **kw: run)
    row = storage_demo._run_case(tmp_path / "store", case, source=SOURCE, models=MODELS, supplement=None)
    (issue,) = row["issues"]
    assert not row["passed"] and (expected == issue["code"] or expected in issue["message"])


def test_failed_demo_can_be_retried_with_same_id(tmp_path, monkeypatch):
    service = dialogue.TaskService(tmp_path, generation_policy="offline")
    slots = BoundedSemaphore(1)
    monkeypatch.setattr(dialogue, "packaged_demo", Mock(side_effect=OSError("unavailable")))
    for _ in range(2):
        with pytest.raises(OSError, match="unavailable"):
            dialogue.start_demo(service, request_id="retry", slots=slots)
    assert slots.acquire(blocking=False)


@pytest.mark.parametrize(("status", "expected"), [("error", "未到达"), ("needs_information", "未定义")])
def test_task_example_has_no_implicit_answer(tmp_path, monkeypatch, status, expected):
    monkeypatch.setattr(dialogue, "build_example", lambda *a, **kw: {"ontology_id": "oid", "version_id": "vid"})
    service = Mock()
    service.start.return_value = {"session_id": "id", "revision": 0}
    service.message.return_value = {"status": status, "gaps": [{"id": "id", "kind": "new_gap"}]}
    monkeypatch.setattr(dialogue, "TaskService", lambda *a, **kw: service)
    with pytest.raises(ValueError, match=expected):
        dialogue.run_demo(case="complete-information", output=tmp_path / "run")
    service.complete.assert_not_called()
