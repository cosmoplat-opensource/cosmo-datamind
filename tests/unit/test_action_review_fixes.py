# -*- coding: utf-8 -*-
"""动作审批与留痕的评审修复:不能自己批自己、定义变更要署名留痕、只做试算的执行器不会被正式调用、
登记文件损坏时拒绝写入而不是覆盖、对外说明按实际回执给出。全部在临时目录里跑。"""
import io
import json
import urllib.error

import pytest
from flask import Flask

import bp_actions
import mcp_action_server as mcp
import srv_actions

HIGH = {"id": "act_release", "cn": "发布计划", "desc": "", "object": "订单", "risk": "high", "enabled": True,
        "builtin": False, "params": [], "effects": [{"type": "append_event", "event": "计划已发布"}]}
LOW = {"id": "act_trial", "cn": "插单试算", "desc": "", "object": "订单", "risk": "low", "enabled": True,
       "builtin": False, "params": [{"name": "qty", "cn": "数量", "type": "number", "required": True}], "effects": []}
BUILTIN = {"id": "act_builtin", "cn": "报修", "desc": "", "object": "设备", "risk": "high", "enabled": True,
           "builtin": True, "params": [], "effects": []}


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
def ledger(tmp_path, monkeypatch):
    types, log = tmp_path / "action_types.json", tmp_path / "action_log.json"
    types.write_text(json.dumps([HIGH, LOW, BUILTIN], ensure_ascii=False), encoding="utf-8")
    for module in (bp_actions, srv_actions):
        monkeypatch.setattr(module, "ACTION_TYPES_F", str(types))
        monkeypatch.setattr(module, "ACTION_LOG_F", str(log))
    monkeypatch.setenv("DATAMIND_ACTION_EXECUTORS", "{}")
    monkeypatch.setattr(bp_actions, "_scope_fields", lambda: {})
    monkeypatch.setattr(bp_actions, "_scope_matches", lambda record: True)
    monkeypatch.setattr(bp_actions, "_quality_guard", lambda aid: "")
    monkeypatch.setattr(bp_actions, "_table_list_fn", None)
    app = Flask(__name__)
    app.register_blueprint(bp_actions.bp_actions)
    calls = []

    def executors(conf, reply=None, error=None):
        monkeypatch.setenv("DATAMIND_ACTION_EXECUTORS", json.dumps(conf))

        def fake(req, timeout=None):
            calls.append(json.loads(req.data))
            if error:
                raise error
            return _Resp(reply if reply is not None else {"ok": True, "summary": "可按期", "real_writeback": False})
        monkeypatch.setattr(bp_actions, "_OPENER", type("Opener", (), {"open": staticmethod(fake)})())

    client = app.test_client()

    def post(path, **body):
        return client.post(path, json=body)

    return {"post": post, "get": client.get, "types": types, "log": log, "calls": calls, "executors": executors,
            "read_log": lambda: json.loads(log.read_text(encoding="utf-8")),
            "read_types": lambda: json.loads(types.read_text(encoding="utf-8"))}


def _pending(ledger, operator="张三"):
    response = ledger["post"]("/api/action/invoke", action_id="act_release", params={}, operator=operator)
    assert response.status_code == 200 and response.json["status"] == "pending"
    return response.json["id"]


# ── 1 发起人不能批准自己的申请 ──
@pytest.mark.parametrize("approver", ["张三", "  张三 ", "ZHANG san"])
def test_initiator_cannot_approve_own_request(ledger, approver):
    record = _pending(ledger, operator="Zhang San" if approver.isascii() else "张三")
    if approver.isascii():
        approver = " zhang SAN "
    refused = ledger["post"]("/api/action/approve", id=record, decision="approve", approver=approver)
    assert refused.status_code == 403 and refused.json["code"] == "self_approval"
    assert "另一位审批人" in refused.json["error"]
    assert ledger["read_log"]()[0]["status"] == "pending"
    for blank in ("", "   ", None):
        assert ledger["post"]("/api/action/approve", id=record, decision="approve", approver=blank).status_code == 400
    passed = ledger["post"]("/api/action/approve", id=record, decision="approve", approver="李四")
    assert passed.status_code == 200 and ledger["read_log"]()[0]["approver"] == "李四"


def test_initiator_may_withdraw_own_request(ledger):
    record = _pending(ledger)
    denied = ledger["post"]("/api/action/approve", id=record, decision="deny", approver="张三", comment="填错了")
    assert denied.status_code == 200 and ledger["read_log"]()[0]["status"] == "denied"


# ── 2 动作类型的降级、启停、删除要署名并留痕 ──
def test_risk_downgrade_needs_operator_and_is_audited(ledger):
    refused = ledger["post"]("/api/action/type/update", id="act_release", risk="low")
    assert refused.status_code == 400 and refused.json["code"] == "operator_required"
    assert "操作人" in refused.json["error"]
    assert ledger["read_types"]()[0]["risk"] == "high" and not ledger["log"].exists()
    # 页面的编辑窗口把填写人放在 creator 里
    assert ledger["post"]("/api/action/type/update", id="act_release", risk="low", creator="王五").status_code == 200
    assert ledger["read_types"]()[0]["risk"] == "low"
    record = ledger["read_log"]()[0]
    assert record["kind"] == "definition_change" and record["execution_mode"] == "definition_change"
    assert record["operator"] == "王五" and record["action_id"] == "act_release"
    assert record["effects"] == ["风险等级:高风险→低风险(已记录)"] and record["real_writeback"] is False
    # 提高风险等级不放宽任何限制,可以不署名,但同样留痕
    assert ledger["post"]("/api/action/type/update", id="act_release", risk="high").status_code == 200
    assert ledger["read_log"]()[0]["effects"] == ["风险等级:低风险→高风险(已记录)"]
    # 没有改动风险和启停的编辑不产生留痕
    assert ledger["post"]("/api/action/type/update", id="act_release", desc="说明", risk="high").status_code == 200
    assert len(ledger["read_log"]()) == 2
    # 定义变更的留痕不计入动作统计
    stats = ledger["get"]("/api/actions").json
    assert stats["executed"] == 0 and len(ledger["get"]("/api/action/log").json["items"]) == 2


def test_toggle_and_delete_need_operator_and_are_audited(ledger):
    for target in ("act_release", "act_builtin"):
        refused = ledger["post"]("/api/action/type/update", id=target, enabled=False)
        assert refused.status_code == 400 and refused.json["code"] == "operator_required"
    assert not ledger["log"].exists()
    assert ledger["post"]("/api/action/type/update", id="act_builtin", enabled=False, operator="王五").status_code == 200
    assert ledger["read_log"]()[0]["effects"] == ["状态:启用→停用(已记录)"]
    # 重复提交同一个状态不算变更:不要求署名,也不重复留痕
    assert ledger["post"]("/api/action/type/update", id="act_builtin", enabled=False).status_code == 200
    assert ledger["post"]("/api/action/type/update", id="act_builtin", enabled=True, operator="王五").status_code == 200
    assert [r["effects"][0] for r in ledger["read_log"]()] == ["状态:停用→启用(已记录)", "状态:启用→停用(已记录)"]

    refused = ledger["post"]("/api/action/type/delete", id="act_release")
    assert refused.status_code == 400 and refused.json["code"] == "operator_required"
    assert len(ledger["read_types"]()) == 3
    assert ledger["post"]("/api/action/type/delete", id="act_builtin", operator="王五").status_code == 400
    assert ledger["post"]("/api/action/type/delete", id="act_release", operator="王五").status_code == 200
    assert [t["id"] for t in ledger["read_types"]()] == ["act_trial", "act_builtin"]
    record = ledger["read_log"]()[0]
    assert record["kind"] == "definition_change" and record["effects"] == ["动作类型已删除(已记录)"]
    assert record["operator"] == "王五" and record["action_cn"].endswith("发布计划")


# ── 3 只做试算的执行器 ──
def test_simulate_only_executor_is_never_called_for_real(ledger):
    conf = {"act_trial": {"url": "http://127.0.0.1:8096/trial", "simulate_only": True},
            "act_release": {"url": "http://127.0.0.1:8096/release", "simulate_only": True}}
    ledger["executors"](conf)
    done = ledger["post"]("/api/action/invoke", action_id="act_trial", params={"qty": "3"}, operator="张三").json
    assert ledger["calls"][-1]["mode"] == "simulate"
    assert done["status"] == "executed" and done["execution_mode"] == "simulate" and done["real_writeback"] is False
    record = _pending(ledger)
    approved = ledger["post"]("/api/action/approve", id=record, decision="approve", approver="李四").json
    assert ledger["calls"][-1]["mode"] == "simulate" and approved["status"] == "executed"
    assert ledger["read_log"]()[0]["execution_mode"] == "simulate"


def test_simulate_only_receipt_claiming_writeback_is_a_violation(ledger):
    conf = {"act_trial": {"url": "http://127.0.0.1:8096/trial", "simulate_only": True}}
    ledger["executors"](conf, reply={"ok": True, "summary": "已下发", "real_writeback": True})
    done = ledger["post"]("/api/action/invoke", action_id="act_trial", params={"qty": "3"}, operator="张三").json
    assert done["ok"] is False and done["status"] == "failed" and done["real_writeback"] is None
    assert "声称写回" in done["result"]["violation"]
    assert ledger["read_log"]()[0]["real_writeback"] is None
    # 错误应答里夹带「已写回」同样不记为事实
    body = io.BytesIO(json.dumps({"ok": False, "real_writeback": True, "summary": "拒收"}).encode())
    ledger["executors"](conf, error=urllib.error.HTTPError("http://127.0.0.1:8096/trial", 422, "bad", {}, body))
    done = ledger["post"]("/api/action/invoke", action_id="act_trial", params={"qty": "3"}, operator="张三").json
    assert done["status"] == "failed" and done["real_writeback"] is None and done["result"]["violation"]


def test_writing_executor_still_executes_and_listing_reflects_it(ledger):
    idle = ledger["get"]("/api/actions").json["execution"]
    assert idle == {"mode": "decision_capture", "real_writeback": False, "connector_status": "not_connected",
                    "executors": [], "simulate_only": []}
    ledger["executors"]({"act_trial": {"url": "http://127.0.0.1:8096/trial", "simulate_only": True}})
    trial = ledger["get"]("/api/actions").json["execution"]
    assert trial["mode"] == "executor" and trial["real_writeback"] is False
    assert trial["connector_status"] == "simulate_only" and trial["simulate_only"] == ["act_trial"]
    ledger["executors"]({"act_trial": {"url": "http://127.0.0.1:8096/trial", "simulate_only": True},
                         "act_release": "http://127.0.0.1:8096/release"},
                        reply={"ok": True, "summary": "已发布", "real_writeback": True})
    live = ledger["get"]("/api/actions").json["execution"]
    assert live["real_writeback"] is True and live["connector_status"] == "connected"
    assert live["executors"] == ["act_release", "act_trial"]
    record = _pending(ledger)
    ledger["post"]("/api/action/approve", id=record, decision="approve", approver="李四")
    assert ledger["calls"][-1]["mode"] == "execute" and ledger["read_log"]()[0]["real_writeback"] is True


# ── 4 参数类型 ──
def test_number_param_type_is_kept_and_unknown_types_are_rejected(ledger):
    number = [{"name": "qty", "cn": "数量", "type": "number", "required": True}]
    created = ledger["post"]("/api/action/type", cn="补料", creator="王五", risk="low", params=number)
    assert created.status_code == 200 and created.json["type"]["params"][0]["type"] == "number"
    ident = created.json["type"]["id"]
    bad = ledger["post"]("/api/action/invoke", action_id=ident, params={"qty": "abc"}, operator="张三")
    assert bad.status_code == 400 and "数字" in bad.json["error"]
    assert ledger["post"]("/api/action/invoke", action_id=ident, params={"qty": "2.5"}, operator="张三").status_code == 200
    for wrong in ("integer", "date", 3, ["text"]):
        params = [{"name": "qty", "type": wrong}]
        refused = ledger["post"]("/api/action/type", cn="补料", creator="王五", params=params)
        assert refused.status_code == 400 and "类型" in refused.json["error"]
        assert ledger["post"]("/api/action/type/update", id=ident, params=params).status_code == 400
    assert srv_actions.valid_action_params([{"name": "note"}])[0]["type"] == "text"      # 不写类型仍按短文本


# ── 5 登记文件读不出来时拒绝写入 ──
@pytest.mark.parametrize("content", ['[{"id": "trunc', "{}", '"text"'])
def test_corrupt_log_is_never_overwritten(ledger, content):
    ledger["log"].write_text(content, encoding="utf-8")
    refused = ledger["post"]("/api/action/invoke", action_id="act_trial", params={"qty": "1"}, operator="张三")
    assert refused.status_code == 503 and refused.json["code"] == "action_store_unreadable"
    assert "暂停写入" in refused.json["error"]
    assert ledger["get"]("/api/actions").status_code == 503
    assert ledger["get"]("/api/action/log").status_code == 503
    assert ledger["post"]("/api/action/approve", id="x", decision="approve", approver="李四").status_code == 503
    assert ledger["post"]("/api/action/resolve", id="x", outcome="failed", operator="李四", comment="查过").status_code == 503
    # 定义变更要留痕:日志不可写时定义也不改
    assert ledger["post"]("/api/action/type/update", id="act_release", risk="low", operator="王五").status_code == 503
    assert ledger["post"]("/api/action/type/delete", id="act_release", operator="王五").status_code == 503
    assert ledger["read_types"]()[0] == HIGH
    assert ledger["log"].read_text(encoding="utf-8") == content
    # 问数推演直接调用 invoke():同样得到明确的应答而不是异常
    code, body = bp_actions.invoke("act_trial", {"qty": "1"}, "张三")
    assert code == 503 and body["code"] == "action_store_unreadable"
    assert srv_actions.load_action_log() == []           # 只读方(构建投影等)仍按「没有记录」处理,不中断


def test_executor_is_not_called_when_the_log_is_unreadable(ledger):
    ledger["executors"]({"act_trial": "http://127.0.0.1:8096/trial"})
    ledger["log"].write_text("[{", encoding="utf-8")
    assert ledger["post"]("/api/action/invoke", action_id="act_trial", params={"qty": "1"}, operator="张三").status_code == 503
    assert ledger["calls"] == []


def test_corrupt_types_file_is_never_overwritten(ledger):
    ledger["types"].write_text("[{", encoding="utf-8")
    assert ledger["post"]("/api/action/type", cn="补料", creator="王五").status_code == 503
    assert ledger["post"]("/api/action/type/update", id="act_release", desc="x").status_code == 503
    assert ledger["types"].read_text(encoding="utf-8") == "[{"


def test_bom_files_are_read_and_new_ids_are_long(ledger):
    old = {"id": "aaaaaaaa", "action_id": "act_trial", "status": "executed", "operator": "老记录", "params": {}}
    ledger["log"].write_bytes(b"\xef\xbb\xbf" + json.dumps([old]).encode())
    ledger["types"].write_bytes(b"\xef\xbb\xbf" + json.dumps([LOW]).encode())
    done = ledger["post"]("/api/action/invoke", action_id="act_trial", params={"qty": "1"}, operator="张三").json
    assert len(done["id"]) >= 16 and int(done["id"], 16) >= 0
    assert [r["id"] for r in ledger["read_log"]()] == [done["id"], "aaaaaaaa"]


def test_new_record_never_replaces_an_existing_id(ledger, monkeypatch):
    ids = iter(["dup", "dup", "dup", "fresh-1", "dup", "fresh-2"])
    monkeypatch.setattr(bp_actions, "_new_id", lambda: next(ids))
    first = ledger["post"]("/api/action/invoke", action_id="act_trial", params={"qty": "1"}, operator="甲").json
    second = ledger["post"]("/api/action/invoke", action_id="act_trial", params={"qty": "2"}, operator="乙").json
    assert (first["id"], second["id"]) == ("dup", "fresh-1")
    assert [r["operator"] for r in ledger["read_log"]()] == ["乙", "甲"]
    # 定义变更的留痕同样不顶掉已有记录
    ledger["post"]("/api/action/type/update", id="act_release", enabled=False, operator="王五")
    assert [r["id"] for r in ledger["read_log"]()] == ["fresh-2", "fresh-1", "dup"]


def test_trial_records_do_not_evict_real_records(monkeypatch):
    monkeypatch.setattr(bp_actions, "ACTION_LOG_LIMIT", 3)
    monkeypatch.setattr(bp_actions, "TRIAL_LOG_LIMIT", 2)
    trials = [{"id": f"t{i}", "status": "executed", "execution_mode": "simulate"} for i in range(6)]
    real = [{"id": f"r{i}", "status": "executed", "execution_mode": "executor"} for i in range(4)]
    waiting = [{"id": "p", "status": "unknown", "execution_mode": "simulate"}]
    kept = [r["id"] for r in bp_actions._retain(trials + waiting + real)]
    assert kept == ["t0", "t1", "p", "r0", "r1", "r2"]


# ── 6 对外说明按实际回执给出 ──
def _mcp(monkeypatch, reply):
    monkeypatch.setattr(mcp, "_http", lambda *args: (reply, None))


@pytest.mark.parametrize("reply,is_error,wanted,unwanted", [
    ({"ok": True, "id": "r1", "status": "executed", "execution_mode": "decision_capture", "real_writeback": False},
     False, "未写回业务系统", "已写回"),
    ({"ok": True, "id": "r1", "status": "executed", "execution_mode": "executor", "real_writeback": True,
      "result": {"summary": "计划已下发"}}, False, "已写回业务系统", "未写回"),
    ({"ok": True, "id": "r1", "status": "executed", "execution_mode": "executor", "real_writeback": False},
     False, "回执显示未写回业务系统", "仅保存决策记录"),
    ({"ok": True, "id": "r1", "status": "executed", "execution_mode": "simulate", "real_writeback": False},
     False, "只读试算", "已写回"),
    ({"ok": False, "id": "r1", "status": "failed", "execution_mode": "executor", "real_writeback": False,
      "result": {"error": "HTTP 422", "summary": "库存不足"}}, True, "库存不足", "已保存动作决策记录"),
    ({"ok": False, "id": "r1", "status": "unknown", "execution_mode": "executor", "real_writeback": None},
     True, "无法确定是否已写回", "已保存动作决策记录"),
    ({"ok": False, "id": "r1", "status": "failed", "execution_mode": "simulate", "real_writeback": None,
      "result": {"violation": "只读试算的执行器声称写回了业务系统"}}, True, "需人工核对", "已保存动作决策记录"),
    ({"ok": True, "id": "r1", "status": "pending", "execution_mode": "decision_capture", "real_writeback": False},
     False, "人工审批", "已写回"),
    ({"ok": True, "id": "r1", "status": "executed"}, False, "不明确", "未写回业务系统（"),
])
def test_mcp_invoke_reply_follows_the_actual_result(monkeypatch, reply, is_error, wanted, unwanted):
    _mcp(monkeypatch, reply)
    text, error = mcp.call_tool("invoke_action", {"action_id": "a", "operator": "张三", "params": {}})
    assert error is is_error and wanted in text and unwanted not in text


@pytest.mark.parametrize("record,wanted", [
    ({"status": "executing", "execution_mode": "executor", "real_writeback": False}, "回执未到"),
    ({"status": "unknown", "execution_mode": "executor", "real_writeback": None,
      "result": {"summary": "没有拿到完整的回执"}}, "须由人核对业务系统"),
    ({"status": "failed", "execution_mode": "executor", "real_writeback": False, "result": {"error": "HTTP 500"}},
     "这次动作没有成功"),
    ({"status": "executed", "execution_mode": "executor", "real_writeback": True}, "已写回业务系统"),
    ({"status": "pending", "execution_mode": "decision_capture", "real_writeback": False}, "仍在等待人工审批"),
    ({"status": "denied", "approver": "李四", "approve_comment": "不发"}, "尚未批准"),
    ({"execution_mode": "decision_capture", "real_writeback": False}, "未知"),
])
def test_mcp_status_understands_every_state(monkeypatch, record, wanted):
    _mcp(monkeypatch, {"items": [{"id": "r1", "action_cn": "发布计划", "operator": "张三", "ts": "2026-01-01", **record}]})
    text, error = mcp.call_tool("get_action_status", {"id": "r1"})
    assert not error and wanted in text
    if record.get("real_writeback") is not False and record.get("status") not in ("pending", "denied"):
        assert "real_writeback=False" not in text


def test_mcp_listing_names_configured_executors(monkeypatch):
    types = [{"id": "act_release", "cn": "发布计划", "risk": "high", "params": []}]
    _mcp(monkeypatch, {"types": types, "execution": {"executors": ["act_release", "act_trial"], "simulate_only": ["act_trial"]}})
    text, _ = mcp.call_tool("list_actions", {})
    assert "可写回业务系统的 act_release" in text and "只做试算、不写回的 act_trial" in text
    _mcp(monkeypatch, {"types": types, "execution": {"executors": ["act_trial"], "simulate_only": ["act_trial"]}})
    text, _ = mcp.call_tool("list_actions", {})
    assert "可写回业务系统的" not in text and "只做试算" in text
    _mcp(monkeypatch, {"types": types, "execution": {"executors": ["act_release"]}})
    text, _ = mcp.call_tool("list_actions", {})
    assert "可写回业务系统的 act_release" in text and "只做试算" not in text
    for execution in ({"executors": []}, None, "bad"):
        _mcp(monkeypatch, {"types": types, "execution": execution})
        assert "未写回业务系统" in mcp.call_tool("list_actions", {})[0]
    for tool in mcp.TOOLS[:3]:
        assert "当前不写回业务系统" not in tool["description"] and "当前只保存决策记录" not in tool["description"]


@pytest.mark.parametrize("approver", ["张三​", "张 三", " 张三 ", "张　三"])
def test_self_approval_ignores_spacing_and_invisible_characters(approver):
    assert bp_actions._same_person(approver, "张三")
    assert bp_actions._same_person("ＺＨＡＮＧ", "zhang")
    assert not bp_actions._same_person("李四", "张三") and not bp_actions._same_person("", "")


def test_blank_action_files_count_as_empty_and_corrupt_ones_name_the_file(tmp_path):
    blank = tmp_path / "action_log.json"
    blank.write_text("  \n")
    assert srv_actions._read_list(str(blank), strict=True) == []
    blank.write_text("{broken")
    with pytest.raises(srv_actions.ActionStoreError, match="action_log.json"):
        srv_actions._read_list(str(blank), strict=True)


@pytest.mark.parametrize("sql", ['SELECT * FROM "pragma_database_list"', "SELECT * FROM [pragma_database_list]",
                                 "SELECT * FROM `pragma_table_info`('t')"])
def test_quoted_pragma_functions_are_not_read_only(sql):
    import srv_context
    assert not srv_context.sql_is_readonly(sql)
