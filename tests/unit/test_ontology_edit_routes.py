"""Ontology editor, session boundary, and streaming adapter contracts."""

import base64
import json
import os
import sys
from types import SimpleNamespace

import pytest
import server
import bp_ontology_chat
import srv_graph_edits
from tests.patching import patch_everywhere


def test_object_and_relation_edit_lifecycle(ir_healthy):
    a, b = ir_healthy["objects"]
    a["candidate"] = True
    ir_healthy["relations"].clear()

    def edit(kind, ref, **params):
        return srv_graph_edits.apply_any(ir_healthy, dict(op=kind, target=ref, params=params, reviewer="销售组"))

    for item in [a, b]:
        edit("confirm", "obj:" + item["id"])
        assert item["confirmed"]
    assert not a["candidate"]
    edit("set_alias", "emp", aliases=["", "员工", "人员", "人员", "employees"])
    assert a["aliases"] == ["人员"]
    rel = "rel:emp->dept"
    edit("add_relation", rel, verb="属于", card="N:1")
    (row,) = ir_healthy["relations"]
    assert row["status"] == "asserted" and row["verb"] == "属于"
    edit("set_card", rel, card="1:1")
    assert row["card"] == "1:1"
    for op, target, params in [
        ("add_relation", "x", {}),
        ("add_relation", "none->dept", {}),
        ("add_relation", "dept->dept", {}),
        ("add_relation", rel, {}),
        ("add_relation", "dept->emp", {"verb": "<"}),
        ("verb", rel, {"verb": ""}),
        ("set_card", rel, {"card": "0:1"}),
        ("confirm", "none", {}),
        ("remove_object", "none", {}),
        ("reject_semantic", "missing", {}),
        ("confirm_semantic", "missing", {}),
        ("confirm_semantic", "semantic:derived:x", {}),
    ]:
        with pytest.raises(ValueError):
            edit(op, target, **params)
    assert ir_healthy["relations"] == [row]
    edit("remove_relation", rel)
    assert not ir_healthy["relations"]


def test_rename_historical_id_does_not_rewrite_graph_keys(monkeypatch):
    ir = {"objects": [{"name": "dept", "id": "old"}], "relations": []}

    def rename(graph, op):
        (obj,) = graph["objects"]
        assert obj["id"] == "old"
        obj.update(cn="组织", evidence="人事部")
        return "部门"

    monkeypatch.setitem(sys.modules, "serve_claw", SimpleNamespace(apply_op=rename))
    patch_everywhere(monkeypatch, "_graph_uses_object_names", lambda graph: True)
    assert srv_graph_edits.apply_any(ir, {"op": "rename", "target": "obj:old"}) == "部门"
    assert ir["objects"] == [dict(name="dept", id="old", cn="组织", evidence="人事部")]
    with pytest.raises(ValueError, match="不存在"):
        srv_graph_edits.apply_any(ir, {"op": "rename", "target": "obj:missing"})


@pytest.fixture
def chat(tmp_path, monkeypatch, runtime_queue, ir_healthy):
    patch_everywhere(monkeypatch, "WORK", str(tmp_path))
    patch_everywhere(monkeypatch, "CHATS_F", str(tmp_path / "chats.json"))
    patch_everywhere(monkeypatch, "load_ir_edited", lambda key: ir_healthy if key == "demo" else None)
    rt, calls = runtime_queue("EDIT_OP:{bad}", 'EDIT_OP:{"op":"confirm"}', TimeoutError("private"))
    patch_everywhere(monkeypatch, "runtime_cached", lambda name: rt)
    return server.app.test_client(), calls


def test_stream_upload_and_edit_suggestion(chat, tmp_path):
    client, calls = chat
    data = {"id": "test", "message": "确认部门", "graph": "demo"}
    r = client.post("/api/ont/chat", json=data)
    assert r.json["suggested_op"] is None
    payload = base64.b64encode("部门".encode()).decode()
    attachments = [{"name": "line.md", "b64": payload}, {"name": "bin.dat", "b64": payload}, None]
    r = client.post("/api/ont/chat/stream", json=dict(data, attachments=attachments))
    events = [json.loads(x[6:]) for x in r.text.splitlines() if x]
    assert events[-1]["suggested_op"] == {"op": "confirm"}
    assert "附件 line.md" in calls[-1][0]
    assert (tmp_path / "chat_uploads/bin.dat").read_bytes() == "部门".encode()
    r = client.post("/api/ont/chat", json=data)
    assert "private" not in r.text and "异常" in r.json["reply"]
    assert client.post("/api/ont/chats/delete", json=data).status_code == 200
    assert client.post("/api/ont/chats/delete", json=data).status_code == 404
    assert client.post("/api/ont/chat", json=dict(data, graph="missing")).status_code == 404


def test_chat_discard_and_engine_selection(chat, tmp_path, monkeypatch):
    client, _ = chat
    monkeypatch.setenv("CLAW_DRIVER", "none")
    assert client.post("/api/ont/runtime", json={"name": "invalid"}).status_code == 400
    import srv_engine
    import store

    saved = tmp_path / "engine.json"
    monkeypatch.setattr(srv_engine, "_ENGINE_STORE", store.JsonStore(str(saved), default={}, mode=0o600))
    srv_engine._RT_CACHE["openai"] = object()
    # 切换运行时与「引擎设置」同一份配置:落盘、设环境变量、清掉已缓存的旧实例
    assert client.post("/api/ont/runtime", json={"name": "openai"}).json["current"] == os.environ["CLAW_DRIVER"]
    assert json.loads(saved.read_text())["driver"] == "openai" and not srv_engine._RT_CACHE
    saved.write_text("{broken")
    monkeypatch.setenv("CLAW_DRIVER", "none")
    blocked = client.post("/api/ont/runtime", json={"name": "openai"})
    assert blocked.status_code == 503 and os.environ["CLAW_DRIVER"] == "none" and saved.read_text() == "{broken"
    # 对话记录损坏:展示时按空处理,但新建会话不得拿空表覆盖它
    (tmp_path / "chats.json").write_text("incomplete")
    assert bp_ontology_chat._chats() == {}
    assert client.post("/api/ont/chats/new", json={"graph": "demo"}).status_code == 503
    assert (tmp_path / "chats.json").read_text() == "incomplete"
    (tmp_path / "chats.json").write_text('\ufeff{}', encoding="utf-8")
    cid = client.post("/api/ont/chats/new", json={"graph": "demo"}).json["id"]

    def delete(*args, **kw):
        bp_ontology_chat._chats_w({})
        return True, "已处理"

    patch_everywhere(monkeypatch, "runtime_cached", lambda name: SimpleNamespace(run_turn=delete))
    assert client.post("/api/ont/chat", json={"id": cid, "message": "员工", "graph": "demo"}).json["discarded"]
    assert not bp_ontology_chat._chats()
    monkeypatch.setitem(sys.modules, "agent_runtime", None)
    assert client.post("/api/ont/runtime", json={}).status_code == 500


def test_invalid_chat_and_edit_requests_are_rejected_before_model_call(chat, monkeypatch):
    client, calls = chat
    for path, data in [
        ("chat", {"graph": "demo"}),
        ("chat", {"message": "查看", "graph": ".."}),
        ("chats/new", {"graph": ".."}),
    ]:
        assert client.post("/api/ont/" + path, json=data).status_code == 400
    assert client.get("/api/ont/chats?graph=..").status_code == 400
    assert client.get("/api/ont/review?graph=missing").status_code == 404
    assert client.post("/api/viz/save", json={"name": "无图表"}).status_code == 400
    for key, code in [("missing", 404), ("..", 400)]:
        assert client.post("/api/build/quality", json={"graph": key}).status_code == code
    monkeypatch.setitem(sys.modules, "serve_claw", SimpleNamespace(ALLOWED_OPS=[]))
    op = {"op": "confirm"}
    for data in (dict(op=op), dict(ops=[op], reviewer="审核人")):
        assert client.post("/api/ont/apply", json=dict(data, graph="missing")).status_code == 404
    assert client.post("/api/ont/apply", json=dict(op={"op": "invalid"}, graph="demo")).status_code == 400
    assert not calls and not srv_graph_edits._reviewed_relations("missing")
    monkeypatch.setitem(sys.modules, "agent_runtime", None)
    assert client.get("/api/ont/runtimes").status_code == 500


def test_stream_preserves_validation_errors_and_masks_internal_detail(chat, monkeypatch):
    client, _ = chat

    def final(message):
        r = client.post("/api/ont/chat/stream", json={"graph": "demo", "message": message})
        return json.loads(r.text.strip().splitlines()[-1][6:])

    assert final("") == {"type": "done", "error": "empty"}

    def broken(key):
        raise OSError("private path")

    patch_everywhere(monkeypatch, "load_ir_edited", broken)
    result = final("查找订单")
    assert result["type"] == "done" and result["error"] and "private" not in str(result)


def test_unavailable_chat_returns_offline_without_a_suggested_operation(chat, monkeypatch):
    client, _ = chat
    patch_everywhere(monkeypatch, "runtime_cached", lambda name: SimpleNamespace(run_turn=lambda *a, **kw: (False, "busy"))
    )
    result = client.post("/api/ont/chat", json={"graph": "demo", "message": "工单"}).json
    assert "离线" in result["reply"] and result["suggested_op"] is None


def test_stream_timeout_reports_progress_and_an_explicit_error(chat, monkeypatch):
    client, _ = chat
    monkeypatch.setattr(server, "_worker_events", lambda *args: iter([("tick", 8), ("done", None, None, True)]))
    r = client.post("/api/ont/chat/stream", json={"graph": "demo", "message": "确认"})
    progress, done = [json.loads(x[6:]) for x in r.text.splitlines() if x][-2:]
    assert "8s" in progress["text"] and "超时" in done["error"]
