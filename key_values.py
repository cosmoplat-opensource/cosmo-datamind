#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""关系裁决用到的取值比对与库表注释(DR-260):去重取值、业务编码形态、多态引用、类别作用域编码。"""
import re
import sqlite3

import dao_core
import key_links
import ontology_domain
from srv_context import ro_connect
from srv_state import _safe_ident

_CODE_VALUE = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9_\-]{5,40}$")


def _distinct_values(con, cache, table, col, where="", args=()):
    """某列的去重非空取值(转成字符串比较,与 dao_core.clean 的比较方式相同),按 (表, 列, 条件) 缓存。"""
    key = (table, col, where, args)
    if key not in cache:
        t, c = _safe_ident(table), _safe_ident(col)
        if not (t and c):
            cache[key] = set()
        else:
            try:
                cache[key] = {str(r[0]).strip() for r in con.execute(
                    f'SELECT DISTINCT src."{c}" FROM "{t}" AS src WHERE src."{c}" IS NOT NULL{where}', args) if str(r[0]).strip()}
            except sqlite3.Error:
                cache[key] = set()
    return cache[key]


def _comment_core(text):
    """库表注释取第一句、去掉「xx表」「-」前缀等装饰:「仪表台账-仪表类型表」→「仪表类型」。"""
    t = re.split(r"[;;。,,\n(()\s]", str(text or "").strip())[0].strip()
    t = t.split("-")[-1].strip() if "-" in t else t
    t = re.sub(r"(表|信息表|数据表)$", "", t)
    return t[:20] if re.search(r"[一-鿿]", t) else ""


def _column_comments(db, cap=40):
    """只读抽样留下的字段注释 {(表, 列): 注释};注释取第一句并截断,没有则空字典。"""
    try:
        con = ro_connect(db)
        try:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='_dm_columns'").fetchone():
                return {}
            out = {}
            for t, c, cm in con.execute("SELECT table_name, column_name, comment FROM _dm_columns"):
                cm = re.split(r"[;;。\n]", str(cm or "").strip())[0].strip()
                if cm:
                    out[(t, c)] = cm[:cap]
            return out
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        return {}


def _table_comments(db):
    """只读抽样留下的库表注释(_dm_tables);没有则返回空字典。"""
    try:
        con = ro_connect(db)
        try:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='_dm_tables'").fetchone():
                return {}
            return {t: cm for t, cm in con.execute("SELECT table_name, comment FROM _dm_tables") if cm}
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        return {}


def _code_like(con, cache, table, col, min_distinct=10, overlap=None):
    """子列取值像业务编码:去重值不少于 10 个、八成以上含字母、平均长度不少于 4(DR-070)。"""
    vals = _distinct_values(con, cache, table, col)
    if len(vals) < (3 if overlap is not None and overlap >= 99.9 and
                    all(_CODE_VALUE.match(v) for v in vals) else min_distinct):
        return None
    alpha = sum(1 for v in vals if re.search(r"[A-Za-z]", v)) / len(vals)
    avg = sum(len(v) for v in vals) / len(vals)
    return {"distinct": len(vals), "alpha_share": round(alpha, 2)} if alpha >= 0.8 and avg >= 4 else None
_SCOPE_GENERIC = {"type", "code", "no", "id", "key", "meta", "inst", "is", "flag", "num", ""}
_SCOPE_SKIP = re.compile(r"(^id$|_id$|name$|_time$|_at$|_date$|^remark|desc|formula|^is_|_by$|create|update|sort|order_num|unit"
                         # 度量列(时长、数量、金额、比率)不是类别列,不能当作用域(DR-074:duration_minutes 曾被当成行号的作用域)
                         r"|minutes|hours|seconds|days|qty|quantity|amount|price|cost|rate|ratio|percent|score|weight|_kwh|_tons)", re.I)
_TENANT_COL = re.compile(r"(factory|tenant|tenement|ent_?no|ent_?id|enterprise|org_?(code|id|no)|company|data_source)", re.I)


def _scoped_key(con, cache, child_table, child_key, parent_table, parent_key, child_cols, parent_cols):
    """类别作用域编码(DR-070):父表编码按某个类别列分组才唯一;子表里取值落在该类别列值域的列就是对应的类别列。

    父表有逻辑删除列时只看未删除行;同一(类别, 编码)的重复行若名称一致(版本重复),按有效行规则认可。"""
    pt, pk = _safe_ident(parent_table), _safe_ident(parent_key)
    ct, ck = _safe_ident(child_table), _safe_ident(child_key)
    if not (pt and pk and ct and ck):
        return None
    # 编码须是父表自己的标识(指标编码之于指标定义);租户键(企业编号)指向任意带该列的表,不能据此建复合键
    if not (key_links._owner_key(key_links.table_core(parent_table), parent_key) or key_links._is_catalog(parent_table)):
        return None
    del_col = next((c for c in parent_cols if re.match(ontology_domain.SOFT_DELETE_COLUMN_PATTERN, c, re.I)), None)
    live = ""
    if del_col and _safe_ident(del_col):
        lits = ",".join(str(v) if isinstance(v, int) else "'" + str(v).replace("'", "''") + "'"
                        for v in ontology_domain.LIVE_MARKERS if v is not None)
        live = f' AND ("{del_col}" IS NULL OR "{del_col}" IN ({lits}))'
    name_col = next((c for c in parent_cols if re.search(r"name$", c, re.I)), None)
    best = None
    try:
        for p2 in parent_cols:
            if p2 in (parent_key, del_col) or _SCOPE_SKIP.search(p2) or not _safe_ident(p2):
                continue
            pvals = _distinct_values(con, cache, parent_table, p2, live)
            if not 2 <= len(pvals) <= 500:
                continue
            # 按原始列分组。编码本身可以包含任意分隔符。
            where = f'p."{pk}" IS NOT NULL AND p."{p2}" IS NOT NULL{live}'
            group = f'p."{p2}", p."{pk}"'
            n, d = con.execute(
                f'SELECT COALESCE(SUM(freq), 0), COUNT(*) FROM '
                f'(SELECT COUNT(*) AS freq FROM "{pt}" AS p WHERE {where} GROUP BY {group})'
            ).fetchone()
            if not n:
                continue
            versioned = False
            if d < n:
                if not name_col or not _safe_ident(name_col):
                    continue
                groups, same = con.execute(
                    f'SELECT COUNT(*), SUM(k = 1) FROM (SELECT COUNT(DISTINCT p."{name_col}") AS k '
                    f'FROM "{pt}" AS p WHERE {where} GROUP BY {group} HAVING COUNT(*) > 1)'
                ).fetchone()
                if not groups or (same or 0) / groups < 0.8:
                    continue
                # 同一指标在不同设备上各有一行时，设备编号可以区分实例。
                if any(re.search(r"_(no|id|code|sn)$", x, re.I) and x.lower() not in (pk.lower(), p2.lower(), "id")
                       and _safe_ident(x) and con.execute(
                           f'SELECT COUNT(*) >= 0.95 * SUM(freq) AND COUNT(DISTINCT identifier) >= 20 '
                           f'FROM (SELECT p."{x}" AS identifier, COUNT(*) AS freq FROM "{pt}" AS p '
                           f'WHERE {where} AND p."{x}" IS NOT NULL GROUP BY {group}, p."{x}")'
                       ).fetchone()[0] for x in parent_cols):
                    continue
                versioned = True
            for c2 in child_cols:
                if c2 == child_key or _SCOPE_SKIP.search(c2) or not _safe_ident(c2) or (
                        c2.lower() == p2.lower() and _TENANT_COL.search(c2)):
                    continue          # 同名的租户列(工厂、企业编号)交由交叉复核的租户作用域规则处理
                cvals = _distinct_values(con, cache, child_table, c2)
                if not cvals or len(cvals & pvals) / len(cvals) < 0.9:
                    continue
                # 类别列要有依据:两列名称有共同词(meta_obj_type ↔ obj_code),或取值是带字母的类别编码;
                # 0/1 这类小整数取值任何两列都对得上,不能据此认定(实测 required ↔ obj_type 误配)
                shared = (set(dao_core._snake(c2).split("_")) & set(dao_core._snake(p2).split("_"))) - _SCOPE_GENERIC
                coded = len(cvals) >= 3 and all(re.search(r"[A-Za-z]", v) for v in cvals)
                if not (shared or coded):
                    continue
                pair_key = ("pairs", parent_table, p2, parent_key, live)
                if pair_key not in cache:
                    cache[pair_key] = {
                        (str(a).strip(), str(b).strip()) for a, b in con.execute(
                            f'SELECT DISTINCT {group} FROM "{pt}" AS p WHERE {where}')}
                ppairs = cache[pair_key]
                cpairs = {(str(a).strip(), str(b).strip()) for a, b in con.execute(
                    f'SELECT DISTINCT c."{c2}", c."{ck}" FROM "{ct}" AS c '
                    f'WHERE c."{ck}" IS NOT NULL AND c."{c2}" IS NOT NULL')}
                if len(cpairs) < dao_core.MIN_DISTINCT:
                    continue
                ov = 100.0 * len(cpairs & ppairs) / len(cpairs)
                if ov >= dao_core.MIN_OVERLAP and (best is None or ov > best[0]):
                    best = (ov, c2, p2, versioned, n, d)
    except sqlite3.Error:
        return None
    if not best:
        return None
    ov, c2, p2, versioned, n, d = best
    evidence = {"child_key": f"{c2},{child_key}", "parent_key": f"{p2},{parent_key}", "overlap": round(ov, 1),
                "source": "scoped_key", "parent_unique": not versioned, "name_ok": True,
                "scope": {"child_column": c2, "parent_column": p2, "rows": n, "distinct": d},
                "adjudication_status": "verified"}
    if versioned:
        evidence["valid_rows"] = {"state": "support", "rule": "keep_latest", "column": None,
                                  "note": f"{parent_table} 的({p2}, {parent_key})有 {n - d} 行版本重复,同键名称一致"}
    note = (f"类别作用域编码:{parent_key} 只在 {p2} 内唯一,按({c2}, {child_key})→({p2}, {parent_key})复合键关联,"
            f"重叠 {ov:.0f}%" + ("(同键版本重复按有效行认可)" if versioned else "·父键唯一"))
    return {"overlap": round(ov, 1), "evidence": evidence, "note": note}


def _scoped_evidence(evidence):
    """复合键的证据单独成立,不继承单列尝试的字段:那次尝试的方向、结论说的是另一组键(DR-218)。"""
    return {**evidence, "theta": dao_core.MIN_OVERLAP, "direction": "child_to_parent"}


def _poly_condition(con, child_table, key, parent_table, parent_key, disc, min_rows=5, cache=None):
    """多态引用按判别值分条件比对:返回重叠最高且达标的 {column, value, overlap},否则 None。
    父列取值与按判别值分组的子列取值各查一次、在内存里求交集(DR-070:相关子查询在无索引大表上逐行扫描)。"""
    cache = {} if cache is None else cache
    ct, k, dc = (_safe_ident(x) for x in (child_table, key, disc))
    if not all((ct, k, dc)):
        return None
    try:
        gkey = ("poly", child_table, key, disc)
        if gkey not in cache:
            groups: dict = {}
            counts: dict = {}
            for v, x, n in con.execute(f'SELECT "{dc}", "{k}", COUNT(*) FROM "{ct}" WHERE "{k}" IS NOT NULL '
                                       f'AND "{dc}" IS NOT NULL GROUP BY 1, 2'):
                if isinstance(v, (int, float, str)) and str(x).strip():
                    groups.setdefault(v, set()).add(str(x).strip())
                    counts[v] = counts.get(v, 0) + n
            cache[gkey] = (groups, counts)
        groups, counts = cache[gkey]
        parent = _distinct_values(con, cache, parent_table, parent_key)
        best = None
        for v in sorted(groups, key=lambda x: -counts[x])[:8]:
            vals = groups[v]
            if counts[v] < min_rows or len(vals) < dao_core.MIN_DISTINCT:
                continue
            ov = 100.0 * len(vals & parent) / len(vals)
            if ov >= dao_core.MIN_OVERLAP and (best is None or ov > best["overlap"]):
                best = {"column": disc, "value": v, "overlap": round(ov, 1)}
        return best
    except sqlite3.Error:
        return None
