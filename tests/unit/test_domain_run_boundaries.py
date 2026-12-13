"""Run submission, worker recovery and read-only validation of stored results."""

import json
import sqlite3
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from domain_runs import contracts, offline_demo
from domain_runs.build_service import BuildService, BuildRequestError, submission_fingerprint
from domain_runs.design_executor import DesignExecutor
from domain_runs.executor import BuildExecutor
from domain_runs.verification import verify_storage
from tests.run_support import complete, outputs, result, setup_run
from tests.robotics_design_support import inputs


def test_build_and_worker_limits(tmp_path):
    for cls, options in [
        (BuildService, {"max_pending": 0}),
        (BuildService, {"file_limit_bytes": True}),
        (BuildExecutor, {"timeout_seconds": True}),
        (BuildExecutor, {"poll_interval": 0}),
    ]:
        with pytest.raises(ValueError):
            cls(tmp_path, **options)
    for changes in (
        {"name": "x" * 257},
        {"sources": []},
        {"sources": {"node_models": {}, "behavior_tree": {}}},
        {"description": False},
    ):
        with pytest.raises(BuildRequestError) as caught:
            submission_fingerprint(**inputs(**changes), file_limit_bytes=10**7)
        assert caught.value.code == "invalid_request"


def test_nonserializable_components_and_invalid_artifacts():
    for invalid in (None, {}, {"model": float("nan")}):
        with pytest.raises(ValueError):
            contracts.components(invalid)
    candidate = outputs()[0]
    for invalid in (None, [{}], [dict(candidate, kind="manifest")], [dict(candidate, content=b"")], [candidate]):
        with pytest.raises(ValueError):
            contracts.completion(result(), invalid)


def test_executor_recovers_after_worker_failure(tmp_path, monkeypatch):
    worker = BuildExecutor(tmp_path)
    worker.runs = Mock()
    worker.runs.claim_build.return_value = {"run_id": "active"}

    def fail(run_id):
        worker._stop.set()
        raise RuntimeError("worker interrupted")

    monkeypatch.setattr(worker, "_compute", fail)
    worker._serve()
    assert not worker.is_owner
    worker.runs.interrupt_build.assert_called_once_with("active")
    worker._commit("bad", {})
    assert worker.runs.finish_build.call_args.kwargs["result"]["issues"][0]["code"] == "invalid_build_result"
    worker._thread = Mock()
    worker._thread.is_alive.return_value = True
    worker.start()
    with pytest.raises(RuntimeError):
        worker.stop()


def test_design_executor_restores_adaptation_and_services_both_queues(tmp_path):
    worker = DesignExecutor(tmp_path)
    worker.stop()
    worker.serve()
    worker.stop_event.clear()
    design, app = Mock(), Mock()
    worker.service, worker.application = design, app
    app.runs.recover_interrupted.return_value = ["old"]
    app.runs.get_run.return_value = {"session_ref": {"id": "session"}}
    app._atomic.return_value = nullcontext("conn")
    app._get.return_value = {"status": "running", "revision": 4}
    design.claim_next.side_effect = [{"run_id": "first"}, None]
    app.claim_next.return_value = {"run_id": "second"}
    app.execute.side_effect = lambda _: worker.stop_event.set()
    worker.start()
    try:
        assert worker.stop_event.wait(3)
    finally:
        worker.stop()
    app._put.assert_called_once_with("conn", {"status": "interrupted", "revision": 5})
    design.execute.assert_called_once_with("first")
    app.execute.assert_called_once_with("second")


def test_interruption_demo_requires_one_idempotent_recovery(tmp_path, monkeypatch, capsys):
    root, _, runs, run, _ = setup_run(tmp_path)
    rid = run["run_id"]
    with pytest.raises(ValueError):
        offline_demo.process_worker("recover", root, rid)

    def stop(code):
        raise SystemExit(code)

    monkeypatch.setattr(offline_demo.os, "_exit", stop)
    with pytest.raises(SystemExit) as caught:
        offline_demo.process_worker("crash", root, rid)
    assert caught.value.code == 23
    assert json.loads(capsys.readouterr().out)["run_id"] == rid and runs.get_run(rid)["status"] == "running"
    monkeypatch.setattr(type(runs), "recover_interrupted", lambda self: [])
    with pytest.raises(ValueError):
        offline_demo.process_worker("recover", root, rid)


@pytest.mark.parametrize("change", ["unexpected_size", "missing_manifest", "changed_name"])
def test_manifest_requires_exact_recorded_artifacts(tmp_path, change):
    root, _, runs, run, _ = setup_run(tmp_path)
    rid = run["run_id"]
    complete(runs, run)
    with sqlite3.connect(root / "domain.sqlite3") as con:
        if change == "unexpected_size":
            con.execute("UPDATE run_artifacts SET byte_size=byte_size+1 WHERE kind='manifest'")
        elif change == "missing_manifest":
            con.execute("DELETE FROM run_artifacts WHERE kind='manifest'")
        else:
            con.execute("UPDATE run_artifacts SET name='changed.xml' WHERE kind='candidate'")
    with pytest.raises(ValueError):
        runs.manifest(rid)
    with pytest.raises(ValueError):
        verify_storage(root)


def test_inconsistent_history_is_reported_read_only(tmp_path, monkeypatch):
    root, _, runs, run, _ = setup_run(tmp_path)
    assert verify_storage(root)["passed"]
    for events in ([], [{"seq": 2, "kind": "state", "payload": {"status": "queued"}}]):
        with monkeypatch.context() as patch:
            patch.setattr(type(runs), "events", lambda self, rid, events=events: events)
            with pytest.raises(ValueError):
                verify_storage(root)
    with monkeypatch.context() as patch:
        patch.setattr(type(runs), "artifacts", lambda self, rid: [{"kind": "candidate"}])
        with pytest.raises(ValueError):
            verify_storage(root)
    complete(runs, run)
    assert verify_storage(root)["passed"]
    original = type(runs).artifacts
    monkeypatch.setattr(
        type(runs), "artifacts", lambda self, rid: [item for item in original(self, rid) if item["kind"] != "candidate"]
    )
    with pytest.raises(ValueError):
        verify_storage(root)


@pytest.mark.parametrize("table", ["sources", "versions"])
def test_mismatched_catalog_size_is_not_accepted(tmp_path, table):
    root, *_ = setup_run(tmp_path)
    with sqlite3.connect(root / "domain.sqlite3") as con:
        con.execute(f"update {table} set byte_size=byte_size+1")
    with pytest.raises(ValueError):
        verify_storage(root)


def test_validation_report_must_describe_the_actual_result(tmp_path):
    root, _, runs, _, args = setup_run(tmp_path)
    run = runs.create_run(**dict(args, operation="generate_bt"))
    done = complete(runs, run)
    assert done["result"]["status"] == "generated"
    with pytest.raises(ValueError, match="生成报告"):
        verify_storage(root)


def test_failing_foreign_key_check_is_reported(tmp_path):
    root, *_ = setup_run(tmp_path)
    with sqlite3.connect(root / "domain.sqlite3") as con:
        con.execute("create table refs(id text references assets(ontology_id))")
        con.execute("insert into refs values ('missing')")
    with pytest.raises(ValueError, match="外键"):
        verify_storage(root)


def test_verify_storage_rejects_unregistered_json_source_reference(tmp_path):
    root, _, _, run, _ = setup_run(tmp_path)
    with sqlite3.connect(root / "domain.sqlite3") as db:
        db.execute(
            "update versions set source_asset_ids=? where version_id=?", (json.dumps(["missing"]), run["version_id"])
        )
    with pytest.raises(ValueError, match="来源"):
        verify_storage(root)


def test_snapshot_cross_checks_build_and_pinned_source(tmp_path):
    root, _, runs, run, _ = setup_run(tmp_path)
    for bad in (dict(run, build_input={}), dict(run, ontology_snapshot=dict(run["ontology_snapshot"], sources=[]))):
        with runs.storage.transaction() as conn, pytest.raises(ValueError):
            runs._verify_snapshot(conn, bad)


@pytest.mark.parametrize("alive", [False, True])
def test_worker_disappears_or_ignores_termination(tmp_path, alive):
    executor = BuildExecutor(tmp_path)
    executor._context = Mock()
    reader, writer, child = Mock(), Mock(), Mock()
    executor._context.Pipe.return_value = (reader, writer)
    executor._context.Process.return_value = child
    child.is_alive.return_value = alive
    reader.poll.side_effect = [True] if alive else [False, False]
    reader.recv.side_effect = EOFError
    outcome = executor._compute("worker")
    assert outcome["result"]["issues"][0]["code"] == "worker_crashed"
    assert child.terminate.call_count == child.kill.call_count == int(alive)
    reader.close.assert_called_once()
    child.close.assert_called_once()


def test_failed_executor_lock_never_claims_ownership(tmp_path, monkeypatch):
    executor = BuildExecutor(tmp_path)
    monkeypatch.setattr("domain_runs.executor.confine", Mock(side_effect=PermissionError("denied")))
    executor._serve()
    assert not executor._owner.is_set()
