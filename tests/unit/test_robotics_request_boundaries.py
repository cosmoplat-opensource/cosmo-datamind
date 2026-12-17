"""HTTP validation, persistence failures and immutable version reads."""

import io
import sqlite3
from unittest.mock import Mock

import pytest
from werkzeug.datastructures import MultiDict

from tests.build_runtime_support import BASE_URL, http_app
from tests.robotics_review_http_support import seed, endpoint, version_endpoint, get, post

TASK = "/api/robotics/tasks/s"
ADAPT = "/api/robotics/application-adaptations/a"


def test_invalid_task_choices_revision_and_import(tmp_path, monkeypatch):
    from domain_runs.robotics_task_service import TaskService

    with http_app(tmp_path) as (_, client, _, root):
        assert get(client, "/api/robotics/task-capabilities").json["enabled"]
        assert get(client, TASK + "/candidate?revision=0&revision=1").status_code == 400
        assert (
            client.post(TASK + "/choices", base_url=BASE_URL, data="{", content_type="application/json").status_code
            == 400
        )
        for fields in [[], [("mode", "offline"), ("mode", "real"), ("request_id", "one"), ("name", "test")]]:
            fields.append(("file", (io.BytesIO(b"invalid"), "input.owl")))
            assert client.post("/api/robotics/imports", base_url=BASE_URL, data=MultiDict(fields)).status_code == 400
        monkeypatch.setattr(TaskService, "choose", Mock(side_effect=sqlite3.OperationalError("internal")))
        response = post(
            client, TASK + "/choices", {"field": "part", "expected_revision": 0, "target": "item", "request_id": "req"}
        )
        assert response.status_code == 503 and "internal" not in response.text


def test_empty_store_is_read_only_when_disabled(tmp_path):
    with http_app(tmp_path, enabled=False) as (_, client, _, root):
        assert get(client, TASK).status_code == 404
        assert not (root / "domain.sqlite3").exists()


def test_adaptation_routes_forward_revisions_and_normalize_errors(tmp_path, monkeypatch):
    from domain_runs.robotics_application_service import ApplicationService
    # 登记记录不存在用 NotFound(KeyError 子类);裸 KeyError 属于程序缺陷,按 500 处理。
    from ontology_assets.storage import NotFound

    with http_app(tmp_path) as (_, client, _, _):
        assert (
            client.post(ADAPT + "/rebase", base_url=BASE_URL, data="{", content_type="application/json").status_code
            == 400
        )
        for op, method, extra, err, status in [
            ("confirm-roles", "confirm_roles", {"bindings": []}, NotFound, 404),
            ("rebase", "rebase", {"asset_ref": {"ontology_id": "ont_x", "version_id": "ver_x"}}, ValueError, 409),
            ("resume-task", "resume_task", {"expected_task_revision": 2}, OSError, 503),
        ]:
            action = Mock(side_effect=err("internal"))
            monkeypatch.setattr(ApplicationService, method, action)
            body = dict(extra, request_id="r", expected_revision=3)
            res = post(client, ADAPT + "/" + op, body)
            assert res.status_code == status and "internal" not in res.text
            action.assert_called_once_with("a", **body)


def test_merge_decisions_are_validated_before_resolution(tmp_path, monkeypatch):
    with http_app(tmp_path) as (_, client, runtime, root):
        _, oid, version = seed(root)
        monkeypatch.setattr(runtime, "guards", {})
        ref = {key: version[key] for key in ("ontology_id", "version_id", "payload_sha256")}
        inputs = dict(
            base=ref, current=ref, incoming=ref, expected_head_version_id=ref["version_id"], expected_revision=0
        )
        body = dict(actor="审核人", reason="合并", request_id="req", merge_token="0" * 64, inputs=inputs)
        path = endpoint(oid, "merges")
        for value in ([], {"label": {"choice": "left", "extra": 1}}):
            assert post(client, path, dict(body, decisions=value)).status_code == 400
        assert client.post(path, base_url=BASE_URL, data="{", content_type="application/json").status_code == 400
        assert get(client, version_endpoint(oid, version, "views/unknown")).status_code == 400


@pytest.mark.parametrize("kind", ["design", "application"])
def test_damaged_version_cannot_be_rendered_or_downloaded(tmp_path, monkeypatch, kind):
    from ontology_assets import AssetStore, robotics_application, robotics_design

    with http_app(tmp_path) as (_, client, _, root):
        _, oid, version = seed(root)
        original = AssetStore.get_version

        def read(self, *args, **kwargs):
            record = original(self, *args, **kwargs)
            record["metadata"]["design_contract"] = True
            return record

        monkeypatch.setattr(AssetStore, "get_version", read)
        monkeypatch.setattr(robotics_application, "is_application", lambda item: kind == "application")
        cls = robotics_application.ApplicationAssets if kind == "application" else robotics_design.DesignAssets
        monkeypatch.setattr(cls, "payload", Mock(side_effect=ValueError("damaged")))
        for path in ("payload", "views/interactive-ontology-graph"):
            response = get(client, version_endpoint(oid, version, path))
            assert response.status_code == 409 and "damaged" not in response.text


def test_run_download_checks_its_kind_and_owning_asset_version(tmp_path, monkeypatch):
    from domain_runs import RunStore
    from ontology_assets import AssetStore
    from tests.robotics_application_integration_support import adapted

    with http_app(tmp_path) as (_, client, _, root):
        _, _, state = adapted(root)
        rid = state["run_id"]
        runs = RunStore(root)
        item = runs.artifacts(rid)[0]
        aid = item["artifact_id"]
        path = f"/api/domain-runs/{rid}/artifacts/{aid}"
        assert runs.verify_artifact(rid, aid) == item["byte_size"]
        assert get(client, path).data == runs.read_artifact(rid, aid)
        with monkeypatch.context() as patch:
            patch.setattr(RunStore, "get_run", lambda *args: {"operation": "generate_bt"})
            assert get(client, path).status_code == 404
        version = AssetStore(root).get_version(**state["output_asset_ref"])
        (root / version["path"]).unlink()
        assert get(client, path).status_code == 409
