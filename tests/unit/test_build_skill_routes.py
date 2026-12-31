"""Skill storage, comparison and graph history over an isolated workspace."""

import io
import json
import threading
from pathlib import Path

import pytest
import bp_skills
import server
import srv_build_proposals
import srv_graph_store
from tests.patching import patch_everywhere


@pytest.fixture
def client(tmp_path, monkeypatch):
    patch_everywhere(monkeypatch, "WORK", str(tmp_path))
    monkeypatch.setattr(bp_skills, "WORK", str(tmp_path))
    monkeypatch.setattr(bp_skills, "_BUILD_SKILL_D", str(tmp_path / "skills"))
    monkeypatch.setattr(bp_skills, "_SKILL_TOMB_F", str(tmp_path / "hidden.json"))
    monkeypatch.setattr(bp_skills, "_SKILL_CMP_F", str(tmp_path / "comparison.json"))
    monkeypatch.setattr(
        bp_skills, "builtin_skill_entries", lambda: [{"name": "standard", "description": "标准", "runnable": False}]
    )
    monkeypatch.setattr(bp_skills, "builtin_skill_dir", lambda name: None)
    monkeypatch.setattr(bp_skills, "SKILL_CMP_JOB", {"running": False})
    return server.app.test_client()


def test_skill_storage_limits_and_reactivation(client, tmp_path):
    url = "/api/build/skill/"
    assert client.get(url + "missing").status_code == 404
    assert client.get(url + "bad.name").status_code == 400
    for action in ("delete", "restore"):
        assert client.post(url + action, json={"name": "bad.name"}).status_code == 400
    assert client.post(url + "delete", json={"name": "missing"}).status_code == 404

    def save(content):
        return client.post(url + "save", json={"name": "standard", "content": content})

    for bad in (" ", "s" * 200001):
        assert save(bad).status_code == 400
    assert not (tmp_path / "skills").exists()
    assert client.get("/api/build/skills").json[0]["name"] == "standard"
    assert client.post(url + "delete", json={"name": "standard"}).json["restorable"]
    assert save("使用行业口径").json["hint"]
    assert client.get(url + "standard").json["content"] == "使用行业口径"
    assert not bp_skills.skill_tombs()


def test_bulk_upload_registers_text_and_skips_unwritable_files(client, tmp_path, monkeypatch):
    original = bp_skills._atomic_bytes

    def write(path, data):
        if str(path).endswith("failed.md"):
            raise OSError("quota")
        original(path, data)

    monkeypatch.setattr(bp_skills, "_atomic_bytes", write)
    files = [(io.BytesIO("口径".encode()), name) for name in ("note.txt", "info.ini", "failed.md")]
    response = client.post("/api/build/skill/upload", data={"files": files})
    assert response.json["saved"] == ["note.txt", "info.md"]
    assert client.get("/api/build/skill/note").json["content"] == "口径"
    assert {r["name"] for r in client.get("/api/build/skills").json} == {"standard", "info", "note"}
    bp_skills._skill_tombs_save({"info"})
    assert "info" not in {r["name"] for r in client.get("/api/build/skills").json}


def test_from_graph_preserves_builtin_definition(client, monkeypatch):
    url = "/api/build/skill/from_graph"
    ir = {"scenario": "采购", "objects": [{"name": "order", "kind": "object"}]}
    patch_everywhere(monkeypatch, "load_ir_edited", lambda key: ir)
    assert client.post(url, json={"graph": "../x"}).status_code == 400
    for bad in ("bad.name", "standard"):
        assert client.post(url, json={"graph": "sales", "name": bad}).status_code == 400
    assert client.post(url, json={"graph": "sales", "name": "orders"}).status_code == 200


def test_comparison_keeps_successful_arm_and_reports_failed_arm(client, tmp_path, monkeypatch):
    url = "/api/build/skill_compare"
    assert client.get(url + "/results").json["empty"]
    assert client.post(url, json={"skills_a": ["missing"]}).status_code == 400
    assert client.post(url, json={"skills_b": 42}).status_code == 400
    started, release, done = threading.Event(), threading.Event(), threading.Event()

    def gather(db):
        started.set()
        assert release.wait(10)
        return {"schema": "sales"}

    original = bp_skills._run_skill_compare

    def run(*args):
        try:
            original(*args)
        finally:
            done.set()

    monkeypatch.setattr(bp_skills, "_run_skill_compare", run)
    patch_everywhere(monkeypatch, "_gather_evidence", gather)
    patch_everywhere(monkeypatch, "_llm_extract_ontology", lambda q, ev, skills: {"objects": [{"name": "sale", "definition": "订单"}]} if skills else None,
    )
    monkeypatch.setattr(server, "_adjudicate_ir", lambda db, name, extracted, ev: extracted)
    try:
        assert client.post(url, json={"skills_a": ["standard"]}).status_code == 202
        assert started.wait(5)
        assert client.post(url, json={}).status_code == 409
    finally:
        release.set()
        assert done.wait(10)
    first, second = client.get(url + "/results").json["arms"]
    assert first["ok"] and first["stats"]["def_coverage"] == 100
    assert (tmp_path / (first["key"] + ".json")).is_file()
    assert not second["ok"] and "key" not in second
    assert client.get(url + "/status").json["running"] is False


def test_graph_history_supports_legacy_scenarios_and_links(client, tmp_path):
    url = "/api/build/history/"
    assert client.get(url + "demo").status_code == 400
    assert client.get(url + "built_none").status_code == 404
    data = {
        "objects": [{"name": "sale"}],
        "links": [{"source": "s", "target": "t"}],
        "scenario": "销售",
        "build_history": [None, {"round": 2, "source": {"name": "订单"}, "merge": {"objects_added": 2}}],
    }
    (tmp_path / "built_sales.json").write_text(json.dumps(data))
    result = client.get(url + "built_sales").json
    assert result["name"] == "销售" and result["relations"] == 1
    assert len(result["rounds"]) == 1 and result["rounds"][0]["merged"]["objects_added"] == 2


def test_invalid_publication_never_persists_changes(client, monkeypatch):
    patch_everywhere(monkeypatch, "load_ir", lambda key: None)
    for graph, status in (("../x", 400), ("built_missing", 404)):
        assert client.get("/api/ont/release", query_string={"graph": graph}).status_code == status
        assert (
            client.post(
                "/api/ont/release", json={"graph": graph, "action": "withdraw", "reviewer": "复核员"}
            ).status_code
            == status
        )
    assert client.post("/api/ont/release", json={"graph": "sales", "action": "x"}).status_code == 400


def test_build_list_skips_unavailable_or_unrelated_graphs(client, monkeypatch, tmp_path):
    import asset_lifecycle

    for key in ("hidden", "empty", "unrelated", "legacy"):
        (tmp_path / f"built_{key}.json").write_text("{}")
    graph = {"objects": [{"name": "现场", "table": "lines"}], "scenario": "车间"}
    monkeypatch.setattr(asset_lifecycle, "deleted", lambda host, key: key == "built_hidden")
    patch_everywhere(monkeypatch, "load_ir_edited", lambda k: None if k == "built_empty" else dict(graph, key=k))
    monkeypatch.setattr(server, "_source_graph_path", lambda ir: "/local" if ir["key"] == "built_legacy" else "/other")
    monkeypatch.setattr(server, "_active_db", lambda: "/local")
    monkeypatch.setattr(server, "_active_source", lambda: {"id": "local"})
    monkeypatch.setattr(server, "_release_state", lambda *a: {})
    result = client.get("/api/build/built")
    assert result.status_code == 200 and [item["name"] for item in result.json] == ["车间"]


def test_revision_cache_excludes_pinned_history_and_logical_delete_keeps_file(client, monkeypatch, tmp_path):
    import asset_lifecycle

    key = "built_previous"
    path = tmp_path / (key + ".json")
    path.write_text('{"objects":[]}')
    monkeypatch.setattr(server, "_REV_CACHE", dict.fromkeys(range(201)))
    token = srv_graph_store._IR_PIN.set({key: 0})
    try:
        revision = server._graph_revision(key)
        assert key not in server._REV_CACHE
    finally:
        srv_graph_store._IR_PIN.reset(token)
    assert server._graph_revision(key) == revision and list(server._REV_CACHE) == [key]
    monkeypatch.setattr(asset_lifecycle, "legacy_delete", lambda *a: {"deleted": True})
    assert client.post("/api/build/delete", json={"key": key}).json["deleted"] and path.exists()


def test_custom_injection_unreadable_skill_and_failed_worker_start(client, tmp_path, monkeypatch):
    from unittest.mock import Mock

    directory = tmp_path / "skills"
    directory.mkdir(exist_ok=True)
    file = directory / "limits.md"
    file.write_text("核对字段含义")
    assert "核对字段含义" in srv_build_proposals._skill_method_text(["limits"])
    file.unlink()
    monkeypatch.setattr(bp_skills, "custom_skill_path", lambda n: str(file))
    assert not srv_build_proposals._skill_method_text(["limits"])
    monkeypatch.setattr(bp_skills.threading.Thread, "start", Mock(side_effect=RuntimeError("thread unavailable")))
    with (
        server.app.test_request_context("/api/build/skill_compare", json={"skills_a": ["standard"]}),
        pytest.raises(RuntimeError),
    ):
        bp_skills.skill_compare_run()
    assert not bp_skills.SKILL_CMP_JOB["running"]


def test_skill_removed_during_listing_retains_builtin_fallback(client, tmp_path, monkeypatch):
    monkeypatch.setattr(bp_skills, "custom_skill_names", lambda: {"removed", "orphan"})
    monkeypatch.setattr(
        bp_skills, "custom_skill_path", lambda name: None if name == "removed" else str(tmp_path / "gone")
    )
    skills = {s["name"]: s for s in client.get("/api/build/skills").json}
    assert skills["standard"]["desc"] == "标准" and "removed" not in skills
    result = client.get("/api/build/skill/orphan")
    assert result.status_code == 500 and str(tmp_path) not in result.text
    patch_everywhere(monkeypatch, "load_ir_edited", lambda key: None)
    assert client.post("/api/build/skill/from_graph", json={"graph": "absent"}).status_code == 404


def test_builtin_skills_carry_an_english_summary():
    """英文界面显示技能自带的英文摘要;改写过的内置技能只用改写版里的说明。"""
    listed = {s["name"]: s for s in server.app.test_client().get("/api/build/skills").json if s["builtin"] and not s.get("hidden")}
    for path in (Path(server.HERE) / "skills_seed").glob("*/SKILL.md"):
        entry = listed[path.parent.name]
        assert entry["desc_en"] and entry["desc_en"].isascii(), path.parent.name
        assert entry["desc"] and not entry["desc"].isascii(), path.parent.name
