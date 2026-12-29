#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""动作类型、调用与审批 blueprint（DR-020 / DR-043）。

路由（8）：GET /api/actions、POST /api/action/type、type/update、type/delete、
invoke、GET log、POST approve、POST resolve。动作默认是可审计的决策记录，不声称写回业务系统。

可执行动作（DR-120、DR-125）：环境变量 DATAMIND_ACTION_EXECUTORS 是 JSON 映射，动作类型 id 对应执行器：
  {"act_x": "http://127.0.0.1:8096/run"}                                   可写回业务系统的执行器
  {"act_y": {"url": "http://127.0.0.1:8096/trial", "simulate_only": true}} 只做试算、不写回的执行器
执行器只能由部署配置指定、只允许本机地址，请求方不能指定；调用不跟随重定向、不走环境代理。
低风险动作在发起时调用执行器；高风险动作在审批通过后调用。问数推演只能调用标了 simulate_only 的执行器。

记录的状态：pending 待审批、executing 已发出调用尚无回执、executed 已执行、failed 执行失败、
unknown 结果未知（超时、连接中断、回执不完整或进程中断）、denied 已驳回。
调用之前先把 executing 落盘；回执里 ok 为 true 才算已执行。结果未知的记录由人核对业务系统后处置。

执行器约定：POST JSON {"params", "operator", "record_id", "idempotency_key", "mode": "simulate"|"execute"}
→ JSON {"ok": bool, "summary": 文字结论, "real_writeback": bool, "effects": [...], 其余字段原样保留}。
同一个 idempotency_key 重复到达时，执行器不应重复执行。
"""
import hashlib
import json
import logging
import math
import os
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Callable

from flask import Blueprint, jsonify, request

import action_objects
import srv_actions
from srv_actions import (
    ACTION_LOG_F,
    ACTION_TYPES_F,
    ActionStoreError,
    action_outcome,
    valid_action_params,
)
from srv_context import _WRITE_LOCK, _atomic_json

bp_actions = Blueprint("actions", __name__)


def load_action_types():
    """本模块读了要再写回:文件损坏时必须报错停下,不能当成空列表(否则下一次保存会覆盖全部记录)。"""
    return srv_actions.load_action_types(strict=True)


def load_action_log():
    return srv_actions.load_action_log(strict=True)


@bp_actions.errorhandler(ActionStoreError)
def _store_unreadable(exc):
    return jsonify({"error": str(exc), "code": "action_store_unreadable"}), 503


ACTION_STATUSES = ("pending", "executing", "executed", "denied", "failed", "unknown")     # 动作记录的全部状态
EXECUTOR_TIMEOUT = 600
STALE_AFTER = EXECUTOR_TIMEOUT + 120       # executing 超过这个秒数仍无回执:进程多半中断过,记为结果未知


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """执行器地址限定为本机;跟随重定向会让实际连接离开本机,所以一律不跟随。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "执行器返回了重定向,已拒绝跟随", headers, fp)


# 不读环境变量里的代理设置(否则发往本机的请求可能被转给代理),不跟随重定向
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
_table_list_fn = None
_scope_fields: Callable[[], dict] = lambda: {}
_scope_matches: Callable[[dict], bool] = lambda record: True


def _executor_spec(action_id):
    """部署配置里为该动作类型指定的执行器 → {"url", "simulate_only"};没有配置、配置不合法或不是本机地址时返回 None。"""
    try:
        conf = json.loads(os.environ.get("DATAMIND_ACTION_EXECUTORS") or "{}")
    except ValueError:
        return None
    entry = conf.get(action_id) if isinstance(conf, dict) else None
    if isinstance(entry, str):
        entry = {"url": entry}
    if not isinstance(entry, dict) or not isinstance(entry.get("url"), str) or not entry["url"]:
        return None
    parsed = urllib.parse.urlparse(entry["url"])
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        return None
    return {"url": entry["url"], "simulate_only": entry.get("simulate_only") is True}


def _action_revision(action):
    """绑定申请时的业务定义及执行配置。展示说明和启停状态另行判断。"""
    definition = {k: v for k, v in action.items() if k not in ("desc", "enabled")}
    payload = json.dumps([definition, _executor_spec(action["id"])], sort_keys=True,
                         ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


_LOG = logging.getLogger(__name__)


class _ReceiptError(ValueError):
    """执行器回执不合约定。说明由本模块写成,可以原样留在记录里。"""


def _run_executor(item, mode="execute"):
    """调用执行器并按回执更新记录;任何失败都留在记录里,不抛出。调用方须已把 executing 状态落盘。"""
    spec = _executor_spec(item["action_id"])
    if not spec:
        return item
    if spec["simulate_only"]:
        mode = "simulate"                      # 只做试算的执行器:无论从哪个入口进来,都只发试算请求
    started = time.time()
    item["execution_mode"] = "simulate" if mode == "simulate" else "executor"
    try:
        payload = json.dumps({"params": item["params"], **({"objects": [o["key"] for o in item["objects"]]} if item.get("objects") else {}),
                              "operator": item["operator"], "record_id": item["id"],
                              "idempotency_key": item["id"], "mode": mode}, ensure_ascii=False).encode()
        req = urllib.request.Request(spec["url"], data=payload, headers={"Content-Type": "application/json"})
        with _OPENER.open(req, timeout=EXECUTOR_TIMEOUT) as resp:
            result = json.loads(resp.read())
        if not isinstance(result, dict):
            raise _ReceiptError("执行器返回的不是 JSON 对象")
        written = result.get("real_writeback", False)
        if not isinstance(written, bool):
            raise _ReceiptError("执行器回执的 real_writeback 必须为布尔值")
        item["real_writeback"] = written
        item["result"] = result
        item["effects"] = [str(e)[:200] for e in (result.get("effects") or [])][:20]
        if result.get("ok") is True:
            item["status"] = "executed"
        elif result.get("ok") is False:
            item["status"] = "failed"
        else:                                   # 回执里没有明确的 ok:不能当作已执行
            item["status"] = "unknown"
            item["result"] = {**result, "error": "回执缺少明确的 ok 字段"}
            if "real_writeback" not in result:
                item["real_writeback"] = None        # 结果未知时不能写成「未写回」
    except urllib.error.HTTPError as exc:      # 执行器答复了错误状态:保留它自己给出的说明
        try:
            body = json.loads(exc.read() or b"{}")
        except Exception:  # noqa: BLE001
            body = {}
        body = body if isinstance(body, dict) else {}
        item["result"] = {"error": f"HTTP {exc.code}", "summary": str(body.get("summary") or exc.reason or "")[:300]}
        if exc.code >= 500 and body.get("ok") is not False:
            # DR-129 5xx 说的是这次通信出了错(执行器中途崩溃、前面的代理超时),不说明业务操作没有提交;
            # 回执里没有明确的 ok=false 时,结果未知,等人核对
            item["status"] = "unknown"
            item["real_writeback"] = None
            item["result"]["summary"] = ((item["result"]["summary"] + ";") if body.get("summary") else "") + \
                "执行器返回了服务端错误且没有给出明确的回执,无法确定是否已执行;请核对业务系统后处置"
        else:                                   # 4xx(请求被拒收),或回执明确说了没有成功
            item["status"] = "failed"
            written = body.get("real_writeback", False)
            item["real_writeback"] = written if isinstance(written, bool) else None
    except Exception as exc:  # noqa: BLE001 —— 失败留在记录里,接口照常应答
        reason = getattr(exc, "reason", exc)
        refused = isinstance(reason, ConnectionRefusedError) or isinstance(exc, ConnectionRefusedError)
        # 连接被拒说明请求没有送达,可以确定没执行;超时、连接中断、回执解析失败时执行器可能已经执行,结果未知
        item["status"] = "failed" if refused else "unknown"
        if not refused:
            item["real_writeback"] = None            # 可能已经执行:是否写回同样未知
        # 网络、系统异常的原文可能带执行器的内网地址和端口:记录与接口里只留异常类型和固定说明,原文只进服务端日志
        if isinstance(exc, _ReceiptError):
            detail = str(exc)
        else:
            _LOG.warning("动作 %s 调用执行器失败: %r", item.get("id"), exc)
            detail = "调用执行器时连接失败或回执无法解析"
        item["result"] = {"error": f"{type(exc).__name__}: {detail}",
                          **({} if refused else {"summary": "没有拿到完整的回执,无法确定是否已执行;请核对业务系统后处置"})}
    if mode == "simulate" and item.get("real_writeback") is True:
        # 只读试算却声称写回:不当作成功,也不把「已写回」记成事实;留痕待人核对业务系统
        item["status"] = "failed"
        item["real_writeback"] = None
        item["result"] = {**item.get("result", {}), "violation": "只读试算的执行器声称写回了业务系统"}
    item["executor_seconds"] = round(time.time() - started, 1)
    return item


def _new_id():
    return uuid.uuid4().hex[:16]


def _store(item, new=False):
    """new=True 表示首次落盘:编号若与已有记录相同就换一个,不能把已有记录顶掉。"""
    with _WRITE_LOCK:
        log = load_action_log()
        if new:
            taken = {entry.get("id") for entry in log}
            while item["id"] in taken:
                item["id"] = _new_id()
        _save_receipt(log, item)


def _save_receipt(log, item):
    """调用方持有写锁。最新处置或执行回执排在最前面，同一 ID 只保留一次。"""
    previous = [entry for entry in log if entry.get("id") != item["id"]]
    _atomic_json(ACTION_LOG_F, _retain([item, *previous]))


ACTION_LOG_LIMIT = 1000                 # 已了结记录的保留上限;未了结的记录不因日志变长而被删除
TRIAL_LOG_LIMIT = 200                   # 试算记录单独计数:问数反复试算不能把正式记录挤出日志
UNRESOLVED = ("pending", "executing", "unknown")


def _retain(log):
    """保留全部未了结记录、最近 ACTION_LOG_LIMIT 条已了结的正式记录、最近 TRIAL_LOG_LIMIT 条已了结的试算记录。"""
    room = {False: ACTION_LOG_LIMIT, True: TRIAL_LOG_LIMIT}
    kept = []
    for entry in log:
        trial = entry.get("execution_mode") == "simulate"
        if entry.get("status") in UNRESOLVED:
            kept.append(entry)
        elif room[trial]:
            kept.append(entry)
            room[trial] -= 1
    return kept


def _reconcile(log):
    """调用发出后长时间没有回执的记录(进程中断过)改记为结果未知。返回是否有改动。"""
    changed = False
    for item in log:
        if item.get("status") == "executing" and time.time() - float(item.get("exec_started") or 0) > STALE_AFTER:
            item["status"] = "unknown"
            item["real_writeback"] = None
            item["result"] = {"error": "调用发出后没有回执(进程可能中断过)",
                              "summary": "无法确定是否已执行;请核对业务系统后处置"}
            changed = True
    return changed


def _load_reconciled():
    with _WRITE_LOCK:
        log = load_action_log()
        if _reconcile(log):
            _atomic_json(ACTION_LOG_F, log)
    return log


_quality_guard = lambda aid: ""  # noqa: E731


class ObjectAccess:
    """读取动作绑定表的方式,由主应用注入。默认什么都读不到。"""

    def key(self, table):
        """定位一行所用的列(小写)。"""
        return ()

    def columns(self, table):
        return []

    def row(self, table, key):
        """按主键读取当前的一行 → dict 或 None。"""
        return None

    def tables_read(self, sql):
        return []

    def references(self):
        """已核实关系 → [(子表, 子列, 父表, 父列)]。"""
        return []


_objects = ObjectAccess()


def configure_actions(table_list_fn, scope_fields=lambda: {}, scope_matches=lambda record: True, quality_guard=None, objects=None):
    """注入主应用的数据目录读取函数，避免 blueprint 反向导入 ``server``。"""
    global _table_list_fn, _scope_fields, _scope_matches
    global _quality_guard, _objects
    if objects is not None:
        _objects = objects
    if quality_guard is not None:
        _quality_guard = quality_guard
    _table_list_fn = table_list_fn
    _scope_fields, _scope_matches = scope_fields, scope_matches


@bp_actions.get("/api/actions")
def actions_list():
    # 定义变更的留痕只进日志,不计入动作的各项统计
    log = [item for item in _load_reconciled() if _scope_matches(item) and item.get("kind") != DEFINITION_CHANGE]
    types = load_action_types()
    specs = {t["id"]: spec for t in types if (spec := _executor_spec(t["id"]))}
    writers = sorted(tid for tid, spec in specs.items() if not spec["simulate_only"])
    return jsonify({
        "types": [item for item in types if not item.get('source_path_fp') or _scope_matches(item)],
        "pending": sum(1 for item in log if item["status"] == "pending"),
        "executed": sum(1 for item in log if item["status"] == "executed"),
        "denied": sum(1 for item in log if item["status"] == "denied"),
        "failed": sum(1 for item in log if item["status"] == "failed"),
        "executing": sum(1 for item in log if item["status"] == "executing"),
        "unknown": sum(1 for item in log if item["status"] == "unknown"),
        "execution": {
            # 三项都按实际配置的执行器给出:有可写回的执行器时不能再说「未接入、不写回」
            "mode": "executor" if specs else "decision_capture",
            "real_writeback": bool(writers),
            "connector_status": "connected" if writers else ("simulate_only" if specs else "not_connected"),
            # DR-120 配置了执行器的动作类型:这些动作发起或批准后会调用执行器,其余只记录
            "executors": sorted(specs),
            # 其中只做试算、不写回的:问数推演只能调用这一类(DR-125)
            "simulate_only": sorted(tid for tid, spec in specs.items() if spec["simulate_only"]),
        },
    })


def _valid_table(object_table):
    if object_table and _table_list_fn is not None:
        try:
            known = {table["name"].lower() for table in _table_list_fn()}
            if object_table.lower() not in known:
                return False
        except Exception:
            # 数据目录短暂不可读不应阻止登记；后续兼容性/漂移检查会显式报告失配。
            pass
    return True


@bp_actions.post("/api/action/type")
def action_type_create():
    body = request.json or {}
    cn = str(body.get("cn") or "").strip()[:40]
    creator = str(body.get("creator") or "").strip()[:40]
    if not cn:
        return jsonify({"error": "动作名称必填", "code": "param_required"}), 400
    if not creator:
        return jsonify({"error": "创建人必填(姓名或工号,入登记)", "code": "operator_required"}), 400
    risk = body.get("risk") if body.get("risk") in ("low", "high") else "high"
    params = valid_action_params(body.get("params") or [])
    if params is None:
        return jsonify({"code": "invalid_param_schema", "error": "参数设置不正确：参数名须为小写字母开头的字母、数字、下划线；类型须为短文本、长文本、下拉或数字；下拉须填写选项"}), 400
    object_table = str(body.get("object_table") or "").strip()[:60]
    if not _valid_table(object_table):
        return jsonify({"error": f"绑定表 {object_table} 不在数据目录中", "code": "table_not_found"}), 400
    conditions = _conditions(body.get("preconditions") or [], object_table)
    if conditions is None:
        return jsonify(_BAD_CONDITIONS), 400
    type_id = "act_" + uuid.uuid4().hex[:6]
    action_type = {
        "id": type_id,
        "cn": cn,
        "object": str(body.get("object") or "").strip()[:40] or (object_table or "—"),
        "object_table": object_table,
        "desc": str(body.get("desc") or "").strip()[:300],
        "risk": risk,
        "source": "自建动作 · " + creator,
        "params": params,
        **({"preconditions": conditions} if conditions else {}),
        "effects": [{
            "type": "append_event",
            "event": str(body.get("effects_note") or "").strip()[:120] or "动作已登记",
        }],
        "builtin": False,
        "enabled": True,
        "created_by": creator,
        "created_ts": time.strftime("%Y-%m-%d %H:%M"),
        **_scope_fields(),
    }
    with _WRITE_LOCK:
        action_types = load_action_types()
        action_types.append(action_type)
        _atomic_json(ACTION_TYPES_F, action_types)
    return jsonify({"ok": True, "type": action_type})


_BAD_CONDITIONS = {"error": "前置条件不正确：须先绑定有主键的业务表，列须在该表中，比较值不能为空，最多 "
                   + str(action_objects.MAX_CONDITIONS) + " 条", "code": "invalid_precondition"}


def _conditions(raw, table):
    if raw == []:
        return []
    return action_objects.valid_conditions(raw, _objects.columns(table)) if table and _objects.key(table) else None


@bp_actions.post("/api/action/type/update")
def action_type_update():
    body = request.json or {}
    type_id = body.get("id")
    operator = _change_operator(body)
    with _WRITE_LOCK:
        action_types = load_action_types()
        action_type = next((item for item in action_types if item["id"] == type_id), None)
        if not action_type:
            return jsonify({"error": "动作类型不存在", "code": "action_not_found"}), 404
        if action_type.get('source_path_fp') and not _scope_matches(action_type):
            return jsonify({"error": "动作类型属于另一数据库，请切换来源后编辑", "code": "source_mismatch"}), 409
        before = {"risk": action_type.get("risk"), "enabled": action_type.get("enabled") is not False}
        after = dict(before)
        if "enabled" in body:
            after["enabled"] = bool(body["enabled"])
        if not action_type.get("builtin") and body.get("risk") in ("low", "high"):
            after["risk"] = body["risk"]
        changes = _definition_changes(before, after)
        conditions = old_conditions = action_type.get("preconditions") or []
        if not action_type.get("builtin") and ("preconditions" in body or ("object_table" in body and old_conditions)):
            # 换了绑定表而没有重新给出条件时,旧条件也要在新表上成立,不能留下读不到的列
            conditions = _conditions(body.get("preconditions", old_conditions) or [],
                                     str(body.get("object_table", action_type.get("object_table")) or "").strip()[:60])
            if conditions is None:
                return jsonify(_BAD_CONDITIONS), 400
        if conditions != old_conditions:
            changes.append("前置条件:" + "→".join("、".join(map(action_objects.describe, c)) or "无" for c in (old_conditions, conditions)))
            if not operator:
                return jsonify({"error": "修改前置条件须填写操作人(姓名或工号)", "code": "operator_required"}), 400
        # 启用/停用、把高风险降为低风险(降级后再发起就不走审批)都要署名并留痕
        if not operator and (before["enabled"] != after["enabled"] or (before["risk"], after["risk"]) == ("high", "low")):
            return jsonify({"error": "启用、停用或降低风险等级须填写操作人(姓名或工号)", "code": "operator_required"}), 400
        log = load_action_log() if changes else None      # 先确认日志可写,再动定义:不能改了定义却留不下痕
        if "enabled" in body:
            action_type["enabled"] = bool(body["enabled"])
        if "desc" in body:
            action_type["desc"] = str(body["desc"]).strip()[:300]
        if not action_type.get("builtin"):
            if "cn" in body and str(body["cn"]).strip():
                action_type["cn"] = str(body["cn"]).strip()[:40]
            if "risk" in body and body["risk"] in ("low", "high"):
                action_type["risk"] = body["risk"]
            action_type.pop("preconditions", None)
            if conditions:
                action_type["preconditions"] = conditions
            if "object" in body:
                action_type["object"] = str(body["object"]).strip()[:40]
            if "object_table" in body:
                table = str(body["object_table"] or "").strip()[:60]
                if not _valid_table(table):
                    return jsonify({"error": f"绑定表 {table} 不在数据目录中", "code": "table_not_found"}), 400
                action_type["object_table"] = table
            if "params" in body:
                params = valid_action_params(body["params"])
                if params is None:
                    return jsonify({"code": "invalid_param_schema", "error": "参数设置不正确：参数名须为小写字母开头的字母、数字、下划线；类型须为短文本、长文本、下拉或数字；下拉须填写选项"}), 400
                action_type["params"] = params
            if "effects_note" in body:
                action_type["effects"] = [{
                    "type": "append_event",
                    "event": str(body["effects_note"]).strip()[:120] or "动作已登记",
                }]
        elif set(body) - {"id", "enabled", "desc", "operator", "creator"}:
            return jsonify({"error": "内置动作只允许 停用/启用 与修改说明", "code": "builtin_locked"}), 400
        action_type["updated_ts"] = time.strftime("%Y-%m-%d %H:%M")
        _atomic_json(ACTION_TYPES_F, action_types)
        if changes:
            _save_receipt(log, _definition_record(action_type, operator, changes, log))
    return jsonify({"ok": True, "type": action_type})


DEFINITION_CHANGE = "definition_change"       # 日志里「动作类型定义变更」留痕的标记,区别于动作本身的记录


def _change_operator(body):
    """页面的编辑窗口把填写人放在 creator 字段里,两个字段都认。"""
    return str(body.get("operator") or body.get("creator") or "").strip()[:40]


def _definition_changes(before, after):
    words: dict[str, dict] = {"risk": {"high": "高风险", "low": "低风险"}, "enabled": {True: "启用", False: "停用"}}
    names = {"risk": "风险等级", "enabled": "状态"}
    return [f"{names[key]}:{words[key].get(before[key], before[key])}→{words[key].get(after[key], after[key])}"
            for key in ("risk", "enabled") if before[key] != after[key]]


def _definition_record(action_type, operator, changes, log):
    """定义变更的留痕,字段与动作记录一致,用 kind 标明这不是一次动作。调用方持有写锁。"""
    taken = {entry.get("id") for entry in log}
    record_id = _new_id()
    while record_id in taken:
        record_id = _new_id()
    return {
        "id": record_id,
        "kind": DEFINITION_CHANGE,
        "ts": time.strftime("%Y-%m-%d %H:%M"),
        "action_id": action_type["id"],
        "action_cn": "动作类型变更 · " + str(action_type.get("cn") or action_type["id"]),
        "object": action_type.get("object", ""),
        "risk": action_type.get("risk", "low"),
        "operator": operator,
        "params": {},
        "status": "executed",
        "execution_mode": DEFINITION_CHANGE,
        "real_writeback": False,
        "effects": [change + "(已记录)" for change in changes],
        "approver": "",
        "approve_comment": "",
        **_scope_fields(),
    }


@bp_actions.post("/api/action/type/delete")
def action_type_delete():
    body = request.json or {}
    type_id = body.get("id")
    operator = _change_operator(body)
    with _WRITE_LOCK:
        action_types = load_action_types()
        action_type = next((item for item in action_types if item["id"] == type_id), None)
        if not action_type:
            return jsonify({"error": "动作类型不存在", "code": "action_not_found"}), 404
        if action_type.get('source_path_fp') and not _scope_matches(action_type):
            return jsonify({"error": "动作类型属于另一数据库，请切换来源后删除", "code": "source_mismatch"}), 409
        if action_type.get("builtin"):
            return jsonify({"error": "内置动作不可删除(可停用)", "code": "builtin_locked"}), 400
        if not operator:
            return jsonify({"error": "删除动作类型须填写操作人(姓名或工号)", "code": "operator_required"}), 400
        log = load_action_log()
        _atomic_json(ACTION_TYPES_F, [item for item in action_types if item["id"] != type_id])
        _save_receipt(log, _definition_record(action_type, operator, ["动作类型已删除"], log))
    return jsonify({"ok": True})


@bp_actions.post("/api/action/invoke")
def action_invoke():
    """发起动作；低风险直接登记(配置了执行器则调用)，高风险进入审批队列。"""
    body = request.get_json()
    if not isinstance(body, dict):
        return jsonify({"error": "请求体必须为 JSON 对象", "code": "invalid_body"}), 400
    code, out = invoke(body.get("action_id"), body.get("params", {}), body.get("operator"), objects=body.get("objects"))
    return jsonify(out), code


def _examine(action_type, raw):
    """核对动作所针对的对象 → (错误应答或 None, 核对结果)。有前置条件的动作必须指明对象。"""
    conditions = action_type.get("preconditions") or []
    if not raw:
        return ((400, {"error": "这个动作有前置条件，须指明对哪些对象执行", "code": "object_required"}) if conditions else None), []
    table = action_type.get("object_table") or ""
    key = _objects.key(table) if table else ()
    if not key:
        return (409, {"error": "动作没有绑定业务表，或绑定的表没有主键，无法指明对象", "code": "object_not_supported"}), []
    objects = action_objects.clean_objects(raw, key)
    if objects is None:
        return (400, {"error": f"objects 须为 1 到 {action_objects.MAX_OBJECTS} 个对象，每个给出主键 {'、'.join(key)}",
                      "code": "invalid_object"}), []
    checked = action_objects.examine(objects, conditions, lambda k: _objects.row(table, k))
    if why := action_objects.problem(checked):
        return (409, {"error": why, "code": "object_state", "objects": checked}), checked
    return None, checked


@bp_actions.post("/api/action/check")
def action_check():
    """试运行：核对对象当前状态，说明发起后会发生什么。不写记录，也不调用执行器。"""
    body = request.get_json(silent=True) or {}
    action_type = next((t for t in load_action_types() if t["id"] == body.get("action_id")), None)
    if not action_type:
        return jsonify({"error": "动作类型不存在", "code": "action_not_found"}), 404
    if action_type.get("source_path_fp") and not _scope_matches(action_type):
        return jsonify({"error": "动作类型属于另一数据库，请先切换数据源", "code": "source_mismatch"}), 409
    refusal, checked = _examine(action_type, body.get("objects"))
    if refusal and refusal[1]["code"] != "object_state":
        return jsonify(refusal[1]), refusal[0]
    why = "该动作类型已停用,不可发起" if action_type.get("enabled") is False else _quality_guard(action_type["id"])
    spec = _executor_spec(action_type["id"])
    return jsonify({"ok": not refusal and not why, "problem": why or (refusal[1]["error"] if refusal else ""), "objects": checked,
                    "conditions": [action_objects.describe(c) for c in action_type.get("preconditions") or []],
                    "next": "approval" if action_type.get("risk") == "high" else "execute" if spec and not spec["simulate_only"]
                    else "simulate" if spec else "record",
                    "effects": _recorded_effects(action_type)})


@bp_actions.post("/api/action/targets")
def action_targets():
    """查询结果里能对哪些行发起哪些动作：结果须带有动作绑定表的主键，或已核实关系指向它的列。"""
    body = request.get_json(silent=True) or {}
    sql, columns = body.get("sql"), body.get("columns")
    if not isinstance(sql, str) or not isinstance(columns, list):
        return jsonify({"error": "须给出 sql 和 columns", "code": "invalid_param"}), 400
    tables, references = _objects.tables_read(sql), _objects.references()
    out = []
    for t in load_action_types() if tables else []:
        if t.get("enabled") is False or not t.get("object_table") or (t.get("source_path_fp") and not _scope_matches(t)):
            continue
        key = action_objects.key_columns(sql, columns, tables, t["object_table"], _objects.key, references)
        if key:
            out.append({"id": t["id"], "cn": t["cn"], "risk": t.get("risk"), "object": t.get("object"), "key": key})
    return jsonify({"actions": out, "max_objects": action_objects.MAX_OBJECTS})


def invoke(action_id, params, operator, simulate=False, objects=None):
    """发起动作(HTTP 接口与问数推演共用):返回 (状态码, 响应体)。

    simulate=True 是问数推演的调用方式:只允许低风险、且执行器标了 simulate_only 的动作,
    不满足时在调用任何东西、写任何记录之前就拒绝(DR-125)。"""
    try:
        return _invoke(action_id, params, operator, simulate, objects)
    except ActionStoreError as exc:               # 问数推演不经过蓝图的错误处理,这里统一成同一个应答
        return 503, {"error": str(exc), "code": "action_store_unreadable"}


def _invoke(action_id, params, operator, simulate, objects):
    if not isinstance(params, dict):
        return 400, {"error": "params 必须为 JSON 对象", "code": "invalid_param"}
    action_type = next(
        (item for item in load_action_types() if item["id"] == action_id),
        None,
    )
    if not action_type:
        return 404, {"error": "动作类型不存在", "code": "action_not_found"}
    if action_type.get('source_path_fp') and not _scope_matches(action_type):
        return 409, {'error': '动作类型属于另一数据库，请先切换数据源', "code": "source_mismatch"}
    if action_type.get("enabled") is False:
        return 400, {"error": "该动作类型已停用,不可发起", "code": "action_disabled"}
    if problem := _quality_guard(action_type["id"]):
        return 409, {"error": problem, "code": "quality_blocked"}
    spec = _executor_spec(action_type["id"])
    if simulate:
        if action_type.get("risk") == "high":
            return 403, {"error": "高风险动作不能由问数发起,请到动作中心发起并走审批", "code": "simulate_not_allowed"}
        if not spec:
            return 409, {"error": "该动作没有配置执行器,无法试算", "code": "no_executor"}
        if not spec["simulate_only"]:
            return 403, {"error": "该动作的执行器没有标记为只做试算,问数不调用;请到动作中心发起", "code": "simulate_not_allowed"}
    operator = str(operator or "").strip()[:40]
    if not operator:
        return 400, {"error": "操作人必填(姓名或工号)", "code": "operator_required"}
    clean = {}
    for param in action_type["params"]:
        raw_value = params.get(param["name"])
        value = "" if raw_value is None else str(raw_value).strip()
        if param.get("required") and not value:
            return 400, {"error": f"参数「{param['cn']}」必填", "code": "param_required"}
        if param.get("type") == "select" and value and value not in (param.get("options") or []):
            return 400, {"error": f"参数「{param['cn']}」须为 {'/'.join(param.get('options') or [])}", "code": "invalid_param"}
        if param.get("type") == "number" and value:
            try:
                number = float(value)
            except (TypeError, ValueError):
                return 400, {"error": f"参数「{param['cn']}」须为数字", "code": "invalid_param"}
            if not math.isfinite(number):
                return 400, {"error": f"参数「{param['cn']}」须为有限数字", "code": "invalid_param"}
        clean[param["name"]] = value[:500]
    refusal, checked = _examine(action_type, objects)
    if refusal:
        return refusal
    item = {
        "id": _new_id(),
        "ts": time.strftime("%Y-%m-%d %H:%M"),
        "action_id": action_type["id"],
        "action_cn": action_type["cn"],
        "object": action_type.get("object", ""),
        "risk": action_type.get("risk", "low"),
        "operator": operator,
        "params": clean,
        **({"objects": [{"key": c["key"], "state": c["state"]} for c in checked]} if checked else {}),
        "status": "pending" if action_type.get("risk") == "high" else "executed",
        "execution_mode": "decision_capture",
        "real_writeback": False,
        "effects": [],
        "approver": "",
        "approve_comment": "",
        **_scope_fields(),
    }
    if item["status"] == "pending":
        item.update(action_revision=_action_revision(action_type), requested_effects=_recorded_effects(action_type))
    if item["status"] == "executed":
        item["effects"] = _recorded_effects(action_type)
        if spec:
            # 先把「已发出调用、尚无回执」落盘,再调用:进程中途中断也留有记录,按同一个编号对账
            item.update(status="executing", exec_started=time.time())
            _store(item, new=True)
            _run_executor(item, "simulate" if simulate else "execute")
            _store(item)
    if "exec_started" not in item:
        _store(item, new=True)
    return 200, {
        "ok": item["status"] in ("executed", "pending"),
        "id": item["id"],
        "status": item["status"],
        "execution_mode": item["execution_mode"],
        "real_writeback": item["real_writeback"],
        "outcome": action_outcome(item),
        **({"result": item["result"]} if "result" in item else {}),
    }


def _recorded_effects(action_type):
    return [
        ((effect.get("event") or "") + "(已记录)")
        if effect.get("type") == "append_event"
        else (effect.get("target") or effect.get("type") or "")
        for effect in (action_type.get("effects") or [])
    ]


@bp_actions.get("/api/action/log")
def action_log():
    # 最近 200 条之外的待审批记录仍要能处理:全部未了结记录都返回,已了结的只返回最近 200 条
    items, shown = [], 0
    log = [item for item in _load_reconciled() if _scope_matches(item)]
    for item in log:
        if item.get("status") in UNRESOLVED:
            items.append(item)
        elif shown < 200:
            items.append(item)
            shown += 1
    items = [{**item, "outcome": action_outcome(item)} for item in items]
    return jsonify({"items": items, "total": len(log), "truncated": len(items) < len(log)})


def _review_record(log, record_id):
    item = next((entry for entry in log if entry["id"] == record_id), None)
    if not item:
        return None, (jsonify(error="记录不存在", code="record_not_found"), 404)
    if not _scope_matches(item):
        return None, (jsonify(error="动作记录属于另一数据库，请先切换数据源", code="source_mismatch"), 409)
    return item, None


@bp_actions.post("/api/action/approve")
def action_approve():
    """审批形成动作记录；动作配置了执行器时，批准后调用执行器，否则只记录。"""
    body = request.json or {}
    record_id, decision = body.get("id", ""), body.get("decision", "")
    approver = str(body.get("approver") or "").strip()[:40]
    comment = str(body.get("comment") or "").strip()[:300]
    if decision not in ("approve", "deny"):
        return jsonify({"error": "decision 须为 approve/deny", "code": "invalid_param"}), 400
    if not approver:
        return jsonify({"error": "审批人必填", "code": "approver_required"}), 400
    if decision == "deny" and not comment:
        return jsonify({"error": "驳回必须填写意见", "code": "comment_required"}), 400
    with _WRITE_LOCK:
        log = load_action_log()
        item, problem = _review_record(log, record_id)
        if problem:
            return problem
        if decision == "approve" and (problem := _quality_guard(item["action_id"])):
            return jsonify(error=problem, code="quality_blocked"), 409
        if item["status"] != "pending":
            return jsonify({"error": "该动作不在待审批状态", "code": "not_pending"}), 400
        if decision == "approve" and _same_person(approver, item.get("operator")):
            # 发起人和审批人都是自己填的名字,至少由服务端保证不是同一个人
            return jsonify({"error": "不能批准自己发起的动作，请由另一位审批人处理", "code": "self_approval"}), 403
        action_type = next(
            (entry for entry in load_action_types() if entry["id"] == item["action_id"]),
            {},
        ) or {}
        if decision == "approve":
            if not action_type or action_type.get("enabled") is False:
                return jsonify(error="动作已停用或删除，请驳回原申请。", code="action_disabled"), 409
            if item.get("action_revision") != _action_revision(action_type):
                return jsonify(error="无法核对原申请的动作版本，请按现行定义重新申请。", code="action_changed"), 409
            if item.get("objects"):              # 等待审批期间状态可能已经变了:批准前按当前数据再核对一次
                refusal, checked = _examine(action_type, [o["key"] for o in item["objects"]])
                if refusal:
                    return jsonify(refusal[1]), refusal[0]
                item["objects"] = [{"key": c["key"], "state": c["state"]} for c in checked]
        item["approver"] = approver
        item["approve_comment"] = comment
        item["approve_ts"] = time.strftime("%Y-%m-%d %H:%M")
        if decision == "approve":
            item["effects"] = item["requested_effects"]
            if _executor_spec(item["action_id"]):      # 批准后要调用执行器:先记「已发出调用」,回执到了再定结果
                item.update(status="executing", exec_started=time.time())
            else:
                item["status"] = "executed"
        else:
            item["status"] = "denied"
        _save_receipt(log, item)
    if item["status"] == "executing":
        _run_executor(item)                       # 调用在锁外进行,完成后按回执写回记录
        _store(item)
    return jsonify({"ok": item["status"] in ("executed", "denied"), "status": item["status"],
                    "execution_mode": item.get("execution_mode"), "real_writeback": item.get("real_writeback"),
                    "outcome": action_outcome(item),
                    **({"result": item["result"]} if "result" in item else {})})


def _person_key(name):
    """全角/半角、大小写、空白和零宽等不可见字符都不区分:「张 三」「张三\u200b」「ＺＨＡＮＧ」与原名视为同一人。"""
    text = unicodedata.normalize("NFKC", str(name or ""))
    return "".join(ch for ch in text if not ch.isspace() and unicodedata.category(ch) not in ("Cf", "Cc", "Zs")).casefold()


def _same_person(a, b):
    key = _person_key(a)
    return bool(key) and key == _person_key(b)


@bp_actions.post("/api/action/resolve")
def action_resolve():
    """处置结果未知的记录:由人核对业务系统后,确认实际是已执行还是未执行。要署名并写明依据。"""
    body = request.json or {}
    record_id, outcome = body.get("id", ""), body.get("outcome", "")
    operator = str(body.get("operator") or "").strip()[:40]
    comment = str(body.get("comment") or "").strip()[:300]
    if outcome not in ("executed", "failed"):
        return jsonify({"error": "outcome 须为 executed(已执行)或 failed(未执行)", "code": "invalid_param"}), 400
    if not operator or not comment:
        return jsonify({"error": "处置人和核对依据必填", "code": "operator_required"}), 400
    with _WRITE_LOCK:
        log = load_action_log()
        item, problem = _review_record(log, record_id)
        if problem:
            return problem
        if item["status"] != "unknown":
            return jsonify({"error": "只有结果未知的记录需要处置", "code": "not_unknown"}), 400
        item.update(status=outcome, resolved_by=operator, resolve_comment=comment,
                    resolve_ts=time.strftime("%Y-%m-%d %H:%M"))
        if item.get("real_writeback") is None:       # 人核对后的结论:已执行的正式调用即已写回,未执行即未写回
            item["real_writeback"] = (True if item.get("execution_mode") == "executor" else None) if outcome == "executed" else False
        _save_receipt(log, item)
    return jsonify({"ok": True, "status": item["status"], "outcome": action_outcome(item)})
