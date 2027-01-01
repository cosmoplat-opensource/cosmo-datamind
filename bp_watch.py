#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""指标预警接口(DR-265):规则的增删、按最近一个完整月份检查、变化拆解。只在页面上提示,不向外发消息。"""
import os
import re
import time
import uuid
from types import SimpleNamespace
from typing import Any

from flask import Blueprint, jsonify, request

import metric_options
import metric_watch
import srv_messages
from srv_context import WORK, _WRITE_LOCK
from srv_state import _for_write, _load_json

bp_watch = Blueprint("watch", __name__)
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_watch
_WATCH_F = os.path.join(WORK, "metric_watch.json")


def configure_watch(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


def _rules():
    value = _load_json(_WATCH_F)
    return [r for r in value if isinstance(r, dict) and r.get("id")] if isinstance(value, list) else []


def _rules_for_write():
    return _for_write(_WATCH_F, "预警规则", list, _rules)


def _graph(key):
    """→ (本体, 数据库)。本体不存在、数据源不可用时抛 Refused。"""
    ir = _host.load_graph(key) if key else None
    if not ir:
        raise metric_options.Refused("本体不存在，请重新选择。")
    db = _host.db_for_source(((ir.get("build_manifest") or {}).get("source") or {}).get("id") or "demo")
    if not db:
        raise metric_options.Refused("数据源不可用，请检查连接。")
    return ir, db


def _checked(rule, english):
    try:
        ir, db = _graph(rule.get("graph"))
        result = metric_watch.monthly(_host.q, db, ir, rule.get("metric"), rule.get("scope"), english)
    except metric_options.Refused as exc:
        return {**rule, "state": "unknown", "reason": "refused", "message": srv_messages.english(exc.message) if english else exc.message}
    except Exception as exc:                                    # noqa: BLE001 —— 一条规则查不了不影响其余规则
        return {**rule, "state": "unknown", "reason": "failed", "message": _host.public_error(exc, "指标没有算出来")}
    return {**rule, **metric_watch.check(rule, result), "name": result["name"], "unit": result["unit"],
            "partial": result["partial"], "series": result["series"][-12:]}


@bp_watch.get("/api/watch")
def watch_list():
    """全部规则和当前状态。graphs 参数只看这些本体的规则。"""
    only = [g for g in (request.args.get("graphs") or "").split(",") if g]
    rules = [r for r in _rules() if not only or r.get("graph") in only]
    items = [_checked(r, request.args.get("lang") == "en") for r in rules]
    return jsonify({"items": items, "alerts": sum(i["state"] == "alert" for i in items)})


@bp_watch.post("/api/watch")
def watch_add():
    body = request.get_json(silent=True) or {}
    try:
        rule = metric_watch.clean(body)
        ir, db = _graph(rule["graph"])
        metric_watch.monthly(_host.q, db, ir, rule["metric"], rule["scope"])       # 先算一遍,算不出来的不保存
    except metric_options.Refused as exc:
        return jsonify({"error": exc.message, "code": "invalid_rule"}), 400
    rule = {"id": "w" + uuid.uuid4().hex[:10], **rule, "created": time.strftime("%Y-%m-%d %H:%M")}
    with _WRITE_LOCK:
        rules = _rules_for_write()
        if len(rules) >= metric_watch.MAX_RULES:
            return jsonify({"error": f"最多保存 {metric_watch.MAX_RULES} 条预警，请先删除不用的。", "code": "too_many"}), 409
        if any({k: r.get(k) for k in ("graph", "metric", "scope", "kind", "value")} == {k: rule[k] for k in ("graph", "metric", "scope", "kind", "value")} for r in rules):
            return jsonify({"error": "已经有一条相同的预警。", "code": "duplicate"}), 409
        _host.atomic_json(_WATCH_F, [*rules, rule])
    return jsonify(_checked(rule, body.get("lang") == "en"))


@bp_watch.post("/api/watch/delete")
def watch_delete():
    rid = (request.get_json(silent=True) or {}).get("id")
    with _WRITE_LOCK:
        rules = _rules_for_write()
        left = [r for r in rules if r["id"] != rid]
        if len(left) == len(rules):
            return jsonify({"error": "这条预警不存在或已删除。", "code": "not_found"}), 404
        _host.atomic_json(_WATCH_F, left)
    return jsonify({"ok": True})


@bp_watch.get("/api/watch/breakdown")
def watch_breakdown():
    month = request.args.get("month") or ""
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month, re.A):
        return jsonify({"error": "月份格式须为 2026-06", "code": "invalid_month"}), 400
    try:
        ir, db = _graph(request.args.get("graph"))
        return jsonify(metric_watch.breakdown(_host.q, db, ir, request.args.get("metric"), month, request.args.get("scope") or None,
                                              request.args.get("lang") == "en"))
    except metric_options.Refused as exc:
        return jsonify({"error": exc.message, "code": "invalid_metric"}), 400
