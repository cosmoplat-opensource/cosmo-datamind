#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本体发布状态与构建记录接口(DR-115、DR-259)。"""
import os
import re
import time
from types import SimpleNamespace
from typing import Any

from flask import Blueprint, jsonify, request

import build_quality
import ir_shape
import observability
import ontology_release
from srv_context import _WRITE_LOCK, WORK, confine
from srv_graph_edits import load_ir_edited
from srv_graph_store import _bad_gkey, load_ir
from srv_state import _load_json

bp_release = Blueprint("release", __name__)
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_release


def configure_release(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


@bp_release.get("/api/ont/release")
def ont_release_get():
    key = request.args.get("graph") or _host.active_graph_key()
    if not key or _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    ir = load_ir(key)
    if ir is None: return jsonify({"error": "图谱不存在"}), 404
    return jsonify({"graph": key, **_host.release_state(key, ir)})


@bp_release.post("/api/ont/release")
def ont_release_set():
    """发布或撤回一张图谱。发布是人的决定:要署名。构建时的验收结论不通过不能发布;
    构建之后有人工编辑时,对编辑后的内容重新做一次验收检查(DR-129),有阻断问题同样不能发布。"""
    body = request.json or {}
    key, action = str(body.get("graph") or ""), str(body.get("action") or "")
    reviewer = str(body.get("reviewer") or "").strip()[:40]
    if not key or _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    if action not in ("publish", "withdraw"): return jsonify({"error": "action 须为 publish 或 withdraw"}), 400
    if not reviewer: return jsonify({"error": "需要署名(reviewer):发布与撤回由具体的人负责"}), 400
    ir = load_ir(key)
    if ir is None: return jsonify({"error": "图谱不存在"}), 404
    if action == "publish":
        quality = ontology_release.quality_of(ir)
        if quality == "fail":
            return jsonify({"error": "验收检查不通过,不能发布;请先处理阻断问题并重新构建",
                            "code": "quality_failed", "release": _host.release_state(key, ir)}), 409
        edited = load_ir_edited(key) or ir
        if ontology_release.revision_of(edited) != ontology_release.revision_of(ir):
            # 发布的是编辑后的内容,构建时的结论管不到它:只看阻断问题(待评审事项与验收问题覆盖不因编辑而重算)
            recheck = build_quality.evaluate(edited)
            if recheck["result"] == "fail":
                return jsonify({"error": "人工编辑之后的内容验收检查不通过,不能发布;请先处理阻断问题",
                                "code": "quality_failed", "release": _host.release_state(key, ir),
                                "blocking_issues": [{"type": i.get("type"), "desc": i.get("desc"), "fix": i.get("fix")}
                                                    for i in recheck["blocking_issues"][:10]]}), 409
        rev = _host.graph_revision(key)
        rec = {"state": "published", "by": reviewer, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
               "revision": rev, "quality": quality}
        # 留一份所发布内容的副本:文件名带修订号,不再改写,供事后核对「当时发布的是什么」
        snap = confine(os.path.join(WORK, "releases"), f"{key}@{rev}.json")
        os.makedirs(os.path.dirname(snap), exist_ok=True)
        if not os.path.exists(snap):
            _host.atomic_json(snap, edited)
    else:
        rec = {"state": "withdrawn", "by": reviewer, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
               "revision": _host.graph_revision(key)}
    with _WRITE_LOCK:
        recs = _host.releases_for_write(); recs[key] = rec
        _host.atomic_json(_host.releases_path(), recs)
    observability.count("ont.release", action=action)
    return jsonify({"ok": True, "graph": key, "release": _host.release_state(key, ir)})


@bp_release.get("/api/build/history/<key>")
def build_history(key):
    """一张本体的构建历程:每轮的诉求、数据源、技能与并入结果。

    继续构建前先看得见「这张图是怎么建起来的」,才谈得上接着建;
    历史存在产物里而非浏览器,换设备、换浏览器都还在。
    """
    k = re.sub(r"[^A-Za-z0-9_]", "", str(key or ""))[:40]
    if not k.startswith("built_"):
        return jsonify({"error": "仅支持自建本体(built_*)"}), 400
    import asset_lifecycle
    # 回收站中的本体只在显式请求删除视图(state=deleted)时可看构建历程。
    if request.args.get("state") != "deleted" and asset_lifecycle.deleted(_host.QA_HOST, k):
        raise asset_lifecycle.LifecycleError("ontology_deleted")
    ir = _load_json(confine(WORK, k + ".json"))
    if not isinstance(ir, dict) or not ir.get("objects"):
        return jsonify({"error": "本体不存在"}), 404
    sc = ir_shape.scenario(ir)
    hist = ir.get("build_history") if isinstance(ir.get("build_history"), list) else []
    rounds = []
    for h in hist:  # type: ignore[union-attr]
        if not isinstance(h, dict): continue
        mg = h.get("merge") or {}
        rounds.append({"round": h.get("round"), "at": h.get("at"),
                       "request": str(h.get("request") or "")[:2000],
                       "source": (h.get("source") or {}).get("name") or "",
                       "skills": h.get("skills") or [], "method": h.get("method") or "",
                       "references": h.get("references"),
                       "cq_count": len(h.get("cqs") or []),
                       "tables": (h.get("evidence") or {}).get("tables"),
                       "documents": (h.get("evidence") or {}).get("documents"),
                       "merged": {kk: mg.get(kk) for kk in
                                  ("objects_added", "relations_added", "relations_upgraded")} if mg else None})
    return jsonify({"key": k, "name": sc.get("name") or k,
                    "iterations": sc.get("iterations") or (len(rounds) or 1),
                    "objects": len(ir.get("objects") or []),
                    "relations": len(ir_shape.rels(ir)[0] or []),
                    "references": (ir.get("build_manifest") or {}).get("references"),
                    "rounds": rounds})
