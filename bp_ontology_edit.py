#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本体修改接口(DR-259):审阅、应用修改、撤销和修改记录。"""
import sqlite3
import time
from types import SimpleNamespace
from typing import Any

from flask import Blueprint, jsonify, request

import ir_shape
from srv_build_proposals import _rejected_patterns, _review_history
from srv_context import _WRITE_LOCK, ro_connect
from srv_graph_edits import (
    LOCAL_OPS,
    REVIEW_OPS,
    _edits_path,
    _load_edits,
    _rels,
    apply_any,
    edit_replay_failures,
    load_ir_edited,
)
from srv_graph_store import _bad_gkey
from srv_state import _public_error, _safe_ident, _strip_paths

bp_ontology_edit = Blueprint("ontology_edit", __name__)
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_ontology_edit


def configure_ontology_edit(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


@bp_ontology_edit.get("/api/ont/accuracy")
def ont_accuracy():
    """按系统原判及关系动词统计人工通过率。

    工业AI 要取得工程师信任,每条输出须能答三问:基于什么数据(已有 provenance)、
    依据什么规则(已有关系接地)、**历史上类似情况准确率**(此端点)。
    样本不足时如实返回 insufficient,不给百分比。
    """
    return jsonify(_review_history(force=bool(request.args.get("force"))))


@bp_ontology_edit.get("/api/ont/rejected-patterns")
def ont_rejected_patterns():
    """人审否决过的关系模式(即注入构建提示的『已知误判模式』),供页面展示与审计。"""
    limit = request.args.get("limit") or "8"
    if not limit.isdecimal():
        return jsonify({"error": "limit 须为正整数", "field": "limit"}), 400
    return jsonify({"patterns": _rejected_patterns(limit=min(int(limit), 200))})


def _review_evidence(l):
    """关系证据里供评审者判断的部分(只取结构化字段,不带整份证据)。"""
    ev = l.get("evidence") or {}
    orph = ev.get("orphans") or ev.get("orphan_tolerant") or {}
    out = {k: ev.get(k) for k in ("child_key", "parent_key", "child_distinct", "matched_distinct", "parent_unique",
                                   "child_unique", "name_ok", "direction", "evidence_complete", "source", "decision",
                                   "condition", "verified_on_sample")}
    out["overlap"] = ev.get("overlap", l.get("overlap"))
    ov = out["overlap"]
    # 子键取值里在父表找不到的比例:证据里有记录就用记录的,否则由重叠率得出
    out["orphan_rate"] = orph.get("orphan_rate") if orph.get("orphan_rate") is not None else (
        round(1 - ov / 100.0, 3) if isinstance(ov, (int, float)) and not isinstance(ov, bool) and 0 <= ov <= 100 else None)
    out["sample_limited"] = ev.get("sample_limited") or None
    out["valid_rows"] = (ev.get("valid_rows") or {}).get("rule")
    return {k: v for k, v in out.items() if v is not None}


def _relation_samples(ir, src, tgt, ev, limit=5):
    """子键里能在父表找到、找不到的取值各取几例(只读、限时),供评审者判断孤儿记录是脏数据还是根本不是引用。"""
    tab = {str(o.get("id") or o.get("name")): _host.obj_table(o) for o in ir.get("objects", [])}
    ct, pt = _safe_ident(tab.get(src)), _safe_ident(tab.get(tgt))
    ck, pk = _safe_ident(ev.get("child_key")), _safe_ident(ev.get("parent_key"))
    if not (ct and pt and ck and pk):
        return {"error": "复合键或未绑定表的关系暂不提供取值样例"}
    db = _host.source_graph_path(ir)
    if not db:
        return {"error": "该图谱的数据来源不可用"}
    out = {"child": f"{ct}.{ck}", "parent": f"{pt}.{pk}", "matched": [], "unmatched": []}
    try:
        con = ro_connect(db)
    except (OSError, sqlite3.Error) as e:
        return {"error": "数据来源打不开:" + type(e).__name__}
    try:
        deadline = time.time() + 4
        con.set_progress_handler(lambda: 1 if time.time() > deadline else 0, 10000)
        base = (f'SELECT DISTINCT c."{ck}" FROM "{ct}" c WHERE c."{ck}" IS NOT NULL AND TRIM(CAST(c."{ck}" AS TEXT)) <> \'\' '
                f'AND {{neg}} EXISTS (SELECT 1 FROM "{pt}" p WHERE CAST(p."{pk}" AS TEXT) = CAST(c."{ck}" AS TEXT)) LIMIT {int(limit)}')
        for name, neg in (("matched", ""), ("unmatched", "NOT")):
            out[name] = [str(v)[:80] for (v,) in con.execute(base.format(neg=neg))]
    except sqlite3.Error as e:
        out["error"] = "取样未完成:" + ("超时" if "interrupted" in str(e) else type(e).__name__)
    finally:
        con.close()
    return out


@bp_ontology_edit.get("/api/ont/review")
def ont_review():
    """按业务角色分别列出物理键证据、语义检查和人工复核结果。"""
    key = request.args.get("graph", _host.active_graph_key())
    if _bad_gkey(key): return jsonify({"error": "bad key"}), 400
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    rels, ks, kt = _rels(ir)
    disp = {}
    for o in ir.get("objects", []):
        oid = str(o.get("id") or o.get("name"))
        disp[oid] = o.get("cn") or o.get("name") or oid
    tab = {str(o.get("id") or o.get("name")): ir_shape.single_table(o) for o in ir.get("objects", [])}
    rows = []
    for l in rels:
        s, t = str(l.get(ks)), str(l.get(kt))
        st, sem, hr = l.get("status", ""), ir_shape.semantic_status(l), l.get("human_review", "")
        rows.append({"s": s, "t": t, "sn": disp.get(s, s), "tn": disp.get(t, t),
                     "role": ir_shape.rel_role(l), "ref": ir_shape.rel_ref(l),      # DR-114 同一对对象的多种关系各占一行
                     # DR-107 评审依据:取证的键、取值统计、孤儿与抽样情况、裁决说明、分流给出的「还缺什么」
                     "evidence": _review_evidence(l), "note": str(l.get("note") or "")[:400],
                     "why_review": str((l.get("review") or {}).get("reason") or "")[:300],
                     "priority": (l.get("review") or {}).get("priority"),
                     "child_table": tab.get(s, ""), "parent_table": tab.get(t, ""),
                     "verb": l.get("verb", "关联"), "card": l.get("card", ""), "status": st,
                     "semantic": sem, "overlap": l.get("overlap", l.get("overlap_pct")),
                     "human_review": hr, "reason": l.get("review_reason", ""),
                     "by": l.get("review_by", ""), "time": l.get("review_time", ""),
                     "pending": (hr == "") and (st == "candidate" or sem in ir_shape.SEMANTIC_DISPUTES)})
    rows.sort(key=lambda r: (not r["pending"], r["status"] == "rejected", r["s"]))
    objs = []
    for o in ir.get("objects", []):
        oid = str(o.get("id") or o.get("name"))
        cand = bool(o.get("candidate", False)) and not o.get("confirmed", False)
        objs.append({"id": oid, "name": o.get("cn") or o.get("name") or oid, "kind": o.get("kind", "object"),
                     "candidate": cand, "confirmed": o.get("confirmed") is True, "tables": ir_shape.table_bindings(o),
                     "by": o.get("review_by", ""), "reason": o.get("review_reason", ""), "time": o.get("review_time", "")})
    objs.sort(key=lambda x: (not x["candidate"], x["id"]))
    counts = {"total": len(rows), "pending": sum(1 for r in rows if r["pending"]),
              "approved": sum(1 for r in rows if r["human_review"] == "approved"),
              "rejected": sum(1 for r in rows if r["human_review"] == "rejected"),
              "disputed": sum(1 for r in rows if r["semantic"] in ir_shape.SEMANTIC_DISPUTES),
              "objects": len(objs), "obj_candidate": sum(1 for x in objs if x["candidate"])}
    import workload_concepts
    semantic = [{**c, 'kind': kind, 'target': 'semantic:' + kind + ':' + workload_concepts.proposal_id(kind, c)}
                for kind in ('concepts', 'themes', 'derived', 'caveats') for c in ir.get(kind) or []]
    counts['semantic_pending'] = sum(c.get('status') != 'rejected' and (c.get('status') not in ('asserted', 'certified')
                                      or c.get('binding_status') in ('stale', 'unresolved')) for c in semantic)
    # 分流移出图谱的关系(自动驳回、无数据暂缓):此前没有任何读取方,评审者看不到它们被移走(DR-107)
    aside = []
    for side, decision in (("rejected_relations", "reject"), ("deferred_relations", "defer")):
        for l in ir.get(side) or []:
            if not isinstance(l, dict): continue
            s, t = str(l.get(ks) or l.get("source_concept")), str(l.get(kt) or l.get("target_concept"))
            aside.append({"s": s, "t": t, "sn": disp.get(s, s), "tn": disp.get(t, t), "verb": l.get("verb", "关联"),
                          "decision": (l.get("triage") or {}).get("decision") or decision,
                          "reason": str((l.get("triage") or {}).get("reason") or "")[:300],
                          "evidence": _review_evidence(l)})
    counts["set_aside"] = len(aside)
    return jsonify({"graph": key, "counts": counts, "rows": rows, "objects": objs, 'semantic': semantic,
                    "set_aside": aside, "replay_failed": edit_replay_failures(key),
                    "undoable": len(_load_edits(key).get("ops") or [])})


@bp_ontology_edit.post("/api/ont/apply")
def ont_apply():
    """白名单编辑(confirm/rename/verb/add_*/remove_*/set_*),按图谱记操作日志,可撤销"""
    body = request.json or {}
    if "ops" in body:
        return _ont_apply_batch(body)
    key, op = body.get("graph") or _host.active_graph_key(), body.get("op") or {}
    if not isinstance(op, dict):
        return jsonify({"error": "op 须为对象,形如 {\"op\": \"confirm_relation\", \"target\": \"rel:A->B\"}", "field": "op"}), 400
    _kind = op.get("op")
    try:
        import serve_claw as SC
        _allowed = tuple(SC.ALLOWED_OPS) + REVIEW_OPS + LOCAL_OPS
    except Exception as e:
        # 引擎缺失时仍放行本地算子:别名/人审是 DataMind 自有能力,不该被上游离线卡住
        if _kind not in (REVIEW_OPS + LOCAL_OPS):
            return jsonify({"error": _public_error(e, "编辑引擎未就绪")}), 503
        _allowed = REVIEW_OPS + LOCAL_OPS
    if _kind not in _allowed:
        return jsonify({"error": f"非白名单操作: {_kind}"}), 400
    reviewer = (body.get("reviewer") or op.get("reviewer") or "").strip()[:40]
    if reviewer: op["reviewer"] = reviewer
    op.setdefault("ts", time.strftime("%Y-%m-%d %H:%M"))
    # DR-027 审计来源:chat=对话建议被人采纳 / review=评审台人工发起 / api=外部直调。
    # 必须可区分——「AI 提的被采纳」与「人自己决定的」责任归属不同,审计要分得开。
    src = (body.get("source") or op.get("source") or "api").strip()[:20]
    op["source"] = src if src in ("chat", "review", "graph", "api") else "api"
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    try: apply_any(ir, op)
    except Exception as e: return jsonify({"error": f"应用失败: {_strip_paths(e)}"}), 400
    with _WRITE_LOCK:
        ed = _load_edits(key); ed["ops"].append(op)
        _host.atomic_json(_edits_path(key), ed)
        n = len(ed["ops"])
    return jsonify({"ok": True, "ops": n})


def _ont_apply_batch(body):
    """一次提交多条人审决定(DR-107):先在副本上逐条试应用,任何一条不成立则整批不记;全部成立后一次写入。
    只接受人审与本地编辑算子,必须署名。来源缺省记为 review。"""
    key, ops = body.get("graph") or _host.active_graph_key(), body.get("ops")
    reviewer = str(body.get("reviewer") or "").strip()[:40]
    if not isinstance(ops, list) or not ops or len(ops) > 500:
        return jsonify({"error": "ops 须为 1 到 500 条操作的列表"}), 400
    if not reviewer:
        return jsonify({"error": "批量评审必须填写评审人"}), 400
    src = str(body.get("source") or "review").strip()[:20]
    src = src if src in ("chat", "review", "graph", "api") else "api"
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    stamp, prepared = time.strftime("%Y-%m-%d %H:%M"), []
    for i, raw in enumerate(ops):
        if not isinstance(raw, dict) or raw.get("op") not in (REVIEW_OPS + LOCAL_OPS):
            return jsonify({"error": f"第 {i + 1} 条不是可批量提交的操作", "failed_index": i}), 400
        op = {"op": raw["op"], "target": str(raw.get("target") or "")[:300], "params": raw.get("params") or {},
              "reason": str(raw.get("reason") or "")[:300], "reviewer": reviewer, "ts": stamp, "source": src}
        try: apply_any(ir, op)
        except Exception as e:                                  # noqa: BLE001
            return jsonify({"error": f"第 {i + 1} 条应用失败: {_strip_paths(e)}", "failed_index": i}), 400
        prepared.append(op)
    with _WRITE_LOCK:
        ed = _load_edits(key); ed["ops"].extend(prepared)
        _host.atomic_json(_edits_path(key), ed)
        n = len(ed["ops"])
    return jsonify({"ok": True, "applied": len(prepared), "ops": n})


@bp_ontology_edit.post("/api/ont/undo")
def ont_undo():
    key = (request.json or {}).get("graph") or _host.active_graph_key()
    with _WRITE_LOCK:
        ed = _load_edits(key)
        if not ed["ops"]:
            return jsonify({"error": "无可撤销操作"}), 400
        last = ed["ops"].pop()
        _host.atomic_json(_edits_path(key), ed)
        n = len(ed["ops"])
    return jsonify({"ok": True, "undone": last, "ops": n})


@bp_ontology_edit.get("/api/ont/edits")
def ont_edits():
    return jsonify(_load_edits(request.args.get("graph") or _host.active_graph_key()))
