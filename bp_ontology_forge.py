#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本体副本接口(DR-259):生成、另存、查看、删除和按格式导出。"""
import json
import os
import re
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from flask import Blueprint, jsonify, request

import ir_shape
from ontology_shacl import _validate_shacl
from ontology_turtle import _ir_to_turtle
from qa_application import QAContractError, qa_record_delete
from srv_context import _WRITE_LOCK, _atomic_text
from srv_graph_edits import load_ir_edited
from srv_graph_store import FORGED_DIR, _forged_files, _forged_path
from srv_state import _load_json, _public_error

bp_ontology_forge = Blueprint("ontology_forge", __name__)
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_ontology_forge


def configure_ontology_forge(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


@bp_ontology_forge.get("/api/graph/<key>/export.<fmt>")
def graph_export_fmt(key, fmt):
    """OWL 多格式导出:ttl / jsonld / owl(rdfxml) —— 三格式对所有图谱一致可用"""
    if fmt not in ("ttl", "jsonld", "owl", "rdf", "xml"):
        return jsonify({"error": "格式仅支持 ttl/jsonld/owl/rdf/xml"}), 400
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    from flask import Response
    ttl = _ir_to_turtle(key, ir)
    if fmt == "ttl":
        return Response(ttl, mimetype="text/turtle", headers={"Content-Disposition": f"attachment;filename={key}.ttl"})
    try:
        import rdflib  # 置于 try 内:缺依赖时给可操作提示,而非异常直穿成 500
        g = rdflib.Graph(); g.parse(data=ttl, format="turtle")
    except ImportError:
        return jsonify({"error": "该格式需要 rdflib(pip3 install rdflib);Turtle 格式无此依赖,可直接导出"}), 503
    except Exception as e:
        return jsonify({"error": _public_error(e, "图谱序列化失败，请检查图谱结构")}), 400
    if fmt == "jsonld":
        return Response(g.serialize(format="json-ld"), mimetype="application/ld+json", headers={"Content-Disposition": f"attachment;filename={key}.jsonld"})
    return Response(g.serialize(format="xml"), mimetype="application/rdf+xml", headers={"Content-Disposition": f"attachment;filename={key}.owl"})


@bp_ontology_forge.get("/api/ont/forged")
def ont_forged():
    import asset_lifecycle
    out = []
    for fid, path in _forged_files().items():
        if asset_lifecycle.deleted(_host.QA_HOST, 'forged_' + fid):
            continue
        doc = _load_json(path)
        if not isinstance(doc, dict):
            continue
        rels, _, _ = ir_shape.rels(doc)
        objects = doc.get("objects") or []
        if isinstance(objects, list) and isinstance(rels, list):
            out.append({"id": fid, "name": ir_shape.scenario(doc).get("name") or doc.get("name"),
                        "objects": len(objects), "links": len(rels)})
    return jsonify({"ontologies": out})


@bp_ontology_forge.get("/api/ont/forged/<fid>")
def ont_forged_one(fid):
    if not re.match(r"^[\w\-\u4e00-\u9fff·]+$", fid): return jsonify({"error": "bad id"}), 400
    p2 = _forged_path(fid)
    if not os.path.exists(p2): return jsonify({"error": "不存在"}), 404
    return jsonify(json.load(open(p2)))


def _write_graph_copy(ir, name, ttl=None):
    """JSON 文件用于发现副本。先写附属文件，最后发布 JSON。"""
    fid = "onto_" + uuid.uuid4().hex[:8]
    snapshot = {**ir, "scenario": {**ir_shape.scenario(ir), "name": name}}
    os.makedirs(FORGED_DIR, exist_ok=True)
    base = os.path.join(FORGED_DIR, fid)
    with _WRITE_LOCK:
        if ttl is not None:
            _atomic_text(base + ".ttl", ttl)
        try:
            _host.atomic_json(base + ".json", snapshot)
        except Exception:
            if ttl is not None:
                Path(base + ".ttl").unlink(missing_ok=True)
            raise
    return fid


@bp_ontology_forge.post("/api/ont/save")
def ont_save():
    """保存当前(含编辑)IR 为版本 → 平台本体库 data/forged/(与 serve_claw 同存储)"""
    body = request.json or {}
    key, name = body.get("graph") or _host.active_graph_key(), (body.get("name") or "").strip()
    if not name or len(name) > 40: return jsonify({"error": "需要 name(≤40字)"}), 400
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    fid = _write_graph_copy({**ir, "ontology_key": ir.get("ontology_key") or key}, name)
    return jsonify({"ok": True, "id": fid, "name": name})


@bp_ontology_forge.post("/api/ont/forged/delete")
def ont_forged_delete():
    fid = str((request.json or {}).get("id") or "")
    import asset_lifecycle
    with _WRITE_LOCK:
        logical=asset_lifecycle.legacy_delete(_host.QA_HOST,'forged_'+str(fid),request.json or {})
        if logical is not None:
            return jsonify(logical)
    if not re.match(r"^[\w\-]+$", fid): return jsonify({"error": "bad id"}), 400
    p2 = _forged_path(fid)
    if not os.path.exists(p2): return jsonify({"error": "不存在"}), 404
    try:
        with _WRITE_LOCK:
            qa_record_delete(_host.QA_HOST, 'forged_' + fid)
            os.remove(p2)
    except (QAContractError, OSError):
        return jsonify({"error": "删除记录保存失败，请稍后重试"}), 503
    # 同删 .ttl 伴生文件,避免孤儿。按 json 的实际所在目录取 —— 产物可能在引擎目录,
    # 而写入目录是 workdir,拿写入目录去拼会漏删
    ttl = p2[:-5] + ".ttl"
    if os.path.exists(ttl): os.remove(ttl)
    return jsonify({"ok": True})


@bp_ontology_forge.post("/api/ont/forge")
def ont_forge():
    """原生锻造:当前(含编辑)IR → OWL Turtle + 结构校验(+pyshacl 若装) → 存入本体库(IR+TTL)"""
    body = request.json or {}
    key, name = body.get("graph") or _host.active_graph_key(), (body.get("name") or "").strip()
    if not name: return jsonify({"error": "需要 name"}), 400
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    ir = {**ir, "ontology_key": ir.get("ontology_key") or key,
          "scenario": {**ir_shape.scenario(ir), "name": name}}
    try:
        ttl = _ir_to_turtle(key, ir)
        import rdflib
        g = rdflib.Graph(); g.parse(data=ttl, format="turtle")
    except ImportError:
        return jsonify({"error": "锻造需要 rdflib(pip3 install rdflib)"}), 503
    except Exception:
        return jsonify({"error": "OWL 生成失败，请检查图谱结构和命名空间。"}), 400
    report = _validate_shacl(g)
    shacl = report["status"]
    if shacl == "unavailable":
        shacl = "未安装 pyshacl（跳过）"
    elif shacl == "error":
        shacl = "shacl error: " + report["detail"][:60]
    elif shacl == "violations":
        shacl = f"{report['violations']} violations"
    fid = _write_graph_copy(ir, name, ttl)
    return jsonify({"ok": True, "id": fid, "triples": len(g), "shacl": shacl, "validation": report})
