#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""核对问题提到的业务对象与查询实际引用的表（DR-026、DR-073）。

按对象名和别名识别问题范围，排除用于筛选的文本值。再从查询结构中提取数据表，
对照本体中的表绑定。比对结果只反映对象覆盖情况，维度和指标口径另行核对。
"""
import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, build_scope

from cq_check import anchor_objects, object_key, relation_is_strong
import query_evidence
import qa_measure
from governance_model import GovernanceInputError
from ir_shape import bound_relations, table_bindings


# DR-156 / IR-028 T06: SQLite quotes must not turn a correct count into a mismatch.
_PART = r'(?:[A-Za-z_][A-Za-z0-9_]*|"[^"]+"|`[^`]+`|\[[^\]]+\])'
_IDENT = _PART + r'(?:\s*\.\s*' + _PART + r')?'


def declared_intent(question, ir):
    """采用验收问题的名称匹配规则识别业务对象，并提取问题中的指标名称。"""
    q = (question or "").lower()
    tables = {object_key(o, i): (o.get("table") or "").lower()
              for i, o in enumerate(ir.get("objects", []))}
    objs = [dict(hit, table=tables[hit["key"]]) for hit in anchor_objects(q, ir)
            if str(hit.get("matched") or "").lower() not in _SQL_WORDS]
    # 指标登记了来源表时,同一个词(「产量」)若又是别的对象(如日汇总表)的别名,以指标登记的来源表为准;
    # 问题直接点名的对象(「和月销售汇总对比」)保留。不按表名前缀猜哪张是汇总表。
    measures = qa_measure.sources(q, ir)
    words = [w.lower() for src in measures for w in src.words]
    # 问题用对象自己的名称、表名或别名点到了它,且这个词不是登记指标名的一部分(「生产日报」「月销售汇总」):
    # 视为点名,保留;只靠指标名(「产量」)碰上的别名不算
    named = set()
    for i, o in enumerate(ir.get("objects", [])):
        names = [o.get("cn"), o.get("name"), o.get("table"), *(o.get("aliases") or [])]
        if any(len(str(n)) >= 2 and str(n).lower() in q and not any(str(n).lower() in w for w in words)
               for n in names if n):
            named.add(object_key(o, i))
    homes = {src.table for src in measures}
    if measures:
        objs = [o for o in objs if o["key"] in named or o["table"] in homes
                or not any(str(o.get("matched") or "").lower() in w for w in words)]
        several = len(homes) > 1
        for src in measures:
            hit = next((o for o in objs if o["table"] == src.table), None)
            if hit is None:
                key = next((k for k, t in tables.items() if t == src.table), None)
                if key is not None:
                    hit = {"key": key, "cn": src.label, "table": src.table, "matched": src.label}
                    objs.append(hit)
            if hit is not None and several:
                hit["measure"] = True      # 多指标问题里的一项指标:各条查询分别负责其中一项
    metrics = []
    seen = {o["key"] for o in objs}
    for i, o in enumerate(ir.get("objects", [])):
        for m in (o.get("supported_metrics") or []):
            if m and len(m) >= 2 and m.lower() in q:
                if m not in metrics:
                    metrics.append(m)
                # 问题点名了对象登记的指标(如「销售额」),该对象就是所问对象之一,不必另登同义词
                key, table = object_key(o, i), (o.get("table") or "").lower()
                if measures and key not in named and table not in homes and any(m.lower() in w for w in words):
                    continue               # 这个指标名已登记在别的来源表上,以登记为准
                if key not in seen:
                    seen.add(key)
                    objs.append({"key": key, "cn": o.get("cn") or o.get("name") or key, "table": table, "matched": m})
    return {"objects": objs, "metrics": metrics}


def _query_references(sql):
    """从最终查询回溯实际使用的数据源，排除未引用的公用表表达式。"""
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
                    prefix = "up." if source.db.lower() == "up" else ""
                    tables.add(prefix + source.name.lower())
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
    """按查询块区分物理表、子查询别名和公用表表达式。"""
    tables, _ = _query_references(sql)
    return _intent_from_tables(tables, ir)


def _intent_from_tables(tabs, ir):
    hit, seen, mapped = [], set(), set()
    for i, o in enumerate(ir.get("objects", [])):
        key = object_key(o, i)
        for name in table_bindings(o):
            t = name.lower()
            if t not in tabs:
                continue
            mapped.add(t)
            if key not in seen:
                hit.append({"key": key, "cn": o.get("cn") or o.get("name") or key, "table": t})
                seen.add(key)
    return {"tables": sorted(tabs), "objects": hit, "unmapped": sorted(tabs - mapped)}


def _mask_filter_values(question, literals):
    """仅屏蔽与筛选条件相同的文本。投影列、标题和注释不能改变所问对象。"""
    q = question or ""
    for lit in sorted(literals, key=lambda x: (-len(x), x)):
        q = q.replace(lit, " ")
    return q


def _linked(ka, kb, ir):
    """问句对象与 SQL 所用对象之间是否有已验证(或人工确认)的直接关系。"""
    # 仅当查询对象通过可用的业务关系指向问题所述对象时，才接受间接匹配。
    for r in bound_relations(ir):
        if r["source"] in kb and r["target"] in ka and relation_is_strong(r):
            return True
    return False


def _declared_link(r):
    """库表结构里声明的外键(DR-217):查询表按这个键引用问句对象,查询结果就落在该对象的数据上。
    模型的语义评审存疑不推翻声明外键;人工否决、交叉核验驳斥和非业务关系(血缘等)仍不算。"""
    ev = r.get("evidence") or {}
    if r.get("relation_kind", "business") not in ("business", "业务逻辑") or r.get("human_review") == "rejected":
        return False
    if (ev.get("cross_check") or {}).get("verdict") == "refuted":
        return False
    return bool(ev.get("declared")) and (r.get("status") or r.get("evidence_status")) in ("verified", "asserted")


def _keyed_by_schema(ka, kb, ir):
    return any(r["source"] in kb and r["target"] in ka and _declared_link(r) for r in bound_relations(ir))


# 英文问句里与 SQL 保留字同形的词(「descending order」「group of」)不是在点名同名的表(DR-217)
_SQL_WORDS = {str(k).lower() for k in sqlglot.tokens.Tokenizer.KEYWORDS if str(k).isalpha()}


def _sql_columns(sql):
    try:
        return {c.name.lower() for root in sqlglot.parse(sql, read="sqlite") if root is not None
                for c in root.find_all(exp.Column) if c.name}
    except (SqlglotError, RecursionError, ValueError):
        return set()


def _keyed_objects(missed, kb, sql, ir):
    """未直接查询、但经已核实关系的外键列被 SQL 显式引用的问句对象 → [(对象, 外键列)]。"""
    if not missed:
        return []
    cols, out = _sql_columns(sql), []
    for o in missed:
        for r in bound_relations(ir):
            child = str((r.get("evidence") or {}).get("child_key") or "").lower()
            if r["target"] == o["key"] and r["source"] in kb and relation_is_strong(r) and child and child in cols:
                out.append((o, child))
                break
    return out


# 英文虚词和问句常用词:跟在对象名后面时,对象名是中心词而不是修饰语
FUNCTION_WORDS = frozenset("""a an the and or nor but of in on at to for from by with without within into onto over under between among
    during before after since until than as per via about against is are was were be been being am do does did done has have had having
    can could may might must shall should will would not no that which who whom whose what when where why how there here this these those
    it its they them their he she his her we our you your i my if then also only each every all any some more most less least""".split())


def name_words(name):
    """标识符或名称 → 小写英文词(拆下划线和驼峰,去掉复数 s)。"""
    parts: list[str] = []
    for upper, lower in re.findall(r"([A-Z]*)([a-z]*)", str(name or "")):
        # 连续大写后面跟小写时,最后一个大写字母属于后一个词:HTTPServer → HTTP、Server
        parts += [upper[:-1], upper[-1:] + lower] if lower else [upper]
    parts = [part for part in parts if part]
    return {w[:-3] + "y" if len(w) > 4 and w.endswith("ies") else
            w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in map(str.lower, parts)}


def _named_by_words(question, keys, ir):
    """SQL 所用的对象名由两个以上的词组成,且全部出现在问题里(breeding code → Breeding_Codes):
    问题说的就是它,较短的同词对象(Code)只是碰巧匹配(DR-219)。"""
    said = name_words((question or "").lower())
    for i, o in enumerate(ir.get("objects", [])):
        if object_key(o, i) in keys and any(len(w) >= 2 and w <= said for w in map(name_words, (o.get("name"), o.get("table")))):
            return True
    return False


def _modifies_next_word(question, name):
    """英文单词名在问题里每次出现都紧跟另一个实词(crash avoidance equipment):它是修饰语,不能据此断定所问对象(DR-219)。"""
    if not re.fullmatch(r"[A-Za-z]+", str(name or "")):
        return False
    after = re.findall(r"(?<![a-z0-9_])%s(?![a-z0-9_])(?:\s+([a-z]+))?" % re.escape(name.lower()), (question or "").lower())
    return bool(after) and all(w and w not in FUNCTION_WORDS for w in after)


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
    if not inter and (_linked(ka, kb, ir) or _keyed_by_schema(ka, kb, ir)):
        # SQL 用的表经已验证关系直接指向问句对象(考勤表的活动外键之于「活动」):通过外键列回答,不算答非所问(DR-080)
        return {"verdict": "partial", "declared": a, "actual": b, "overlap": 0.0, "missed": missed,
                "reason": "以下对象仅通过已核实的关联关系与查询表相连，SQL 未直接查询它们："
                          + "、".join(o["cn"] for o in missed),
                "advice": "请核对外键能否反映所问对象的实际范围。"}
    if not inter and (_named_by_words(question, kb, ir) or all(_modifies_next_word(question, o["matched"]) for o in a["objects"])):
        return {"verdict": "partial", "declared": a, "actual": b, "overlap": 0.0, "missed": missed,
                "reason": "问题里的「%s」可能只是另一个名称的一部分，SQL 未查询对应的表。" % "、".join(str(o["matched"]) for o in missed),
                "advice": "请核对查询的表是否为所问对象。"}
    if not inter:
        return {"verdict": "mismatch", "declared": a, "actual": b,
                "overlap": 0.0, "missed": missed,
                "reason": "SQL 未引用问题所指对象对应的表。",
                "advice": "请先澄清要统计的业务对象，再核对数据表。"}
    cov = round(len(inter) * 100.0 / len(ka), 1)
    measures = {o["key"] for o in a["objects"] if o.get("measure")}
    if missed and inter & measures and all(o["key"] in measures for o in missed):
        # 「总产量和销售额分别是多少」:每条查询只算其中一项指标,没查另一项的明细表不算遗漏
        covered = [o["cn"] for o in a["objects"] if o["key"] in inter]
        return {"verdict": "aligned", "declared": a, "actual": b, "overlap": cov, "missed": [],
                "reason": "问题同时问了多项指标，此查询负责其中的「%s」" % "、".join(covered)}
    keyed = _keyed_objects(missed, kb, sql, ir)
    if missed and len(keyed) == len(missed):
        # 「销售额最高客户的月度销售额」:只读订单表,按已核实关系的外键列(cust_id)锁定客户,客户已被限定
        return {"verdict": "aligned", "declared": a, "actual": b, "overlap": cov, "missed": [],
                "reason": "SQL 直接查询了「%s」,并经已核实关系的外键列限定了%s"
                          % ("、".join(o["cn"] for o in a["objects"] if o["key"] in inter),
                             "、".join(f"「{o['cn']}」({col})" for o, col in keyed)),
                "advice": ""}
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
              "limit", "union", "having", "as", "using", "natural", "end", "null"}   # END 结束 CASE,不是列名


def dimension_check(question, sql, ir):
    """对照本体中的对象名称、别名和列名，提示需要复核的分组维度。"""
    q, s = question or "", sql or ""
    alias, tables = {}, []
    for m in re.finditer(r"\b(?:from|join)\s+(%s)(?:\s+(?:as\s+)?([A-Za-z_]\w*))?" % _IDENT, s, re.I):
        parts = [v.strip('"`[]').lower() for v in re.findall(_PART, m.group(1))]
        t = ".".join(parts) if parts[0] == "up" else parts[-1]
        tables.append(t)
        al = (m.group(2) or "").lower()
        alias[parts[-1]] = t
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
