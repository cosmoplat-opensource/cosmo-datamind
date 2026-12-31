#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本体注释接口(DR-259):补全定义、重新接地、成熟度、元数据和重建。"""
import os
import re
import uuid
from types import SimpleNamespace
from typing import Any

from flask import Blueprint, jsonify, request

import llm_json
import ontology_grounding
from srv_context import _WRITE_LOCK, WORK, confine
from srv_engine import _drv_order, _looks_like_error
from srv_graph_edits import _edits_path, _load_edits, load_ir_edited
from graph_view import _KIND_BFO
from srv_graph_store import IR_SOURCES, _bad_gkey, _forged_path, load_ir

bp_ontology_annotate = Blueprint("ontology_annotate", __name__)
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_ontology_annotate


def configure_ontology_annotate(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


def _ir_write_path(key):
    """图谱键 → 可回写的 IR JSON 路径;只读平台源(cq 的 .js)或非法键返 None,绝不逃逸。"""
    if _bad_gkey(key): return None
    if key.startswith("built_"): return confine(WORK, key + ".json")
    if key.startswith("forged_"):
        p = _forged_path(key[7:]); return p if os.path.exists(p) else None
    src = IR_SOURCES.get(key)
    if src:
        for p in src["paths"]:
            if p.endswith(".json"): return p              # demo→WORK/demo_ir.json、app→WORK/app_ontology_ir.json
    return None


def _open_writable(key, need_objects=False):
    """IR 写端点(enrich/reground/maturity)统一前奏:图谱必填校验 + 可回写路径守卫 + 载图 + 存在性校验。
    成功返回 (ir, write_path, None);失败返回 (None, None, (响应, 状态码))——缺图谱参数/只读源/穿越 400,缺图/缺对象 404。"""
    if not key:   # 写端点必须显式指定图谱,不静默默认到示例主图(防漏传/拼错时误改生产本体)
        return None, None, (jsonify({"error": "需要指定图谱(graph)"}), 400)
    wp = _ir_write_path(key)
    if not wp:
        return None, None, (jsonify({"error": "该图谱为只读平台源,不支持回写(请选示例/应用/构建/锻造图谱)"}), 400)
    import asset_lifecycle
    ir = asset_lifecycle.base(_host.QA_HOST, key)
    if ir is None: ir = load_ir(key)
    if not ir:
        return None, None, (jsonify({"error": "图谱不存在"}), 404)
    if need_objects and not isinstance(ir.get("objects"), list):
        return None, None, (jsonify({"error": "图谱无对象"}), 404)
    return ir, wp, None


def _annotation_unavailable():
    try:
        from agent_runtime import available
        if available():
            return None
    except Exception:
        return jsonify({"error": "智能引擎不可用"}), 503
    return jsonify({"error": "智能引擎离线，无法生成标注"}), 503


def _annotation_reply(prefix, prompt):
    from agent_runtime import available, get_runtime
    engines = available()
    for driver in _drv_order():
        if driver in engines:
            ok, reply = get_runtime(driver).run_turn(f"{prefix}_{uuid.uuid4().hex[:6]}", prompt, timeout=110)
            if ok and reply and not _looks_like_error(reply):
                result = llm_json.extract(reply)
                if result is not None:
                    return result
    return {}


def _llm_define(objs):
    """根据结构元数据提出待复核的定义和概念反例，不生成实例。"""
    items = []
    for o in objs:
        cols = ", ".join(a.get("col", "") for a in (o.get("attrs") or [])[:12])
        tb = o.get("table") or (o.get("tables") or [""])[0]
        items.append(f'- name={o.get("name") or o.get("id")}; cn={o.get("cn") or ""}; kind={o.get("kind")}; table={tb}; 列[{cols}]')
    prompt = ("你是企业本体定义专家。为下列对象各写一条 IOF 风格『属加种差』定义和一个易混淆的概念反例。\n"
              "对象清单:\n" + "\n".join(items) +
              '\n\n只输出一个 JSON(无其它文字):{"<name>":{"definition":"X 是一种 Y,且…(属加种差,简洁准确,基于给定语义,不编造)",'
              '"example":"","counterExample":"类别层面的易混淆概念及辨析(如 报价单仅表达价格意向，不是销售订单)"}, ...}\n'
              "要求:①定义用中文属加种差句式;②不虚构表/列中没有的语义;③反例要有辨析价值;④JSON 的 key 必须是上面给出的 name;"
              "⑤**非循环**:定义体中不得复用被定义术语名本身及其中文名(如定义『销售订单』不得出现『销售订单』字样),用上位类(属)+区别特征(种差)描述,避免自指;"
              "⑥没有实例数据，example 必须为空；反例不得包含虚构的企业名、编号、日期、数量或金额。")
    return _annotation_reply("def", prompt)


@bp_ontology_annotate.post("/api/ont/enrich")
def ont_enrich():
    """为缺少注释的对象生成属加种差定义和概念反例建议并回写 IR。

    默认只补缺失项；``force=1`` 会替换既有自然语言注释。生成内容保持 Provisional，
    仍需人工复核，也不会因此自动宣称符合 IOF。
    """
    body = request.json or {}
    key = body.get("graph")
    force = body.get("force") in (True, "1", "true")
    limit = body.get("limit", 60)
    if type(limit) not in (int, str) or not re.fullmatch(r"[0-9]{1,9}", str(limit)) or int(limit) < 1:
        return jsonify({"error": "limit 必须为正整数"}), 400
    limit = min(int(limit), 120)
    ir, wp, err = _open_writable(key, need_objects=True)
    if err: return err
    objs = ir["objects"]
    targets = [o for o in objs if force or not (o.get("definition") or "").strip()][:limit]
    if not targets: return jsonify({"ok": True, "enriched": 0, "note": "所有对象已有定义,无需补全"})
    err = _annotation_unavailable()
    if err: return err
    enriched = 0
    for i in range(0, len(targets), 20):                  # 分批≤20,控 prompt 体量防超时
        batch = targets[i:i + 20]
        idx = {(o.get("name") or o.get("id")): o for o in batch}
        gen = _host.bounded(lambda b=batch: _llm_define(b), 120) or {}
        for nm, ann in gen.items():
            o = idx.get(nm)
            if not o or not isinstance(ann, dict): continue
            d = ann.get("definition")
            if not isinstance(d, str) or not d.strip(): continue
            # 自然语言定义不等于 OWL 等价类公理，仍按原始类（primitive class）处理。
            o["definition"] = d.strip(); o["isPrimitive"] = True
            # 该端点没有读取实例行；模型即使违反提示返回正例，也不得落入产物。
            if not ((o.get("example_provenance") or {}).get("status") == "observed"):
                o["example"] = ""
                o["example_provenance"] = {"status": "withheld_no_source",
                                             "note": "定义补全没有实例证据输入"}
            o["definition_status"] = "model_proposed_pending_review"
            counter = ann.get("counterExample")
            if isinstance(counter, str) and counter.strip():
                o["counterExample"] = counter.strip()
                o["counterexample_status"] = "illustrative_pending_review"
            o.setdefault("maturity", "Provisional")
            o["bfo"] = o.get("bfo") or _KIND_BFO.get(o.get("kind"), "MaterialEntity")
            enriched += 1
    if enriched:
        with _WRITE_LOCK: _host.atomic_json(wp, ir)            # 原子回写(只增注释字段,非破坏)
    return jsonify({"ok": True, "enriched": enriched, "targets": len(targets),
                    "note": f"已为 {enriched}/{len(targets)} 个对象生成待复核的定义和概念反例；因未读取实例行，不生成正例" + ("" if enriched else ",引擎未产出有效建议")})


_VERB_VOCAB = ["归属", "包含", "组成", "产生", "输出", "触发", "输入", "服务", "参与", "承载", "实现", "描述"]


def _rel_ends(r):
    """兼容 links(source/target)与 relations(source_concept/target_concept)两种关系结构。"""
    if "source" in r or "target" in r: return r.get("source"), r.get("target")
    return r.get("source_concept"), r.get("target_concept")


def _llm_verbs(pairs):
    """按批内序号选择受控动词，区分同一对象对之间的不同关系。"""
    lines = [f'{i}. {sn}({scn}) → {tn}({tcn})' for i, (sn, scn, tn, tcn) in enumerate(pairs)]
    prompt = ("你是本体关系标注专家。为每条『源→目标』关系,从受控词表选一个最贴切的关系动词。\n"
              f"受控词表(只能选其一):{'|'.join(_VERB_VOCAB)}\n关系清单:\n" + "\n".join(lines) +
              '\n\n只输出 JSON(无其它文字):{"<序号>":"动词", ...};动词必须来自受控词表,序号对应上面每条。')
    data = _annotation_reply("vb", prompt)
    return {i: data[str(i)] for i in range(len(pairs)) if data.get(str(i)) in _VERB_VOCAB}


@bp_ontology_annotate.post("/api/ont/reground")
def ont_reground():
    """为通用关系建议受控动词，并按关系定义域和值域检查上层本体映射。

    LLM 只建议动词；标准关系是否可用由确定性类别检查决定。无法确认的关系仍作为
    本地对象属性保存，不构造 BFO/IOF IRI。
    """
    body = request.json or {}; key = body.get("graph")
    ir, wp, err = _open_writable(key)
    if err: return err
    rels = ir.get("links") if isinstance(ir.get("links"), list) and ir.get("links") else ir.get("relations")
    if not isinstance(rels, list) or not rels: return jsonify({"ok": True, "grounded": 0, "note": "无关系"})
    cn = {(o.get("name") or o.get("id")): (o.get("cn") or o.get("name") or o.get("id")) for o in ir.get("objects", [])}
    categories = {(o.get("name") or o.get("id")):
                  (o.get("bfo") or ontology_grounding.default_category(o.get("kind")))
                  for o in ir.get("objects", [])}
    todo = [r for r in rels if (r.get("verb") or "关联") in ("", "关联")]
    if todo:
        err = _annotation_unavailable()
        if err: return err
    annotated = 0
    for i in range(0, len(todo), 30):
        chunk = todo[i:i + 30]
        pairs = [(s, cn.get(s, s), t, cn.get(t, t)) for r in chunk for (s, t) in [_rel_ends(r)]]
        vmap = _host.bounded(lambda p=pairs: _llm_verbs(p), 120) or {}
        for index, r in enumerate(chunk):
            v = vmap.get(index)
            if v:
                r["verb"] = v
                annotated += 1
    mapped = 0
    for r in rels:                                        # 新旧 IR 统一做官方 IRI 与类别相容性检查
        s, t = _rel_ends(r)
        item = ontology_grounding.normalize(
            r.get("founded_relation"), r.get("temporal"), r.get("verb", "关联"),
            categories.get(s), categories.get(t),
        )
        r["founded_relation"] = item["relation"]
        r["grounding_iri"] = item["iri"]
        r["grounding_status"] = item["status"]
        r["grounding_reason"] = item["reason"]
        r["temporal"] = item["temporal"]
        mapped += item["status"] == "mapped"
    with _WRITE_LOCK: _host.atomic_json(wp, ir)
    return jsonify({"ok": True, "annotated": annotated, "targets": len(todo), "mapped": mapped,
                    "unmapped": len(rels) - mapped,
                    "note": (f"已为 {annotated}/{len(todo)} 条待标注关系生成受控动词；"
                             f"{mapped}/{len(rels)} 条关系通过 BFO/IOF 类别相容性检查")})


@bp_ontology_annotate.post("/api/ont/maturity")
def ont_maturity():
    """成熟度人审:把对象成熟度置为 Provisional/Released/Deprecated(IOF 治理),回写 IR。"""
    body = request.json or {}; key = body.get("graph")
    oid = (body.get("object") or "").strip(); mat = (body.get("maturity") or "").strip()
    if mat not in ("Provisional", "Released", "Deprecated"):
        return jsonify({"error": "maturity 仅 Provisional/Released/Deprecated"}), 400
    ir, wp, err = _open_writable(key)
    if err: return err
    o = next((x for x in ir.get("objects", []) if x.get("name") == oid or x.get("id") == oid), None)
    if not o: return jsonify({"error": "对象不存在"}), 404
    o["maturity"] = mat
    with _WRITE_LOCK: _host.atomic_json(wp, ir)
    return jsonify({"ok": True, "object": oid, "maturity": mat})


@bp_ontology_annotate.get("/api/ont/metadata")
def ont_metadata():
    """拼音↔中文字典(对齐平台 /api/metadata / export_metadata)"""
    ir = load_ir_edited(request.args.get("graph") or _host.active_graph_key()) or {}
    dic = {}
    for o in ir.get("objects", []):
        dic[o.get("name") or o.get("id")] = o.get("cn")
        for a in o.get("attrs", []):
            if a.get("cn"): dic[f'{o.get("id")}.{a["col"]}'] = a["cn"]
    return jsonify({"count": len(dic), "dict": dic})


@bp_ontology_annotate.post("/api/ont/rebuild")
def ont_rebuild():
    """重建:清空该图谱的草案编辑层,回到构建产物基线(对齐平台 /api/rebuild)。

    两道保险,缺一不可:
    ① 必须显式 confirm —— 这是丢弃全部人审与编辑成果的破坏性动作,而 undo 只退一步,
       退不回来。上游引擎的同名端点一直要求 confirm,auto-ontology 技能也照此写明
       「不带 confirm 服务端会拒绝」;此处若不要求,照技能行事的 agent 会在这里踩空。
    ② 不直接删,改名留底 —— 误触后还能从 .discarded 找回。"""
    body = request.json or {}
    key = body.get("graph") or _host.active_graph_key()
    if _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    ep = _edits_path(key)
    n_ops = len((_load_edits(key) or {}).get("ops") or []) if os.path.exists(ep) else 0
    if body.get("confirm") is not True:
        return jsonify({"error": "重建会丢弃该图谱草案层的全部编辑(当前 %d 条)且 undo 退不回来,"
                                 "请先向用户确认,然后带 {\"confirm\": true} 重试" % n_ops,
                        "pending_ops": n_ops}), 400
    discarded = ""
    if os.path.exists(ep):
        with _WRITE_LOCK:
            discarded = ep + ".discarded"
            # Version the cleared overlay before moving the journal aside.
            old_edits = _load_edits(key)
            _host.atomic_json(ep, {**old_edits, 'ops': []})
            _host.atomic_json_before_lifecycle(discarded, old_edits)
            os.remove(ep)          # 留底而非删除:误触可恢复
    ir = load_ir(key)
    return jsonify({"ok": True, "objects": len(ir.get("objects", [])) if ir else 0,
                    "discarded_ops": n_ops,
                    "backup": os.path.basename(discarded) if discarded else ""})
