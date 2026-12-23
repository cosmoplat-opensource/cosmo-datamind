"""Exercise both startup languages without reloading other tests' modules."""
import json
import re
import runpy
from pathlib import Path

import mcp_sample

SERVER = Path(__file__).resolve().parents[2] / "mcp_action_server.py"


def load(monkeypatch, lang):
    monkeypatch.setenv("DATAMIND_MCP_LANG", lang)
    return runpy.run_path(str(SERVER))


def test_tool_schemas_and_fallback(monkeypatch):
    en, zh = load(monkeypatch, "en"), load(monkeypatch, "zh")
    assert zh["TOOLS"] == load(monkeypatch, "fr")["TOOLS"]

    def structure(obj):
        if isinstance(obj, dict):
            return {k: structure(v) for k, v in obj.items() if k not in ("title", "description")}
        if isinstance(obj, list):
            return [structure(v) for v in obj]
        return obj

    assert structure(en["TOOLS"]) == structure(zh["TOOLS"])
    assert not re.search("[一-龥]", json.dumps(en["TOOLS"], ensure_ascii=False))
    names = [t["name"] for t in en["TOOLS"]]
    assert not re.search("[一-龥]", en["instructions"](names))


def test_english_preserves_records_and_errors(monkeypatch):
    en = load(monkeypatch, "en")
    call = en["call_tool"]
    paths = []

    def respond(data, err=None):
        def request(method, path, payload=None):
            paths.append(path)
            return data, err
        return request

    args = {"q": "库存"}
    for tool in ("search_docs", "search_concept"):
        assert call(tool, args, respond({"hits": [1], "rendered": ["库存"] if tool == "search_concept" else "库存"})) == ("库存", False)
        assert "&lang=en" in paths[-1]
    assert call("check_sql", {"sql": "SELECT 1"}, respond({"ok": True})) == ("Passed", False)
    assert call("check_sql", {"sql": "SELECT 1"}, respond({}, "错误 [check_error]")) == ("Check failed: 错误 [check_error]", True)
    text, error = call("query_metric", {"name": "销量"}, respond({"metric": {"name": "销量"}}))
    assert error and "销量" in text and "certified" in text and "Refused" in text
    result = {"id": "a", "status": "executed", "real_writeback": False}
    action = {"action_id": "a", "operator": "张三"}
    out = call("invoke_action", action, respond(result))
    default = load(monkeypatch, "")["call_tool"]("invoke_action", action, respond(result))
    assert out[1:] == default[1:] and out[2]["id"] == "a"
    assert "writeback=not_written" in out[0] and "Not written" in out[0]
    assert "retry_safe=false" in out[0] and "next=none" in out[0]
    monkeypatch.setattr(mcp_sample.SAMPLE, "_app", object())
    wrapped = mcp_sample.with_notice(lambda *_: ("库存", False), english=True)
    assert wrapped("", {})[0].startswith("[Sample data]")
    assert wrapped("", {})[0].endswith("库存")


def test_writeback_and_retry_are_independent_of_language(monkeypatch):
    en, zh = load(monkeypatch, "en"), load(monkeypatch, "zh")
    for status, written, expected in [
        ("executed", True, "written"),
        ("executed", False, "not_written"),
        ("unknown", None, "unknown"),
        ("pending", False, "not_written"),
    ]:
        item = {"id": "r1", "status": status, "real_writeback": written,
                "execution_mode": "executor", "action_cn": "复核订单", "operator": "王五"}

        def request(method, path, payload=None, record=item):
            return {"items": [record]}, None

        args = ("get_action_status", {"id": "r1"}, request)
        translated = en["call_tool"](*args)
        original = zh["call_tool"](*args)
        assert original[1:] == translated[1:]
        assert "复核订单" in translated[0] and "王五" in translated[0]
        assert f"writeback={expected}" in translated[0]
        assert translated[2]["outcome"]["writeback"] == expected
        assert not translated[2]["outcome"]["retry_safe"]


def test_readiness_and_truncation_in_english(monkeypatch):
    call = load(monkeypatch, "en")["call_tool"]
    text, error = call("check_readiness", {}, lambda *_: (None, "offline"))
    assert error and "ready=false" in text and "DATAMIND_URL" in text
    responses = iter([{"metric": {"status": "certified"}},
                      {"metric": "销量", "data": {"rows": [{"销量": 12}], "truncated": True}}])
    text, error = call("query_metric", {"name": "销量"}, lambda *_: (next(responses), None))
    assert not error and "销量" in text and "truncated=true" in text and "rankings" in text
