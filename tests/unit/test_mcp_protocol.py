"""Shared MCP wire contracts. Send requests over stdio and replace only the upstream API."""

import io
import json
import runpy
import sys
import urllib.error

import pytest

import mcp_action_server as actions
import mcp_build_server as builds
import mcp_transport


@pytest.mark.parametrize("module", [actions, builds])
def test_every_tool_is_fully_declared(module):
    names = [tool["name"] for tool in module.TOOLS]
    assert names and len(set(names)) == len(names)
    for tool in module.TOOLS:
        assert tool["name"] and tool["title"] and tool["description"]
        assert tool["inputSchema"]["type"] == "object"
        assert tool["inputSchema"].get("additionalProperties") is False


@pytest.mark.parametrize("module", [actions, builds])
def test_stdio_recovers_after_tool_error(monkeypatch, capsys, module):
    requests = [
        {"method": "tools/list"},
        {"id": 1, "method": "tools/list", "params": 42},
        {"id": 2, "method": "tools/call", "params": {"arguments": False}},
        {"id": 3, "method": "tools/call", "params": {"name": "bad"}},
        {"id": 4, "method": "tools/call", "params": {"name": "good"}},
        {"id": 5, "method": "tools/list"},
    ]

    def call(name, args):
        if name == "bad":
            raise ValueError("upstream details")
        return "ok", False

    monkeypatch.setattr(module, "call_tool", call)
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n" + "\n".join(map(json.dumps, requests))))
    module.main()
    messages = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [m["id"] for m in messages] == [1, 2, 3, 4, 5]
    assert all(m["error"]["code"] == -32602 for m in messages[:2])
    assert messages[2]["result"]["isError"] and "upstream details" not in str(messages[2])
    assert messages[3]["result"]["content"][0]["text"] == "ok"
    assert messages[4]["result"]["tools"] == module.TOOLS


@pytest.mark.parametrize("module", [actions, builds])
def test_entry_point_can_list_offline(module, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"method":"tools/list","id":1}\n'))
    runpy.run_path(module.__file__, run_name="__main__")
    assert json.loads(capsys.readouterr().out)["result"]["tools"] == module.TOOLS


@pytest.mark.parametrize("module", [actions, builds])
def test_http_error_and_unavailable_server(module, monkeypatch):
    replies = iter([b'{"error":"unavailable"}', b"not json", None])

    def open_api(request, timeout):
        body = next(replies)
        if body is None:
            raise OSError("offline")
        raise urllib.error.HTTPError(request.full_url, 503, "busy", {}, io.BytesIO(body))

    monkeypatch.setattr("urllib.request.urlopen", open_api)
    assert module._http("GET", "/api/test") == (None, "unavailable")
    assert module._http("GET", "/api/test") == (None, "HTTP 503")
    assert "OSError" in module._http("GET", "/api/test")[1]


def test_certified_metric_query_and_error_propagation(monkeypatch):
    metadata = {"metric": {"status": "certified", "name": "销量"}}
    responses = iter([metadata, {"data": {"rows": [{"sales": 12}]}}, {"hits": []}, metadata])

    def open_api(request, timeout):
        return io.BytesIO(json.dumps(next(responses)).encode())

    monkeypatch.setattr("urllib.request.urlopen", open_api)
    args = {"name": "销量"}
    text, failed = actions.call_tool("query_metric", args)
    assert not failed and "12" in text
    assert not actions.call_tool("search_concept", {"q": "销量"})[1]
    for tool, tool_args in (("query_metric", args), ("describe_metric", args), ("search_concept", {"q": "销量"})):
        assert actions.call_tool(tool, tool_args)[1]


def test_build_job_request_and_error_events(monkeypatch):
    seen = []
    monkeypatch.setattr(builds, "start_job", lambda payload: seen.append(payload) or ("bj_1", None))
    opts = {"q": "orders", "name": "shop", "stability": False, "references": {"mode": "none"}}
    assert not builds.call_tool("start_build", opts)[1]
    assert seen == [dict(opts, source="uploads")]
    assert builds.call_tool("start_build", None)[1]
    monkeypatch.setattr(
        builds,
        "_http",
        lambda *a, **kw: (
            {
                "state": "error",
                "events": [
                    None, {"type": "log", "text": "phase 1"}, {"type": "tick"},
                    {"type": "status", "text": "等待重试"},
                ],
                "error": "offline",
            },
            None,
        ),
    )
    job, _ = builds._fetch_job("bj_1")
    assert job["error"] == "offline"
    assert job["events"] == ["  phase 1", "  等待重试"]
    assert builds.call_tool("wait_build", {"job_id": "bj_1", "timeout": "invalid"})[1]
    monkeypatch.setattr(builds, "_http", lambda *a, **kw: (None, "offline"))
    for tool in ("review_queue", "get_quality"):
        assert builds.call_tool(tool, {"graph": "demo"}) == ("offline", True)


def test_review_and_skills_summaries_respect_preview_limit():
    text, err = builds._render_skills([{"name": "review", "desc": "范围核对"}])
    assert "范围核对" in text and not err
    assert builds._render_built([])[0]
    assert builds._render_quality({"cq": {"provided": True}})[0]
    rows = [{"pending": True, "sn": "item" + str(i)} for i in range(10)]
    text, _ = builds._render_review({"rows": rows})
    assert "item7" in text and "item8" not in text


@pytest.mark.parametrize("module,name", [(actions, "datamind-actions"), (builds, "datamind-build")])
def test_protocol_negotiation_and_recovery(module, name, monkeypatch, capsys):
    versions = [*module.SUPPORTED_PROTOS, "2099-01-01", None]

    def initialize(version):
        params = {} if version is None else {"protocolVersion": version}
        return json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params})

    lines = [
        *(initialize(v) for v in versions),
        '{"jsonrpc":"2.0","method":"notifications/initialized"}',
        '{"jsonrpc":"2.0","id":9,"method":"nope/x"}',
        "[1,2,3]",
        "not json at all",
        '{"jsonrpc":"2.0"}',
        '{"jsonrpc":"2.0","id":10,"method":"ping"}',
    ]
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(lines) + "\n"))
    module.main()
    messages = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    # "[1,2,3]" 是三个非法元素的批量:同一行答一个数组,每个元素一条 -32600(id 为 null)
    batch = messages.pop(len(versions) + 1)
    assert [(m["id"], m["error"]["code"]) for m in batch] == [(None, -32600)] * 3
    # 不是 JSON 的一行:按规范答 Parse error(id 为 null),不能让对方一直等
    parse = messages.pop(len(versions) + 1)
    assert parse["id"] is None and parse["error"]["code"] == -32700
    assert len(messages) == len(versions) + 2
    for reply, version in zip(messages, versions):
        result = reply["result"]
        expected = version if version in module.SUPPORTED_PROTOS else module.SUPPORTED_PROTOS[0]
        assert result["protocolVersion"] == expected
        assert result["serverInfo"]["name"] == name and "tools" in result["capabilities"]
    assert messages[-2]["id"] == 9 and messages[-2]["error"]["code"] == -32601
    assert messages[-1]["id"] == 10 and messages[-1]["result"] == {}


@pytest.mark.parametrize("module", [actions, builds])
def test_batch_is_answered_as_one_array_and_non_objects_get_an_error(monkeypatch, capsys, module):
    lines = [
        json.dumps([{"jsonrpc": "2.0", "id": 7, "method": "ping"}, {"jsonrpc": "2.0", "method": "initialized"},
                    {"jsonrpc": "2.0", "id": "b", "method": "tools/list"}, 5]),
        json.dumps([{"jsonrpc": "2.0", "method": "initialized"}]),  # 全是通知:不答
        "[]", '"text"', "42",
        '{"jsonrpc":"2.0","id":3,"result":{}}', '{"jsonrpc":"2.0","id":4,"error":{"code":1,"message":"x"}}',  # 对端的应答:不答
        '{"jsonrpc":"2.0","id":8,"method":"ping"}',
    ]
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(lines) + "\n"))
    module.main()
    messages = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    batch, *rest = messages
    # 批量按 JSON-RPC 2.0 答一个数组:通知不答,非法元素答 -32600
    assert [m["id"] for m in batch] == [7, "b", None]
    assert batch[0]["result"] == {} and "tools" in batch[1]["result"] and batch[2]["error"]["code"] == -32600
    assert [m["id"] for m in rest] == [None, None, None, 8]
    assert all(m["error"]["code"] == -32600 for m in rest[:3])
    assert rest[-1]["result"] == {}


def test_upstream_structured_error_shows_its_message(monkeypatch):
    import urllib.error

    import mcp_transport

    def failing(body):
        def opener(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 409, "Conflict", {}, io.BytesIO(json.dumps(body).encode()))
        return opener

    monkeypatch.setattr(mcp_transport.urllib.request, "urlopen", failing({"error": {"code": "busy", "message": "构建进行中"}}))
    assert mcp_transport.request_json("svc", "http://127.0.0.1:1/x", "GET", None, 1) == (None, "构建进行中 [busy]")
    monkeypatch.setattr(mcp_transport.urllib.request, "urlopen", failing({"error": {"code": "busy"}}))
    assert mcp_transport.request_json("svc", "http://127.0.0.1:1/x", "GET", None, 1) == (None, "HTTP 409 [busy]")
    monkeypatch.setattr(mcp_transport.urllib.request, "urlopen", failing({"error": "参数不对"}))
    assert mcp_transport.request_json("svc", "http://127.0.0.1:1/x", "GET", None, 1) == (None, "参数不对")


@pytest.mark.parametrize("module", [actions, builds])
def test_initialize_reports_current_server_version(module, monkeypatch, capsys):
    request = {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request) + "\n"))
    module.main()
    info = json.loads(capsys.readouterr().out)["result"]["serverInfo"]
    assert info["version"] == mcp_transport.__version__
    assert info["version"] != "0.1.0"


def _rpc_lines(*requests):
    return "\n".join(json.dumps(r) for r in requests) + "\n"


def _action_http(responses):
    def fake(method, path, payload=None):
        return responses[(method, path)], None
    return fake


def _assert_outcome_matches_text(result, action_id):
    text = result["content"][0]["text"]
    structured = result["structuredContent"]
    outcome = structured["outcome"]
    assert structured["id"] == action_id
    assert set(outcome) == {"status", "mode", "writeback", "retry_safe", "next"}
    # DR-211:文本结论行与 structuredContent 必须是同一个 _outcome() 结果。
    assert actions._outcome_line(outcome) in text
    assert outcome["status"] in actions._STATUS_ZH
    assert outcome["writeback"] in actions._WRITEBACK_ZH
    assert outcome["next"] in actions._NEXT_ZH
    return outcome


@pytest.mark.parametrize("tool_name,path,payload,record_key,response", [
    ("invoke_action", "/api/action/invoke", {"action_id": "dispatch", "params": {"line": "一线"}, "operator": "张三"},
     None, {"id": "a1", "status": "executed", "execution_mode": "decision_capture", "real_writeback": False,
            "ok": True, "result": {"summary": "已登记"}}),
    ("get_action_status", "/api/action/log", {"id": "a1"},
     "items", [{"id": "a1", "action_cn": "派工", "status": "pending", "operator": "张三", "ts": "2026-09-03 10:00",
                "execution_mode": "decision_capture", "real_writeback": False}]),
])
def test_new_protocol_action_tools_return_structured_content(monkeypatch, capsys, tool_name, path, payload, record_key, response):
    resp = {"items": response} if record_key else response
    monkeypatch.setattr(actions, "_http", _action_http({("POST" if tool_name == "invoke_action" else "GET", path): resp}))
    monkeypatch.setattr(sys, "stdin", io.StringIO(_rpc_lines(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": tool_name, "arguments": payload}},
    )))
    actions.main()
    messages = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    result = messages[1]["result"]
    outcome = _assert_outcome_matches_text(result, "a1")
    assert not result["isError"]
    assert outcome == actions._outcome(resp["items"][0] if record_key else resp)


def test_old_protocol_omits_structured_content_and_output_schema(monkeypatch, capsys):
    resp = {"id": "a1", "status": "executed", "execution_mode": "decision_capture", "real_writeback": False, "ok": True, "result": {}}
    monkeypatch.setattr(actions, "_http", _action_http({("POST", "/api/action/invoke"): resp}))
    monkeypatch.setattr(sys, "stdin", io.StringIO(_rpc_lines(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "invoke_action",
                                                                      "arguments": {"action_id": "dispatch", "params": {}, "operator": "张三"}}},
    )))
    actions.main()
    init, listed, called = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert all("outputSchema" not in t for t in listed["result"]["tools"])
    assert "structuredContent" not in called["result"]
    assert actions._outcome_line(actions._outcome(resp)) in called["result"]["content"][0]["text"]


def test_new_protocol_tools_list_exposes_output_schema_only_for_action_tools(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(_rpc_lines(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )))
    actions.main()
    listed = [json.loads(line) for line in capsys.readouterr().out.splitlines()][1]["result"]["tools"]
    by = {t["name"]: t for t in listed}
    assert set(by["invoke_action"]["outputSchema"]["required"]) == {"id", "outcome"}
    assert by["get_action_status"]["outputSchema"]["properties"]["outcome"]["required"] == [
        "status", "mode", "writeback", "retry_safe", "next"]
    props = by["invoke_action"]["outputSchema"]["properties"]["outcome"]["properties"]
    assert props["status"]["enum"] == list(actions._STATUS_ZH)
    assert props["writeback"]["enum"] == list(actions._WRITEBACK_ZH)
    assert props["next"]["enum"] == list(actions._NEXT_ZH)
    assert props["mode"] == {"type": "string"}  # mode 来自记录,是自由文本
    for name, tool in by.items():
        if name in {"invoke_action", "get_action_status"}:
            assert "outputSchema" in tool
        else:
            assert "outputSchema" not in tool


def test_legacy_two_tuple_tool_still_works_through_serve(monkeypatch, capsys):
    def call(name, args):
        return "ok-text", False

    monkeypatch.setattr(sys, "stdin", io.StringIO(_rpc_lines(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "legacy", "arguments": {}}},
    )))
    mcp_transport.serve("svc", "Svc", [], call)
    messages = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    result = messages[1]["result"]
    assert result["content"][0]["text"] == "ok-text"
    assert result["isError"] is False
    assert "structuredContent" not in result


def test_error_path_omits_structured_content(monkeypatch, capsys):
    monkeypatch.setattr(actions, "_http", lambda *a, **k: (None, "DataMind 服务不可达"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(_rpc_lines(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "invoke_action",
                                                                      "arguments": {"action_id": "dispatch", "params": {}, "operator": "张三"}}},
    )))
    actions.main()
    result = [json.loads(line) for line in capsys.readouterr().out.splitlines()][1]["result"]
    assert result["isError"] is True
    assert "structuredContent" not in result
    assert "发起失败" in result["content"][0]["text"]


def test_batch_after_initialize_respects_negotiated_version(monkeypatch, capsys):
    resp = {"id": "a1", "status": "executed", "execution_mode": "decision_capture", "real_writeback": False, "ok": True, "result": {}}
    monkeypatch.setattr(actions, "_http", _action_http({("POST", "/api/action/invoke"): resp}))
    monkeypatch.setattr(sys, "stdin", io.StringIO(_rpc_lines(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        [{"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
         {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "invoke_action",
                                                                        "arguments": {"action_id": "dispatch", "params": {}, "operator": "张三"}}}],
    )))
    actions.main()
    messages = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    batch = messages[1]
    listed = next(m for m in batch if m["id"] == 2)
    called = next(m for m in batch if m["id"] == 3)
    assert all("outputSchema" not in t for t in listed["result"]["tools"])
    assert "structuredContent" not in called["result"]


def test_shared_tools_not_mutated_after_old_version_tools_list(monkeypatch, capsys):
    before = {t["name"]: ("outputSchema" in t) for t in actions.TOOLS}
    monkeypatch.setattr(sys, "stdin", io.StringIO(_rpc_lines(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )))
    actions.main()
    after = {t["name"]: ("outputSchema" in t) for t in actions.TOOLS}
    assert before == after
    assert after["invoke_action"] is True and after["get_action_status"] is True


@pytest.mark.parametrize("broken", ["just text", ("one",), ("a", False, None, "extra"), None])
def test_malformed_tool_result_becomes_an_error_instead_of_breaking_the_session(monkeypatch, capsys, broken):
    monkeypatch.setattr(sys, "stdin", io.StringIO(_rpc_lines(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "broken", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
    )))
    mcp_transport.serve("svc", "Svc", [], lambda name, args: broken)
    called, ping = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert called["result"]["isError"] is True and "structuredContent" not in called["result"]
    assert ping["result"] == {}                         # 会话继续可用


def test_record_without_an_id_gives_no_structured_content():
    assert actions._structured({"status": "executed"}) is None
    assert actions._structured({"id": 5, "status": "executed"}) is None
    assert actions._structured(None) is None
