"""Reference integrity, idempotent imports and evidence checks on stored versions."""

import json
from unittest.mock import Mock

import pytest
from rdflib import Graph, Literal

from domain_runs import RunStore, robotics
from domain_runs.robotics_task_service import TaskService, TaskError
from domains.robotics import consumer, grounding
from ontology_assets.governance import GovernanceService, GovernanceError
from ontology_assets.robotics_offline import OfflineAssets
from tests.robotics_generation_support import task
from tests.robotics_governance_support import actual_build, setup
from tests.robotics_support import S, FIXTURES


def test_reimport_reuses_only_valid_files_and_active_versions(tmp_path, monkeypatch):
    from tests.unit.test_asset_lifecycle import apply
    from ontology_assets.lifecycle import LifecycleService

    api = TaskService(tmp_path)
    raw = (FIXTURES / "owl/agent_real.owl").read_bytes()
    monkeypatch.setattr(consumer, "load_ontology_bytes", lambda *a, **kw: {})

    def register(request):
        return api.import_owl(content=raw, name="装配本体", mode="real", request_id=request)

    first = register("a")
    assert register("a") == register("b") == first
    oid, vid = first["ontology_id"], first["version_id"]
    original = api.assets.get_version(oid, vid)
    source = api.assets.get_source(original["source_asset_ids"][0])
    apply(LifecycleService(tmp_path), oid)
    (tmp_path / source["path"]).write_bytes(b"corrupt")
    new = register("c")
    assert new["ontology_id"] != oid
    imported = api.assets.get_version(new["ontology_id"], new["version_id"])
    assert imported["source_asset_ids"] != original["source_asset_ids"]
    assert api.assets.read_source(imported["source_asset_ids"][0]) == raw
    (tmp_path / imported["path"]).write_bytes(b"corrupt")
    recovered = register("d")
    assert recovered != new
    assert api.assets.read_payload(recovered["ontology_id"], recovered["version_id"]) == raw
    (tmp_path / api.assets.get_source(imported["source_asset_ids"][0])["path"]).unlink()
    assert register("e") != recovered
    with pytest.raises(TaskError) as caught:
        api.start(ontology_id=new["ontology_id"], version_id="missing", mode="real", request_id="unknown")
    assert caught.value.code == "not_found"


def test_missing_task_reference_is_not_a_blank_task(tmp_path):
    from application_contracts.adapters import Resolver, ContractError
    from tests.robotics_task_support import start

    root, assets, oid, version = setup(tmp_path)
    service = TaskService(root, generation_policy="offline")
    resolver = Resolver(root)

    def resolve(session_id):
        ref = {"ontology_id": oid, "version_id": version["version_id"]}
        return resolver.resolve(
            entrypoint="robotics.pick_place",
            asset_refs=[ref],
            context={"mode": "real", "task_ref": {"session_id": session_id}},
        )

    with pytest.raises(ContractError) as caught:
        resolve("missing")
    assert caught.value.code == "not_found"
    state = start(service, version)
    assert resolve(state["session_id"])["task"] is None


def test_evidence_attachments_preserve_digest_and_review_scope(tmp_path):
    root, assets, oid, version = setup(tmp_path)
    service = GovernanceService(root)
    blob = b"report"
    damaged = assets.put_source(blob, role="evidence", media_type="text/plain")
    (root / damaged["path"]).unlink()
    source = service.register_source(oid, blob, "text/plain")
    assert source["source_asset_id"] != damaged["source_asset_id"]
    graph = Graph()
    graph.add((S.TestEvidence, S.evidenceSourceId, Literal(source["source_asset_id"])))
    with service._atomic() as conn:
        with pytest.raises(ValueError, match="固定摘要"):
            service._check_evidence_attachments(conn, graph, S.TestEvidence)
        snap = {"source_asset_id": source["source_asset_id"], "sha256": "d" * 64}
        graph.add((S.TestEvidence, S.evidenceSourceSnapshot, Literal(json.dumps(snap))))
        with pytest.raises(GovernanceError, match="审核范围"):
            service._check_evidence_attachments(conn, graph, S.TestEvidence)
        with pytest.raises(GovernanceError, match="策略"):
            service._graph(conn, {**version, "metadata": {"evidence_policy": "declared"}})


def test_offline_report_checks_origin_and_run_result(tmp_path, monkeypatch):
    version, run = actual_build(tmp_path)
    reader = OfflineAssets(tmp_path)
    oid, meta = version["ontology_id"], version["metadata"]
    with pytest.raises(ValueError, match="来源"):
        reader._verified_build("foreign", meta, include_files=True)
    with monkeypatch.context() as patch:
        patch.setattr(RunStore, "get_run", lambda *a: {**run, "result": {}})
        with pytest.raises(ValueError):
            reader._verified_build(oid, meta, include_files=True)
    with monkeypatch.context() as patch:
        patch.setattr(reader.assets, "read_payload", lambda *a: b"<!DOCTYPE>")
        with pytest.raises(ValueError):
            reader._load(oid, version["version_id"])


@pytest.mark.parametrize("status", ["generated", "error"])
def test_candidate_path_must_belong_to_this_generation(tmp_path, monkeypatch, status):
    root, assets, oid, version = setup(tmp_path)
    graph = Graph().parse(data=assets.read_payload(oid, version["version_id"]), format="xml")
    context = {"graph": graph, "validation": {"validation_shapes_sha256": "a" * 64}}
    result = {"candidate_written": True, "candidate_path": str(tmp_path / "foreign.xml"), "status": status}
    monkeypatch.setattr(robotics.generation, "generate_task", lambda *args, **kw: result)
    run = robotics._generate(
        root, assets, context, oid, version["version_id"], task(), "real", {"namespace": "test", "id": "one"}
    )
    assert run["result"]["issues"][0]["code"] == "generation_error"
    assert not any(a["kind"] == "candidate" for a in RunStore(root).artifacts(run["run_id"]))


def test_revoked_evidence_removes_generated_candidate_before_commit(tmp_path, monkeypatch):
    from tests.run_support import components

    root, _, oid, version = setup(tmp_path)
    runs = RunStore(root)
    run = runs.create_run(
        ontology_id=oid,
        version_id=version["version_id"],
        operation="generate_bt",
        task=task(),
        mode="real",
        components=components(),
        session_ref={"namespace": "test", "id": "one"},
    )
    runs.start(run["run_id"])
    monkeypatch.setattr(
        grounding, "resolve_request", Mock(return_value={"issues": [{"code": "revoked", "message": "已撤销"}]})
    )
    result = {"status": "generated", "candidate_written": True, "execution_readiness": "not_verified", "issues": []}
    artifacts = [
        {"kind": "candidate"},
        {"name": "validation.json", "media_type": "application/json", "kind": "validation"},
    ]
    final = robotics._finish_governed(runs, run["run_id"], {"graph": Graph()}, result, artifacts)
    assert final["result"]["status"] == "needs_information" and not final["result"]["candidate_written"]
    assert {a["kind"] for a in runs.artifacts(run["run_id"])} == {"validation", "manifest"}
