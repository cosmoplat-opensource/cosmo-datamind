"""Shared MCP wire contracts. Send requests over stdio and replace only the upstream API."""

import io
import json
import runpy
import sys
import urllib.error

import pytest

import mcp_action_server as actions
import mcp_build_server as builds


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
    assert not actions.call_tool("search_concept", {})[1]
    for tool in ("query_metric", "describe_metric", "search_concept"):
        assert actions.call_tool(tool, args)[1]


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
    assert len(messages) == len(versions) + 2
    for reply, version in zip(messages, versions):
        result = reply["result"]
        expected = version if version in module.SUPPORTED_PROTOS else module.SUPPORTED_PROTOS[0]
        assert result["protocolVersion"] == expected
        assert result["serverInfo"]["name"] == name and "tools" in result["capabilities"]
    assert messages[-2]["id"] == 9 and messages[-2]["error"]["code"] == -32601
    assert messages[-1]["id"] == 10 and messages[-1]["result"] == {}
