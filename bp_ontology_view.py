#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对象与关系的详情接口(DR-259)。"""


from flask import Blueprint, jsonify, request

import cq_check
import ir_shape
import ontology_grounding
from bp_ontology_edit import _relation_samples
from srv_graph_edits import _okey, _relation_by_role, load_ir_edited
from graph_view import _KIND_BFO, _bfo_enabled_for_ir, _iof_edge_ann

bp_ontology_view = Blueprint("ontology_view", __name__)


@bp_ontology_view.get("/api/ont/object/<key>/<oid>")
def ont_object(key, oid):
    """单对象详情:属性(含中文/证据)/关系/指标 —— 对齐平台 /api/object/<id>"""
    ir = load_ir_edited(key) or {}
    # 图上节点的 id 是对象主键:先按主键找,主键都不中时才认 name,避免别的对象的 name 恰好等于这个主键而被选中
    objs = ir.get("objects", [])
    o = (next((x for x in objs if x.get("id") == oid), None)
         or next((x for x in objs if not x.get("id") and x.get("name") == oid), None)
         or next((x for x in objs if x.get("name") == oid), None))
    if not o: return jsonify({"error": "对象不存在"}), 404
    object_key = o.get("id") or o.get("name")
    rels = []
    for link in ir_shape.bound_relations(ir):
        if object_key not in (link["source"], link["target"]):
            continue
        outgoing = link["source"] == object_key
        rels.append({"dir": "out" if outgoing else "in", "verb": link.get("verb"),
                     "other": link["target"] if outgoing else link["source"], "status": link.get("status"),
                     "role": ir_shape.rel_role(link), "usable": cq_check.relation_is_strong(link),
                     "evidence_status": link.get("evidence_status") or link.get("status"),
                     "semantic_status": ir_shape.semantic_status(link)})
    KMAP = {"object": "对象", "event": "事件", "action": "动作", "asset": "资产", "role": "角色", "ice": "信息内容实体"}
    tables = ir_shape.table_bindings(o)
    bound = {t.casefold() for t in tables}
    ev = o.get("evidence", {}) or {}
    src = "、".join(ev.get("sources", []) or [])
    bfo_enabled = _bfo_enabled_for_ir(ir)
    bfo = (o.get("bfo") or _KIND_BFO.get(o.get("kind"), "MaterialEntity")) if bfo_enabled else ""
    defn = (o.get("definition") or "").strip()
    cex = (o.get("counterExample") or "").strip()
    desc = f'{KMAP.get(o.get("kind"),"对象")}「{o.get("cn") or o.get("name") or object_key}」'
    if bfo:
        desc += f"（上层类 {bfo}）"
    if tables:
        desc += "对应数据表 " + "、".join(tables)
    desc += f"，共 {ir_shape.field_count(o)} 个字段。"
    if src:
        desc += f"来源为{src}。"
    summary = desc
    if defn:
        desc += " " + defn
    if cex:
        desc += f"（反例为{cex}）"
    LNAME = {"atomic": "原子指标", "derived": "派生指标", "composite": "复合指标"}
    metrics = []
    for lk, arr in (ir.get("metric_layers") or {}).items():
        for m in arr:
            if (m.get("table") or "").casefold() in bound:
                metrics.append({"name": m.get("name"), "code": m.get("id"), "table": m["table"], "desc": m.get("desc"),
                                "type": LNAME.get(lk, lk), "unit": m.get("unit")})
    return jsonify({"id": object_key, "cn": o.get("cn"), "name": o.get("name"), "kind": o.get("kind"),
                    "tables": tables, "table": tables[0] if len(tables) == 1 else None, "pk": o.get("pk"), "candidate": o.get("candidate"),
                    "description": desc, "summary": summary, "scene": o.get("scene") or o.get("scenario") or "",
                    "attrs": o.get("attrs", []), "supported_metrics": o.get("supported_metrics", []),
                    "metrics": metrics, "evidence": ev, "relations": rels,
                    # ── IOF-AV 机读注释(供审计/导出/前端展示)──
                    "bfo": bfo, "definition": defn, "isPrimitive": o.get("isPrimitive"),
                    "industry_reference": o.get("industry_reference"),
                    "standard_alignment": o.get("standard_alignment"),
                    "reused_from": o.get("reused_from"), "foundational_kind": o.get("foundational_kind"),
                    "example": o.get("example", ""), "counterExample": cex,
                    "maturity": o.get("maturity", ""), "provenance": o.get("provenance"),
                    "action_id": o.get("action_id"), "action_spec": o.get("action_spec")})


@bp_ontology_view.get("/api/ont/relation/<key>")
def ont_relation(key):
    """按方向和业务角色读取关系证据，保留旧格式中的基数和取值重叠率。"""
    src, tgt = request.args.get("s", ""), request.args.get("t", "")
    ir = load_ir_edited(key) or {}
    try:
        l = _relation_by_role(ir, src, tgt, request.args.get("role"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409
    if not l:
        return jsonify({"error": "关系不存在"}), 404
    ev = l.get("evidence") or {}
    overlap = next((value for source in (ev, l) for k in ("overlap_pct", "overlap")
                    if (value := source.get(k)) is not None), None)
    categories = {}
    for obj in ir.get("objects", []):
        oid = obj.get("id") or obj.get("name")
        if oid:
            categories[oid] = obj.get("bfo") or ontology_grounding.default_category(obj.get("kind"))
    grounding = _iof_edge_ann(l, l.get("verb"), categories.get(_okey(ir, src)), categories.get(_okey(ir, tgt)),
                              _bfo_enabled_for_ir(ir))
    detail = {"source": src, "target": tgt, "role": ir_shape.rel_role(l),
                    "usable": cq_check.relation_is_strong(l), "verb": l.get("verb"), "status": l.get("status"),
                    "evidence_status": l.get("evidence_status") or l.get("status"),
                    "semantic_status": ir_shape.semantic_status(l),
                    "candidate": l.get("candidate"), "note": l.get("note", ""), "card": l.get("card", ""),
                    "child_key": ev.get("child_key"), "parent_key": ev.get("parent_key"),
                    "overlap_pct": overlap, "child_distinct": ev.get("child_distinct"),
                    "sources": ev.get("sources", []),
                    "founded_relation": grounding["founded_relation"],
                    "grounding_iri": grounding["grounding_iri"],
                    "grounding_status": grounding["grounding_status"],
                    "grounding_reason": grounding["grounding_reason"],
                    "temporal": grounding["temporal"],
                    "semantic": l.get("semantic", "")}
    if request.args.get("samples"):                 # DR-107 评审时按需取样,不随每次详情请求查库
        detail["samples"] = _relation_samples(ir, src, tgt, ev)
    return jsonify(detail)   # IOF/BFO 映射检查 + 语义复核标注
