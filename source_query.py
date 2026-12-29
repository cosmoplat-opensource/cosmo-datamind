#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地没有取全的表,到 PostgreSQL 源库的全表上执行查询和核对关系(DR-244)。

查询照旧先在本地副本上通过全部检查,再改写成 PostgreSQL 写法。只改写两边含义相同的部分:
语法树里出现不在清单内的内容就不改写,仍用本地结果并注明基于部分数据。
"""
from __future__ import annotations

import re
import sqlite3
import time
from decimal import Decimal

import sqlglot
from sqlglot import exp

import ext_sample

ROW_LIMIT = 500
CHECK_SECONDS = 60
_ALLOWED = (exp.Select, exp.Subquery, exp.CTE, exp.With, exp.From, exp.Join, exp.Where, exp.Group, exp.Having, exp.Order, exp.Ordered,
            exp.Limit, exp.Offset, exp.Union, exp.Distinct, exp.Table, exp.TableAlias, exp.Column, exp.Identifier, exp.Alias, exp.Star,
            exp.Literal, exp.Null, exp.Paren, exp.Neg, exp.And, exp.Or, exp.Not, exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE,
            exp.Is, exp.In, exp.Between, exp.Like, exp.Exists, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Case, exp.If, exp.Coalesce,
            exp.Nullif, exp.Abs, exp.Round, exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max, exp.Window, exp.RowNumber, exp.Cast,
            exp.DataType, exp.TimeToStr, exp.TsOrDsToTimestamp, exp.Upper, exp.Lower, exp.Trim)
_TEXT = re.compile(r"^(text|character|varchar|char|citext|name|uuid|\")", re.I)
_UNSAFE_TYPE = re.compile(r"with time zone|^character\(|^bpchar|\[\]$|^time\b|interval", re.I)      # 本地存法与源库的比较规则不同
_ONLY_SAMPLE = re.compile(r"\(在抽样数据上成立;.*?才能认定\)")          # 抽样时写下的保留意见,全表核对成立后不再适用
_YEAR_FIRST = re.compile(r"^(%Y|%m|%d|%H|%M|%S|[-/ :])+$")


class NotPortable(ValueError):
    """这条查询不能保证两边含义相同。"""


def catalog(con):
    """抽样库的记录 → {本地表名小写: {"source": 源表名, "columns": {列名小写: (列名, 类型)}}}。"""
    out = {}
    for name, source in con.execute("SELECT table_name, source_table FROM _dm_tables"):
        out[name.lower()] = {"source": source, "columns": {}}
    for table, col, kind in con.execute("SELECT table_name, column_name, type FROM _dm_columns"):
        # 只差大小写的列本地只保留了第一列,与抽样时一致
        out.get(table.lower(), {"columns": {}})["columns"].setdefault(col.lower(), (col, str(kind or "")))
    return out


def _source_table(name):
    parts = str(name).split(".")
    if len(parts) > 2 or not all(parts):
        raise NotPortable("源表名无法识别")
    return parts


def _quoted(name):
    return exp.to_identifier(name, quoted=True)


def to_postgres(sql, tables, limit=ROW_LIMIT + 1):
    """SQLite 查询 → PostgreSQL 查询;不能保证含义相同时抛出 NotPortable。"""
    try:
        tree = sqlglot.parse_one(sql, read="sqlite")
    except (sqlglot.errors.SqlglotError, RecursionError) as exc:
        raise NotPortable("无法解析") from exc
    if not isinstance(tree, exp.Query):
        raise NotPortable("不是查询")
    for node in tree.walk():
        if not isinstance(node, _ALLOWED):
            raise NotPortable(type(node).__name__)
    ctes = {c.alias.lower() for c in tree.find_all(exp.CTE)}
    aliases = {a.alias.lower() for a in tree.find_all(exp.Alias)}
    columns: dict = {}
    for t in tree.find_all(exp.Table):
        if t.db or t.name.lower() in ctes:
            if t.db:
                raise NotPortable("带库名的表")
            continue
        if t.name.lower() not in tables:
            raise NotPortable("表不在源库")
        for low, item in tables[t.name.lower()]["columns"].items():
            columns.setdefault(low, set()).add(item)

    for c in list(tree.find_all(exp.Column)):
        low = c.name.lower()
        found = columns.get(low, set())
        if isinstance(c.this, exp.Star):
            continue
        if len({name for name, _ in found}) > 1 or not (found or low in aliases):
            raise NotPortable("列名无法对应")
        if any(_UNSAFE_TYPE.search(kind) for _, kind in found):
            raise NotPortable("列类型")
        text = any(_TEXT.search(kind) for _, kind in found)
        c.set("this", _quoted(next(iter(found))[0] if found else low))
        if c.args.get("table"):
            c.set("table", _quoted(c.table.lower()))
        # 文本的先后次序按字节比较,与 SQLite 相同;源库的语言排序规则会得出别的次序
        if text and isinstance(c.parent, (exp.Ordered, exp.Min, exp.Max, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between)):
            c.replace(exp.Collate(this=c.copy(), expression=_quoted("C")))
    for node in list(tree.find_all(exp.Star)):
        if not isinstance(node.parent, exp.Count):
            raise NotPortable("SELECT *")                       # 本地不导出的列在源库会多出来
    for a in tree.find_all(exp.Alias):
        a.set("alias", _quoted(a.alias.lower()))
    for ta in tree.find_all(exp.TableAlias):
        if ta.args.get("columns"):
            raise NotPortable("表别名带列名")
        ta.set("this", _quoted(ta.name.lower()))
    for t in list(tree.find_all(exp.Table)):
        low = t.name.lower()
        if low in ctes:
            t.set("this", _quoted(low))
            continue
        if not t.alias:                                          # 列前缀写的是本地表名,换表名后用别名接住
            t.set("alias", exp.TableAlias(this=_quoted(low)))
        parts = _source_table(tables[low]["source"])
        t.set("this", _quoted(parts[-1]))
        if len(parts) == 2:
            t.set("db", _quoted(parts[0]))
    for n in list(tree.find_all(exp.Like)):
        if not isinstance(n.expression, exp.Literal) or "\\" in n.expression.name:
            raise NotPortable("LIKE")                            # 反斜杠在 PostgreSQL 里是转义符
        n.replace(exp.ILike(this=n.this.copy(), expression=n.expression.copy()))      # SQLite 的 LIKE 不分大小写
    for test in tree.find_all(exp.Is):
        if not isinstance(test.expression, exp.Null):
            raise NotPortable("IS")
    for cast in tree.find_all(exp.Cast):
        if cast.to.this in (exp.DataType.Type.FLOAT, exp.DataType.Type.DOUBLE):
            cast.set("to", exp.DataType.build("double"))         # SQLite 的 REAL 是双精度
        else:
            raise NotPortable("CAST")                            # 转整数:SQLite 截断,PostgreSQL 四舍五入
    for shown in tree.find_all(exp.TimeToStr):
        if not _YEAR_FIRST.match(str(shown.args["format"].name)):
            raise NotPortable("日期格式")
    asked = tree.args.get("limit")
    if asked is not None and not (isinstance(asked.expression, exp.Literal) and asked.expression.name.isdigit()):
        raise NotPortable("LIMIT")
    if asked is None or int(asked.expression.name) > limit:
        tree = tree.limit(limit)
    return tree.sql(dialect="postgres")


def _value(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() and int(v.as_tuple().exponent or 0) >= 0 else float(v)
    return ext_sample._conv(v)


def _full_name(item):
    return ".".join(ext_sample._qi(p) for p in _source_table(item["source"]))


def _require_all_rows(reader, items):
    if reader.row_filtered([_full_name(i) for i in items]):
        raise NotPortable("源库只让这个账号看到部分行")


def run(reader, sql, tables, columns):
    """在源库执行 → {"columns", "rows", "truncated"?}。列名沿用本地结果的列名。"""
    translated = to_postgres(sql, tables)
    used = {t.name.lower() for t in sqlglot.parse_one(sql, read="sqlite").find_all(exp.Table)}
    _require_all_rows(reader, [tables[t] for t in sorted(used & set(tables))])
    fetched = reader.rows(translated)
    if fetched and len(fetched[0]) != len(columns):
        raise NotPortable("列数不同")
    out = {"columns": list(columns), "rows": [dict(zip(columns, map(_value, r))) for r in fetched[:ROW_LIMIT]]}
    return {**out, "truncated": True} if len(fetched) > ROW_LIMIT else out


def check_relation(reader, tables, child, child_key, parent, parent_key):
    """在源库全表上核对一条关系 → {"child_rows", "orphans", "parent_unique"}。空值不参与核对。"""
    ends = []
    for table, key in ((child, child_key), (parent, parent_key)):
        item = tables.get(str(table).lower())
        names = [item["columns"].get(k.strip().lower()) for k in str(key).split(",")] if item else [None]
        if not all(names):
            raise NotPortable("列名无法对应")
        ends.append((_full_name(item), [ext_sample._qi(n[0]) for n in names]))
    (ct, ck), (pt, pk) = ends
    if len(ck) != len(pk):
        raise NotPortable("两端列数不同")
    _require_all_rows(reader, [tables[str(t).lower()] for t in (child, parent)])
    filled = " AND ".join(f"c.{c} IS NOT NULL" for c in ck)
    match = " AND ".join(f"p.{p} = c.{c}" for c, p in zip(ck, pk))
    rows, orphans = reader.rows(f"SELECT count(*), count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM {pt} p WHERE {match})) "
                                f"FROM {ct} c WHERE {filled}")[0]
    repeated = reader.rows(f"SELECT 1 FROM {pt} p WHERE {' AND '.join(f'p.{p} IS NOT NULL' for p in pk)} "
                           f"GROUP BY {', '.join(f'p.{p}' for p in pk)} HAVING count(*) > 1 LIMIT 1")
    return {"child_rows": int(rows), "orphans": int(orphans), "parent_unique": not repeated}


def recheck(reader, tables, relations, seconds=CHECK_SECONDS):
    """在抽样上成立、因取数不全而降为候选的关系,到源库全表核对。→ {"verified", "refuted", "failed"} 条数。

    relations 是 [(关系, 子表, 父表)]。全表上没有孤儿且父键唯一才恢复为已验证;否则保持候选并写明实际数字。"""
    out = {"verified": 0, "refuted": 0, "failed": 0}
    deadline = time.monotonic() + seconds
    for r, child, parent in relations:
        ev = r["evidence"]
        try:
            if time.monotonic() > deadline:
                raise TimeoutError
            found = check_relation(reader, tables, child, ev["child_key"], parent, ev["parent_key"])
        except Exception as exc:                                # noqa: BLE001 —— 核对不了就保持候选,不中断构建
            ev["source_check"] = {"error": type(exc).__name__}
            out["failed"] += 1
            continue
        ev["source_check"] = found
        text = f"源库全表 {found['child_rows']:,} 行，对不上的 {found['orphans']:,} 行，父键{'唯一' if found['parent_unique'] else '有重复'}"
        if found["child_rows"] and not found["orphans"] and found["parent_unique"]:
            r["status"] = r["evidence_status"] = "verified"
            ev["evidence_complete"] = True
            ev.pop("verified_on_sample", None)
            r["note"] = _ONLY_SAMPLE.sub("", str(r.get("note") or ""))
            out["verified"] += 1
        else:
            out["refuted"] += 1
        r["note"] = f"{r.get('note') or ''}({text})"
    return out


def readable(path_connect):
    """抽样库的表目录;不是抽样库时返回空字典。"""
    con = path_connect()
    try:
        return catalog(con)
    except sqlite3.Error:
        return {}
    finally:
        con.close()
