#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Apache Ossie 语义模型导入 —— DR-239。

``to_ir(doc)`` 把 ``semantic_model`` 转成 DataMind 的图谱:datasets → 对象,fields → 属性,
relationships → 关系,带聚合的 metrics → 指标契约。

- 先按仓库里快照的官方 schema 校验,再查名称重复、引用是否存在、键的列数是否一致;有错误时逐条返回,不生成图谱。
- 外部文件里的声明没有经过本库数据核验,关系和指标一律是 candidate。文件里写着已核验或已确认也不采用;
  但停用、否决和语义争议会保留,导入不能让已经否掉的内容重新可用。
- DataMind 自己导出的文件在 ``custom_extensions`` 里带着原始定义,据此恢复标识、连接证据和计算规则。
- 转不了的内容(按表达式计算的字段、跨表或嵌套的指标等)不猜,写进 ``import_notes``。

命令行:python osi_import.py 模型.json -o 图谱.json。YAML 只支持 ``osi_export.emit`` 输出的写法,其他 YAML 请先转成 JSON。
"""
from __future__ import annotations

import argparse
import json
import re
import sys

import sqlglot
from sqlglot import exp

import ir_shape
import metric_contract as MC
import osi_export

_TYPE = {"Integer": "INTEGER", "Float": "REAL", "Decimal": "DECIMAL", "String": "TEXT", "Boolean": "BOOLEAN",
         "Date": "DATE", "Time": "TIME", "DateTime": "DATETIME", "DateTimeTz": "TIMESTAMP"}
_AGG = {exp.Sum: "sum", exp.Avg: "avg", exp.Min: "min", exp.Max: "max", exp.Count: "count"}
_OP = {exp.EQ: "=", exp.NEQ: "!=", exp.GT: ">", exp.GTE: ">=", exp.LT: "<", exp.LTE: "<="}


# ── YAML(只覆盖 osi_export.emit 的输出:键不加引号,字符串加双引号,两格缩进)──
_KEY_LINE = re.compile(r"([A-Za-z_]\w*):(?: (.*))?\Z", re.S)
_ESCAPE = re.compile(r'\\(?:x([0-9a-f]{2})|([\\"nrtNLP]))')
_ESCAPED = {"\\": "\\", '"': '"', "n": "\n", "r": "\r", "t": "\t", "N": "\x85", "L": "\u2028", "P": "\u2029"}


def _scalar(text, line):
    if len(text) >= 2 and text[0] == text[-1] == '"':
        body = text[1:-1]
        rest = _ESCAPE.sub("", body)
        if "\\" not in rest and '"' not in rest:
            return _ESCAPE.sub(lambda m: chr(int(m[1], 16)) if m[1] else _ESCAPED[m[2]], body)
    elif text in ("true", "false"):
        return text == "true"
    elif text in ("{}", "[]"):
        return {} if text == "{}" else []
    elif re.fullmatch(r"-?\d+", text):
        return int(text)
    elif re.fullmatch(r"-?\d+(\.\d+)?(e[-+]?\d+)?", text):
        return float(text)
    raise ValueError(f"第 {line} 行的写法不支持;只能读取 DataMind 导出的 YAML,其他文件请先转成 JSON")


def parse_yaml(text):
    """读回 ``osi_export.emit`` 的输出;遇到其他写法时抛 ValueError 并指出行号。"""
    rows = []
    for number, raw in enumerate(text.split("\n"), 1):          # 不用 splitlines:它会在字符串里的特殊换行符处断开
        if raw.strip():
            body = raw.lstrip(" ")
            rows.append((len(raw) - len(body), body, number))
    pos = 0

    def block(indent):
        nonlocal pos
        is_list = rows[pos][1].startswith("- ")
        out: list = []
        mapping: dict = {}
        while pos < len(rows) and rows[pos][0] == indent:
            _, body, number = rows[pos]
            if body.startswith("- ") != is_list:
                raise ValueError(f"第 {number} 行的列表和映射混在一起")
            if is_list:
                rest = body[2:]
                if rest.startswith("- ") or _KEY_LINE.match(rest):   # 列表项是容器:首行与短横写在一起
                    rows[pos] = (indent + 2, rest, number)
                    out.append(block(indent + 2))
                else:
                    pos += 1
                    out.append(_scalar(rest, number))
                continue
            m = _KEY_LINE.match(body)
            if not m or m[1] in mapping:
                raise ValueError(f"第 {number} 行的写法不支持或键重复")
            pos += 1
            if m[2] is not None:
                mapping[m[1]] = _scalar(m[2], number)
            elif pos < len(rows) and rows[pos][0] == indent + 2:
                mapping[m[1]] = block(indent + 2)
            else:
                raise ValueError(f"第 {number} 行的键没有内容")
        return out if is_list else mapping

    if not rows:
        raise ValueError("文件是空的")
    result = _scalar(rows[0][1], rows[0][2]) if len(rows) == 1 and rows[0][1] in ("{}", "[]") else block(rows[0][0])
    if rows[0][1] not in ("{}", "[]") and pos < len(rows):
        raise ValueError(f"第 {rows[pos][2]} 行的缩进不对")
    return result


def load(text):
    """JSON 或 DataMind 导出的 YAML → 文档。"""
    return json.loads(text) if text.lstrip()[:1] == "{" else parse_yaml(text)


# ── 辅助 ──
def _ext(item):
    """DataMind 写的扩展;其他厂商的扩展和读不懂的内容忽略。"""
    for e in item.get("custom_extensions") or []:
        if e.get("vendor_name") == osi_export.VENDOR:
            try:
                data = json.loads(e["data"])
            except ValueError:
                continue
            if isinstance(data, dict):
                return data
    return {}


def _context(item):
    c = item.get("ai_context")
    return c if isinstance(c, dict) else {"instructions": c} if c else {}


def _dicts(value):
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def _sql(item):
    """优先取 ANSI_SQL 的表达式,没有时取第一种方言。"""
    dialects = item["expression"]["dialects"]
    return next((d for d in dialects if d["dialect"] == "ANSI_SQL"), dialects[0])["expression"]


def _parse(text):
    try:
        tree = sqlglot.parse_one(text)
    except (sqlglot.errors.SqlglotError, RecursionError):
        return None
    return tree


def _column(text):
    """表达式就是一个列时返回 (限定名, 列名),否则返回 None。"""
    tree = _parse(text)
    return (tree.table, tree.name) if isinstance(tree, exp.Column) else None


def _physical(source):
    """``库.模式.表`` 取表名;来源是查询时没有物理表。"""
    tree = _parse(f"SELECT 1 FROM {source}") if re.fullmatch(r'[^\s()]+|(?:"[^"]+"\.?)+', source) else None
    tables = list(tree.find_all(exp.Table)) if tree is not None else []
    return tables[0].name if len(tables) == 1 else ""


def _reference_errors(model):
    errors, columns = [], {}
    for i, d in enumerate(model["datasets"]):
        if d["name"] in columns:
            errors.append(f"datasets[{i}]: 名称「{d['name']}」重复")
        names = [f["name"] for f in d.get("fields") or []]
        errors += [f"datasets[{i}]: 字段「{n}」重复" for n in dict.fromkeys(names) if names.count(n) > 1]
        columns[d["name"]] = names
    for i, r in enumerate(model.get("relationships") or []):
        errors += [f"relationships[{i}]: 数据集「{r[k]}」不存在" for k in ("from", "to") if r[k] not in columns]
        if len(r["from_columns"]) != len(r["to_columns"]):
            errors.append(f"relationships[{i}]: from_columns 与 to_columns 的列数不同")
    names = [m["name"] for m in model.get("metrics") or []]
    return errors + [f"metrics: 名称「{n}」重复" for n in dict.fromkeys(names) if names.count(n) > 1]


# ── 对象 ──
def _object(dataset, notes):
    e = _ext(dataset)
    name, synonyms = dataset["name"], list(_context(dataset).get("synonyms") or [])
    table = _physical(dataset["source"])
    if not table:
        notes.append(f"数据集「{name}」的来源是查询,没有绑定物理表")
    columns, attrs = {}, []
    for f in dataset.get("fields") or []:
        ref = _column(_sql(f))
        if ref is None:
            notes.append(f"字段「{name}.{f['name']}」是计算表达式,没有转成属性:{_sql(f)[:200]}")
            continue
        columns[f["name"]] = ref[1]
        attrs.append({k: v for k, v in {"col": ref[1], "cn": f.get("label") or f.get("description"),
                                        "type": _TYPE.get(f.get("datatype", ""))}.items() if v})
    saved = [{k: str(a[k]) for k in ("col", "cn", "type") if a.get(k)} for a in _dicts(e.get("attrs"))]
    if [a.get("col") for a in saved] == [a["col"] for a in attrs]:
        attrs = saved                                               # 列没有被改动过,用原来的中文名和源库类型
    keys = [columns.get(c, c) for c in dataset.get("primary_key") or []]
    if len(keys) > 1:
        notes.append(f"数据集「{name}」的主键由多列组成({'、'.join(keys)}),图谱只登记单列主键")
    cn = e.get("cn") if "cn" in e else (synonyms or [name])[0]       # DataMind 导出时没有中文名的,导回也不补
    obj = {"id": str(e.get("object") or name), "name": str(e.get("name") or name), "cn": cn and str(cn),
           "kind": str(e.get("kind") or "object"), "table": table, "pk": keys[0] if len(keys) == 1 else None,
           "attrs": attrs, "definition": str((e.get("definition") or "") if "definition" in e else dataset.get("description") or ""),
           "candidate": bool(e.get("candidate", True)), "evidence": {"sources": ["ossie"], "table": dataset["source"]}}
    obj.update({k: str(e[k]) for k in ("bfo", "maturity") if e.get(k)})
    if extra := [s for s in synonyms if s != cn]:
        obj["aliases"] = extra
    return obj, columns


# ── 关系 ──
def _relation(source, target, child, parent, e, note=""):
    saved = e.get("evidence")
    evidence = {**(saved if isinstance(saved, dict) else {}), "imported_from": "ossie"}
    evidence.update({k: v for k, v in (("child_key", child), ("parent_key", parent)) if v})
    if e.get("overlap") is not None:
        evidence.setdefault("overlap", e["overlap"])
    rel = {"source": source, "target": target, "verb": str(e.get("verb") or "关联"), "status": "candidate", "candidate": True,
           "note": str(e.get("note") or note), "evidence": evidence}
    if e.get("role"):
        rel["role"] = str(e["role"])
    if e.get("semantic_status") in ir_shape.SEMANTIC_DISPUTES:       # 被否决或有争议的语义不能因导入而恢复
        rel["semantic_status"] = e["semantic_status"]
    if e.get("id") and str(e["id"]) != ir_shape.relation_key(rel):
        rel["relation_id"] = str(e["id"])
    return rel


# ── 指标 ──
def _literal(node):
    negative = isinstance(node, exp.Neg)
    node = node.this if negative else node
    if not isinstance(node, exp.Literal) or (negative and node.is_string):
        return None
    if node.is_string:
        return node.this
    value = float(node.this) if re.search(r"[.eE]", node.this) else int(node.this)
    return -value if negative else value


def _filters(node, column):
    """只含 AND 的简单条件 → 过滤条件列表;有其他写法时返回 None。"""
    parts = list(node.flatten()) if isinstance(node, exp.And) else [node]
    out = []
    for part in parts:
        negated = isinstance(part, exp.Not)
        body = (part.this if negated else part).unnest()
        if not isinstance(body.this, exp.Column):
            return None
        item = {"col": column(body.this)}
        if isinstance(body, exp.Is) and isinstance(body.expression, exp.Null):
            item["op"] = "not_null" if negated else "is_null"
        elif isinstance(body, exp.In) and body.expressions:
            item.update(op="not_in" if negated else "in", value=[_literal(v) for v in body.expressions])
        elif type(body) in _OP and not negated:
            item.update(op=_OP[type(body)], value=_literal(body.expression))
        else:
            return None
        if item["op"] not in ("is_null", "not_null") and (item["value"] is None or item["value"] == []
                                                          or (isinstance(item["value"], list) and None in item["value"])):
            return None
        out.append(item)
    return out


def _measure(text, datasets):
    """单张表上的一个聚合 → (表, measure, filters);过滤条件须写成 ``CASE WHEN 条件 THEN 列 END``。其他返回 None。"""
    node = _parse(text)
    if type(node) not in _AGG:
        return None
    agg, inner = _AGG[type(node)], node.this
    if isinstance(inner, exp.Distinct) and len(inner.expressions) == 1 and agg == "count":
        agg, inner = "count_distinct", inner.expressions[0]
    owners = set()

    def column(c):
        found = [c.table] if c.table in datasets else [] if c.table else [d for d, (_, cols) in datasets.items() if c.name in cols]
        owners.add(found[0] if len(found) == 1 else None)
        return datasets[found[0]][1].get(c.name, c.name) if len(found) == 1 else c.name

    filters = []
    if isinstance(inner, exp.Case):
        branches = inner.args.get("ifs") or []
        if inner.this or inner.args.get("default") or len(branches) != 1:
            return None
        found = _filters(branches[0].this, column)
        if found is None:
            return None
        filters, inner = found, branches[0].args["true"]
    if isinstance(inner, exp.Column):
        col = column(inner)
    elif agg == "count" and (isinstance(inner, exp.Star) or (isinstance(inner, exp.Literal) and not inner.is_string)):
        col = ""
        if not owners and len(datasets) == 1:
            owners.add(next(iter(datasets)))
    else:
        return None
    if len(owners) != 1 or None in owners or not datasets[next(iter(owners))][0]:
        return None
    return datasets[next(iter(owners))][0], {"agg": agg, "col": col}, filters


def _contract(raw, e, layers):
    """归一成指标契约并放进图谱;停用状态保留,其余为 candidate。定义不合法时抛 ValueError。"""
    raw = {**raw, "status": "deprecated" if e.get("status") == "deprecated" else "candidate",
           "layer": e.get("layer"), "evidence": {}}
    try:
        m = MC.normalize(raw, {"metric_layers": layers})
    except (TypeError, AttributeError, KeyError) as exc:               # 外部文件里的定义可能连类型都不对
        raise ValueError(f"定义的格式不对({exc})") from exc
    m["evidence"] = {"imported_from": "ossie"}
    if isinstance(e.get("evidence"), dict):                           # 对方当时的核验结果只作参考,不当作本库的核验
        m["evidence"]["exported"] = e["evidence"]
    if isinstance(e.get("provenance"), list):
        m["provenance"] = e["provenance"][:20]
    if e.get("certified_by"):
        m["previous_certified_by"] = str(e["certified_by"])[:120]
    layers[m["layer"]].append(m)


def _metric(metric, datasets, layers, notes):
    e, text, name = _ext(metric), _sql(metric), metric["name"]
    saved = e.get("definition")
    if isinstance(saved, dict):
        try:
            if osi_export._metric_expression(MC.normalize(saved)) == text:   # 表达式没有被改动过,原定义仍然有效
                return _contract(saved, e, layers)
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        notes.append(f"指标「{name}」的表达式与扩展里的定义不一致,以表达式为准")
    found = _measure(text, datasets)
    base = {"name": name, "desc": metric.get("description"), "synonyms": _context(metric).get("synonyms")}
    if found:
        try:
            return _contract({**base, "table": found[0], "measure": found[1], "filters": found[2]}, e, layers)
        except ValueError as exc:
            notes.append(f"指标「{name}」没有转成计算规则:{exc}")
    else:
        notes.append(f"指标「{name}」不是单张表上的一个聚合,只保留说明和原表达式:{text[:200]}")
    try:
        _contract({**base, "formula": text}, e, layers)
    except ValueError as exc:
        notes.append(f"指标「{name}」没有导入:{exc}")


# ── 入口 ──
def to_ir(doc, model=None):
    """→ (图谱, 错误列表)。有错误时图谱为 None。文件里有多个语义模型时用 ``model`` 指定名称。"""
    errors = osi_export.validate(doc)
    if errors is None:
        return None, ["没有安装 jsonschema,无法按 Ossie 的 schema 校验,未导入"]
    if errors:
        return None, errors
    models = [m for m in doc["semantic_model"] if model in (None, m["name"])]
    if len(models) != 1:
        names = "、".join(m["name"] for m in doc["semantic_model"]) or "无"
        return None, [f"需要指定一个语义模型,文件里有:{names}"]
    source = models[0]
    if errors := _reference_errors(source):
        return None, errors
    notes: list = []
    whole, objects, datasets, ids = _ext(source), [], {}, {}
    for d in source["datasets"]:
        obj, columns = _object(d, notes)
        objects.append(obj)
        datasets[d["name"]], ids[d["name"]] = (obj["table"], columns), obj["id"]
    for o in _dicts(whole.get("unbound_objects")):
        if o.get("id"):
            objects.append({**{k: o[k] for k in ("name", "cn", "kind", "bfo", "definition") if isinstance(o.get(k), str)},
                            "id": str(o["id"]), "tables": [t for t in o.get("tables") or [] if isinstance(t, str)],
                            "attrs": _dicts(o.get("attrs")), "candidate": True, "evidence": {"sources": ["ossie"]}})
    known = [o["id"] for o in objects]
    if len(set(known)) != len(known):
        return None, [f"对象标识「{k}」重复" for k in dict.fromkeys(known) if known.count(k) > 1]
    links = []
    for r in source.get("relationships") or []:
        child, parent = (",".join(datasets[r[end]][1].get(c, c) for c in r[end + "_columns"]) for end in ("from", "to"))
        links.append(_relation(ids[r["from"]], ids[r["to"]], child, parent, _ext(r), _context(r).get("instructions") or ""))
    for r in _dicts(whole.get("candidate_relations")):
        if r.get("source") in known and r.get("target") in known:
            links.append(_relation(r["source"], r["target"], r.get("child_key"), r.get("parent_key"), r))
    layers: dict = {name: [] for name in MC.LAYERS}
    for m in source.get("metrics") or []:
        _metric(m, datasets, layers, notes)
    # 组合指标引用别的指标,放在最后处理
    for m in sorted(_dicts(whole.get("unbound_metrics")), key=lambda m: '"inputs"' in json.dumps(m)):
        saved = m.get("definition")
        try:
            _contract(saved if isinstance(saved, dict) else m, m, layers)
        except ValueError as exc:
            notes.append(f"指标「{m.get('name')}」没有导入:{exc}")
    return {"scenario": {"name": source["name"], "description": source.get("description") or "", "source": "Apache Ossie"},
            "objects": objects, "links": links, "metric_layers": layers, "import_notes": notes}, []


def main(argv=None):
    ap = argparse.ArgumentParser(description="把 Apache Ossie 语义模型转成 DataMind 图谱(关系和指标均为候选)")
    ap.add_argument("file", help="JSON,或 DataMind 导出的 YAML")
    ap.add_argument("-o", "--out", required=True, help="图谱写到哪个文件")
    ap.add_argument("--model", help="文件里有多个语义模型时指定名称")
    a = ap.parse_args(argv)
    try:
        with open(a.file, encoding="utf-8") as f:
            ir, errors = to_ir(load(f.read()), a.model)
    except (OSError, ValueError) as exc:
        ir, errors = None, [str(exc)]
    if ir is None:
        print("未导入:", *errors, sep="\n- ", file=sys.stderr)
        return 1
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(ir, f, ensure_ascii=False, indent=1)
    print(f"对象 {len(ir['objects'])} · 候选关系 {len(ir['links'])} · 指标 {sum(map(len, ir['metric_layers'].values()))},已写入 {a.out}")
    for note in ir["import_notes"]:
        print("- " + note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
