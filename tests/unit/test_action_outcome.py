# -*- coding: utf-8 -*-
"""动作结论与错误代码(DR-211)。

同一条动作记录,后端、MCP 和页面给出同一个结论:状态、是否写回(written / not_written / unknown)、
能否重新发起、下一步。MCP 和页面用的中文说法一致;MCP 用到的接口报错都带稳定的 code。"""
import ast
import io
import itertools
import json
import re
import urllib.error
from pathlib import Path

import pytest

import bp_actions
import mcp_action_server as mcp
import mcp_transport
import server
import srv_actions
from srv_actions import action_outcome

ROOT = Path(__file__).resolve().parents[2]

STATUSES = (*srv_actions.OUTCOME_STATUSES, "bogus", None)
WRITTEN = (True, False, None, "yes", "missing")
MODES = ("decision_capture", "executor", "simulate", None)


def _record(status, written, mode):
    record = {"status": status, "execution_mode": mode}
    if written != "missing":
        record["real_writeback"] = written
    return record


# ── 推导规则 ──

@pytest.mark.parametrize("record, expected", [
    ({"status": "pending", "real_writeback": None}, ("not_written", False, "await_approval")),
    ({"status": "denied"}, ("not_written", False, "none")),
    ({"status": "executing", "real_writeback": False}, ("unknown", False, "check_later")),
    ({"status": "executed", "real_writeback": False}, ("not_written", False, "none")),
    ({"status": "executed", "real_writeback": True}, ("written", False, "none")),
    ({"status": "failed", "real_writeback": False}, ("not_written", True, "retry")),
    ({"status": "failed", "real_writeback": None}, ("unknown", False, "reconcile")),
    ({"status": "unknown", "real_writeback": None}, ("unknown", False, "reconcile")),
    ({"status": "unknown", "real_writeback": True}, ("written", False, "reconcile")),
    ({"status": "weird"}, ("unknown", False, "reconcile")),
])
def test_outcome_rules(record, expected):
    o = action_outcome(record)
    assert (o["writeback"], o["retry_safe"], o["next"]) == expected


def test_only_a_record_known_to_have_done_nothing_is_safe_to_retry():
    for status, written, mode in itertools.product(STATUSES, WRITTEN, MODES):
        o = action_outcome(_record(status, written, mode))
        assert o["retry_safe"] == (o["status"] == "failed" and o["writeback"] == "not_written")
        assert o["status"] in srv_actions.OUTCOME_STATUSES
        assert o["writeback"] in srv_actions.OUTCOME_WRITEBACK and o["next"] in srv_actions.OUTCOME_NEXT


def test_mcp_fallback_matches_the_server_rule():
    # MCP 包不能导入服务端模块,旧服务没有 outcome 时由 MCP 自己推导:两边必须一致
    for status, written, mode in itertools.product(STATUSES, WRITTEN, MODES):
        record = _record(status, written, mode)
        assert mcp._outcome_fallback(record) == action_outcome(record), record
    assert action_outcome(None) == mcp._outcome_fallback({})


# ── 说法一致 ──

def _ui_dict(lang):
    text = (ROOT / "ui/modules/i18n.js").read_text(encoding="utf-8")
    start = text.index(f"    {lang}: {{")
    block = text[start:text.index("\n    },", start)]
    return dict(re.findall(r"'(action\.[a-z_.]+)': '([^']*)'", block))


def test_mcp_and_ui_use_the_same_chinese_labels():
    zh = _ui_dict("zh")
    for prefix, table, codes in (("action.status.", mcp._STATUS_ZH, srv_actions.OUTCOME_STATUSES),
                                 ("action.writeback.", mcp._WRITEBACK_ZH, srv_actions.OUTCOME_WRITEBACK),
                                 ("action.next.", mcp._NEXT_ZH, srv_actions.OUTCOME_NEXT)):
        assert set(table) == set(codes)
        for code in codes:
            if code != "none":
                assert zh[prefix + code] == table[code], code


def test_every_outcome_code_has_an_english_label():
    en = _ui_dict("en")
    for prefix, codes in (("action.status.", srv_actions.OUTCOME_STATUSES),
                          ("action.writeback.", srv_actions.OUTCOME_WRITEBACK),
                          ("action.next.", srv_actions.OUTCOME_NEXT)):
        for code in codes:
            if code != "none":
                assert en[prefix + code], code


def test_the_page_reads_status_and_writeback_from_the_outcome():
    index = (ROOT / "ui/index.html").read_text(encoding="utf-8")
    assert "已形成记录" not in index and "已由执行器执行" not in index
    toast = index[index.index("function acToast(d)"):]
    toast = toast[:toast.index("\n", toast.index("toast(["))]
    assert "d.outcome" in toast and "acWritebackText(o.writeback)" in toast
    assert "acWritebackText(x.outcome.writeback)" in index
    assert "x.outcome.writeback" in (ROOT / "ui/modules/action-log.js").read_text(encoding="utf-8")


# ── 接口带上结论 ──

LOW = {"id": "act_low", "cn": "登记", "object": "订单", "risk": "low", "enabled": True, "params": [], "effects": []}
HIGH = {"id": "act_high", "cn": "发布", "object": "订单", "risk": "high", "enabled": True, "params": [], "effects": []}


class _Resp:
    def __init__(self, body):
        self._b = json.dumps(body).encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def client(tmp_path, monkeypatch):
    log = tmp_path / "action_log.json"
    log.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(bp_actions, "ACTION_LOG_F", str(log))
    monkeypatch.setattr(bp_actions, "load_action_types", lambda: [LOW, HIGH])
    monkeypatch.setattr(bp_actions, "load_action_log", lambda: json.loads(log.read_text(encoding="utf-8")))
    monkeypatch.delenv("DATAMIND_ACTION_EXECUTORS", raising=False)
    return server.app.test_client()


def test_invoke_approve_resolve_and_log_return_the_outcome(client, monkeypatch):
    low = client.post("/api/action/invoke", json={"action_id": "act_low", "params": {}, "operator": "甲"}).get_json()
    assert low["outcome"] == {"status": "executed", "mode": "decision_capture", "writeback": "not_written",
                              "retry_safe": False, "next": "none"}
    monkeypatch.setenv("DATAMIND_ACTION_EXECUTORS", json.dumps({"act_high": "http://127.0.0.1:8096/run"}))
    high = client.post("/api/action/invoke", json={"action_id": "act_high", "params": {}, "operator": "甲"}).get_json()
    assert high["outcome"]["next"] == "await_approval"
    monkeypatch.setattr(bp_actions, "_OPENER", type("O", (), {"open": staticmethod(
        lambda req, timeout=None: (_ for _ in ()).throw(TimeoutError("slow")))})())
    approved = client.post("/api/action/approve", json={"id": high["id"], "decision": "approve", "approver": "乙"}).get_json()
    assert approved["outcome"] == {"status": "unknown", "mode": "executor", "writeback": "unknown",
                                   "retry_safe": False, "next": "reconcile"}
    resolved = client.post("/api/action/resolve", json={"id": high["id"], "outcome": "executed", "operator": "丙",
                                                         "comment": "已核对业务系统"}).get_json()
    assert resolved["outcome"]["status"] == "executed" and resolved["outcome"]["writeback"] == "written"
    items = client.get("/api/action/log").get_json()["items"]
    assert all(item["outcome"] == action_outcome(item) for item in items) and len(items) == 2


def test_rejected_requests_carry_a_code(client):
    r = client.post("/api/action/invoke", json={"action_id": "nope", "params": {}, "operator": "甲"})
    assert r.status_code == 404 and r.get_json()["code"] == "action_not_found"
    r = client.post("/api/action/approve", json={"id": "x", "decision": "maybe", "approver": "乙"})
    assert r.get_json()["code"] == "invalid_param"


# ── MCP 给出结论行 ──

def test_mcp_puts_the_outcome_line_first(monkeypatch):
    reply = {"id": "r1", "status": "unknown", "execution_mode": "executor", "real_writeback": None, "ok": False,
             "outcome": {"status": "unknown", "mode": "executor", "writeback": "unknown",
                         "retry_safe": False, "next": "reconcile"}}
    monkeypatch.setattr(mcp, "_http", lambda *a: (reply, None))
    text, error = mcp.call_tool("invoke_action", {"action_id": "a", "operator": "甲", "params": {}})
    first = text.splitlines()[0]
    assert error and first.startswith("结论:status=unknown(结果未知)")
    assert "writeback=unknown" in first and "retry_safe=false" in first and "next=reconcile" in first
    assert "请勿重复发起" in text


def test_mcp_derives_the_outcome_from_an_older_server(monkeypatch):
    monkeypatch.setattr(mcp, "_http", lambda *a: ({"items": [{
        "id": "r1", "status": "failed", "execution_mode": "executor", "real_writeback": False,
        "action_cn": "登记", "operator": "甲", "ts": "t"}]}, None))
    text, error = mcp.call_tool("get_action_status", {"id": "r1"})
    assert not error and text.splitlines()[0] == (
        "结论:status=failed(未成功) · writeback=not_written(未写回业务系统) · retry_safe=true"
        " · next=retry(确定没有办成也没有写回，可以修正后重新发起)")


def test_a_malformed_outcome_from_the_server_is_not_trusted(monkeypatch):
    monkeypatch.setattr(mcp, "_http", lambda *a: ({
        "id": "r1", "status": "executed", "execution_mode": "executor", "real_writeback": True,
        "outcome": {"status": "executed", "writeback": "maybe", "next": "none"}}, None))
    text, _ = mcp.call_tool("invoke_action", {"action_id": "a", "operator": "甲", "params": {}})
    assert "writeback=written(已写回业务系统)" in text.splitlines()[0]


# ── 错误代码 ──

def _http_error(body, status=404):
    def opener(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, status, "x", {}, io.BytesIO(json.dumps(body).encode()))
    return opener


def test_transport_appends_a_well_formed_code(monkeypatch):
    monkeypatch.setattr(mcp_transport.urllib.request, "urlopen", _http_error({"error": "指标不存在", "code": "metric_not_found"}))
    _, err = mcp_transport.request_json("svc", "http://127.0.0.1:1/x", "GET", None, 1)
    assert err == "指标不存在 [metric_not_found]" and err.code == "metric_not_found"
    monkeypatch.setattr(mcp_transport.urllib.request, "urlopen", _http_error({"error": "坏了", "code": "Not A Code!"}))
    _, err = mcp_transport.request_json("svc", "http://127.0.0.1:1/x", "GET", None, 1)
    assert err == "坏了" and err.code is None


# 只读这些文件里 MCP 会调用的接口;其它路由不在本次范围
_CODED = {
    "bp_actions.py": None, "bp_metrics.py": None, "bp_semantic.py": None, "bp_qa_health.py": None, "bp_agents.py": None,
    "server.py": {"metric_quick", "_resolve_metric", "_execute_metric", "ont_check"},
}


def _error_without_code(tree, functions):
    missing = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef) or (functions is not None and fn.name not in functions):
            continue
        for node in ast.walk(fn):
            candidates = []
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "jsonify":
                kw = {k.arg for k in node.keywords}
                if "error" in kw and "code" not in kw:
                    missing.append(node.lineno)
                candidates = node.args
            elif isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple):
                candidates = node.value.elts
            for d in candidates:
                if isinstance(d, ast.Dict):
                    keys = {k.value for k in d.keys if isinstance(k, ast.Constant)}
                    if "error" in keys and "code" not in keys:
                        missing.append(d.lineno)
    return missing


@pytest.mark.parametrize("name", sorted(_CODED))
def test_every_error_the_mcp_server_can_see_has_a_code(name):
    tree = ast.parse((ROOT / name).read_text(encoding="utf-8"))
    assert _error_without_code(tree, _CODED[name]) == []


def test_mcp_and_ui_use_the_same_english_labels():
    en = _ui_dict("en")
    for prefix, table, codes in (("action.status.", mcp._STATUS_EN, srv_actions.OUTCOME_STATUSES),
                                 ("action.writeback.", mcp._WRITEBACK_EN, srv_actions.OUTCOME_WRITEBACK),
                                 ("action.next.", mcp._NEXT_EN, srv_actions.OUTCOME_NEXT)):
        assert set(table) == set(codes)
        for code in codes:
            if code != "none":
                assert en[prefix + code] == table[code], code
