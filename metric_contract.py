#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""指标契约:可编译、可执行、可核验的指标定义 —— DR-054。

此前 ``metric_layers`` 里的指标只有名称、说明、绑定表和取值列,聚合方式在查询时
按名称正则猜(带「率」取均值,带「库存」取月均,否则求和),日期列也是现场找。指标
因此只是文本,转不成稳定 SQL,也无法与任何参照结果比对。

本模块把指标提到与关系同等的地位:

- 契约字段声明「怎么算」——绑定对象、度量列、聚合、过滤、时间列与粒度、可用维度;
- ``compile_sql`` 由契约**确定性**生成 SQL(不调模型),同一契约反复编译逐字节一致;
- ``adjudicate`` 只读执行编译结果,并与参照(历史 SQL / 参考基准 / 已保存的 SQL)比对;
  ``verified`` 只来自「可执行 ∧ 与参照一致」,与关系的裁决原则同源;
- ``audit`` 检查 ``verified`` 指标是否携带可回放证据,供验收检查消费。

状态(与关系的 verified/asserted/candidate 对称):
  candidate   提议或反解得到,尚未通过执行核验;可执行但无参照者仍是 candidate
  verified    编译结果只读执行成功,且与参照结果一致
  certified   人工确认计算规则(等价于关系的 asserted);只能由人授予,本模块不会自动升
  deprecated  人工停用;保留记录,不再被默认消费

旧形状(只有 table/value_col)的指标仍可读取:``normalize`` 会把它归一成契约,但没有
聚合声明的指标不会被编译,也不会被标成任何比 candidate 更高的状态。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import time
from decimal import Decimal, DecimalException

import cq_check
import ir_shape
from srv_context import ro_connect, sql_is_readonly

AGGS = ("ratio", "period_end", "formula", "sum", "count", "count_distinct", "avg", "min", "max")
# 组合指标(formula)可引用的输入聚合:同表、同时间列、同过滤条件的基础指标
PART_AGGS = ("sum", "count", "count_distinct", "avg", "min", "max")
FILTER_OPS = ("=", "!=", ">", ">=", "<", "<=", "in", "not_in", "is_null", "not_null")
GRAINS = ("day", "month", "quarter", "year")
LAYERS = ("atomic", "derived", "composite")
STATUSES = ("candidate", "verified", "certified", "deprecated")
STATUS_RANK = {"deprecated": -1, "candidate": 0, "verified": 1, "certified": 2}
STATUS_HISTORY_FIELDS = ("by", "at", "from", "to", "reason")
STATUS_HISTORY_LIMIT = 50
DEFAULT_TOLERANCE = 0.01          # 相对容差 1%;参照为 0 时退化为绝对容差
QUERY_TIMEOUT_S = 8.0             # 与深度问数的语句级超时一致

# 字母(含中文等)、数字、下划线,不以数字开头。引号、空白、控制字符、标点一律不在其中,
# 所以即使某处漏了 _q() 加引号也拼不出别的语句;中文表名、列名是正常用法,不应被拒
_IDENT = re.compile(r"^[^\W\d]\w*$")



def _ident(name):
    """标识符白名单:表名/列名要拼进 SQL 标识符位,不能靠「来自 IR」这层假设。"""
    s = str(name or "").strip()
    return s if _IDENT.match(s) else ""


def _q(name):
    return '"' + str(name).replace('"', '""') + '"'


def _alias(name):
    """结果列别名可以是中文;成对转义引号即可,不能越出引号边界。"""
    return '"' + str(name).replace('"', '""') + '"'


def is_contract(m):
    return isinstance(m, dict) and isinstance(m.get("measure"), dict) and bool(m["measure"].get("agg"))


def registered(ir):
    """图谱里可编译、未停用的指标契约,按登记先后返回 (原始登记, 归一化契约)。
    原始登记里可能还有本模块不归一的附加项(如预警阈值),调用方按需读取。字段不合法的跳过。"""
    out = []
    for arr in ((ir or {}).get("metric_layers") or {}).values():
        for m in arr if isinstance(arr, list) else []:
            if not is_contract(m) or suspension(m):
                continue
            try:
                out.append((m, normalize(m, ir)))
            except ValueError:
                continue
    return out


def model_version(ir):
    """模型中影响指标的来源、定义及复核结果发生变化时，请求必须重新读取。"""
    data = {k: ir.get(k) for k in ("ontology_key", "build_manifest", "metric_layers")}
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def find_metric(ir, name):
    """优先按标识解析，旧调用方传入的名称必须唯一。条件未读入的候选不与同名的其他指标争用名称(DR-233)。"""
    entries = [(layer, i, m) for layer, arr in ((ir or {}).get("metric_layers") or {}).items()
               for i, m in enumerate(arr or []) if isinstance(m, dict)]
    named = [e for e in entries if e[2].get("name") == name]
    matches = ([e for e in entries if e[2].get("id") == name]
               or [e for e in named if not unread_filter(e[2])] or named)
    if len(matches) > 1:
        raise ValueError("指标标识或名称不唯一")
    return matches[0] if matches else (None, None, None)


def unread_filter(m):
    """反解时未能读入、且指标尚未经人工确认的 WHERE 原文(DR-233);没有时返回空串。
    这样的契约算的是不带条件的合计,名称却来自带条件的语句。"""
    return "" if m.get("status") in ("certified", "deprecated") else str(m.get("unread_where") or "")


def suspension(m):
    """业务确认和最近一次复算是两项独立事实。暂停使用时仍保留二者。"""
    if m.get("status") == "deprecated":
        return "指标已停用，请选择现行指标。"
    if where := unread_filter(m):
        return f"来源语句的筛选条件未能读入，当前计算规则不含该条件，确认后才能使用：WHERE {where}"
    evidence = m.get("evidence") or {}
    if evidence.get("match") is False:
        return "指标复算结果与参照不一致，请核对计算规则和参照范围。"
    if evidence.get("error") or evidence.get("executed") is False or (
        evidence.get("reference") and evidence.get("match") is None and evidence["reference"].get("note")
    ):
        return "指标最近一次复算未成功，请重新核验。"
    return ""


def status_rank(status):
    return STATUS_RANK.get(str(status or "candidate"), 0)


def normalize(m, ir=None):
    """归一为契约。结构非法(标识符/聚合/算子不合法)时抛 ValueError——带病入库会污染下游。

    旧形状指标(无 measure)也归一,保留 table/value_col 供既有消费方使用,
    但 measure.agg 为空,表示「尚无可编译的计算规则」。
    """
    if not isinstance(m, dict):
        raise ValueError("指标须为对象")
    name = str(m.get("name") or "").strip()
    if not name:
        raise ValueError("指标 name 必填")
    identifier = str(m.get("id") or name).strip()
    if not identifier or len(identifier) > 256 or len(name) > 80:
        raise ValueError("指标标识应为 1 至 256 个字符，名称应为 1 至 80 个字符")
    out = {
        "id": identifier,
        "name": name,
        "synonyms": _clean_list(m.get("synonyms") or m.get("aliases"), 20, 40),
        "layer": m.get("layer") if m.get("layer") in LAYERS else "atomic",
        "type": str(m.get("type") or "")[:40],
        "desc": str(m.get("desc") or m.get("description") or "")[:400],
        "unit": str(m.get("unit") or "")[:20],
        "entity": str(m.get("entity") or "").strip()[:80],
        "status": m.get("status") if m.get("status") in STATUSES else "candidate",
        "provenance": list(m.get("provenance") or [])[:20] if isinstance(m.get("provenance"), list)
                      else ([m["provenance"]] if isinstance(m.get("provenance"), dict) else []),
        "evidence": dict(m.get("evidence") or {}) if isinstance(m.get("evidence"), dict) else {},
    }
    out["candidate"] = out["status"] == "candidate"      # 由状态推出,不允许出现「已核验却仍标候选」
    measure = m.get("measure") if isinstance(m.get("measure"), dict) else {}
    raw_col = measure.get("col") or m.get("value_col")
    col = _ident(raw_col)
    if raw_col and not col:
        raise ValueError("度量列名不合法")
    agg = str(measure.get("agg") or "").strip().lower()
    if agg and agg not in AGGS:
        raise ValueError(f"聚合方式不合法:{agg}(允许 {'/'.join(AGGS)})")
    if agg and not col and agg not in ("count", "formula"):
        raise ValueError(f"指标「{name}」声明了聚合 {agg} 但缺少合法度量列")
    out["measure"] = {"col": col, "agg": agg}
    if agg == "ratio":
        denominator = _ident(measure.get("denominator"))
        basis = str(measure.get("basis") or "").strip()
        if not denominator or not basis or out["unit"] not in ("%", "1"):
            raise ValueError("比率须登记分母列、统计对象和结果单位（% 或 1）")
        out["measure"].update(denominator=denominator, basis=basis)
    if agg == "period_end":
        keys = measure.get("keys")
        if (not isinstance(keys, list) or not keys or not all(_ident(k) for k in keys)
                or measure.get("missing") != "null"):
            raise ValueError("期末值须登记对象键，并指定缺测时返回空值")
        out["measure"].update(keys=[_ident(k) for k in keys], missing="null")
    table = _ident(m.get("table") or m.get("bound_table"))
    if not table and out["entity"] and ir:
        table = _ident(_entity_table(out["entity"], ir))
    out["table"] = table
    out["value_col"] = col                      # 旧消费方(计算规则卡/上下文)仍读这两个字段
    filters = []
    for f in (m.get("filters") or []):
        if not isinstance(f, dict):
            raise ValueError("filters 元素须为对象")
        fc, op = _ident(f.get("col")), str(f.get("op") or "=").strip().lower()
        if not fc:
            raise ValueError("过滤条件缺少合法列名")
        if op not in FILTER_OPS:
            raise ValueError(f"过滤算子不合法:{op}")
        val = f.get("value")
        if op in ("in", "not_in"):
            if not isinstance(val, (list, tuple)) or not 1 <= len(val) <= 50:
                raise ValueError("in/not_in 需要包含 1 至 50 项的取值列表")
            val = [_scalar(v) for v in val]
        elif op in ("is_null", "not_null"):
            val = None
        else:
            val = _scalar(val)
        if op not in ("is_null", "not_null") and (val is None or (isinstance(val, list) and None in val)):
            # 与空值比较(= NULL、NOT IN (..., NULL))在 SQL 里恒不成立,结果永远是空的
            raise ValueError(f"过滤条件「{fc}」的取值不能为空；判断是否为空请使用 is_null 或 not_null")
        filters.append({"col": fc, "op": op, "value": val})
    out["filters"] = filters
    tm = m.get("time") if isinstance(m.get("time"), dict) else {}
    tcol = _ident(tm.get("col") or m.get("time_col"))
    raw_grains = tm.get("grain") or tm.get("grains") or []
    if isinstance(raw_grains, str):                  # "day" 与 ["day"] 同义;此前字符串被悄悄换成了按月
        if raw_grains not in GRAINS:
            raise ValueError(f"时间粒度不合法:{raw_grains}(允许 {'/'.join(GRAINS)})")
        raw_grains = [raw_grains]
    if not isinstance(raw_grains, (list, tuple)):
        raise ValueError("时间粒度应为 day/month/quarter/year 之一或其列表")
    bad = [g for g in raw_grains if g not in GRAINS]
    if bad:
        # 与单个字符串同样处理:列表里的非法粒度不能被悄悄丢掉,否则按月/按天的口径会在不知情时改变
        raise ValueError(f"时间粒度不合法:{'、'.join(map(str, bad[:5]))}(允许 {'/'.join(GRAINS)})")
    grains = list(dict.fromkeys(raw_grains))
    if agg == "period_end" and (not tcol or list(raw_grains) != ["month"]):
        raise ValueError("期末值目前仅支持已登记日期列的自然月末快照")
    out["time"] = {"col": tcol, "grain": grains or (["month"] if tcol else [])}
    dims = m.get("dimensions") or []
    if not isinstance(dims, (list, tuple)) or len(dims) > 20 or not all(_ident(x) for x in dims):
        raise ValueError("维度应为不超过 20 项的合法列名列表")
    out["dimensions"] = [_ident(x) for x in dims]
    inputs = m.get("inputs") or []
    if not isinstance(inputs, (list, tuple)) or len(inputs) > 20 or any(len(str(i)) > 256 for i in inputs):
        raise ValueError("指标输入应为不超过 20 项的标识列表")
    out["inputs"] = _clean_list(inputs, 20, 256)
    out["formula"] = str(m.get("formula") or "")[:400]
    decimals = m.get("decimals")
    if decimals is not None:
        if not isinstance(decimals, int) or isinstance(decimals, bool) or not 0 <= decimals <= 6:
            raise ValueError("decimals 应为 0 至 6 的整数")
        out["decimals"] = decimals
    if agg == "formula":
        _normalize_formula(out, m, ir)
    if m.get("unread_where"):
        out["unread_where"] = str(m["unread_where"])[:300]
    for key in ("certified_by", "certified_at", "review_reason", "previous_certified_by", "previous_certified_at"):
        if m.get(key):
            out[key] = str(m[key])[:120]
    history = [{k: str(h.get(k) or "")[:200] for k in STATUS_HISTORY_FIELDS}
               for h in (m.get("status_history") or []) if isinstance(h, dict)] \
        if isinstance(m.get("status_history"), list) else []
    if history:
        out["status_history"] = history[-STATUS_HISTORY_LIMIT:]     # 人工改状态的留痕随指标保留,重新核验不丢
    return out


_FORMULA_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?)|([^\W\d]\w*)|([-+*/()]))")


def _formula_tokens(text):
    tokens, pos, text = [], 0, str(text or "")
    while pos < len(text):
        if text[pos:].strip() == "":
            break
        hit = _FORMULA_TOKEN.match(text, pos)
        if not hit:
            raise ValueError(f"公式只能包含指标名、数字、四则运算和括号:{text[pos:pos + 10]}")
        num, name, op = hit.groups()
        tokens.append(("num", num) if num else ("name", name) if name else ("op", op))
        pos = hit.end()
    if not tokens or len(tokens) > 80:
        raise ValueError("公式为空或过长")
    return tokens


def formula_sql(text, term):
    """把「(销售额-成本)/销售额*100」编译成 SQL 表达式:term(指标名) 给出该输入的 SQL,
    除法的分母为零时结果为空。只接受四则运算、括号、数字与指标名,不拼接任意文本。"""
    tokens, i = _formula_tokens(text), 0

    def peek():
        return tokens[i] if i < len(tokens) else (None, None)

    def take(kind=None, value=None):
        nonlocal i
        tok = peek()
        if tok[0] is None or (kind and tok[0] != kind) or (value and tok[1] != value):
            raise ValueError("公式结构不完整")
        i += 1
        return tok

    def factor(depth):
        if depth > 20:
            raise ValueError("公式嵌套过深")
        kind, value = peek()
        if (kind, value) == ("op", "-"):
            take()
            return f"(-{factor(depth + 1)})"
        if (kind, value) == ("op", "("):
            take()
            inner = expr(depth + 1)
            take("op", ")")
            return f"({inner})"
        if kind == "num":
            take()
            return value
        if kind == "name":
            take()
            return f"({term(value)})"
        raise ValueError("公式结构不完整")

    def product(depth):
        left = factor(depth)
        while peek() in (("op", "*"), ("op", "/")):
            op = take()[1]
            right = factor(depth)
            left = f"{left} * {right}" if op == "*" else f"{left} * 1.0 / NULLIF({right}, 0)"
        return left

    def expr(depth):
        left = product(depth)
        while peek() in (("op", "+"), ("op", "-")):
            op = take()[1]
            left = f"{left} {op} {product(depth)}"
        return left

    sql = expr(0)
    if i != len(tokens):
        raise ValueError("公式结构不完整")
    return sql


def _normalize_formula(out, m, ir):
    """组合指标:inputs 列出引用的基础指标(标识或名称),formula 用这些名称写四则运算。
    输入须与本指标同表、同时间列、同过滤条件;解析结果存进 measure.parts,编译时不再需要图谱。"""
    names = [t[1] for t in _formula_tokens(out["formula"]) if t[0] == "name"]
    given = (m.get("measure") or {}).get("parts")
    parts = {}
    if isinstance(given, dict) and given:
        for name, part in given.items():
            if not isinstance(part, dict) or part.get("agg") not in PART_AGGS:
                raise ValueError("组合指标的输入聚合不合法")
            col = _ident(part.get("col"))
            if part.get("col") and not col or (part["agg"] != "count" and not col):
                raise ValueError("组合指标的输入列不合法")
            parts[str(name)] = {"col": col, "agg": part["agg"], "unit": str(part.get("unit") or "")[:20]}
            if isinstance(part.get("decimals"), int) and not isinstance(part["decimals"], bool) \
                    and 0 <= part["decimals"] <= 6:
                parts[str(name)]["decimals"] = part["decimals"]
    else:
        if not ir:
            raise ValueError("组合指标需要在图谱中解析输入指标")
        entries = [x for arr in ((ir.get("metric_layers") or {}).values()) if isinstance(arr, list)
                   for x in arr if isinstance(x, dict)]
        for ref in out["inputs"]:
            found = [x for x in entries if x.get("id") == ref] or [x for x in entries if x.get("name") == ref]
            if len(found) != 1:
                raise ValueError(f"组合指标的输入「{ref}」{'不存在' if not found else '不唯一'}")
            raw = found[0]
            if ((raw.get("measure") or {}).get("agg")) not in PART_AGGS:
                raise ValueError(f"组合指标的输入「{ref}」须为求和、计数、平均或最值类基础指标")
            c = normalize(raw, ir)
            if not out["table"]:
                out["table"] = c["table"]
            if not out["time"].get("col") and c["time"].get("col"):
                out["time"] = dict(c["time"])
            if (c["table"].lower(), c["time"].get("col")) != (out["table"].lower(), out["time"].get("col")) \
                    or c["filters"] != out["filters"]:
                raise ValueError(f"组合指标的输入「{ref}」须与本指标同表、同时间列、同过滤条件")
            parts[c["name"]] = {"col": c["measure"]["col"], "agg": c["measure"]["agg"], "unit": c["unit"],
                                **({"decimals": c["decimals"]} if "decimals" in c else {})}
    missing = [n for n in names if n not in parts]
    if missing or not names:
        raise ValueError(f"公式引用了未登记为输入的指标:{'、'.join(missing) or '无'}")
    formula_sql(out["formula"], lambda n: "0")
    out["measure"]["parts"] = parts


def _scalar(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, float) and not math.isfinite(v):
        raise ValueError("过滤取值必须是有限数值")
    if isinstance(v, (int, float)):
        return v
    if v is None:
        return None
    if len(str(v)) > 200:
        raise ValueError("单个过滤取值不能超过 200 个字符")
    return str(v)


def _clean_list(values, max_items, max_len):
    out = []
    for v in (values or []) if isinstance(values, (list, tuple)) else []:
        s = str(v).strip()[:max_len]
        if s and s not in out:
            out.append(s)
        if len(out) >= max_items:
            break
    return out


def _objects(ir):
    return (ir or {}).get("objects") or []


def _obj_key(o, idx):
    return o.get("id") or o.get("name") or o.get("cn") or f"_obj{idx}"


def _entity_table(entity, ir):
    e = str(entity).strip().lower()
    for i, o in enumerate(_objects(ir)):
        names = {str(_obj_key(o, i)).lower(), str(o.get("name") or "").lower(),
                 str(o.get("cn") or "").lower(), str(ir_shape.single_table(o)).lower()}
        if e in names:
            return ir_shape.single_table(o)
    return ""


def allowed_dimensions(contract, ir):
    """返回本表字段及通过业务关系直接关联的维度，保留连接键与业务角色。

    仅采用允许用于查询且两端都能确定物理表的关系。反向连接标明行数增加的风险。
    """
    table = (contract.get("table") or "").lower()
    own, joined = [], []
    key_by_table = {}
    for i, o in enumerate(_objects(ir)):
        t = ir_shape.single_table(o)
        if t:
            key_by_table[t.lower()] = _obj_key(o, i)
        if t and t.lower() == table:
            own = [a.get("col") for a in (o.get("attrs") or []) if a.get("col")]
    me = key_by_table.get(table)
    if me:
        for r in ir_shape.bound_relations(ir):
            if not cq_check.relation_is_strong(r):
                continue
            ev = r.get("evidence") or {}
            ck, pk = ev.get("child_key"), ev.get("parent_key")
            if not (ck and pk):
                continue
            s, t, role = ir_shape.rel_id(r)
            if me not in (s, t):
                continue
            reverse = s != me
            other = s if reverse else t
            dim = {"object": other, "table": _table_of(other, ir), "status": r.get("status"),
                   "child_key": pk if reverse else ck, "parent_key": ck if reverse else pk}
            if reverse:
                dim["fan_out_risk"] = True
            if role:
                dim["role"] = role
            joined.append(dim)
    return {"columns": own, "objects": [j for j in joined if j["table"]]}


def dimension_paths(contract, ir, hops=2):
    """从指标来源表出发,沿可用于查询的关系逐跳找能作分组维度的对象(DR-203)。

    只走「本表外键 → 对方主键」的多对一方向:每行事实至多对上一行维表,分组不会放大行数。
    返回 {对象键: {"object","table","path":[{table,child_key,parent_key,role}]}};
    只能经反向关系到达的对象带 problem="fan_out",同一深度有多条不同路径的带 problem="ambiguous"。"""
    table = (contract.get("table") or "").lower()
    tables = {}
    for i, o in enumerate(_objects(ir)):
        t = ir_shape.single_table(o)
        if t:
            tables[_obj_key(o, i)] = t
    me = next((k for k, t in tables.items() if t.lower() == table), None)
    if not me:
        return {}
    edges = []
    for r in ir_shape.bound_relations(ir):
        ev = r.get("evidence") or {}
        s, t, role = ir_shape.rel_id(r)
        if cq_check.relation_is_strong(r) and ev.get("child_key") and ev.get("parent_key") \
                and s in tables and t in tables and s != t:
            edges.append((s, t, role, ev["child_key"], ev["parent_key"]))
    out: dict = {}
    frontier = [(me, [])]
    seen = {me}
    for _ in range(max(0, int(hops))):
        found: dict = {}
        for node, path in frontier:
            for s, t, role, ck, pk in edges:
                if s == node and t not in seen:
                    step = {"table": tables[t], "child_key": ck, "parent_key": pk, **({"role": role} if role else {})}
                    found.setdefault(t, []).append(path + [step])
                elif t == node and s not in seen and s not in out:
                    out.setdefault(s, {"object": s, "table": tables[s], "problem": "fan_out"})
        for key, paths in found.items():
            distinct = {json.dumps(p, sort_keys=True) for p in paths}
            entry = {"object": key, "table": tables[key], "path": paths[0]}
            if len(distinct) > 1:
                entry["problem"] = "ambiguous"
            out[key] = entry
        seen.update(found)
        frontier = [(k, v["path"]) for k, v in out.items() if k in found and "problem" not in v]
    return {k: v for k, v in out.items() if k != me}


def joined_dimension(entry, col, label=""):
    """把 dimension_paths 的一项和维表上的展示列拼成 compile_sql 可用的跨表维度。"""
    if not entry or entry.get("problem") or not entry.get("path"):
        reason = {"fan_out": "只能经一对多关系到达,按它分组会放大行数",
                  "ambiguous": "有多条关系可以到达,无法确定按哪一条分组"}.get((entry or {}).get("problem"), "没有可用的关系路径")
        raise ValueError(f"维度「{label or (entry or {}).get('table') or col}」{reason}")
    path = [{k: _ident(v) if k != "role" else v for k, v in step.items()} for step in entry["path"]]
    if not _ident(col) or not all(step["table"] and step["child_key"] and step["parent_key"] for step in path):
        raise ValueError("维度的表或列名不合法")
    return {"col": _ident(col), "path": path, "as": str(label or col)[:40]}


def dimension_problems(db_path, contract, dimensions, *, connection=None):
    """跨表维度上线前的目录核对:两端连接键和展示列都在,且每一跳的父表连接键在库里唯一
    (否则按维度分组会重复计数)。"""
    joined = [d for d in dimensions or [] if isinstance(d, dict)]
    if not joined:
        return []
    try:
        con = connection if connection is not None else ro_connect(db_path)
    except (OSError, sqlite3.Error) as exc:
        return [f"打开数据库失败:{type(exc).__name__}"]
    out = []
    try:
        def columns(table):
            return {r[1].lower() for r in con.execute(f"PRAGMA table_info({_q(table)})")}

        for d in joined:
            child = _ident(contract.get("table"))
            for i, step in enumerate(d["path"]):
                cols = columns(step["table"])
                wanted = [step["parent_key"]] + ([d["col"]] if i == len(d["path"]) - 1 else [])
                missing = [f"{step['table']}.{c}" for c in wanted if c.lower() not in cols]
                if step["child_key"].lower() not in columns(child):
                    missing.insert(0, f"{child}.{step['child_key']}")
                child = step["table"]
                if missing:
                    out.append(f"列不存在:{missing[0]}")
                    break
                pk = _q(step["parent_key"])
                dup = con.execute(f"SELECT COUNT({pk}) - COUNT(DISTINCT {pk}) FROM {_q(step['table'])}").fetchone()[0]
                if dup:
                    out.append(f"{step['table']}.{step['parent_key']} 有重复值,按「{d['as']}」分组会重复计数")
    except sqlite3.Error as exc:
        out.append(f"读取表结构失败:{type(exc).__name__}")
    finally:
        if connection is None:
            con.close()
    return list(dict.fromkeys(out))


def _table_of(key, ir):
    for i, o in enumerate(_objects(ir)):
        if _obj_key(o, i) == key:
            return ir_shape.single_table(o)
    return ""


def _time_bucket(col, grain):
    c = _q(col)
    if grain == "day":
        return f"substr({c},1,10)"
    if grain == "month":
        return f"substr({c},1,7)"
    if grain == "year":
        return f"substr({c},1,4)"
    if grain == "quarter":
        return (f"substr({c},1,4) || '-Q' || "
                f"((CAST(substr({c},6,2) AS INTEGER)+2)/3)")
    raise ValueError(f"粒度不合法:{grain}")


def _filter_sql(f):
    c, op, v = _q(f["col"]), f.get("op") or "=", f.get("value")
    if op == "is_null":
        return f"{c} IS NULL"
    if op == "not_null":
        return f"{c} IS NOT NULL"
    if op in ("in", "not_in"):
        vals = ", ".join(_lit(x) for x in v)
        return f"{c} {'IN' if op == 'in' else 'NOT IN'} ({vals})"
    return f"{c} {op} {_lit(v)}"


def _lit(v):
    if v is None:
        return "NULL"
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def ratio_expression(c, numerator, denominator, rows="*"):
    """分子、分母须在每一行都是有限数值才计算:SQLite 的 SUM 会把文本当 0,COUNT 也会把文本计入。"""
    scale = "100.0" if c.get("unit") == "%" else "1.0"
    return (f"CASE WHEN {_numeric_count(numerator)} = COUNT({rows}) AND {_numeric_count(denominator)} = COUNT({rows}) "
            f"THEN {scale} * SUM({numerator}) / NULLIF(SUM({denominator}), 0) END")


def _closing_sql(c, grain, dimensions, order):
    """逐对象核对月末快照。对象范围为当月有观测记录的对象。"""
    measure = c["measure"]
    keys = measure["keys"]
    if grain not in (None, "month") or not set(dimensions).issubset(keys):
        raise ValueError("期末库存只支持按月和已登记的对象键汇总")
    day, value = _q(c["time"]["col"]), _q(measure["col"])
    month = _time_bucket(c["time"]["col"], "month")
    end = f"date({day}) = date({day}, 'start of month', '+1 month', '-1 day')"
    valid = " AND ".join(f"{_q(k)} IS NOT NULL" for k in keys)
    where = " AND ".join(_filter_sql(f) for f in c["filters"])
    select = [f"{month} AS p", *[f"{_q(k)} AS k{i}" for i,k in enumerate(keys)]]
    positions = ", ".join(str(i+1) for i in range(len(select)))
    select.append(f"CASE WHEN {valid} AND COUNT(CASE WHEN {end} THEN 1 END) = 1 "
                  f"THEN MAX(CASE WHEN {end} THEN {value} END) END AS qty")
    inner = f"SELECT {', '.join(select)} FROM {_q(c['table'])}"
    if where:
        inner += " WHERE " + where
    inner += " GROUP BY " + positions
    labels = (['p AS "期间"'] if grain else []) + [f"k{keys.index(k)} AS {_q(k)}" for k in dimensions]
    group = ", ".join(str(i+1) for i in range(len(labels)))
    labels.append(f"CASE WHEN COUNT(qty) = COUNT(*) THEN SUM(qty) END AS {_alias(c['name'])}")
    sql = f"WITH snapshots AS ({inner}) SELECT {', '.join(labels)} FROM snapshots"
    if not grain:
        sql += " WHERE p = (SELECT MAX(p) FROM snapshots)"
    if group:
        sql += " GROUP BY " + group
        if order:
            sql += " ORDER BY " + group
    return sql


_PERIOD = {"day": r"\d{4}-\d{2}-\d{2}", "month": r"\d{4}-(?:0[1-9]|1[0-2])",
           "quarter": r"\d{4}-Q[1-4]", "year": r"\d{4}"}


def _numeric_count(column):
    """SQLite 的 SUM 把文本当 0;只数有限数值,用于「输入不完整就不出结果」的判断。"""
    return (f"COUNT(CASE WHEN typeof({column}) IN ('integer','real') AND {column} "
            f"BETWEEN -1.7976931348623157e308 AND 1.7976931348623157e308 THEN 1 END)")


def _part_sql(part):
    col, agg = part.get("col"), part["agg"]
    if agg == "count":
        return f"COUNT({_q(col)})" if col else "COUNT(*)"
    if agg == "count_distinct":
        return f"COUNT(DISTINCT {_q(col)})"
    return f"{agg.upper()}({_q(col)})"


def _complete(cols):
    """所有输入列在本组每一行都是数值时才算,有缺失或文本就留空,不按 0 估算。"""
    checks = [f"{_numeric_count(_q(col))} = COUNT(*)" for col in dict.fromkeys(cols) if col]
    return " AND ".join(checks)


def _rounded(expr, decimals):
    return f"ROUND({expr}, {decimals})" if isinstance(decimals, int) and not isinstance(decimals, bool) else expr


UNIT_SUFFIXES = {"%": "_pct", "万元": "_万元", "亿元": "_亿元", "元": "_元", **{c: "_" + c for c in ("CNY", "USD", "EUR", "GBP", "JPY")}}


def labelled(name, unit):
    """结果列名带单位后缀(毛利率_pct、销售额_元、Sales_CNY),页面与摘要据此标注单位。"""
    return str(name) + UNIT_SUFFIXES.get(unit or "", "")


def _value_sql(c, inputs=False, units=False):
    """指标值的聚合表达式,以及组合指标各输入的附加列(inputs=True 时)。"""
    col, agg = _ident((c.get("measure") or {}).get("col")), (c.get("measure") or {}).get("agg")
    extra = []
    if agg == "formula":
        parts = c["measure"]["parts"]
        guard = _complete(p.get("col") for p in parts.values() if p["agg"] in ("sum", "avg", "min", "max"))
        body = formula_sql(c["formula"], lambda n: _part_sql(parts[n]))
        expr = f"CASE WHEN {guard} THEN {body} END" if guard else body
        if inputs:
            for name, part in parts.items():
                own = _complete([part.get("col")] if part["agg"] in ("sum", "avg", "min", "max") else [])
                value = _rounded(f"CASE WHEN {own} THEN {_part_sql(part)} END" if own else _part_sql(part),
                                 part.get("decimals"))
                extra.append((labelled(name, part.get("unit")) if units else name, value))
    elif agg == "ratio":
        expr = ratio_expression(c, _q(col), _q(c["measure"]["denominator"]))
    elif agg == "count" and not col:
        expr = "COUNT(*)"
    elif agg == "count_distinct":
        expr = f"COUNT(DISTINCT {_q(col)})"
    else:
        expr = f"{agg.upper()}({_q(col)})"
    name = c.get("name") or "value"
    return extra + [(labelled(name, c.get("unit")) if units else name, _rounded(expr, c.get("decimals")))]


def _columns_of(c):
    """指标计算读到的来源表列:度量、分母、组合输入、过滤与时间列。"""
    measure = c.get("measure") or {}
    cols = [measure.get("col"), measure.get("denominator"),
            *[p.get("col") for p in (measure.get("parts") or {}).values() if isinstance(p, dict)],
            *[f.get("col") for f in c.get("filters") or []], (c.get("time") or {}).get("col")]
    return [_ident(x) for x in cols if x and _ident(x)]


def _period_grain(values):
    """「2025」「2026-04」「2026-04-01」各自对应的期间粒度;两端写法不一致或不合法时返回 None。"""
    grains = {next((g for g in ("year", "quarter", "month", "day") if isinstance(v, str)
                    and re.fullmatch(_PERIOD[g], v)), None) for v in values}
    return grains.pop() if len(grains) == 1 else None


def _member_sql(dim, value):
    """「关联对象的某列等于某取值」写成对外键的条件,逐级取父键,不联接,所以不会放大行数。"""
    sql = f"{_q(dim['col'])} = {_lit(value)}"
    for step in reversed(dim["path"]):
        sql = f"{_q(step['child_key'])} IN (SELECT {_q(step['parent_key'])} FROM {_q(step['table'])} WHERE {sql})"
    return sql


def compile_sql(contract, grain=None, dimensions=None, order=True, *, between=None, inputs=False, units=False,
                rank=None, limit=None, also=(), period="期间", only=(), scale=None):
    """由契约确定性生成 SQLite SQL。

    - 无 grain、无 dimensions:标量总量(用于与参照比对);
    - grain:按时间列分桶;dimensions:只接受绑定表自身列(跨表维度由问数链路经已验证
      关系 JOIN,不在此处自造 JOIN)。
    - between=(起, 止):只取这段期间(按 grain 的期间写法,如 2026-04);
    - inputs:组合指标同时列出各输入的合计;units:结果列名带单位后缀;
    - dimensions 中的字典项是跨表维度(joined_dimension 生成):先在子查询里沿多对一关系 LEFT JOIN
      取来展示列与父键,外层再按「父键 + 展示列」分组,重名的维度成员不会被合并;带 merge 时只按展示列分组;
    - rank="desc"/"asc":按指标值排序(多个指标时按第一个);limit:只取前若干行(1-1000);
    - also:同表、同过滤条件、同时间列的其他指标,作为附加列放进同一条查询;
    - period:时间分桶列的列名;
    - scale=(倍数, 列名):数值除以倍数后输出,用于「多少万元」;排序不受影响;
    - only=[(跨表维度, 取值)]:只算关联对象的这一列等于该取值的记录;
    - 不按时间分桶时,between 按期间写法(年、季度、月或日)只取这段期间。
    """
    c = normalize(contract)
    table, agg = _ident(c.get("table")), (c.get("measure") or {}).get("agg")
    if not table:
        raise ValueError("指标未绑定表,无法编译")
    if agg not in AGGS:
        raise ValueError("指标缺少合法聚合方式,无法编译")
    if agg == "period_end":
        if only or scale:
            raise ValueError("期末值不能按关联对象筛选或换算单位")
        return _closing_sql(c, grain, dimensions or [], order)
    values = []
    others = [normalize(o) for o in also or ()]
    for o in others:
        if (_ident(o.get("table")) or "").lower() != table.lower() or o.get("filters") != c.get("filters") \
                or (o.get("time") or {}).get("col") != (c.get("time") or {}).get("col") \
                or (o.get("measure") or {}).get("agg") in (None, "period_end"):
            raise ValueError(f"指标「{o.get('name')}」与「{c.get('name')}」的来源表、过滤条件或时间列不同,不能合并查询")
    for one in [c, *others]:
        values += [v for v in _value_sql(one, inputs, units) if v[0] not in {n for n, _e in values}]
    if scale:
        values = [(scale[1], f"ROUND(({values[0][1]}) / {float(scale[0])!r}, 4)")]
    select, group = [], []
    if grain:
        if grain not in GRAINS:
            raise ValueError(f"粒度不合法:{grain}")
        tcol = _ident((c.get("time") or {}).get("col"))
        if not tcol:
            raise ValueError("指标未声明时间列,不能按时间分桶")
        select.append(f"{_time_bucket(tcol, grain)} AS {_alias(period)}")
        group.append("1")
    joins, carried, keys, carried_n = [], [], [], 0
    for d in (dimensions or []):
        if isinstance(d, dict):
            n = carried_n
            prev = "t0"
            for k, step in enumerate(d["path"]):
                alias = f"j{n}_{k}"
                joins.append(f"LEFT JOIN {_q(step['table'])} AS {alias} "
                             f"ON {prev}.{_q(step['child_key'])} = {alias}.{_q(step['parent_key'])}")
                prev = alias
            carried += [f"{prev}.{_q(d['col'])} AS {_q(f'__d{n}')}",
                        f"{prev}.{_q(d['path'][-1]['parent_key'])} AS {_q(f'__k{n}')}"]
            select.append(f"{_q(f'__d{n}')} AS {_alias(d['as'])}")
            carried_n += 1
            if not d.get("merge"):                       # DR-249 按维表的分类列(如产品类别)汇总时,同一取值合成一行
                keys.append(_q(f"__k{n}"))
            group.append(str(len(select)))
            continue
        di = _ident(d)
        if not di:
            raise ValueError(f"维度列不合法:{d}")
        select.append(_q(di))
        group.append(str(len(select)))
    lead = len(select) + len(_value_sql(c, inputs, units))          # 主指标所在列,排名按它
    select.extend(f"{expr} AS {_alias(label)}" for label, expr in values)
    conditions = [*(_filter_sql(f) for f in (c.get("filters") or [])), *(_member_sql(d, value) for d, value in only)]
    if between is not None:
        span = grain or _period_grain(between if isinstance(between, (list, tuple)) else ())
        if not span or not isinstance(between, (list, tuple)) or len(between) != 2 or not all(
                isinstance(v, str) and re.fullmatch(_PERIOD[span], v) for v in between) or between[0] > between[1]:
            raise ValueError("期间范围须按所选粒度书写,且起点不晚于终点")
        tcol = _ident((c.get("time") or {}).get("col"))
        if not tcol:
            raise ValueError("指标未声明时间列,不能限定期间")
        bucket = _time_bucket(tcol, span)
        conditions.append(f"{bucket} BETWEEN {_lit(between[0])} AND {_lit(between[1])}")
    where = " AND ".join(conditions)
    source = _q(table)
    if joins:
        # 子查询只带出用到的列:写成 t0.* 会让字段质量检查把没参与计算的列也算作读取
        used = list(dict.fromkeys(x for x in (_columns_of(one) for one in [c, *others]) for x in x))
        used += [k for k in dict.fromkeys(d["path"][0]["child_key"] for d, _v in only) if k not in used]
        own = ", ".join(f"t0.{_q(x)}" for x in used)
        source = f"(SELECT {own + ', ' if own else ''}{', '.join(carried)} FROM {_q(table)} AS t0 {' '.join(joins)}) AS src"
    sql = f"SELECT {', '.join(select)} FROM {source}"
    if where:
        sql += f" WHERE {where}"
    if rank not in (None, "desc", "asc") or limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000):
        raise ValueError("排序方向须为 desc 或 asc,行数上限须为 1 至 1000 的整数")
    if group:
        sql += f" GROUP BY {', '.join(group + keys)}"
        if rank:
            sql += f" ORDER BY {lead} {rank.upper()}, {', '.join(group)}"
        elif order:
            sql += f" ORDER BY {', '.join(group)}"
    if limit:
        sql += f" LIMIT {limit}"
    return sql


def schema_missing(db_path, contract, *, connection=None):
    """契约引用的表/列是否真实存在。

    必须先于执行做:SQLite 在兼容模式下会把未知的双引号标识符当字符串字面量,
    ``SUM("amt")`` 对不存在的列也能「成功」算出 0——不查目录就会给不存在的列发证据。
    """
    c = contract
    table = _ident(c.get("table"))
    if not table:
        return ["未绑定表"]
    try:
        con = connection if connection is not None else ro_connect(db_path)
    except (OSError, sqlite3.Error) as exc:
        return [f"打开数据库失败:{type(exc).__name__}"]
    try:
        names = {r[0].lower() for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        if table.lower() not in names:
            return [f"表不存在:{table}"]
        cols = {r[1].lower() for r in con.execute(f"PRAGMA table_info({_q(table)})")}
    except sqlite3.Error as exc:
        return [f"读取表结构失败:{type(exc).__name__}"]
    finally:
        if connection is None:
            con.close()
    wanted = []
    measure = c.get("measure") or {}
    wanted.extend(measure.get("keys") or [])
    wanted.append(measure.get("denominator"))
    mc = measure.get("col")
    if mc:
        wanted.append(mc)
    wanted += [p.get("col") for p in (measure.get("parts") or {}).values() if isinstance(p, dict)]
    wanted += [f.get("col") for f in (c.get("filters") or [])]
    tc = (c.get("time") or {}).get("col")
    if tc:
        wanted.append(tc)
    wanted += list(c.get("dimensions") or [])
    return [f"列不存在:{table}.{w}" for w in wanted if w and w.lower() not in cols]


_ALGEBRA = {
    "sum": ("additive", "可以相加"), "count": ("additive", "可以相加"),
    "min": ("rollup", "可以从细粒度取最值上卷,不能相加"), "max": ("rollup", "可以从细粒度取最值上卷,不能相加"),
    "ratio": ("reconstructible", "分别汇总分子和分母后计算比率"),
    "formula": ("reconstructible", "各输入分别汇总后按公式计算,不能直接相加或平均"),
    "period_end": ("semi_additive", "按对象汇总月末快照，跨月取最后一期"),
    "avg": ("reconstructible", "不能直接相加或再求平均,要用合计除以计数重算"),
    "count_distinct": ("opaque", "不能相加也不能上卷,换粒度要回到明细重算"),
}


_ALGEBRA_EN = {
    "sum": "can be added up", "count": "can be added up",
    "min": "take the minimum when rolling up, never add", "max": "take the maximum when rolling up, never add",
    "ratio": "add up numerator and denominator, then divide",
    "formula": "add up each input, then apply the formula",
    "period_end": "add up month-end snapshots; across months use the last one",
    "avg": "recalculate from total and count, never average averages",
    "count_distinct": "recount from detail rows at every level",
}


def algebra(contract):
    """这个指标换粒度时能怎么汇总(DR-130),由聚合方式推出,不需要另填字段。
    additive 可加;rollup 可上卷不可加;reconstructible 拆成合计与计数后重算;opaque 只能回到明细重算。"""
    measure = (contract or {}).get("measure")
    agg = measure.get("agg") if isinstance(measure, dict) else None
    kind, text = _ALGEBRA.get(agg.lower() if isinstance(agg, str) else "", ("", ""))
    return {"kind": kind, "text": ("汇总:" + text) if text else ""}


def describe_en(contract):
    """英文界面上的一行计算规则。比率只写分子和分母,数值完整性判断见结果附带的 SQL。"""
    m, t = contract.get("measure") or {}, contract.get("time") or {}
    agg, col = str(m.get("agg") or "").lower(), m.get("col") or "*"
    if agg == "ratio":
        scale = "100 × " if contract.get("unit") == "%" else ""
        text = f"{scale}SUM({col}) / SUM({m.get('denominator')})"
    elif agg == "formula":
        text = f"{contract.get('formula')} (" + ", ".join(f"{n} = {_part_sql(p)}" for n, p in (m.get("parts") or {}).items()) + ")"
    else:
        text = f"COUNT(DISTINCT {col})" if agg == "count_distinct" else f"{agg.upper()}({col})"
    if contract.get("filters"):
        text += " WHERE " + " AND ".join(_filter_sql(f) for f in contract["filters"])
    if t.get("col"):
        text += f" by {t['col']}"
    return text + (f"; {_ALGEBRA_EN[agg]}" if agg in _ALGEBRA_EN else "")


def describe(contract):
    """契约的一行计算规则文本(供计算规则卡与问数上下文):SUM(amount) WHERE status != 'cancelled' 按 order_date/month。"""
    m = contract.get("measure") or {}
    agg, col = (m.get("agg") or "").upper(), m.get("col") or "*"
    if agg == "RATIO":
        expr = f"{m.get('basis')}，{ratio_expression(contract, col, m.get('denominator'))}"
    elif agg == "FORMULA":
        expr = f"{contract.get('formula')}(" + "，".join(
            f"{n}={_part_sql(p)}" for n, p in (m.get("parts") or {}).items()) + ")"
    elif agg == "PERIOD_END":
        expr = f"期末值 SUM({col})，按 {', '.join(m.get('keys') or [])} 取月末唯一快照，缺失或重复返回空值"
    elif agg == "COUNT_DISTINCT":
        expr = f"COUNT(DISTINCT {col})"
    else:
        expr = f"{agg}({col})"
    parts = [expr]
    if contract.get("filters"):
        parts.append("WHERE " + " AND ".join(_filter_sql(f) for f in contract["filters"]))
    t = contract.get("time") or {}
    if t.get("col"):
        parts.append(f"按 {t['col']}/{(t.get('grain') or ['month'])[0]}")
    if algebra(contract)["text"]:
        parts.append("· " + algebra(contract)["text"])
    return " ".join(parts)


def execute(db_path, sql, limit=2000, *, connection=None):
    """只读执行;失败返回 {"error": ...} 而不是抛异常——裁决要把失败如实记进证据。"""
    if not isinstance(sql, str) or not sql_is_readonly(sql):
        return {"error": "只允许单条 SELECT/WITH 查询"}
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 10000:
        return {"error": "结果行数上限必须在 1–10000 之间"}
    try:
        con = connection if connection is not None else ro_connect(db_path)
    except (OSError, sqlite3.Error) as exc:
        return {"error": f"打开数据库失败:{type(exc).__name__}"}
    if connection is None:
        deadline = time.monotonic() + QUERY_TIMEOUT_S
        con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
    try:
        cur = con.execute(sql)
        cols = [d[0] for d in (cur.description or [])]
        rows = [list(r) for r in cur.fetchmany(limit + 1)]
        return {"columns": cols, "rows": rows[:limit], "truncated": len(rows) > limit}
    except sqlite3.Error as exc:
        return {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    finally:
        if connection is None:
            con.close()


def _num(v):
    if isinstance(v, bool):
        return None
    try:
        n = Decimal(str(v).strip())
        return n if n.is_finite() and abs(n.adjusted()) <= 10000 else None
    except (TypeError, ValueError, DecimalException):
        return None


def _close(a, b, tol):
    if a is None or b is None:
        return False
    if tol == 0:
        return a == b
    if b == 0:
        return abs(a) <= tol
    return abs(a - b) <= tol * max(abs(a), abs(b))


def compare_results(mine, ref, tol=DEFAULT_TOLERANCE, allow_text=False):
    """比较完整结果:最后一列为度量,此前维度逐值逐类型精确匹配。

    返回 (是否一致, 说明)。形状不同(行数/列数)即不一致——不做「取第一列求和」之类的
    宽松折算,那会把计算规则不同的两个指标判成相同。
    """
    tolerance = _num(tol)
    if tolerance is None or not 0 <= tolerance < 1:
        return False, "容差须为 [0,1) 内有限数值"
    if mine.get("error") or ref.get("error") or mine.get("truncated") or ref.get("truncated"):
        return False, "查询失败或结果截断,不能证明一致"
    if not mine.get("rows") or not ref.get("rows"):
        return False, "一方无结果"
    mr, rr = mine["rows"], ref["rows"]
    if not all(isinstance(r, (list, tuple)) and r for r in mr + rr):
        return False, "结果行形状不合法"
    if len(mr) != len(rr) or len(mr[0]) != len(rr[0]):
        return False, f"形状不同:{len(mr)}×{len(mr[0])} vs {len(rr)}×{len(rr[0])}"
    width = len(mr[0])
    if any(len(r) != width for r in mr + rr):
        return False, "结果行宽不一致"

    def grouped(rows):
        out = {}
        for row in rows:
            # Numeric-looking IDs are dimensions, never approximate measures.
            key = tuple((type(v).__name__, repr(v)) for v in row[:-1])
            if allow_text and isinstance(row[-1], str):
                value = ("text", row[-1])
            else:
                numeric = _num(row[-1])
                if numeric is None:
                    return None
                value = ("number", numeric)
            out.setdefault(key, []).append(value)
        return {key: sorted(values) for key, values in out.items()}

    a, b = grouped(mr), grouped(rr)
    if a is None or b is None:
        return False, "度量须为非空有限数值"
    if a.keys() != b.keys():
        return False, "维度值不一致"
    for key, values in a.items():
        if len(values) != len(b[key]):
            return False, "维度重复行数不一致"
        for x, y in zip(values, b[key]):
            if x[0] != y[0]:
                return False, "取值类型不同"
            if x[0] == "text" and x[1] != y[1]:
                return False, "文本度量不一致"
            if x[0] == "number" and not _close(x[1], y[1], tolerance):
                return False, f"数值不一致:{x} vs {y}"
    return True, "一致"


def _own_part(res, columns):
    """来源语句算出多项指标时,只取分组列和本指标那一列(DR-248)。位置与结果对不上时原样返回,按形状不同处理。"""
    rows = res.get("rows") or []
    if not (rows and columns and isinstance(columns, list)
            and all(type(i) is int and 0 <= i < len(rows[0]) for i in columns)):
        return res
    return {**res, "rows": [[row[i] for i in columns] for row in rows]}


def adjudicate(db_path, contract, ir=None, references=None, tol=DEFAULT_TOLERANCE):
    """执行核验:列存在 → 编译 → 只读执行 → 与参照比对。返回带 evidence/status 的契约副本。

    只降不升的例外:人工授予的 certified/deprecated 不因本轮结果改变(证据照记),
    与关系的「asserted 不被数据裁决覆盖」一致。
    """
    c = dict(contract)
    ev = {"compiled_sql": "", "executed": False, "rows": 0, "reference": None, "match": None,
          "error": "", "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    con = None
    try:
        con = ro_connect(db_path)
        con.execute("BEGIN")
        deadline = time.monotonic() + QUERY_TIMEOUT_S
        con.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        ev["snapshot"] = "sqlite-read-transaction"
        return _adjudicate_snapshot(db_path, c, ev, con, references, tol)
    except (OSError, sqlite3.Error) as exc:
        return _failed_adjudication(c, ev, f"核验快照失败:{type(exc).__name__}: {str(exc)[:160]}")
    finally:
        if con is not None:
            con.close()


def _failed_adjudication(contract, evidence, error):
    reference = (contract.get("evidence") or {}).get("reference")
    contract["evidence"] = {**evidence, "reference": reference, "error": error}
    if contract.get("status") not in ("certified", "deprecated"):
        contract.update(status="candidate", candidate=True)
    return contract


def _adjudicate_snapshot(db_path, c, ev, con, references, tol):
    """Schema, main SQL, references and regrouped queries share one read snapshot."""
    human = c.get("status") in ("certified", "deprecated")
    missing = schema_missing(db_path, c, connection=con)
    try:
        if missing:
            raise ValueError(";".join(missing))
        sql = compile_sql(c)
    except ValueError as exc:
        return _failed_adjudication(c, ev, str(exc))
    ev["compiled_sql"] = sql
    res = execute(db_path, sql, connection=con)
    if res.get("error"):
        return _failed_adjudication(c, ev, res["error"])
    ev["executed"] = True
    ev["rows"] = len(res.get("rows") or [])
    if ev["rows"] != 1 or len(res["rows"][0]) != 1:
        return _failed_adjudication(c, ev, "汇总指标应返回单行单列结果")
    ev["value"] = res["rows"][0][0]
    # DR-233 契约缺少来源语句的条件时不比对:当前数据恰好都满足该条件时两者相等,不能说明规则相同
    refs = [] if c.get("unread_where") else [r for r in (references or []) if isinstance(r, dict)]
    # DR-099 独立给出的参照值先比。契约自己的来源 SQL 也在参照里,它与契约出自同一条语句,
    # 比对必然一致;此前它排在前面且一致即停,人工校准的参照值永远比不到。
    refs.sort(key=lambda r: r.get("kind") != "value")
    best = None
    for ref in refs:
        rres = None
        if ref.get("kind") == "value":
            rres = {"columns": ["value"], "rows": [[ref.get("value")]]}
            mine = res
        elif ref.get("kind") == "sql" and ref.get("sql"):
            rres = execute(db_path, ref["sql"], connection=con)
            if rres.get("error"):
                best = best or {**ref, "source": ref.get("source", ""), "kind": "sql",
                                "note": "参照 SQL 无法执行:" + rres["error"], "match": None}
                continue
            rres = _own_part(rres, ref.get("columns"))
            # 参照带分组时,按参照的形状重新编译本指标再比;分组列取参照的非数值列
            mine = res
            if len(rres.get("rows") or []) != 1 or len(rres["rows"][0]) != 1:
                dims = ref.get("dimensions") or c.get("dimensions") or []
                grain = ref.get("grain")
                try:
                    missing_dims = schema_missing(db_path, {**c, "dimensions": dims}, connection=con)
                    if missing_dims:
                        raise ValueError(";".join(missing_dims))
                    mine = execute(db_path, compile_sql(c, grain=grain, dimensions=dims), connection=con)
                except ValueError as exc:
                    best = best or {**ref, "source": ref.get("source", ""), "kind": "sql",
                                    "note": f"无法按参照形状编译:{exc}", "match": None}
                    continue
                if mine.get("error"):
                    best = best or {**ref, "source": ref.get("source", ""), "kind": "sql",
                                    "note": "按参照形状执行失败:" + mine["error"], "match": None}
                    continue
        else:
            continue
        ok, why = compare_results(mine, rres, ref.get("tol", tol),
                                  allow_text=(c.get("measure") or {}).get("agg") in ("min", "max"))
        rec = {k: ref[k] for k in ("sql", "value", "dimensions", "grain", "columns", "tol") if k in ref}
        rec.update({"source": str(ref.get("source") or "")[:160], "kind": ref.get("kind"),
                    "tol": ref.get("tol", tol), "match": ok, "note": why})
        if ok:
            best = rec
            break
        if ref.get("kind") == "value":
            best = rec                             # 与独立参照值不一致:不再用来源 SQL 的自比结果改判
            break
        if best is None or best.get("match") is None:
            best = rec
    ev["reference"] = best
    ev["match"] = best["match"] if best else None
    c["evidence"] = ev
    if human:
        return c
    c["status"] = "verified" if ev["match"] is True else "candidate"
    c["candidate"] = c["status"] == "candidate"
    return c


def audit(ir):
    """verified 指标的证据契约审计;certified 指标须记录授予人。返回 issues 列表。"""
    issues = []
    for layer, arr in ((ir or {}).get("metric_layers") or {}).items():
        for m in (arr or []):
            if not isinstance(m, dict):
                continue
            name = m.get("name") or m.get("id") or "?"
            st = m.get("status") or "candidate"
            ev = m.get("evidence") if isinstance(m.get("evidence"), dict) else {}
            if st == "verified":
                if not (ev.get("compiled_sql") and ev.get("executed") and ev.get("match") is True
                        and ev.get("reference")):
                    issues.append({"type": "verified_metric_missing_evidence", "metric": name, "layer": layer,
                                   "desc": f"指标「{name}」标为 verified 但缺少「编译 SQL + 执行成功 + 与参照一致」的证据",
                                   "fix": "重新执行指标核验;无参照或不一致时降为 candidate"})
            elif st == "certified" and not m.get("certified_by"):
                issues.append({"type": "certified_metric_missing_reviewer", "metric": name, "layer": layer,
                               "desc": f"指标「{name}」标为 certified 但未记录确认人",
                               "fix": "certified 只能由人授予,须记录 certified_by"})
    return issues


def counts(ir):
    out = {s: 0 for s in STATUSES}
    out["legacy"] = 0
    for arr in ((ir or {}).get("metric_layers") or {}).values():
        for m in (arr or []):
            if not isinstance(m, dict):
                continue
            if not is_contract(m):
                out["legacy"] += 1
            out[m.get("status") if m.get("status") in STATUSES else "candidate"] += 1
    return out


def upsert_layers(ir, contracts):
    """把契约并入 ir["metric_layers"]:人工决定保留,机器状态服从最新核验,
    旧形状指标原样保留。返回 (metric_layers, 统计)。"""
    layers = ir.get("metric_layers") if isinstance(ir.get("metric_layers"), dict) else {}
    layers = {k: list(v) for k, v in layers.items() if isinstance(v, list)}
    for k in LAYERS:
        layers.setdefault(k, [])
    stat = {"added": 0, "updated": 0, "kept": 0}
    index = {}
    for k, arr in layers.items():
        for i, m in enumerate(arr):
            if isinstance(m, dict):
                key = m.get("id") or m.get("name")
                if key:
                    index.setdefault(str(key), (k, i))
    for c in contracts:
        hit = index.get(str(c.get("id") or c.get("name")))
        if hit is None:
            layers[c["layer"]].append(c)
            index[str(c["id"])] = (c["layer"], len(layers[c["layer"]]) - 1)
            stat["added"] += 1
            continue
        k, i = hit
        old = layers[k][i]
        if old.get("status") in ("certified", "deprecated"):
            merged = dict(old)
            # Evidence for a different formula must not certify the retained contract.
            if _same_caliber(old, c):
                merged["evidence"] = c.get("evidence") or old.get("evidence")
            merged["provenance"] = _merge_prov(old.get("provenance"), c.get("provenance"))
            layers[k][i] = merged
            stat["kept"] += 1
        else:
            merged = dict(c)
            for key in ("certified_by", "certified_at", "review_reason", "desc", "unit", "synonyms"):
                if not merged.get(key) and old.get(key):
                    merged[key] = old[key]
            merged["provenance"] = _merge_prov(old.get("provenance"), c.get("provenance"))
            layers[k][i] = merged
            stat["updated"] += 1
    return layers, stat


def _same_caliber(a, b):
    fields = ("table", "entity", "unit", "measure", "filters", "time", "dimensions", "inputs", "formula")
    try:
        ca, cb = normalize(a), normalize(b)
    except ValueError:
        return False
    return all(ca[k] == cb[k] for k in fields)


def _merge_prov(a, b):
    out = []
    for p in (a or []) + (b or []):
        if isinstance(p, dict) and p not in out:
            out.append(p)
    return out[:20]
