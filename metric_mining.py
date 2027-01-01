#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""指标反解:从三类工程产物里抽取指标候选与参照 —— DR-054。

没有成熟指标体系时,指标不该由模型凭空提议。三个入口都是已经在用的东西:
  ① 历史 SQL(视图 / ETL / 上传的 .sql 文件):聚合表达式即原子指标,GROUP BY 即维度;
  ② 看板与指标定义表(Excel 反解出的名称 / 说明 / 计算逻辑 / 维度 / 来源);
  ③ 已保存的问数 SQL 与参考基准 —— 它们是被真实查询验证过的计算规则,天然是参照。

本模块只做确定性文本解析(正则,不调模型),产物一律 ``candidate`` 且带 ``provenance``;
能否升为 ``verified`` 由 ``metric_contract.adjudicate`` 执行核验决定。含 JOIN 的语句
不产出契约(v1 契约是单实体的),只登记为「待人工拆解」,不猜计算规则。
"""
from __future__ import annotations

import re

import metric_contract as MC

_AGG_RE = re.compile(
    r"\b(SUM|COUNT|AVG|MIN|MAX)\s*\(\s*(DISTINCT\s+)?(\*|`?\"?[A-Za-z_][A-Za-z0-9_]*\"?`?)\s*\)"
    r"(?:\s+AS\s+(\"[^\"]+\"|`[^`]+`|[A-Za-z_一-鿿][A-Za-z0-9_一-鿿]*))?",
    re.I)
# SELECT 列表里含有聚合或窗口函数的列是指标,其余是分组列;上面的规则读不懂的写法(如 SUM(a * b))也算
_CALL_RE = re.compile(r"\b(?:SUM|COUNT|AVG|MIN|MAX|TOTAL|GROUP_CONCAT)\s*\(", re.I)
_MEASURE_RE = re.compile(_CALL_RE.pattern + r"|\bOVER\b", re.I)
# 别名只在这一列就是聚合本身(或乘以 1、1.0)时才是该聚合的名称;100 * SUM(a) AS x 里的 x 不是 SUM(a)
_BARE_RE = re.compile(r"(?:,|\bSELECT(?:\s+(?:DISTINCT|ALL))?)\s*(?:1(?:\.0*)?\s*\*\s*)?$", re.I)
_ALIAS_RE = re.compile(r"\s+AS\s+(\"[^\"]+\"|`[^`]+`|[A-Za-z_一-鿿][A-Za-z0-9_一-鿿]*)\s*$", re.I)
_ROUND_RE = re.compile(r"\s*ROUND\s*\((.*),\s*([0-6])\s*\)\s*$", re.I | re.S)
_CAST_RE = re.compile(r"\bCAST\s*\(\s*(\w+\s*\([^()]*\))\s+AS\s+(?:REAL|FLOAT|DOUBLE(?:\s+PRECISION)?)\s*\)", re.I)
_DIVISOR_RE = re.compile(r"/\s*NULLIF\s*\(([^(),]+),\s*0(?:\.0*)?\s*\)", re.I)
_FROM_RE = re.compile(r"\bFROM\s+(`?\"?[A-Za-z_][A-Za-z0-9_.]*\"?`?)(?:\s+(?:AS\s+)?([A-Za-z_][A-Za-z0-9_]*))?", re.I)
_JOIN_RE = re.compile(r"\bJOIN\b", re.I)
_GROUP_RE = re.compile(r"\bGROUP\s+BY\s+(.+?)(?:\bORDER\b|\bHAVING\b|\bLIMIT\b|;|$)", re.I | re.S)
_WHERE_RE = re.compile(r"\bWHERE\b\s*(?=\S)", re.I)
_LIT = r"(?:'(?:[^']|'')*'|-?\d+(?:\.\d+)?)"
_LIT_RE = re.compile(_LIT)
# 一个条件连同它后面的 AND(或结尾)。取值按整个字面量匹配,引号里的逗号、括号和 AND 不会被拆开。
_PRED_RE = re.compile(
    r"\s*`?\"?(?P<col>[A-Za-z_][A-Za-z0-9_]*)\"?`?"
    rf"(?:\s*(?P<op>=|!=|<>|>=|<=|>|<)\s*(?P<lit>{_LIT})"
    rf"|\s+(?P<not_in>NOT\s+)?IN\s*\(\s*(?P<vals>{_LIT}(?:\s*,\s*{_LIT})*)\s*\)"
    r"|\s+IS\s+(?P<not_null>NOT\s+)?NULL\b)"
    r"\s*(?:\bAND\b|(?P<end>$))", re.I)
_MAX_IN = 50          # 与 metric_contract 对 in / not_in 的上限一致
_TIME_BUCKET_RE = re.compile(r"substr\(\s*`?\"?([A-Za-z_][A-Za-z0-9_]*)\"?`?\s*,\s*1\s*,\s*(4|7|10)\s*\)", re.I)
_TOKEN_RE = re.compile(r"'(?:[^']|'')*'|\"[^\"]*\"|`[^`]*`|\w+|[^\w\s]")
_SQL_KW = {"select", "from", "where", "group", "order", "by", "as", "on", "and", "or", "not", "null"}
_DATE_HINT = re.compile(r"date|time|day|month|dt$|_at$", re.I)


def _strip(ident):
    return ident.strip().strip('`"').split(".")[-1]


def _clean_sql(text):
    text = re.sub(r"--[^\n]*", " ", text or "")
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return text


def _statements(text):
    return [s.strip() for s in _clean_sql(text).split(";") if s.strip() and re.search(r"\bSELECT\b", s, re.I)]


def _value(lit):
    return lit[1:-1].replace("''", "'") if lit.startswith("'") else (float(lit) if "." in lit else int(lit))


def _filters(where):
    """只接受 AND 连接的简单谓词:与字面量比较、IN / NOT IN 字面量列表、IS [NOT] NULL。
    含 OR / 子查询 / 函数、列表里有 NULL 或超过上限时不猜,整段放弃并如实标注。"""
    out, pos, done = [], 0, not where
    while not done:
        m = _PRED_RE.match(where, pos)
        if not m:
            return [], True
        if m["op"]:
            op, val = "!=" if m["op"] == "<>" else m["op"], _value(m["lit"])
        elif m["vals"]:
            lits = _LIT_RE.findall(m["vals"])
            if len(lits) > _MAX_IN:
                return [], True
            # 先后和重复不影响结果,统一后同一条件只占一个 id
            op, val = "not_in" if m["not_in"] else "in", [_value(x) for x in sorted(set(lits))]
        else:
            op, val = "not_null" if m["not_null"] else "is_null", None
        out.append({"col": m["col"], "op": op, "value": val})
        pos, done = m.end(), m["end"] is not None
    return out, False


def _in_brackets(before):
    """这段 SQL 结束时是否还有未闭合的括号;引号里的括号不算。"""
    words = [t.group() for t in _TOKEN_RE.finditer(before)]
    return words.count("(") > words.count(")")


def _where_text(rest):
    """WHERE 之后的条件原文,到本层查询的 GROUP / ORDER / HAVING / LIMIT 为止。

    引号和括号里的同名词不算结束,例如 ``IN ('order placed')``。"""
    depth = end = 0
    for t in _TOKEN_RE.finditer(rest):
        word = t.group().upper()
        if depth == 0 and word in ("GROUP", "ORDER", "HAVING", "LIMIT", ")"):
            break
        depth += (word == "(") - (word == ")")
        end = t.end()
    return rest[:end]


def _select_items(st):
    """SELECT 列表里每一列的起止位置。语句含子查询、CTE 或 UNION,或者有 ``*`` 列时,位置对不上结果列,返回空。"""
    words = [(t.group().upper(), t.start(), t.end()) for t in _TOKEN_RE.finditer(st)]
    at = [i for i, w in enumerate(words) if w[0] == "SELECT"]
    if len(at) != 1:
        return []
    items, depth, start, before = [], 0, words[at[0]][2], ","
    for word, begin, end in words[at[0] + 1:]:
        if depth == 0 and word in (",", "FROM"):
            items.append((start, begin))
            if word == "FROM":
                return items
            start = end
        elif depth == 0 and word == "*" and before in (",", "."):
            return []
        depth += (word == "(") - (word == ")")
        before = word
    return []


def _own_columns(st, items, own):
    """第 ``own`` 列的聚合要与来源结果的哪几列比较:各分组列,加上它自己那一列(DR-248)。

    一条语句算出多项指标时,每项只与自己的那一列比较。只有一项时不需要,返回空。"""
    measures = [i for i, (a, b) in enumerate(items) if _MEASURE_RE.search(st, a, b)]
    if own is None or len(measures) < 2:
        return []
    return [i for i in range(len(items)) if i not in measures] + [own]


def _combined(text, table):
    """由多个聚合算出的列 → 组合指标的公式和输入(DR-251);读不懂时返回空。

    只读聚合、数字、四则运算和括号,外加三种不改变含义的写法:最外层的 ROUND、除数上的 NULLIF(…, 0)
    (组合指标的除数为零时本来就为空)、把聚合转成小数的 CAST。"""
    named = _ALIAS_RE.search(text)
    body = text[:named.start()] if named else text
    rounded = _ROUND_RE.match(body)
    if rounded:
        body = rounded[1]
    parts: dict = {}

    def part(m):
        fn, distinct, col = m[1].lower(), bool(m[2]), "" if m[3] == "*" else _strip(m[3])
        name = f"{col}_{fn}{'_distinct' if distinct else ''}" if col else f"{table}_rows"
        if not (fn == "count" or not distinct and col):
            return '"'                                # 读不懂的聚合留下引号,公式解析时会拒绝
        parts[name] = {"col": col, "agg": "count_distinct" if distinct else fn}
        return name

    body = _DIVISOR_RE.sub(r"/ (\1)", _AGG_RE.sub(part, _CAST_RE.sub(r"\1", body)))
    try:
        MC.formula_sql(body, lambda name: str(parts[name]["agg"]))
    except (ValueError, KeyError):
        return None
    formula = " ".join(token for _kind, token in MC._formula_tokens(body))
    return {"name": _strip(named[1]) if named else formula, "formula": formula,
            "measure": {"col": "", "agg": "formula", "parts": parts},
            **({"decimals": int(rounded[2])} if rounded else {})}


def _where_key(where):
    """条件的比较形式:忽略空白和引号外的大小写,引号内的取值原样保留。"""
    return " ".join(t if t[0] in "'\"`" else t.lower() for t in _TOKEN_RE.findall(where or ""))


def parse_sql(text, source, tab_cols=None):
    """一段 SQL 文本 → 指标候选列表 + 跳过项。``tab_cols`` 给出时只保留表存在的候选。"""
    cands, skipped = [], []
    known = {t.lower(): t for t in (tab_cols or {})}
    for idx, st in enumerate(_statements(text)):
        stmt_src = f"{source}#{idx + 1}"
        if _JOIN_RE.search(st):
            skipped.append({"source": stmt_src, "reason": "含 JOIN,契约 v1 只覆盖单实体指标,留待人工拆解"})
            continue
        fm = _FROM_RE.search(st)
        if not fm:
            continue
        table = _strip(fm.group(1))
        if known and table.lower() not in known:
            skipped.append({"source": stmt_src, "reason": f"表 {table} 不在当前数据源中"})
            continue
        if known:
            table = known[table.lower()]
        aggs = list(_AGG_RE.finditer(st))
        items = _select_items(st)
        # 用到几个聚合的列,含读不懂的聚合,如 SUM(CASE WHEN … END) / SUM(a)
        mixed = {i for i, (a, b) in enumerate(items) if len(_CALL_RE.findall(st, a, b)) > 1}
        if not aggs and not mixed:
            continue
        gm = _GROUP_RE.search(st)
        dims, grain, tcol = [], None, ""
        if gm:
            group = gm.group(1)
            # 先提取时间分桶，避免把 substr 的实参当成分组列。
            # 按序号分组时，分桶表达式可能只出现在 SELECT 列表中。
            tb = _TIME_BUCKET_RE.search(group) or _TIME_BUCKET_RE.search(st[:gm.start()])
            if tb:
                tcol, grain = tb.group(1), {"4": "year", "7": "month", "10": "day"}[tb.group(2)]
            for part in _TIME_BUCKET_RE.sub("", group).split(","):
                g = part.strip()
                if re.fullmatch(r'[`"]?[A-Za-z_][A-Za-z0-9_]*[`"]?', g):
                    dims.append(_strip(g))
        wm = _WHERE_RE.search(st)
        rest = st[wm.end():] if wm else ""
        where = _where_text(rest)
        filters, unparsed = _filters(where)
        if wm and _in_brackets(st[:wm.start()]):      # 条件写在子查询里,外层还有别的计算,不猜
            filters, unparsed = [], True
        unread = where if unparsed else ""
        owner = {am: next((i for i, (a, b) in enumerate(items) if a <= am.start() < b), None) for am in aggs}
        found: list[tuple] = []                       # (名称, 计算规则, id 片段, 结果中的列)
        for i in sorted(mixed):
            text = st[slice(*items[i])].strip()
            made = _combined(text, table)
            if made:
                found.append((made.pop("name"), {"layer": "composite", **made}, "formula." + _short(made["formula"]), i))
            else:
                skipped.append({"source": stmt_src, "reason": "由多个聚合算出的列,尚不能自动登记为指标,留待人工登记:" + text[:120]})
        for am in aggs:
            own = owner[am]
            if own in mixed:                          # 比率等的一部分,不单独成为指标,也不占用这一列的名称
                continue
            fn, distinct, col = am.group(1).lower(), bool(am.group(2)), _strip(am.group(3))
            alias = am.group(4) if _BARE_RE.search(st[:am.start()]) else None
            if distinct and (fn != "count" or col == "*"):
                skipped.append({"source": stmt_src, "reason": "仅支持对指定列执行 COUNT(DISTINCT ...)"})
                continue
            agg = "count_distinct" if distinct else fn
            if col == "*":
                if fn != "count":
                    continue
                col = ""
            name = _strip(alias) if alias else (f"{col}_{agg}" if col else f"{table}_count")
            if name.lower() in _SQL_KW:
                name = f"{col}_{agg}"
            found.append((name, {"layer": "atomic", "measure": {"col": col, "agg": agg}}, f"{col or 'rows'}.{agg}", own))
        for name, rule, key, own in found:
            if not tcol:
                tcol = _guess_time_col(table, tab_cols)
            cand = {
                "id": f"mine.{table}.{key}" + _filter_suffix(filters, unread),
                "name": name, "table": table, **rule,
                "filters": filters, "dimensions": dims,
                "time": {"col": tcol, "grain": [grain] if grain else (["month"] if tcol else [])},
                "status": "candidate",
                "provenance": [{"kind": "sql", "source": stmt_src, "snippet": st[:300]}],
                "references": [{"kind": "sql", "sql": st, "source": stmt_src,
                                "dimensions": dims, "grain": grain}],
            }
            if columns := _own_columns(st, items, own):
                cand["references"][0]["columns"] = columns
            if unparsed:
                cand["provenance"][0]["note"] = "WHERE 含无法确定性解析的条件,未作为过滤写入契约"
                cand["references"] = []           # 过滤条件不完整时,原 SQL 不能作为该契约的参照
                cand["unread_where"] = unread     # DR-233 人工确认前不参与问数,见 metric_contract.unread_filter
            cands.append(cand)
    return cands, skipped


def _short(text):
    import hashlib
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def _filter_suffix(filters, unread=""):
    """过滤条件进入指标 id(DR-099)。此前 id 只含表、列、聚合:同一列上「已支付金额」与「已作废金额」
    共用一个 id,写入指标层时后一个覆盖前一个。无过滤条件时 id 不变。
    未能读入的条件按原文进入 id(DR-233),否则会与没有条件的合计共用一个 id。"""
    import hashlib
    import json
    if unread:
        return ".w" + hashlib.sha1(_where_key(unread).encode("utf-8")).hexdigest()[:8]
    if not filters:
        return ""
    canon = json.dumps(sorted(filters, key=lambda f: json.dumps(f, sort_keys=True, ensure_ascii=False, default=str)),
                       sort_keys=True, ensure_ascii=False, default=str)
    return ".f" + hashlib.sha1(canon.encode("utf-8")).hexdigest()[:8]


def _guess_time_col(table, tab_cols):
    if not tab_cols:
        return ""
    cols = tab_cols.get(table) or []
    names = [c[0] if isinstance(c, (list, tuple)) else c for c in cols]
    types = {(c[0] if isinstance(c, (list, tuple)) else c): (c[1] if isinstance(c, (list, tuple)) and len(c) > 1 else "")
             for c in cols}
    for n in names:
        if "DATE" in str(types.get(n, "")).upper():
            return n
    for n in names:
        if _DATE_HINT.search(n or ""):
            return n
    return ""


def parse_glossary(rows, source="dashboard"):
    """看板 / 指标定义表反解出的行 → 未绑定的指标候选(名称 / 说明 / 计算逻辑 / 维度)。

    这类候选绑定不到表列时不可编译,保留为 candidate 供人工绑定;含运算符的计算逻辑
    记为派生指标并保留 formula 原文,不改写。
    """
    out = []
    for i, r in enumerate(rows or []):
        if not isinstance(r, dict):
            continue
        name = str(r.get("name") or r.get("指标名称") or "").strip()
        if not name or len(name) > 40:
            continue
        formula = str(r.get("formula") or r.get("计算逻辑") or "").strip()
        derived = bool(re.search(r"[+\-*/÷×%]", formula)) and len(formula) > 3
        out.append({
            "id": f"glossary.{i + 1}", "name": name,
            "layer": "derived" if derived else "atomic",
            "desc": str(r.get("desc") or r.get("指标说明") or "")[:300],
            "formula": formula[:300],
            "measure": {"col": "", "agg": ""},
            "dimensions": [], "status": "candidate",
            "provenance": [{"kind": "dashboard", "source": f"{source}#{i + 1}",
                            "dimension": str(r.get("dimension") or r.get("业务维度") or "")[:60],
                            "origin": str(r.get("source") or r.get("来源") or "")[:60]}],
            "references": [],
        })
    return out


def from_qa_skills(store, tab_cols=None):
    """已保存技能里的已验证 SQL → 候选(参照即该 SQL)。"""
    cands, skipped = [], []
    for sk in (store or []):
        if not isinstance(sk, dict):
            continue
        q = str(sk.get("question") or "")[:60]
        for i, a in enumerate(sk.get("analyses") or []):
            sql = (a or {}).get("sql") if isinstance(a, dict) else None
            if not sql:
                continue
            c, s = parse_sql(sql, f"qa_skill:{q}[{i + 1}]", tab_cols)
            cands += c
            skipped += s
    return cands, skipped


def from_gold_set(items, tab_cols=None):
    """参考基准的 gold_sql → 候选(带 gold 数值参照;它们是经人工校准的计算规则)。"""
    cands, skipped = [], []
    for it in (items or []):
        if not isinstance(it, dict) or not it.get("gold_sql"):
            continue
        c, s = parse_sql(it["gold_sql"], f"gold:{it.get('id', '?')}", tab_cols)
        for x in c:
            if it.get("gold") is not None and not x.get("dimensions") and not x.get("unread_where"):
                x["references"].append({"kind": "value", "value": it["gold"], "tol": float(it.get("tol") or 0.01) or 0.01,
                                        "source": f"gold:{it.get('id', '?')}"})
        cands += c
        skipped += s
    return cands, skipped


def _key(c):
    m = c.get("measure") or {}
    return (str(c.get("table") or "").lower(), str(m.get("col") or "").lower(), m.get("agg") or "", c.get("formula") or "",
            tuple(sorted((f["col"], f["op"], str(f["value"])) for f in (c.get("filters") or []))),
            _where_key(c.get("unread_where")))


def collect(tab_cols=None, sql_texts=None, glossary_rows=None, qa_skills=None, gold_items=None):
    """汇总三个入口,按(表,列,聚合,过滤)去重;计算规则相同的参照合并到同一候选。

    返回 {"candidates": [契约...], "skipped": [...], "sources": 计数}。
    """
    cands, skipped, sources = [], [], {"sql": 0, "dashboard": 0, "qa_skill": 0, "gold": 0}
    for name, text in (sql_texts or {}).items():
        c, s = parse_sql(text, f"file:{name}", tab_cols)
        sources["sql"] += len(c); cands += c; skipped += s
    g = parse_glossary(glossary_rows)
    sources["dashboard"] += len(g); cands += g
    c, s = from_qa_skills(qa_skills, tab_cols)
    sources["qa_skill"] += len(c); cands += c; skipped += s
    c, s = from_gold_set(gold_items, tab_cols)
    sources["gold"] += len(c); cands += c; skipped += s
    merged: list = []
    index: dict = {}
    for c in cands:
        if not (c.get("measure") or {}).get("agg"):
            merged.append(c)
            continue
        k = _key(c)
        if k in index:
            tgt = merged[index[k]]
            tgt["provenance"] = MC._merge_prov(tgt.get("provenance"), c.get("provenance"))
            for r in c.get("references") or []:
                if r not in tgt["references"]:
                    tgt["references"].append(r)
            if not tgt.get("dimensions") and c.get("dimensions"):
                tgt["dimensions"] = c["dimensions"]
            continue
        index[k] = len(merged)
        merged.append(c)
    return {"candidates": merged, "skipped": skipped, "sources": sources}
