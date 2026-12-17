"""Regression coverage for decision-capture wording and malformed action inputs."""
import copy
import io
import json
import sys

from flask import Flask
import pytest

import bp_actions as actions
import mcp_action_server as mcp


def _dispatch(monkeypatch, messages):
    output = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(
        "\n".join(json.dumps(message) for message in messages) + "\n"))
    monkeypatch.setattr(sys, "stdout", output)
    mcp.main()
    return [json.loads(line) for line in output.getvalue().splitlines()]


@pytest.mark.parametrize("method", ["initialize", "tools/call"])
@pytest.mark.parametrize("params", [[], [1], "bad", 1, False, None])
def test_non_object_rpc_params_do_not_end_the_session(monkeypatch, method, params):
    def unexpected(*args, **kwargs):
        pytest.fail("invalid request must not reach a tool or HTTP")

    monkeypatch.setattr(mcp, "call_tool", unexpected)
    replies = _dispatch(monkeypatch, [
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
    ])
    assert replies[0]["error"]["code"] == -32602
    assert replies[1] == {"jsonrpc": "2.0", "id": 2, "result": {}}


@pytest.mark.parametrize("arguments", [[], [1], "bad", 1, False, None])
def test_non_object_tool_arguments_are_rejected_before_dispatch(monkeypatch, arguments):
    monkeypatch.setattr(mcp, "call_tool", lambda *args: pytest.fail("unexpected dispatch"))
    replies = _dispatch(monkeypatch, [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": "invoke_action", "arguments": arguments}},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
    ])
    assert replies[0]["error"]["code"] == -32602
    assert replies[1]["result"] == {}


def test_invalid_notification_is_silent_and_session_continues(monkeypatch):
    assert _dispatch(monkeypatch, [
        {"jsonrpc": "2.0", "method": "initialize", "params": [1]},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
    ]) == [{"jsonrpc": "2.0", "id": 2, "result": {}}]


@pytest.mark.parametrize("arguments", [[], [1], "bad", 1, False, None])
def test_direct_tool_call_rejects_non_object_arguments(monkeypatch, arguments):
    monkeypatch.setattr(mcp, "_http", lambda *args: pytest.fail("unexpected HTTP"))
    text, error = mcp.call_tool("invoke_action", arguments)
    assert error and "对象" in text


@pytest.mark.parametrize("params", [[], [1], "bad", 1, False, None])
def test_mcp_invoke_rejects_non_object_action_params(monkeypatch, params):
    monkeypatch.setattr(mcp, "_http", lambda *args: pytest.fail("unexpected HTTP"))
    text, error = mcp.call_tool("invoke_action", {
        "action_id": "number", "operator": "tester", "params": params})
    assert error and "对象" in text


def test_action_tool_descriptions_state_decision_capture():
    for tool in mcp.TOOLS:
        if tool["name"] in {"list_actions", "invoke_action", "get_action_status"}:
            description = tool["description"]
            assert "决策记录" in description
            assert "写回" in description
            assert "立即执行" not in description
            assert "批准后才生效" not in description


@pytest.mark.parametrize("status", ["pending", "executed"])
def test_invoke_response_does_not_claim_business_execution(monkeypatch, status):
    monkeypatch.setattr(mcp, "_http", lambda *args: ({
        "id": "record", "status": status,
        "execution_mode": "decision_capture", "real_writeback": False}, None))
    text, error = mcp.call_tool("invoke_action", {
        "action_id": "number", "operator": "tester", "params": {"amount": 0}})
    assert not error and status in text
    assert "决策记录" in text and "未写回业务系统" in text
    assert "已执行" not in text and "才会执行" not in text


def test_list_and_status_identify_recorded_effects(monkeypatch):
    monkeypatch.setattr(mcp, "_http", lambda *args: ({
        "types": [{"id": "number", "cn": "金额", "risk": "low", "params": []}],
        "executed": 4, "pending": 1,
        "execution": {"mode": "decision_capture", "real_writeback": False}}, None))
    text, error = mcp.call_tool("list_actions", {})
    assert not error and "已登记 4" in text and "低风险,直接登记" in text
    assert "决策记录" in text and "未写回业务系统" in text
    monkeypatch.setattr(mcp, "_http", lambda *args: ({"items": [{
        "id": "record", "action_cn": "金额", "status": "executed",
        "operator": "tester", "ts": "2026-09-07", "effects": ["请求已记录"],
        "execution_mode": "decision_capture", "real_writeback": False}]}, None))
    text, error = mcp.call_tool("get_action_status", {"id": "record"})
    assert not error and "记录内容:" in text
    assert "决策记录" in text and "未写回业务系统" in text


@pytest.fixture
def action_client(monkeypatch):
    records = []
    types = [{"id": "number", "cn": "数值登记", "risk": "low", "enabled": True,
              "params": [{"name": "amount", "cn": "数值", "type": "number", "required": True}],
              "effects": [{"type": "append_event", "event": "数值已登记"}]}]
    monkeypatch.setattr(actions, "load_action_types", lambda: copy.deepcopy(types))
    monkeypatch.setattr(actions, "load_action_log", lambda: copy.deepcopy(records))

    def save(path, values):
        assert path == actions.ACTION_LOG_F
        records[:] = copy.deepcopy(values)

    monkeypatch.setattr(actions, "_atomic_json", save)
    app = Flask(__name__)
    app.config.update(TESTING=True, PROPAGATE_EXCEPTIONS=False)
    app.register_blueprint(actions.bp_actions)
    return app.test_client(), records


@pytest.mark.parametrize("params", [[], [1], "bad", 1, False, None])
def test_http_invoke_rejects_non_object_params_without_writing(action_client, params):
    client, records = action_client
    response = client.post("/api/action/invoke", json={
        "action_id": "number", "operator": "tester", "params": params})
    assert response.status_code == 400
    assert "对象" in response.get_json()["error"]
    assert records == []


@pytest.mark.parametrize("body", [[], [1], "bad", 1, False, None])
def test_http_invoke_rejects_non_object_body_without_writing(action_client, body):
    client, records = action_client
    response = client.post("/api/action/invoke", data=json.dumps(body), content_type="application/json")
    assert response.status_code == 400
    assert "对象" in response.get_json()["error"]
    assert records == []


@pytest.mark.parametrize("value,expected", [(0, "0"), (0.0, "0.0"), ("0", "0"),
                                           (-2.5, "-2.5"), (" 1e3 ", "1e3")])
def test_http_number_preserves_zero_and_finite_values(action_client, value, expected):
    client, records = action_client
    response = client.post("/api/action/invoke", json={
        "action_id": "number", "operator": "tester", "params": {"amount": value}})
    assert response.status_code == 200
    assert response.get_json()["execution_mode"] == "decision_capture"
    assert response.get_json()["real_writeback"] is False
    assert records[0]["params"]["amount"] == expected


@pytest.mark.parametrize("value", ["NaN", "nan", "Infinity", "+inf", "-Infinity", "1e309",
                                  float("nan"), float("inf"), float("-inf")])
def test_http_non_finite_numbers_are_rejected_without_writing(action_client, value):
    client, records = action_client
    response = client.post("/api/action/invoke", json={
        "action_id": "number", "operator": "tester", "params": {"amount": value}})
    assert response.status_code == 400
    assert "有限" in response.get_json()["error"]
    assert records == []


@pytest.mark.parametrize("value", [True, False, {}, [], "not-a-number"])
def test_http_invalid_numbers_are_rejected_without_writing(action_client, value):
    client, records = action_client
    response = client.post("/api/action/invoke", json={
        "action_id": "number", "operator": "tester", "params": {"amount": value}})
    assert response.status_code == 400
    assert records == []


def test_custom_action_fields_validate_before_save(action_client, monkeypatch):
    c, _ = action_client
    types = []
    monkeypatch.setattr(actions, "load_action_types", lambda: copy.deepcopy(types))

    audit = []

    def store(path, items):
        if path == actions.ACTION_LOG_F:
            audit[:] = items
            return
        assert path == actions.ACTION_TYPES_F
        types[:] = items

    monkeypatch.setattr(actions, "_atomic_json", store)

    def edit(route="", **args):
        return c.post("/api/action/type" + route, json=args)

    for route in ("/delete", "/update"):
        assert edit(route, id="missing").status_code == 404
    for settings in ({"cn": "退货"}, {"creator": "登记员"}):
        assert edit(**settings).status_code == 400

    def unavailable():
        raise OSError("catalog unavailable")

    monkeypatch.setattr(actions, "_table_list_fn", unavailable)
    created = edit(cn="退货", creator="登记员", object_table="orders").json["type"]
    assert types == [created]
    ident = created["id"]
    assert edit("/update", id=ident, params=[{"name": "!!"}]).status_code == 400
    monkeypatch.setattr(actions, "_table_list_fn", lambda: [{"name": "returns"}])
    assert edit("/update", id=ident, object_table="missing").status_code == 400
    assert types == [created]
    fields = {
        "desc": "登记退货",
        "cn": "新增退货",
        "risk": "low",
        "object": "退货单",
        "object_table": "returns",
        "params": [],
    }
    refused = edit("/update", id=ident, effects_note="已受理", **fields)
    assert refused.status_code == 400 and refused.json["code"] == "operator_required"
    assert types == [created] and audit == []
    updated = edit("/update", id=ident, effects_note="已受理", operator="登记员", **fields).json["type"]
    assert audit[0]["kind"] == "definition_change" and audit[0]["operator"] == "登记员"
    assert audit[0]["effects"] == ["风险等级:高风险→低风险(已记录)"]
    assert all(updated[k] == v for k, v in fields.items())
    assert updated["effects"] == [{"type": "append_event", "event": "已受理"}]
    assert types == [updated]


def test_action_review_respects_source_and_preserves_receipt(action_client, monkeypatch):
    client, records = action_client

    def approve(decision):
        return client.post("/api/action/approve", json={"id": "absent", "decision": decision, "approver": "复核员"})

    def resolve():
        return client.post(
            "/api/action/resolve",
            json={"id": "a", "outcome": "executed", "operator": "复核员", "comment": "核对业务单据"},
        )

    assert approve("unknown").status_code == 400
    assert approve("approve").status_code == 404
    assert resolve().status_code == 404
    meta = {"id": "a", "source_path_fp": "other"}
    records.append({**meta, "status": "unknown", "real_writeback": False})
    monkeypatch.setattr(actions, "load_action_types", lambda: [meta])
    monkeypatch.setattr(actions, "_scope_matches", lambda item: False)
    assert resolve().status_code == 409
    assert (
        client.post("/api/action/invoke", json={"action_id": "a", "operator": "登记员", "params": {}}).status_code
        == 409
    )
    monkeypatch.setattr(actions, "_scope_matches", lambda item: True)
    assert resolve().status_code == 200
    assert records[0]["status"] == "executed" and records[0]["real_writeback"] is False


def test_action_input_and_optional_files(tmp_path, monkeypatch):
    import srv_actions as mod

    path = tmp_path / "actions.json"
    monkeypatch.setattr(mod, "ACTION_LOG_F", path)
    monkeypatch.setattr(mod, "ACTION_TYPES_F", path)
    for content in ("{", "{}"):
        path.write_text(content)
        assert mod.load_action_types() == mod.load_action_log() == []
    select = {"name": "station", "type": "select"}
    for params in ([0], {}, [select], [dict(select, options="ab")], [dict(select, options=3)]):
        assert mod.valid_action_params(params) is None
    assert mod.valid_action_params([dict(select, options=[" a ", "", "b"])])[0]["options"] == ["a", "b"]


@pytest.mark.parametrize("change", ["disabled", "changed", "removed", "description"])
def test_pending_approval_uses_requested_definition(action_client, monkeypatch, change):
    client, records = action_client
    definitions = actions.load_action_types()
    definitions[0]["risk"] = "high"
    monkeypatch.setattr(actions, "load_action_types", lambda: copy.deepcopy(definitions))
    response = client.post("/api/action/invoke", json={"action_id":"number","operator":"甲","params":{"amount":1}})
    assert response.status_code == 200 and records[0]["status"] == "pending"
    if change == "removed":
        definitions.clear()
    elif change == "disabled":
        definitions[0]["enabled"] = False
    elif change == "changed":
        definitions[0]["effects"][0]["event"] = "已销账"
    else:
        definitions[0]["desc"] = "补充填报说明"
    body = {"id":records[0]["id"], "decision":"approve", "approver":"乙"}
    result = client.post("/api/action/approve", json=body)
    if change == "description":
        assert result.status_code == 200 and records[0]["effects"] == ["数值已登记(已记录)"]
        assert records[0]["real_writeback"] is False
    else:
        assert result.status_code == 409 and records[0]["status"] == "pending"
        assert not records[0]["effects"]
        body.update(decision="deny", comment="需按现行定义重新申请")
        assert client.post("/api/action/approve", json=body).status_code == 200
