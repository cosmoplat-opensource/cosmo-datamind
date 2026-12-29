"""Exercise both startup languages without reloading other tests' modules."""
import json
import re
import runpy
from pathlib import Path

import mcp_sample

SERVER = Path(__file__).resolve().parents[2] / "mcp_action_server.py"


BUILD_SERVER = SERVER.with_name("mcp_build_server.py")


def load(monkeypatch, lang, server=SERVER):
    monkeypatch.setenv("DATAMIND_MCP_LANG", lang)
    return runpy.run_path(str(server))


def structure(obj):
    if isinstance(obj, dict):
        return {k: structure(v) for k, v in obj.items() if k not in ("title", "description")}
    if isinstance(obj, list):
        return [structure(v) for v in obj]
    return obj


def test_tool_schemas_and_fallback(monkeypatch):
    en, zh = load(monkeypatch, "en"), load(monkeypatch, "zh")
    assert zh["TOOLS"] == load(monkeypatch, "fr")["TOOLS"]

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


def test_build_server_schemas_match_in_both_languages(monkeypatch):
    en, zh = load(monkeypatch, "en", BUILD_SERVER), load(monkeypatch, "", BUILD_SERVER)
    assert zh["TOOLS"] == load(monkeypatch, "fr", BUILD_SERVER)["TOOLS"]
    assert structure(en["TOOLS"]) == structure(zh["TOOLS"])
    assert not re.search("[一-龥]", json.dumps(en["TOOLS"], ensure_ascii=False) + en["INSTRUCTIONS"])
    assert "构建" in zh["INSTRUCTIONS"]


BUILD_REPLIES = {
    "/api/build/sources": {"sources": [{"id": "demo", "name": "订单库", "kind": "sqlite", "tables": 4, "ready": True}],
                           "assets": [{"name": "口径.md", "usable": True}]},
    "/api/build/skills": [{"name": "s1", "builtin": True, "desc": "方法"}],
    "/api/build/built": [{"key": "built_a", "name": "销售", "quality_result": "review", "objects": 3, "links": 2, "verified": 1}],
    "/api/build/quality": {"result": "fail", "summary": {"blocking_issues": 1},
                           "blocking_issues": [{"type": "missing_key", "desc": "缺键", "fix": "补键"}]},
    "/api/ont/review": {"graph": "built_a", "counts": {"total": 9, "pending": 9},
                        "rows": [{"sn": "订单", "s": "orders", "verb": "属于", "tn": "客户", "t": "customers",
                                  "status": "candidate", "pending": True}] * 9},
}
BUILD_CALLS = [("list_build_sources", {}, ["订单库", "口径.md"]), ("list_build_skills", {}, ["方法"]),
               ("list_built_graphs", {}, ["销售"]), ("get_quality", {"graph": "built_a"}, ["缺键", "补键"]),
               ("review_queue", {"graph": "built_a"}, ["订单", "属于", "客户"]),
               ("start_build", {}, []), ("start_build", {"q": "x", "source": "../a"}, []), ("get_build", {}, []),
               ("review_queue", {}, []), ("no_such_tool", {}, [])]


def _reply(method, path, payload=None, timeout=20):
    return BUILD_REPLIES[path.split("?")[0]], None


def test_build_server_messages_in_english_keep_business_names(monkeypatch):
    en, zh = load(monkeypatch, "en", BUILD_SERVER), load(monkeypatch, "", BUILD_SERVER)
    for mod in (en, zh):
        monkeypatch.setitem(mod["call_tool"].__globals__, "_http", _reply)
    for tool, args, names in BUILD_CALLS:
        text, error = en["call_tool"](tool, args)
        assert error == zh["call_tool"](tool, args)[1]
        for name in names:
            assert name in text
            text = text.replace(name, "")
        assert not re.search("[一-龥]", text), text


def test_build_status_and_waiting_do_not_depend_on_the_language(monkeypatch):
    """等待是否结束按作业状态判断,不按返回的文字判断。"""
    jobs = {"running": {"state": "running", "events": [{"type": "step", "step": "a"}]},
            "done": {"state": "done", "events": [{"type": "done", "graph_key": "built_x", "stats": {"verified": 2},
                                                  "quality": {"result": "pass", "summary": {}}}]},
            "error": {"state": "interrupted", "events": []}, "lost": {"state": "done", "events": []}}
    for lang in ("en", ""):
        mod = load(monkeypatch, lang, BUILD_SERVER)
        for job_id, reply in jobs.items():
            seen: list = []

            def http(method, path, payload=None, timeout=20, reply=reply, seen=seen):
                seen.append(path)
                return (jobs["done"] if len(seen) > 2 else reply), None
            monkeypatch.setitem(mod["call_tool"].__globals__, "_http", http)
            text, error = mod["call_tool"]("wait_build", {"job_id": job_id, "timeout": 30})
            assert error == (job_id in ("error", "lost"))
            assert len(seen) == (3 if job_id == "running" else 1)
            assert ("built_x" in text) == (not error)
            assert lang == "" or not re.search("[一-龥]", text), text
        monkeypatch.setitem(mod["call_tool"].__globals__, "_http", lambda *a, **k: (None, "错误 [not_found]"))
        text, error = mod["call_tool"]("get_build", {"job_id": "x"})
        assert error and "错误 [not_found]" in text
