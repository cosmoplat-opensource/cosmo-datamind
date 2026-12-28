# -*- coding: utf-8 -*-
"""用数据核对连接是否真的让被汇总的行重复(DR-231)。

重复计数检查按键的登记情况推断「可能会重复」。推断要拦下查询时,这里在当前数据上数一遍:
每个带汇总的查询块里,被汇总的那张表连接后的行数与不同行数相同,就没有重复,不必拦。
数不了(超时、写法不支持、没有数据)一律当作没有证明,仍然拦下。

行有重复但结果不受影响的一种情况也放行(DR-235):只求平均值,且每组里各行重复的次数都相同。
"""
import sqlite3
import time

import sqlglot
from sqlglot import exp

AGGREGATES = (exp.Sum, exp.Avg, exp.Count, exp.Stddev, exp.StddevPop, exp.StddevSamp, exp.Variance, exp.VariancePop)
TIME_LIMIT = 2.0
MAX_CHECKS = 8
_ROW = "dm_source_row"


def aggregates(node):
    """节点里会受重复行影响的汇总。STD 不在 sqlglot 的函数表里,按名称识别。"""
    for agg in node.find_all(*AGGREGATES, exp.Anonymous):
        if not isinstance(agg, exp.Anonymous) or agg.name.upper() == "STD":
            yield agg


def distinct(agg):
    return isinstance(agg.this, exp.Distinct) or (isinstance(agg, exp.Anonymous) and bool(agg.find(exp.Distinct)))


def _with(node):
    return node.args.get("with_") or node.args.get("with")


def _sources(block):
    first = block.args.get("from_") or block.args.get("from")
    return [first.this, *(j.this for j in block.args.get("joins") or [])] if first else []


def _visible_ctes(block):
    """这个查询块能引用到的 WITH 定义。内外层有重名时返回 None:搬到一处后分不清指的是哪一个。"""
    out, recursive, node = [], False, block
    while node is not None:
        w = _with(node) if isinstance(node, (exp.Select, exp.SetOperation)) else None
        if w is not None:
            out = [*w.expressions, *out]
            recursive = recursive or bool(w.args.get("recursive"))
        node = node.parent
    names = [c.alias_or_name.lower() for c in out]
    return (out, recursive) if len(names) == len(set(names)) else None


def _needed(block):
    """被汇总的列来自哪些别名;有没写表名的列或 COUNT(*) 时,所有来源都要核对。没有要核对的汇总时为空。"""
    names = {s.alias_or_name.lower() for s in _sources(block)}
    need = set()
    for agg in aggregates(block):
        if agg.find_ancestor(exp.Select) is not block or distinct(agg):
            continue
        cols = list(agg.find_all(exp.Column))
        owners = {c.table.lower() for c in cols}
        need |= owners if cols and owners <= names else names
    return need


def _check_sql(block, alias, ctes):
    """数这个来源在连接后的行数与不同行数。基表用 rowid,子查询和 CTE 先给每行编号。"""
    q = exp.Select()
    q.set("from_", (block.args.get("from_") or block.args.get("from")).copy())
    q.set("joins", [j.copy() for j in block.args.get("joins") or []])
    if block.args.get("where"):
        q.set("where", block.args["where"].copy())
    names = {c.alias_or_name.lower() for c in ctes[0]}
    row = "rowid"
    for src in _sources(q):
        if src.alias_or_name.lower() != alias:
            continue
        if isinstance(src, exp.Subquery) or (isinstance(src, exp.Table) and not src.db and src.name.lower() in names):
            inner = src.copy()
            inner.set("alias", None)
            numbered = sqlglot.parse_one(f"SELECT *, ROW_NUMBER() OVER () AS {_ROW} FROM {inner.sql('sqlite')}", read="sqlite")
            src.replace(exp.Subquery(this=numbered, alias=exp.TableAlias(this=exp.to_identifier(src.alias_or_name, quoted=True))))
            row = _ROW
    col = f'{exp.to_identifier(alias, quoted=True).sql("sqlite")}.{row}'
    q = q.select(f"COUNT({col})", f"COUNT(DISTINCT {col})", dialect="sqlite")
    if ctes[0]:
        q.set("with_", exp.With(expressions=[c.copy() for c in ctes[0]], recursive=ctes[1]))
    return q.sql("sqlite")


def _group_keys(block, agg):
    """这个汇总按哪些表达式分组;分不清时返回 None。窗口里有排序或范围时每行的取值范围不同,不适用。"""
    window = agg.find_ancestor(exp.Window)
    if window is not None and window.find_ancestor(exp.Select) is block:
        if window.args.get("order") or window.args.get("spec") or block.args.get("group"):
            return None
        keys = list(window.args.get("partition_by") or [])
    else:
        group = block.args.get("group")
        if group is not None and {k for k, v in group.args.items() if v} != {"expressions"}:
            return None
        keys = list(group.expressions) if group else []
    # 序号和没写表名的列可能指输出列,换个位置意思就变了
    if any(isinstance(k, exp.Literal) or any(not c.table for c in k.find_all(exp.Column)) for k in keys):
        return None
    return keys


def _uneven_sql(block, alias, ctes):
    """只对这个来源求平均时,找出「组内各行重复次数不同」的组;有别的汇总时返回 None。"""
    out = []
    for agg in aggregates(block):
        if agg.find_ancestor(exp.Select) is not block or distinct(agg):
            continue
        owners = {c.table.lower() for c in agg.find_all(exp.Column)}
        if owners and alias not in owners and "" not in owners:
            continue                                        # 汇总的是别的来源,由它自己的核对负责
        keys = _group_keys(block, agg)
        if not isinstance(agg, exp.Avg) or owners != {alias} or keys is None:
            return None
        base = sqlglot.parse_one(_check_sql(block, alias, ctes), read="sqlite")
        row = base.expressions[0].this.copy()
        names = [exp.alias_(k.copy(), f"dm_key_{i}") for i, k in enumerate(keys)]
        inner = base.copy()
        inner.set("expressions", [*names, exp.alias_(row.copy(), _ROW), exp.alias_(exp.Count(this=exp.Star()), "dm_times")])
        inner = inner.where(exp.Not(this=exp.Is(this=row.copy(), expression=exp.Null())))
        inner = inner.group_by(*[k.copy() for k in keys], row.copy())
        cte = _with(inner)
        for name in ("with_", "with"):
            if name in inner.args:
                inner.set(name, None)
        by = ", ".join(n.alias for n in names)
        text = (f"SELECT 1 FROM (SELECT MIN(dm_times) AS lo, MAX(dm_times) AS hi FROM ({inner.sql('sqlite')})"
                + (f" GROUP BY {by}" if by else "") + ") WHERE lo <> hi LIMIT 1")
        out.append((cte.sql("sqlite") + " " if cte is not None else "") + text)
    return out or None


def no_repeats(con, sql, alias=None, limit=TIME_LIMIT):
    """被汇总的行没有因连接而重复 → True。con 是调用方打开的只读连接。
    alias 是被认为会重复的那个来源的别名,凡是汇总它的查询块都要核对;不指定时核对所有带汇总的连接。"""
    try:
        checks = []
        for block in sqlglot.parse_one(sql, read="sqlite").find_all(exp.Select):
            if len(_sources(block)) < 2:
                continue
            need = _needed(block) if alias is None else _needed(block) & {alias.lower()}
            if not need:
                continue
            ctes = _visible_ctes(block)
            if ctes is None:
                return False
            checks += [(_check_sql(block, name, ctes), block, name, ctes) for name in sorted(need)]
        if not checks or len(checks) > MAX_CHECKS:
            return False
        deadline = time.monotonic() + limit
        con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
        for text, block, name, ctes in checks:
            rows, different = con.execute(text).fetchone()
            if not rows:
                return False
            if rows != different:
                uneven = _uneven_sql(block, name, ctes)
                if not uneven or any(con.execute(u).fetchone() for u in uneven):
                    return False
        return True
    except (sqlite3.Error, sqlglot.errors.SqlglotError, ValueError, AttributeError, KeyError, RecursionError):
        return False
