"""Public storage rejects invalid bytes, unsupported event transitions and malformed revisions."""

import sqlite3

import pytest

from domain_runs import RunStore
from ontology_assets import AssetStore
from ontology_assets.storage import Storage, digest
from tests.asset_support import add_data, data_bytes


def test_store_creation_and_immutable_bytes(tmp_path):
    with pytest.raises(ValueError):
        Storage("relative")
    with sqlite3.connect(tmp_path / "domain.sqlite3") as con:
        con.execute("create table unrelated (id integer)")
    with pytest.raises(ValueError):
        Storage(tmp_path)
    store = Storage(tmp_path / "isolated")
    payload = b"sample"
    store.write_bytes("sources/blob", payload)
    readonly = Storage(store.root, read_only=True)
    with pytest.raises(ValueError):
        readonly.write_bytes("sources/new", payload)
    for size in (False, -1, 2):
        with pytest.raises(ValueError):
            readonly.verify_file("sources/blob", digest(payload), size, chunk_size=2)


def test_content_validation_precedes_addition(tmp_path):
    store = AssetStore(tmp_path)
    with pytest.raises(ValueError):
        store.create_asset(name=" ", domain="data")
    with pytest.raises(ValueError):
        store.put_source("text", role="evidence", media_type="text/plain")
    asset, base = add_data(store)
    oid = asset["ontology_id"]
    for invalid in ({"metadata": []}, {"source_asset_ids": "sources"}, {"source_asset_ids": [None]}):
        with pytest.raises(ValueError):
            store.add_version(oid, data_bytes(), payload_kind="datamind_ir", **invalid)
    assert store.list_versions(oid) == [base]
    with pytest.raises(ValueError):
        store._robotics_context(base, "real")


def test_invalid_run_operations_and_cursor(tmp_path):
    runs = RunStore(tmp_path)
    with pytest.raises(ValueError):
        runs.events("missing", after=-1)
    with pytest.raises(ValueError):
        runs.append_event("missing", kind="state", payload={})
    for op in ("build_ontology", "design_tbox", "extract_abox"):
        with pytest.raises(ValueError):
            runs.create_run(
                ontology_id="oid", version_id="vid", operation=op, task={}, mode="real", session_ref=None, components={}
            )


def test_application_audit_compares_documents_runs_and_references(tmp_path, monkeypatch):
    from tests.robotics_application_integration_support import adapted, service
    from ontology_assets import robotics_application as app
    from domain_runs import store as runs

    _, _, state = adapted(tmp_path)
    assets = AssetStore(tmp_path)
    ref = state["output_asset_ref"]
    version = assets.get_version(**ref)
    storage = assets.storage
    extra = assets.put_source(b"record", role="operation_record", media_type="text/plain")
    with storage.transaction() as conn:
        records = app.verify_sources(
            storage, conn, {**version, "source_asset_ids": version["source_asset_ids"] + [extra["source_asset_id"]]}
        )
        assert records[-1]["role"] == "operation_record"
        raw, _, doc = app.load(storage, conn, version)
        with pytest.raises(ValueError, match="长度"):
            app.load(storage, conn, {**version, "byte_size": 1})
        with pytest.raises(ValueError, match="固定版本"):
            app.load(storage, conn, {**version, "parent_version_id": "other"})
        with monkeypatch.context() as patch:
            patch.setattr(runs, "_run", lambda *a: {"operation": "unexpected"})
            with pytest.raises(ValueError, match="适配运行"):
                app.load(storage, conn, version)
        with monkeypatch.context() as patch:
            patch.setattr(runs, "_manifest", lambda *a: {})
            with pytest.raises(ValueError, match="清单"):
                app.load(storage, conn, version)
        read = storage.read_bytes
        for replacement, error in [(b"?", "长度"), (b"?" * len(raw), "当前工件")]:

            def read_artifact(path, expected, replacement=replacement):
                return (
                    replacement if path.endswith("/candidate.owl") and path != version["path"] else read(path, expected)
                )

            with monkeypatch.context() as patch:
                patch.setattr(storage, "read_bytes", read_artifact)
                with pytest.raises(ValueError, match=error):
                    app.load(storage, conn, version)
        with monkeypatch.context() as patch:
            patch.setattr(app, "restore_bundle", lambda _: b"?")
            with pytest.raises(ValueError, match="保存校验"):
                app.save(storage, conn, version, doc)
    derived = assets.add_version(
        version["ontology_id"],
        raw,
        payload_kind="robotics_rdf",
        parent_version_id=version["version_id"],
        metadata=version["metadata"],
    )
    assert derived["metadata"]["origin_build_run_id"] == state["run_id"]
    assert "build_run_id" not in derived["metadata"]
    assert service(tmp_path).get(state["adaptation_id"])["status"] == "completed"


def test_publication_requires_consistent_digest_policy_and_mode(tmp_path, monkeypatch):
    from domains.robotics import consumer, evidence
    from tests.robotics_governance_support import setup

    _, assets, oid, version = setup(tmp_path)
    vid = version["version_id"]
    original = assets.read_payload(oid, vid)
    result = {"graph": None, "validation": {"ontology_sha256": "changed"}}

    def load(raw, **kw):
        assert raw == original
        return result

    monkeypatch.setattr(consumer, "load_ontology_bytes", load)
    with pytest.raises(ValueError, match="摘要"):
        assets.publish_version(oid, vid)
    result["validation"]["ontology_sha256"] = version["payload_sha256"]
    monkeypatch.setattr(evidence, "policy", lambda g: None)
    with pytest.raises(ValueError, match="证据契约"):
        assets._robotics_context({**version, "metadata": {"evidence_policy": "v1"}}, "real")
    published = assets.publish_version(oid, vid)
    assert assets.publish_version(oid, vid) == published
    with pytest.raises(ValueError, match="模式"):
        assets.publish_version(oid, vid, mode="demo")


def test_old_catalog_registration_never_commits_unstable_provenance(tmp_path):
    from ontology_assets.legacy import register_legacy

    store = AssetStore(tmp_path)
    valid = {"name": "员工", "key": "emp"}
    for rows in ([valid, valid], [dict(valid, name="")], [valid]):
        versions = iter([0, 1] if len(rows) == 1 else [0, 0])
        with pytest.raises(ValueError):
            register_legacy(
                store,
                enumerate_graphs=lambda rows=rows: rows,
                load_effective=lambda k: {"objects": []},
                provenance=lambda k, versions=versions: {"revision": next(versions)},
            )
        assert store.list_assets() == []


def test_changed_source_snapshot_and_incomplete_build_error(tmp_path):
    from domain_runs import build_contracts

    store = AssetStore(tmp_path)
    ids = [
        store.put_source(b"<root/>", role=role, media_type="application/xml")["source_asset_id"]
        for role in ("behavior_tree", "node_models")
    ]
    with store.storage.transaction() as conn:
        fixed = build_contracts.build_input(
            store.storage, conn, name="test", recipe="bt_xml", profile_id="ur_pick_place", source_asset_ids=ids
        )
        fixed["sources"][0]["byte_size"] = 0
        with pytest.raises(ValueError, match="固定输入"):
            build_contracts.verify_input(store.storage, conn, fixed)
    with pytest.raises(ValueError, match="位置"):
        build_contracts.completion(
            {
                "status": "error",
                "execution_readiness": "not_verified",
                "task_readiness": "not_assessed",
                "issues": [{"code": "missing"}],
            },
            None,
            fixed,
        )


def test_staging_cleans_partial_output_on_failed_flush(tmp_path, monkeypatch):
    import file_publication
    import pytest
    from unittest.mock import Mock

    monkeypatch.setattr(file_publication.os, "fsync", Mock(side_effect=OSError("device is full")))
    with pytest.raises(OSError, match="device is full"):
        with file_publication.staged_bytes(tmp_path, b"partial", prefix=".asset-"):
            pytest.fail("file became visible before fsync")
    assert not list(tmp_path.iterdir())
