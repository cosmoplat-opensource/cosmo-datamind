#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把图谱转成页面与导出用的节点和边(DR-259)。只做计算,不读写文件。"""
import os

import build_references
import cq_check
import ir_shape
import ontology_grounding

# ── BFO 2020 / IOF Core 对齐(官方 IRI + 定义域/值域检查)──
_KIND_BFO = ontology_grounding.KIND_DEFAULTS


def _bfo_enabled_for_ir(ir):
    """旧 IR 保持历史 BFO/IOF 行为；带新构建配置的 IR 只在确实选择时启用。"""
    raw = (ir.get("build_manifest") or {}).get("references") if isinstance(ir, dict) else None
    if not isinstance(raw, dict) and isinstance(ir, dict):
        raw = ir_shape.scenario(ir).get("build_references")
    if not isinstance(raw, dict):
        return True
    try:
        return build_references.uses_bfo_iof(raw)
    except ValueError:
        return False


def _iof_node_ann(o, bfo_enabled=True):
    """透传 IOF-AV 注释字段到图节点(缺失则从 kind 推 BFO 范畴);老 IR 无这些字段时优雅降级。"""
    kind = o.get("kind", "object")
    return {"bfo": (o.get("bfo") or _KIND_BFO.get(kind, "Continuant")) if bfo_enabled else None,
            "definition": o.get("definition", ""), "isPrimitive": o.get("isPrimitive"),
            "example": o.get("example", ""), "counterExample": o.get("counterExample", ""),
            "provenance": o.get("provenance"), "maturity": o.get("maturity", ""),
            "industry_reference": o.get("industry_reference"),
            "standard_alignment": o.get("standard_alignment"),
            "reused_from": o.get("reused_from"), "foundational_kind": o.get("foundational_kind"),
            "action_id": o.get("action_id"), "action_spec": o.get("action_spec")}


def _iof_edge_ann(r, verb, source_bfo=None, target_bfo=None, bfo_enabled=True):
    """规范化关系接地；旧 IR 的非官方名称和类别不相容映射不会进入导出。"""
    if not bfo_enabled:
        return {"founded_relation": "", "grounding_iri": "", "grounding_status": "not_selected",
                "grounding_reason": "本轮未选择 BFO/IOF", "temporal": "",
                "semantic": r.get("semantic", ""),
                "semantic_status": ir_shape.semantic_status(r),
                "evidence_status": r.get("evidence_status") or r.get("status", "")}
    item = ontology_grounding.normalize(
        r.get("founded_relation"), r.get("temporal"), verb, source_bfo, target_bfo,
    )
    return {
        "founded_relation": item["relation"],
        "grounding_iri": item["iri"],
        "grounding_status": item["status"],
        "grounding_reason": item["reason"],
        "temporal": item["temporal"],
        "semantic": r.get("semantic", ""),
        "semantic_status": ir_shape.semantic_status(r),
        "evidence_status": r.get("evidence_status") or r.get("status", ""),
    }


def _graph_uses_object_names(ir):
    # 旧构建产物可能没有 kind。关系端点用 name，示例图谱的 links 用 id。
    return "relations" in ir and "links" not in ir


def _key_text(relation, side):
    """连接键的文字写法，复合键按顺序用逗号分隔。"""
    value = (relation.get("evidence") or {}).get(side)
    return ", ".join(map(str, value)) if isinstance(value, (list, tuple)) else str(value or "")


def ir_to_graph(key, ir):
    """统一示例图谱和构建产物的节点、关系及语义注释。"""
    nodes: list = []
    edges: list = []
    if not isinstance(ir, dict):
        return {"nodes": nodes, "edges": edges}
    bfo_enabled = _bfo_enabled_for_ir(ir)
    use_names = _graph_uses_object_names(ir)
    aliases = {}
    for i, obj in enumerate(ir.get("objects") or []):
        identity = obj.get("name") if use_names else obj.get("id")
        tables = ir_shape.table_bindings(obj)
        indicators = obj.get("indicators" if use_names else "supported_metrics") or []
        fields = ir_shape.field_count(obj)
        identity = identity or _obj_key(obj, i)
        alternate = obj.get("id" if use_names else "name")
        if alternate:
            aliases[alternate] = identity
        nodes.append({
            "id": identity, "name": obj.get("cn") or obj.get("name"),
            "kind": obj.get("kind", "object"), "candidate": bool(obj.get("candidate")) and not obj.get("confirmed"),
            "confirmed": obj.get("confirmed") is True,
            "tables": tables, "indicators": indicators, "fields": fields,
            **_iof_node_ann(obj, bfo_enabled),
        })
    categories = {node["id"]: node.get("bfo") for node in nodes}
    # 旧文件中的关系可能引用对象的另一种标识，优先保留图上存在的主标识。
    aliases.update({key: key for key in categories})
    relations, source, target = ir_shape.rels(ir)
    for link in relations or []:
        left, right = link.get(source), link.get(target)
        if left is None or right is None or link.get("status") == "rejected":
            continue
        left, right = aliases.get(left, left), aliases.get(right, right)
        verb = link.get("verb") or "关联"
        edges.append({
            "s": left, "t": right, "verb": verb, "status": link.get("status", ""),
            **({"role": ir_shape.rel_role(link)} if ir_shape.rel_role(link) else {}),
            "overlap": link.get("overlap_pct", link.get("overlap")),
            "human_review": link.get("human_review", ""),
            "usable": cq_check.relation_is_strong(link),
            "relation_id": link.get("relation_id") or link.get("id") or "",
            **{name: value for name, value in (
                ("child_key", _key_text(link, "child_key")), ("parent_key", _key_text(link, "parent_key")),
                ("card", link.get("card"))) if value},
            **_iof_edge_ann(link, verb, categories.get(left), categories.get(right), bfo_enabled),
        })
    return {"nodes": nodes, "edges": edges}


def _obj_key(o, i=0):
    """对象主键:示例 IR 用 id,构建产物用 name"""
    return o.get("id") or o.get("name") or f"_obj{i}"


def _safe_fname(name):
    """把任意输入裁成单一安全文件名组件:丢掉目录部分与路径穿越符,非法则落回占位名。
    供 _forged_path / _custom_skill_path 在 sink 处再裁一次,调用方已校验时也多一道关。"""
    n = os.path.basename(str(name or ""))
    if not n or n in (".", "..") or "/" in n or "\\" in n or ".." in n or n.startswith("."):
        return "__invalid__"
    return n
