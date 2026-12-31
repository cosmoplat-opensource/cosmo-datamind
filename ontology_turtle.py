#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本体图谱导出为 Turtle:OWL 类与属性、SHACL 约束和 BFO/IOF 对齐(DR-259)。"""
import collections
import hashlib
import json
import re
import urllib.error

import ir_shape
import metric_contract
import ontology_grounding
import osi_export
from graph_view import _bfo_enabled_for_ir, ir_to_graph

# IOF 风格 SHACL 形状:非原始类须有定义、每个类须有标签(本体质量校验,借鉴 IOF『非原始类须有定义』)
_IOF_SHACL = """@prefix sh:     <http://www.w3.org/ns/shacl#> .
@prefix owl:    <http://www.w3.org/2002/07/owl#> .
@prefix rdfs:   <http://www.w3.org/2000/01/rdf-schema#> .
@prefix iof-av: <https://spec.industrialontologies.org/ontology/annotation/> .
@prefix dm: <http://datamind.local/ont#> .
dm:ClassShape a sh:NodeShape ;
   sh:property [ sh:path rdfs:label ; sh:minCount 1 ; sh:minLength 1 ; sh:message "类缺少名称" ] ;
   sh:or ( [ sh:path [ sh:alternativePath (iof-av:isPrimitive dm:isPrimitive) ] ; sh:hasValue true ]
           [ sh:path [ sh:alternativePath (iof-av:naturalLanguageDefinition dm:naturalLanguageDefinition) ] ;
             sh:minCount 1 ; sh:minLength 1 ] ) ;
   sh:message "未声明为原始概念的类须有自然语言定义" .
"""
# BFO 2020 / IOF Core 上层类 IRI(供 rdfs:subClassOf 归类;借鉴 Industrial Ontology Foundry)
_BFO_UP = ontology_grounding.UPPER_CLASS_IRIS
_TTL_XSD = {"Integer": "integer", "Float": "decimal", "Decimal": "decimal", "DateTime": "dateTime", "Boolean": "boolean"}
# XML 1.0 不允许的控制字符，留着会使 RDF/XML 文件无法解析。
_XML_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_CJK = re.compile(r"[\u3400-\u9fff]")
_PN_RANGES = ((0xC0, 0xD6), (0xD8, 0xF6), (0xF8, 0x2FF), (0x370, 0x37D), (0x37F, 0x1FFF), (0x2070, 0x218F),
              (0x2C00, 0x2FEF), (0x3001, 0xD7FF), (0xF900, 0xFDCF), (0xFDF0, 0xFFFD), (0x10000, 0xEFFFF))


def _pn_char(ch):
    """字符能否原样出现在 Turtle 本地名里(PN_CHARS_BASE 加 ASCII 字母数字与下划线),且是字母或数字。"""
    if ch == "_" or (ch.isascii() and ch.isalnum()): return True
    o = ord(ch)
    return ch.isalnum() and any(a <= o <= b for a, b in _PN_RANGES)


def _ir_to_turtle(key, ir):
    """IR → OWL2 Turtle，带 BFO/IOF 上层类别、IOF-AV 注释和关系映射状态。
    自包含、确定性纯函数;所有图谱(示例/应用/quick_build/forged)统一走此路径,ttl/jsonld/owl 三格式一致且带注释。"""
    g = ir_to_graph(key, ir)
    bfo_enabled = _bfo_enabled_for_ir(ir)
    # 图节点与原始对象逐个对应。按名称查找会在一个对象的名称等于另一个对象的标识时取错表和字段。
    raw = {n["id"]: o for n, o in zip(g["nodes"], ir.get("objects") or [])}
    _loc_of: dict = {}
    _loc_used: set = set()
    def loc(x):
        """本地名:保留 Turtle 允许的字母数字(含中文),其余换成下划线;不同的原名不共用一个本地名(DR-100)。
        此前非 ASCII 字符一律换成下划线,「客户」「订单」都成了 :__,全部对象并成一个类。"""
        rx = str(x)
        if rx in _loc_of: return _loc_of[rx]
        s = "".join(ch if _pn_char(ch) else "_" for ch in rx) or "_"
        lossy = s != rx                                    # 有字符被换掉;数字开头只补前缀,不算有损
        if s[0].isdigit(): s = "_" + s
        # 转写有损时一律加原名摘要:本地名只由原名决定,不随对象排列顺序变化。
        # 此前只给后出现的撞名者加摘要,「pump-east」「pump east」调换顺序后两个 IRI 互换。
        if lossy or not s.strip("_"):
            s = (s.rstrip("_") or "n") + "_" + hashlib.sha1(rx.encode("utf-8")).hexdigest()[:6]
            if s[0].isdigit(): s = "_" + s
        if s in _loc_used:                                  # 极少见:摘要后仍与另一原名相同,用更长的摘要
            s = s + "_" + hashlib.sha1(rx.encode("utf-8")).hexdigest()[6:16]
        _loc_used.add(s); _loc_of[rx] = s
        return s
    def esc(x):
        s = _XML_ILLEGAL.sub("", str(x)).replace("\\", "\\\\").replace('"', '\\"')
        return s.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    def text(x):                                          # 含汉字才标 @zh，英文和技术名不加语言标签
        return f'"{esc(x)}"' + ("@zh" if _CJK.search(str(x)) else "")
    def xsd(t):
        kind = osi_export._datatype(t)
        # DATE 无时分秒，保留源类型，避免补造午夜时间。
        return "rdfs:Literal" if kind == "Date" else "xsd:" + _TTL_XSD.get(kind, "string")
    scen = ir_shape.scenario(ir).get("name") or key
    # 示例模型保留已有的资源标识。副本继承原模型标识，版本标识取决于保存内容。
    identity = str(ir.get("ontology_key") or key)
    base = "http://datamind.local/ont"
    if identity != "demo":
        base += "/" + urllib.parse.quote(identity, safe="")
    version = hashlib.sha256(json.dumps(ir, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    L = [f"@prefix :       <{base}#> .",
         "@prefix dm:     <http://datamind.local/ont#> .",
         "@prefix skos:   <http://www.w3.org/2004/02/skos/core#> .",
         "@prefix owl:    <http://www.w3.org/2002/07/owl#> .",
         "@prefix rdfs:   <http://www.w3.org/2000/01/rdf-schema#> .",
         "@prefix xsd:    <http://www.w3.org/2001/XMLSchema#> ."]
    if bfo_enabled:
        L.extend(["@prefix obo:    <http://purl.obolibrary.org/obo/> .",
                  "@prefix iof:    <https://spec.industrialontologies.org/ontology/construct/> .",
                  "@prefix iof-av: <https://spec.industrialontologies.org/ontology/annotation/> .",
                  "@prefix iof-ind:<https://spec.industrialontologies.org/ontology/individual/> ."])
    L.extend(["", ":temporal a owl:AnnotationProperty ; rdfs:label \"关系的时间限定\"@zh .",
              ":groundingStatus a owl:AnnotationProperty ; rdfs:label \"上层关系映射状态\"@zh .",
              ":groundingNote a owl:AnnotationProperty ; rdfs:label \"上层关系映射说明\"@zh .",
              ":lifecycleStatus a owl:AnnotationProperty ; rdfs:label \"本地生命周期状态\"@zh .",
              ":naturalLanguageDefinition a owl:AnnotationProperty ; rdfs:label \"自然语言定义\"@zh .",
              ":isPrimitive a owl:AnnotationProperty ; rdfs:label \"是否原始概念\"@zh .",
              ":example a owl:AnnotationProperty ; rdfs:label \"正例\"@zh .",
              ":counterExample a owl:AnnotationProperty ; rdfs:label \"反例\"@zh .",
              ":usageNote a owl:AnnotationProperty ; rdfs:label \"使用说明\"@zh .",
              ":industryConcept a owl:AnnotationProperty ; rdfs:label \"行业参照概念\"@zh .",
              ":standardCandidate a owl:AnnotationProperty ; rdfs:label \"本体标准候选对齐\"@zh ."])
    L.append((f':  a owl:Ontology ; rdfs:label {text(scen)} ; iof-av:maturity iof-ind:Provisional .'
              if bfo_enabled else f':  a owl:Ontology ; rdfs:label {text(scen)} .'))
    L.append(f': owl:versionIRI <{base}/versions/{version}> .')
    for prop in ("sourceTable", "sourceColumn", "sourceDatatype", "expectedFieldCount", "relationEvidence",
                 "naturalLanguageDefinition", "isPrimitive", "candidate", "childKey", "parentKey", "cardinality",
                 "businessRole"):
        L.append(f"dm:{prop} a owl:AnnotationProperty .")
    if bfo_enabled:
        for prop in ("maturity", "naturalLanguageDefinition", "directSource", "adaptedFrom", "isPrimitive",
                     "counterExample", "usageNote"):
            L.append(f"iof-av:{prop} a owl:AnnotationProperty .")
        L.append("skos:example a owl:AnnotationProperty .")
        for iri in sorted({_BFO_UP[n["bfo"]] for n in g["nodes"] if n.get("bfo") in _BFO_UP}):
            L.append(f"{iri} a owl:Class .")
    used_iris = set()
    _field_names = collections.Counter(
        loc(n["id"]) + "_" + str(a.get("col")) for n in g["nodes"]
        for a in ((raw.get(n["id"]) or {}).get("attrs") or []) if a.get("col"))
    _object_ids = {str(n["id"]) for n in g["nodes"]} | {loc(n["id"]) for n in g["nodes"]}
    for n in g["nodes"]:
        cid = loc(n["id"]); up = _BFO_UP.get(n.get("bfo") or "", "")
        parts = [f':{cid} a owl:Class']
        if up: parts.append(f'rdfs:subClassOf {up}')     # BFO/IOF 上层归类
        parts.append(f'rdfs:label {text(n["name"])}')
        defn = (n.get("definition") or "").strip()
        original = raw.get(n["id"]) or {}
        for table in ir_shape.table_bindings(original):
            parts.append(f'dm:sourceTable "{esc(table)}"')
        if n["candidate"]:
            parts.append('dm:candidate true')
        count = original.get("field_count", original.get("attr_count", len(original.get("attrs") or [])))
        if isinstance(count, int) and count >= 0:
            parts.append(f'dm:expectedFieldCount {count}')
        ann = "iof-av:" if bfo_enabled else "dm:"
        if defn: parts.append(f'{ann}naturalLanguageDefinition {text(defn)}')
        if n.get("isPrimitive") is not None:
            parts.append(f'{ann}isPrimitive "{str(bool(n["isPrimitive"])).lower()}"^^xsd:boolean')
        if (n.get("example") or "").strip(): parts.append(f'{"skos:" if bfo_enabled else ":"}example {text(n["example"])}')
        if (n.get("counterExample") or "").strip(): parts.append(f'{"iof-av:" if bfo_enabled else ":"}counterExample {text(n["counterExample"])}')
        mat = (n.get("maturity") or "").strip() or "Provisional"
        if bfo_enabled and mat in ("Provisional", "Released"):
            parts.append(f'iof-av:maturity iof-ind:{mat}')
        elif mat:
            parts.append(f':lifecycleStatus "{esc(mat)}"')
        prov = n.get("provenance") or {}
        if bfo_enabled:
            if prov.get("directSource"): parts.append(f'iof-av:directSource "{esc(prov["directSource"])}"')
            for ad in (prov.get("adaptedFrom") or []):
                if ad: parts.append(f'iof-av:adaptedFrom "{esc(ad)}"')
        industry_ref = n.get("industry_reference") or {}
        if industry_ref.get("concept"):
            parts.append(f':industryConcept "{esc(industry_ref.get("industry"))}::{esc(industry_ref.get("concept"))}"')
        standard_ref = n.get("standard_alignment") or {}
        if standard_ref.get("candidate"):
            parts.append(f':standardCandidate "{esc(standard_ref.get("standard"))}::{esc(standard_ref.get("candidate"))}"')
        L.append(" ;\n    ".join(parts) + " .")
        for a in ((raw.get(n["id"]) or {}).get("attrs") or []):   # 字段级数据类型属性,全部导出不截断
            col = a.get("col")
            if not col: continue
            # 「对象_列」在全图唯一时沿用;与别的对象/列拼成同一名字(plant+line_code 与 plant_line+code)时改用双下划线;
            # 与某个对象同名(plant+line 与对象 plant_line)时也改用,避免一个标识既是类又是字段
            joined = cid + "_" + col
            field = joined if _field_names[joined] <= 1 and joined not in _object_ids else cid + "__" + col
            L.append(f':{loc(field)} a owl:DatatypeProperty ; rdfs:domain :{cid} ; '
                     f'dm:sourceColumn "{esc(col)}" ; dm:sourceDatatype "{esc(a.get("type") or "")}" ; rdfs:range {xsd(a.get("type"))} ; rdfs:label {text(a.get("cn") or col)} .')
    concepts = {}
    for layer in (ir.get("metric_layers") or {}).values():
        for m in layer or []:
            if (isinstance(m, dict) and m.get("status") == "certified" and m.get("name")
                    and not metric_contract.suspension(m)):
                concepts["metric_" + str(m.get("id") or m["name"])] = m["name"]
    if concepts:
        L.extend(["skos:Concept a owl:Class .", "skos:prefLabel a owl:AnnotationProperty ."])
        for mid, title in sorted(concepts.items()):
            L.append(f':{loc(mid)} a owl:NamedIndividual, skos:Concept ; skos:prefLabel {text(title)} .')
    _rel_seen: dict = {}
    for e2 in g["edges"]:
        if not e2["usable"] or e2["s"] not in raw or e2["t"] not in raw:
            note = {k:e2.get(k) for k in ("s", "t", "verb", "role", "relation_id", "status", "grounding_status")}
            note.update({k: e2[k] for k in ("child_key", "parent_key", "card") if e2.get(k)})
            L.append(f': dm:relationEvidence "{esc(json.dumps(note, ensure_ascii=False, sort_keys=True))}" ; '
                     f':groundingStatus "{esc(e2.get("grounding_status") or "unmapped")}" .')
            continue
        # 关系 IRI 由 源+动词+目标 决定,只在完全相同的三元组之间编号;不用列表下标,关系调换顺序后 IRI 不变。
        # 仍保证同一对节点的多条关系不塌缩成一个属性(丢边)
        base = f'rel_{loc(e2["s"])}_{loc(e2.get("verb",""))}_{loc(e2["t"])}'
        role = e2.get("relation_id") or e2.get("role")
        if role:
            base += "_" + loc(role)
        i2 = _rel_seen.get(base, 0); _rel_seen[base] = i2 + 1
        rid = f'{base}_{i2}'
        seg = [f':{rid} a owl:ObjectProperty', f'rdfs:domain :{loc(e2["s"])}',
               f'rdfs:range :{loc(e2["t"])}', f'rdfs:label {text(e2.get("verb",""))}']
        for prop, value in (("childKey", e2.get("child_key")), ("parentKey", e2.get("parent_key")),
                            ("cardinality", e2.get("card")), ("businessRole", e2.get("role"))):
            if value:
                seg.append(f'dm:{prop} "{esc(value)}"')
        grounding_iri = e2.get("grounding_iri") or ""
        grounding_status = e2.get("grounding_status") or "unmapped"
        if bfo_enabled:
            if grounding_status == "mapped" and grounding_iri:
                seg.append(f'rdfs:subPropertyOf {grounding_iri}')
                used_iris.add(grounding_iri)
            seg.append(f':groundingStatus "{esc(grounding_status)}"')
            if e2.get("grounding_reason"):
                seg.append(f':groundingNote {text(e2["grounding_reason"])}')
            if e2.get("temporal"):
                seg.append(f':temporal "{esc(e2["temporal"])}"')
        if e2.get("status"): seg.append(f'{"iof-av:" if bfo_enabled else ":"}usageNote "{esc("status=" + str(e2["status"]))}"')
        L.append(" ;\n    ".join(seg) + " .")
    for iri in sorted(used_iris):                         # 声明实际引用的官方关系,保证离线解析
        L.append(f'{iri} a owl:ObjectProperty .')
    return "\n".join(L)
