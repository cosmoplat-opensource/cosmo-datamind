#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""简易版 blueprint(DR-249)。路由(6):GET /simple、GET /api/simple/state、POST /api/simple/prepare、
POST /api/simple/metric、POST /api/simple/metric/delete、POST /api/simple/ask。

和专业版共用数据源、本体和指标:这里登记的指标在专业版的指标中心能看到,专业版登记的在这里也能点选。
"""
import itertools
import os
import re
import sqlite3
import tempfile

from flask import Blueprint, jsonify, request

import ir_shape
import metric_contract
import quick_build
import simple_mode

bp_simple = Blueprint("simple", __name__)
_deps: dict = {}
MAX_TABLES = 200            # 自动找关系的范围;更大的库在专业版里分批构建


def configure_simple(**deps):
    """page、source、tables、keys、active_key、load_graph、open_writable、build_path、write_json、write_lock、
    is_sample、deleted、guard、has_model 均为函数(write_lock 为锁),避免反向导入 ``server``。"""
    _deps.update(deps)


def _body():
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def _english():
    return (request.args.get("lang") or _body().get("lang")) == "en"


def _say(zh, en):
    return en if _english() else zh


def _refuse(message, code, status=400):
    return jsonify({"error": message, "code": code}), status


def _own_key(source):
    """简易版自己的本体键。在专业版里删除过的不再沿用:删除记录仍在,同名写入会被拒绝。"""
    base = "built_simple_" + re.sub(r"[^A-Za-z0-9_-]", "_", source["id"])
    return next(k for n in itertools.count(1) if not _deps["deleted"](k := base if n == 1 else f"{base}_{n}"))


def _graph(source):
    """这个数据源用哪张本体:覆盖全部表的优先;已登记指标的也用。都没有时返回 (None, None),需要先准备。"""
    wanted = {t.lower() for t in _deps["tables"](source["path"])}
    own = _own_key(source)
    keys = [k for k in dict.fromkeys([own, _deps["active_key"](), *_deps["keys"](source["path"])]) if k]
    sample = _deps["is_sample"](source["path"])
    for key in keys:
        ir = _deps["load_graph"](key)
        if not ir:
            continue
        have = {(ir_shape.single_table(o) or "").lower() for o in ir.get("objects") or []}
        if wanted <= have or sample or (key != own and metric_contract.registered(ir)):
            return key, ir
    return None, None


def _editable(source, key):
    return bool(key) and not _deps["is_sample"](source["path"])


@bp_simple.get("/simple")
def page():
    return _deps["page"]()


@bp_simple.get("/api/simple/state")
def state():
    source = _deps["source"]()
    tables = _deps["tables"](source["path"])
    key, ir = _graph(source) if tables else (None, None)
    out = {"source": {"id": source["id"], "name": source["name"]}, "sample": _deps["is_sample"](source["path"]), "tables": len(tables),
           "ready": bool(ir), "graph": key, "editable": _editable(source, key), "has_model": _deps["has_model"](),
           "too_large": len(tables) > MAX_TABLES, "metrics": []}
    if ir:
        out["metrics"] = simple_mode.catalog(source["path"], ir, _english())
        if out["editable"]:
            out["found"] = simple_mode.overview(source["path"], ir, _english())
    return jsonify(out)


@bp_simple.post("/api/simple/prepare")
def prepare():
    """只按数据找出表之间的关系,不调用模型。重新上传后再准备时,还能用的指标保留下来。"""
    source = _deps["source"]()
    tables = _deps["tables"](source["path"])
    if not tables:
        return _refuse(_say("还没有数据，请先上传表格。", "There is no data yet. Please upload a file first."), "no_tables")
    if len(tables) > MAX_TABLES:
        return _refuse(_say(f"这个库有 {len(tables)} 张表，超过简易版一次能处理的 {MAX_TABLES} 张。请在专业版里选择要用的表。",
                            f"This database has {len(tables)} tables. The simple version handles up to {MAX_TABLES}. Please choose tables in the full version."), "too_large")
    if _graph(source)[1]:
        return jsonify({"ok": True, "kept": 0, "dropped": []})
    key = _own_key(source)
    before = _deps["load_graph"](key) or {}
    kept: list[dict] = []
    dropped: list[dict] = []
    for raw, contract in metric_contract.registered(before):
        (dropped if metric_contract.schema_missing(source["path"], contract) else kept).append(raw)
    with _deps["write_lock"]:
        try:
            with tempfile.TemporaryDirectory() as scratch:
                ir = quick_build.build(source["path"], os.path.join(scratch, "graph.json"), source["name"],
                                       source={"id": source["id"], "name": source["name"]}, metrics=kept or None)
        except (ValueError, RuntimeError, OSError, sqlite3.Error):
            return _refuse(_say("没能读懂这份数据，请检查文件后重新上传。", "The data could not be read. Please check the file and upload it again."), "build_failed", 422)
        _deps["write_json"](_deps["build_path"](key), ir)                    # 经统一入口写入:已登记过版本的本体也会更新
    return jsonify({"ok": True, "kept": len(kept), "dropped": [str(m.get("name")) for m in dropped]})


def _writable(source):
    key, _ir = _graph(source)
    if not _editable(source, key):
        return None, None, _refuse(_say("示例数据不能修改，请上传自己的表格。", "The sample data cannot be changed. Please upload your own file."), "read_only", 409)
    return _deps["open_writable"](key)


@bp_simple.post("/api/simple/metric")
def add_metric():
    source = _deps["source"]()
    with _deps["write_lock"]:
        ir, path, err = _writable(source)
        if err:
            return err
        try:
            metric = simple_mode.definition(source["path"], ir, _body(), _english())
        except simple_mode.Refused as exc:
            return _refuse(exc.message, "invalid_metric")
        ir.setdefault("metric_layers", {}).setdefault("atomic", []).append(metric)
        _deps["write_json"](path, ir)
    return jsonify({"ok": True, "id": metric["id"], "name": metric["name"]})


@bp_simple.post("/api/simple/metric/delete")
def delete_metric():
    """只能删除在简易版里登记的;专业版登记的指标有评审记录,在那边停用。"""
    source, wanted = _deps["source"](), str(_body().get("id") or "")
    with _deps["write_lock"]:
        ir, path, err = _writable(source)
        if err:
            return err
        layer = (ir.get("metric_layers") or {}).get("atomic") or []
        rest = [m for m in layer if not (m.get("id") == wanted and wanted.startswith(simple_mode.PREFIX))]
        if len(rest) == len(layer):
            return _refuse(_say("没有找到这个数。", "That number was not found."), "not_found", 404)
        ir["metric_layers"]["atomic"] = rest
        _deps["write_json"](path, ir)
    return jsonify({"ok": True})


@bp_simple.post("/api/simple/ask")
def ask():
    """{"text"} 或 {"metric","by","period","rank","top","where","scope"}。

    能算时返回 state=answer;缺少选择或有没认出的词时返回 state=choose,由使用者点选后再算。"""
    source, body, english = _deps["source"](), _body(), _english()
    _key, ir = _graph(source)
    if not ir:
        return _refuse(_say("请先准备数据。", "Please prepare the data first."), "not_ready", 409)
    db, pick = source["path"], body
    if "text" in body:
        text = str(body.get("text") or "").strip()
        if not text or len(text) > 500:
            return _refuse(_say("请输入 500 字以内的问题。", "Please enter a question of up to 500 characters."), "invalid_text")
        pick = simple_mode.understand(db, ir, text, english)
        if pick["unknown"] or not pick["metric"] or pick["period"] is False or (pick["rank"] and not pick["by"]):
            why = "period" if pick["period"] is False else "metric" if not pick["metric"] else "words" if pick["unknown"] else "by"
            return jsonify({"state": "choose", "why": why, "pick": {**pick, "period": pick["period"] or None}})
    try:
        plan = simple_mode.query(db, ir, pick, english)
    except simple_mode.Refused as exc:
        return _refuse(exc.message, "cannot_compute", 422)
    picked = {k: pick.get(k) for k in ("metric", "by", "period", "rank", "top", "where", "scope")}
    if plan["needs_scope"]:
        return jsonify({"state": "choose", "why": "scope", "scopes": plan["scopes"], "pick": picked})
    problem, note = _deps["guard"](db, plan["sql"])
    if problem:
        return _refuse(problem, "governance_blocked", 409)
    result = metric_contract.execute(db, plan["sql"], limit=simple_mode.ROW_LIMIT)
    if result.get("error"):
        return _refuse(_say("没有算出来，请换一种问法。", "That could not be calculated. Please try another question."), "query_failed", 422)
    rows = result["rows"]
    return jsonify({"state": "answer", "pick": picked, "title": plan["title"], "columns": plan["columns"], "rows": rows,
                    "empty": not rows or all(r[-1] is None for r in rows), "time": plan["time"], "range": plan["range"], "how": plan["how"],
                    "scope": plan["scope"], "sql": plan["sql"], "note": note, "truncated": result["truncated"]})
