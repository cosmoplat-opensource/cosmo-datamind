# -*- coding: utf-8 -*-
"""用数据核对连接是否真的让被汇总的行重复(DR-231)。

重复计数检查按键的登记情况推断「可能会重复」。推断要拦下查询时,这里在当前数据上数一遍:
每个带汇总的查询块里,被汇总的那张表连接后的行数与不同行数相同,就没有重复,不必拦。
数不了(超时、写法不支持、没有数据)一律当作没有证明,仍然拦下。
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
            checks += [_check_sql(block, name, ctes) for name in sorted(need)]
        if not checks or len(checks) > MAX_CHECKS:
            return False
        deadline = time.monotonic() + limit
        con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
        for text in checks:
            rows, distinct = con.execute(text).fetchone()
            if not rows or rows != distinct:
                return False
        return True
    except (sqlite3.Error, sqlglot.errors.SqlglotError, ValueError, AttributeError, KeyError, RecursionError):
        return False
