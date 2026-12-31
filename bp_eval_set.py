#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评测题集与历次成绩 blueprint(DR-254)。

路由(3):POST /api/eval/set 添加一道题、POST /api/eval/set/delete 删除自己添加的题、GET /api/eval/history 历次成绩。
自己添加的题按数据源分文件保存,参考答案不入库:每次评测时执行参考 SQL 当场算出。"""
import time
import uuid

from flask import Blueprint, jsonify, request

bp_eval_set = Blueprint("eval_set", __name__)
_deps: dict = {}
MAX_OWN = 200
MAX_HISTORY = 50
_KEYS = ("accuracy", "wrong_rate", "over_refusal", "refusal_hit")


def configure_eval_set(**deps):
    """own、history 返回当前数据源的 JsonStore;items 返回当前题集;check(sql) 返回 (使用的表, 列名, 行),SQL 不可用时抛 ValueError。"""
    _deps.update(deps)


def _bad(message, field, status=400):
    return jsonify({"error": message, "code": "invalid_param", "field": field}), status


@bp_eval_set.post("/api/eval/set")
def add():
    body = request.get_json(silent=True) or {}
    texts = {k: body.get(k, "") for k in ("q", "gold_sql", "why")}
    for key, value in texts.items():
        if not isinstance(value, str):
            return _bad("内容须为字符串", key)
    q, sql, why = (texts[k].strip() for k in ("q", "gold_sql", "why"))
    refuse = body.get("refuse") is True
    if not q or len(q) > 500:
        return _bad("请填写问题，不超过 500 字", "q")
    if any(it["q"].strip() == q for it in _deps["items"]()):
        return _bad("题集里已有这个问题", "q", 409)
    item = {"id": "U" + uuid.uuid4().hex[:6], "q": q, "own": True, "ts": time.strftime("%Y-%m-%d %H:%M")}
    if refuse:
        item.update(refuse=True, why=why[:200])
    else:
        if not sql:
            return _bad("请填写参考 SQL；库里没有数据可答的题，请勾选“应当拒答”", "gold_sql")
        try:
            tables, columns, rows = _deps["check"](sql)
        except ValueError as exc:
            return _bad(str(exc), "gold_sql", 422)
        if not rows:
            return _bad("参考 SQL 没有查到数据，无法作为参考答案", "gold_sql", 422)
        item.update(gold_sql=sql, gold_tables=tables, tol=0.01)
        if len(rows) > 1 or len(columns) > 1:
            item["rows"] = True
    full = []

    def push(rows):
        if len(rows) >= MAX_OWN:
            full.append(True)
            return rows
        return [*rows, item]
    _deps["own"]().update(push)
    if full:
        return _bad(f"每个数据源最多保存 {MAX_OWN} 道题", "q", 409)
    return jsonify({"ok": True, "item": item}), 201


@bp_eval_set.post("/api/eval/set/delete")
def delete():
    wanted = str((request.get_json(silent=True) or {}).get("id") or "")
    found: list[dict] = []

    def drop(rows):
        keep = [r for r in rows if r.get("id") != wanted]
        found.extend(r for r in rows if r.get("id") == wanted)
        return keep
    _deps["own"]().update(drop)
    return jsonify({"ok": True}) if found else (jsonify({"error": "没有找到自己添加的这道题", "code": "not_found"}), 404)


@bp_eval_set.get("/api/eval/history")
def history():
    return jsonify({"runs": _deps["history"]().load()[::-1]})


def summary_row(out):
    """一次完整评测在历次成绩里的一行。题集摘要不同的两次成绩不能直接比较,因此一并保存。"""
    arms = (out.get("summary") or {}).get("arms") or {}
    return {"ts": out["ts"], "n": out["n"], "repeats": out["repeats"], "models": out["ledger"]["models"],
            "graph": out["ledger"]["graph"], "set": out["ledger"]["question_set_sha256"], "scoring_version": out["scoring_version"],
            "healthy": bool((out.get("summary") or {}).get("healthy")),
            "arms": {k: {f: v.get(f) for f in _KEYS} for k, v in arms.items()}}


def remember(out):
    _deps["history"]().update(lambda rows: [*rows, summary_row(out)][-MAX_HISTORY:])
