#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""动作所针对的业务对象(DR-243):前置条件、对象定位和从查询结果认出对象。

对象用绑定表的主键定位。状态一律在发起和批准的那一刻从数据库重新读取,不用查询结果里的旧值。
"""
from __future__ import annotations

import math
import re

import sqlglot
from sqlglot import exp

OPS = ("eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte", "is_null", "not_null")
MAX_CONDITIONS = 8
MAX_OBJECTS = 50
_SIGN = {"eq": "=", "ne": "≠", "in": "属于", "not_in": "不属于", "gt": ">", "gte": "≥", "lt": "<", "lte": "≤", "is_null": "为空", "not_null": "不为空"}


def valid_conditions(raw, columns):
    """前置条件 → 规整后的列表;不合法时返回 None。columns 是绑定表现有的列。"""
    if not isinstance(raw, list) or len(raw) > MAX_CONDITIONS:
        return None
    known = {str(c).lower(): c for c in columns}
    out = []
    for item in raw:
        if not isinstance(item, dict) or item.get("op") not in OPS:
            return None
        col = known.get(str(item.get("col") or "").strip().lower())
        if not col:
            return None
        row = {"col": col, "op": item["op"]}
        if item["op"] in ("in", "not_in"):
            values = item.get("value")
            values = re.split(r"[,,、]", values) if isinstance(values, str) else values
            values = [str(v).strip()[:80] for v in values if str(v).strip()][:20] if isinstance(values, list) else []
            if not values:
                return None
            row["value"] = values
        elif item["op"] not in ("is_null", "not_null"):
            value = str("" if item.get("value") is None else item["value"]).strip()[:80]
            if not value:
                return None
            row["value"] = value
        out.append(row)
    return out


def describe(condition):
    value = condition.get("value")
    text = "、".join(value) if isinstance(value, list) else value
    return f"{condition['col']} {_SIGN[condition['op']]}" + (f" {text}" if text is not None else "")


def _number(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def _same(a, b):
    x, y = _number(a), _number(b)
    return x == y if x is not None and y is not None else str(a).strip() == str(b)


def _holds(value, condition):
    op, want = condition["op"], condition.get("value")
    if op in ("is_null", "not_null"):
        return (value is None) == (op == "is_null")
    if value is None:                       # 状态未知:任何比较都不算满足
        return False
    if op in ("in", "not_in"):
        return any(_same(value, w) for w in want) == (op == "in")
    if op in ("eq", "ne"):
        return _same(value, want) == (op == "eq")
    x, y = _number(value), _number(want)
    if (x is None) != (y is None):          # 一边是数一边不是,无法比大小
        return False
    a, b = (x, y) if x is not None else (str(value).strip(), str(want))
    return {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]


def unmet(row, conditions):
    """这一行不满足的条件 → [{"condition", "actual"}]。"""
    values = {str(k).lower(): v for k, v in row.items()}
    return [{"condition": describe(c), "actual": values.get(c["col"].lower())}
            for c in conditions if not _holds(values.get(c["col"].lower()), c)]


def clean_objects(raw, key):
    """请求里的对象列表 → 只含主键列的列表(去重);不合法时返回 None。"""
    if not isinstance(raw, list) or not raw or len(raw) > MAX_OBJECTS:
        return None
    out = []
    for item in raw:
        values = {str(k).lower(): v for k, v in item.items()} if isinstance(item, dict) else {}
        row = {k: values.get(k) for k in key}
        if any(isinstance(v, bool) or not isinstance(v, (str, int, float)) or v == "" for v in row.values()):
            return None
        if row not in out:
            out.append(row)
    return out


def examine(objects, conditions, read):
    """逐个读取当前状态并核对。read(主键) 返回一行或 None。→ [{"key", "found", "state", "unmet"}]。"""
    shown = [c["col"] for c in conditions]
    out = []
    for key in objects:
        row = read(key)
        values = {str(k).lower(): v for k, v in (row or {}).items()}
        out.append({"key": key, "found": row is not None, "state": {c: values.get(c.lower()) for c in shown} if row else {},
                    "unmet": unmet(row, conditions) if row else []})
    return out


def problem(checked):
    """核对结果 → 不能发起的说明;都满足时返回空串。"""
    name = lambda c: "、".join(str(v) for v in c["key"].values())  # noqa: E731
    lines = [f"{name(c)}:数据库里没有这一行" if not c["found"] else
             f"{name(c)}:" + ";".join(f"要求 {u['condition']},当前为 {'空' if u['actual'] is None else u['actual']}" for u in c["unmet"])
             for c in checked if not c["found"] or c["unmet"]]
    return "以下对象当前不能执行这个动作。" + " / ".join(lines[:5]) + (f" 等 {len(lines)} 个" if len(lines) > 5 else "") if lines else ""


def _plain_columns(sql):
    """最外层直接取出、没有改名也没有计算的列 → 列名集合;含 * 时返回 None,表示全部照原名。"""
    try:
        tree = sqlglot.parse_one(sql, read="sqlite")
        items = tree.selects if isinstance(tree, exp.Query) else []
    except (sqlglot.errors.SqlglotError, RecursionError):
        return {}
    if any(isinstance(i, exp.Star) or isinstance(getattr(i, "this", None), exp.Star) and isinstance(i, exp.Column) for i in items):
        return None
    return {i.alias_or_name.lower() for i in items
            if isinstance(i.unalias(), exp.Column) and i.unalias().name.lower() == i.alias_or_name.lower()}


def key_columns(sql, columns, tables, target, key_of, references):
    """查询结果里能定位 target 表对象的列 → {主键列: 结果列};认不出时返回 None。

    tables 是查询读到的表;references 是已核实关系 [(子表, 子列, 父表, 父列)]。
    两张读到的表主键同名时无法判断是谁的主键,不认。"""
    target, tables = target.lower(), {t.lower() for t in tables}
    key = [k.lower() for k in key_of(target)]
    plain = _plain_columns(sql)
    present = {str(c).lower(): c for c in columns if plain is None or str(c).lower() in plain}
    if not key:
        return None
    if target in tables and all(k in present for k in key):
        if len(key) == 1 and any([k.lower() for k in key_of(t)] == key for t in tables - {target}):
            return None
        return {k: present[k] for k in key}
    if len(key) == 1:
        for child, col, parent, parent_col in references:
            if (parent.lower(), parent_col.lower()) == (target, key[0]) and child.lower() in tables and col.lower() in present \
                    and [k.lower() for k in key_of(child.lower())] != [col.lower()]:
                return {key[0]: present[col.lower()]}
    return None
