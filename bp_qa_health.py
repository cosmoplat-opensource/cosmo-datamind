#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""问数质量 blueprint(DR-242)。路由(3):GET /api/qa/health、GET /api/qa/terms、POST /api/qa/terms/ignore。"""
from flask import Blueprint, jsonify, request

import qa_health

bp_qa_health = Blueprint("qa_health", __name__)
_deps: dict = {}


def configure_qa_health(**deps):
    """obs_dir、source、load_graph、graph_name、feedback 为函数;terms 为 JsonStore。"""
    _deps.update(deps)


@bp_qa_health.get("/api/qa/health")
def health():
    try:
        days = int(request.args.get("days") or 14)
    except ValueError:
        days = 0
    if not 1 <= days <= qa_health.MAX_DAYS:
        return jsonify({"error": f"days 须为 1 到 {qa_health.MAX_DAYS} 的整数", "code": "invalid_param", "field": "days"}), 400
    out = qa_health.summarize(_deps["obs_dir"](), days, _deps["source"]())
    first = out["days"][0]["date"]
    rows = [f for f in _deps["feedback"]() if str(f.get("ts") or "") >= first]
    out["feedback"] = {"useful": sum(f.get("verdict") == "useful" for f in rows),
                       "needs_work": sum(f.get("verdict") == "needs_work" for f in rows),
                       "open": sum(f.get("verdict") == "needs_work" and not f.get("resolved") for f in rows)}
    return jsonify(out)


def _vocabulary(graph):
    ir = _deps["load_graph"](graph)
    return qa_health.vocabulary(ir) if ir else None


@bp_qa_health.get("/api/qa/terms")
def terms():
    rows = qa_health.pending_terms(_deps["terms"].load(), _deps["source"](), _vocabulary)
    objects = {}
    for graph in {r["graph"] for r in rows}:
        ir = _deps["load_graph"](graph) or {}
        objects[graph] = {"name": _deps["graph_name"](graph),
                          "objects": [{"id": o.get("id") or o.get("name"), "name": o.get("cn") or o.get("name")}
                                      for o in ir.get("objects") or [] if o.get("id") or o.get("name")]}
    return jsonify({"terms": rows, "graphs": objects, "min_times": qa_health.MIN_TIMES})


@bp_qa_health.post("/api/qa/terms/ignore")
def ignore():
    body = request.get_json(silent=True) or {}
    source, found = _deps["source"](), []

    def mark(rows):
        for r in rows:
            if (r.get("term"), r.get("graph"), r.get("source")) == (body.get("term"), body.get("graph"), source):
                r["ignored"] = True
                found.append(r)
        return rows
    _deps["terms"].update(mark)
    return jsonify({"ok": True}) if found else (jsonify({"error": "没有找到这个说法，请刷新后重试", "code": "term_not_found"}), 404)
