#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""核对问题提到的业务对象与查询实际引用的表（DR-026、DR-073）。

按对象名和别名识别问题范围，排除用于筛选的文本值。再从查询结构中提取数据表，
对照本体中的表绑定。比对结果只反映对象覆盖情况，维度和指标口径另行核对。
"""
import re

from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, build_scope

import query_evidence
from governance_model import GovernanceInputError
from ir_shape import obj_names as _obj_names


# DR-156 / IR-028 T06: SQLite quotes must not turn a correct count into a mismatch.
_PART = r'(?:[A-Za-z_][A-Za-z0-9_]*|"[^"]+"|`[^`]+`|\[[^\]]+\])'
_IDENT = _PART + r'(?:\s*\.\s*' + _PART + r')?'


def declared_intent(question, ir):
    """通道 A:只看问句。确定性锚定本体对象 + 抽取指标词。"""
    q = (question or "").lower()
    objs, seen = [], set()
    for o in ir.get("objects", []):
        key = o.get("id") or o.get("name")
        if not key or key in seen:
            continue
        for nm in _obj_names(o):
            n = nm.lower()
            # 与 CQ 锚定同一从严策略:中文≥2字、英文≥3字符,完整出现才算命中
            if (len(n) >= 2 if re.search(r"[一-鿿]", n) else len(n) >= 3) and n in q:
                objs.append({"key": key, "matched": nm,
                             "cn": o.get("cn") or o.get("name") or key,
                             "table": (o.get("table") or "").lower()})
                seen.add(key)
                break
    metrics = []
    for o in ir.get("objects", []):
        for m in (o.get("supported_metrics") or []):
            if m and len(m) >= 2 and m.lower() in q and m not in metrics:
                metrics.append(m)
    return {"objects": objs, "metrics": metrics}


def _query_references(sql):
    """从最终查询回溯实际使用的数据源，排除未引用的公共表表达式。"""
    tables, literals = set(), set()
    try:
        root = build_scope(query_evidence.parse(sql))
        pending = [root] if root else []
        seen = set()
        while pending:
            scope = pending.pop()
            if scope in seen:
                continue
            seen.add(scope)
            pending.extend(scope.union_scopes)
            pending.extend(scope.subquery_scopes)
            for _, source in scope.selected_sources.values():
                if isinstance(source, Scope):
                    pending.append(source)
                elif isinstance(source, exp.Table) and source.name:
                    tables.add(source.name.lower())
            for predicate in scope.find_all(exp.EQ, exp.NEQ, exp.Like, exp.In):
                clause = predicate.find_ancestor(exp.Where, exp.Having, exp.Select)
                if not isinstance(clause, (exp.Where, exp.Having)):
                    continue
                if isinstance(predicate.this, exp.Column):
                    values = predicate.expressions if isinstance(predicate, exp.In) else [predicate.expression]
                elif isinstance(predicate.expression, exp.Column) and isinstance(predicate, (exp.EQ, exp.NEQ)):
                    values = [predicate.this]
                else:
                    continue
                for value in values:
                    if isinstance(value, exp.Literal) and value.is_string and 2 <= len(value.this) <= 40:
                        literals.add(value.this)
    except (GovernanceInputError, SqlglotError, RecursionError, ValueError):
        return set(), set()
    return tables, literals


def actual_intent(sql, ir):
    """按查询块区分物理表、子查询别名和公共表表达式。"""
    tables, _ = _query_references(sql)
    return _intent_from_tables(tables, ir)


def _intent_from_tables(tabs, ir):
    hit, seen = [], set()
    for o in ir.get("objects", []):
        t = (o.get("table") or "").lower()
        key = o.get("id") or o.get("name")
        if t and t in tabs and key not in seen:
            hit.append({"key": key, "cn": o.get("cn") or o.get("name") or key, "table": t})
            seen.add(key)
    return {"tables": sorted(tabs), "objects": hit,
            "unmapped": sorted(t for t in tabs
                               if t not in {o["table"] for o in hit})}


def _mask_filter_values(question, literals):
    """仅屏蔽与筛选条件相同的文本。投影列、标题和注释不能改变所问对象。"""
    q = question or ""
    for lit in sorted(literals, key=lambda x: (-len(x), x)):
        q = q.replace(lit, " ")
    return q


def _linked(ka, kb, ir):
    """问句对象与 SQL 所用对象之间是否有已验证(或人工确认)的直接关系。"""
    rels = list(ir.get("relations") or []) + list(ir.get("links") or [])
    for r in rels:
        if r.get("status") not in ("verified", "asserted"):
            continue
        s_, t_ = r.get("source_concept") or r.get("source"), r.get("target_concept") or r.get("target")
        # 只认「SQL 所用的表持有指向问句对象的外键」这一方向:考勤表 → 活动。
        # 反方向(问句问器具、SQL 只查了器具的上级企业)仍是答非所问
        if s_ in kb and t_ in ka:
            return True
    return False


def cross_check(question, sql, ir):
    """比较问题提及的对象与查询引用的对象。"""
    tables, literals = _query_references(sql)
    a = declared_intent(_mask_filter_values(question, literals), ir)
    b = _intent_from_tables(tables, ir)
    ka = {o["key"] for o in a["objects"]}
    kb = {o["key"] for o in b["objects"]}

    if not ka:
        return {"verdict": "unknown", "declared": a, "actual": b,
                "reason": "未识别出问题所指的本体对象，无法比对。",
                "advice": ""}
    inter = ka & kb
    missed = [o for o in a["objects"] if o["key"] not in kb]
    if not inter and _linked(ka, kb, ir):
        # SQL 用的表经已验证关系直接指向问句对象(考勤表的活动外键之于「活动」):通过外键列回答,不算答非所问(DR-080)
        return {"verdict": "partial", "declared": a, "actual": b, "overlap": 0.0, "missed": missed,
                "reason": "以下对象仅通过已核实的关联关系与查询表相连，SQL 未直接查询它们："
                          + "、".join(o["cn"] for o in missed),
                "advice": "请核对外键能否反映所问对象的实际范围。"}
    if not inter:
        return {"verdict": "mismatch", "declared": a, "actual": b,
                "overlap": 0.0, "missed": missed,
                "reason": "SQL 未引用问题所指对象对应的表。",
                "advice": "请先澄清要统计的业务对象，再核对数据表。"}
    cov = round(len(inter) * 100.0 / len(ka), 1)
    if missed:
        return {"verdict": "partial", "declared": a, "actual": b,
                "overlap": cov, "missed": missed,
                "reason": "SQL 未查询以下对象："
                          + "、".join(o["cn"] for o in missed),
                "advice": "请核对查询所含维度和统计范围。"}
    # 仅说明已识别的业务对象，不推断其他维度或指标是否符合要求。
    return {"verdict": "aligned", "declared": a, "actual": b,
            "overlap": cov, "missed": [],
            "reason": "SQL 覆盖了从问题中识别的 %d 个业务对象（%s）"
                      % (len(ka), "、".join(o["cn"] for o in a["objects"][:4])
                         + ("…" if len(a["objects"]) > 4 else "")),
            "advice": ""}


def step_of(res):
    """转成问数执行记录里的一个步骤条目(与既有 steps 结构一致)。"""
    ok = res["verdict"] in ("aligned", "unknown")
    label = {"aligned": "意图一致", "partial": "意图部分一致",
             "mismatch": "意图不一致(疑似答非所问)", "unknown": "意图无法比对"}[res["verdict"]]
    info = label + " · " + res["reason"]
    if res.get("advice"):
        info += " · " + res["advice"]
    return {"step": "intent_crosscheck", "ok": ok, "info": info[:300]}


_SQL_WORDS = {"on", "where", "join", "left", "right", "inner", "outer", "full", "cross", "group", "order",
              "limit", "union", "having", "as", "using", "natural"}


def dimension_check(question, sql, ir):
    """维度词核对(DR-069):问句里的维度词(「线别」)在 SQL 中取自哪一列,该列在本体中有没有这层含义。

    依据只认本体:列所在对象的中文名、列的中文名(库表注释或代码中的字段说明)。都对不上时,
    这一列是模型自己挑的——实测把轨道列(track)当成了线别,答案完全错误却没有任何提示。
    只提示、不阻断:提示写进执行记录与报告,由使用者核对。
    """
    q, s = question or "", sql or ""
    alias, tables = {}, []
    for m in re.finditer(r"\b(?:from|join)\s+(%s)(?:\s+(?:as\s+)?([A-Za-z_]\w*))?" % _IDENT, s, re.I):
        t = m.group(1).strip('"`[]').lower()
        t = t.split(".")[-1] if t.startswith("up.") else t
        tables.append(t)
        al = (m.group(2) or "").lower()
        alias[t] = t
        if al and al not in _SQL_WORDS:
            alias[al] = t
    by_table = {(o.get("table") or "").lower(): o for o in ir.get("objects", []) if o.get("table")}
    warns, seen = [], set()
    for m in re.finditer(r"(?:\b([A-Za-z_]\w*)\.)?\b([A-Za-z_]\w*)\s+as\s+[\"'`]?([一-鿿]{2,})", s, re.I):
        qual, col, term = (m.group(1) or "").lower(), m.group(2), m.group(3)
        if term not in q or term in seen or col.lower() in _SQL_WORDS:
            continue
        table = alias.get(qual) if qual else (tables[0] if len(set(tables)) == 1 else None)
        obj = by_table.get(table or "")
        if not obj:
            continue
        labels = [obj.get("cn") or ""] + [str(x) for x in obj.get("aliases") or []] + \
                 [str(a.get("cn") or "") for a in obj.get("attrs") or []
                                          if str(a.get("col") or "").lower() == col.lower()]
        if any(len(lb) >= 2 and (term in lb or lb in term) for lb in labels):
            continue
        seen.add(term)
        warns.append({"term": term, "column": col, "table": table,
                      "reason": f"问句中的「{term}」在本体中没有对应:取自 {table}.{col},该列没有这层含义的说明,"
                                "是模型自行选用的,结果可能不是所问的维度,请核对"})
    return warns
