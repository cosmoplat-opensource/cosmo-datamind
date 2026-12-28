# -*- coding: utf-8 -*-
"""结构相近的表之间,数据上有什么差别(DR-233)。

库里常有几张列名大半相同的表:明细与汇总、全部与当前、不同系统各存一份。只看列名分不清该用哪一张。
这里只写从当前数据数出来的事实:行数、哪一列能唯一确定一行、各自独有的列、共同编码各覆盖多少取值。
不判断哪张更好,也不写业务含义。
"""
import sqlite3
import time

import runtime_join

MIN_SHARED = 3           # 至少这么多个同名列
MIN_SHARE = 0.4          # 同名列占较小一张表的比例
MAX_PAIRS = 6
MAX_NAMED = 6            # 每侧最多列出几个独有的列
MAX_KEYS = 6             # 每张表最多试几列能不能唯一确定一行
TIME_LIMIT = 6.0


def similar(a, b):
    """两组列名是否相近。"""
    shared = {c.lower() for c in a} & {c.lower() for c in b}
    return len(shared) >= MIN_SHARED and len(shared) >= MIN_SHARE * min(len(a), len(b))


def pairs(tables, columns):
    """按给定顺序(与问题的相关度)取出相近的表对。"""
    cols = {t: columns(t) for t in tables}
    out = []
    for i, a in enumerate(tables):
        for b in tables[i + 1:]:
            if len(out) < MAX_PAIRS and cols[a] and cols[b] and similar(cols[a], cols[b]):
                out.append((a, b))
    return out


def _codes(cols):
    """像编码的列在前。名称只决定先试哪几列,是不是唯一由数据说了算。"""
    return sorted(cols, key=lambda c: not c.lower().endswith(("key", "id", "code", "no", "编号", "编码")))


def _profile(con, table, cols):
    q = runtime_join._q
    rows = con.execute(f"SELECT COUNT(*) FROM {q(table)}").fetchone()[0]
    unique = next((c for c in _codes(cols)[:MAX_KEYS] if rows and runtime_join._unique(con, table, c)), None)
    return {"ok": True, "rows": rows, "unique": unique}


def _coverage(con, a, b, shared):
    """共同列里取值不同最多的一列编码,两张表各有多少个取值、共同多少个。"""
    q, best = runtime_join._q, None
    for c in _codes(shared)[:3]:
        na, nb = (con.execute(f"SELECT COUNT(DISTINCT {q(c)}) FROM {q(t)}").fetchone()[0] for t in (a, b))
        if min(na, nb) >= 2 and (best is None or na + nb > best[1] + best[2]):
            best = (c, na, nb)
    if best is None:
        return {"ok": True, "column": None}
    c, na, nb = best
    both = con.execute(f"SELECT COUNT(*) FROM (SELECT DISTINCT {q(c)} AS v FROM {q(a)} INTERSECT SELECT {q(c)} FROM {q(b)}) "
                       "WHERE v IS NOT NULL").fetchone()[0]
    return {"ok": True, "column": c, "a": na, "b": nb, "both": both}


def describe(tables, columns, db, limit=TIME_LIMIT):
    """→ 每对相近的表一行;算不出来的部分省略。"""
    stop, lines = time.monotonic() + limit, []
    for a, b in pairs(list(dict.fromkeys(tables)), columns):
        if time.monotonic() > stop:
            break
        ca, cb = columns(a), columns(b)
        low = {c.lower() for c in cb}
        shared = [c for c in ca if c.lower() in low]
        names = {c.lower() for c in shared}
        said = []
        for t, cols in ((a, ca), (b, cb)):
            p = _measure(db, ("contrast", t.lower()), lambda con, t=t, cols=cols: _profile(con, t, cols))
            own = [c for c in cols if c.lower() not in names]
            said.append(t + (f"({p['rows']} 行" + (f",{p['unique']} 唯一" if p["unique"] else ",没有单列唯一") + ")" if p.get("ok") else "")
                        + (f"独有 {'、'.join(own[:MAX_NAMED])}{' 等' if len(own) > MAX_NAMED else ''}" if own else "没有独有的列"))
        cover = _measure(db, ("contrast", a.lower(), b.lower()), lambda con: _coverage(con, a, b, shared))
        tail = (f";{cover['column']} 的不同取值:{a} 有 {cover['a']} 个,{b} 有 {cover['b']} 个,共同 {cover['both']} 个"
                if cover.get("ok") and cover["column"] else "")
        lines.append(f"- {said[0]};{said[1]}{tail}")
    return lines


def _measure(db, key, fn):
    try:
        return runtime_join._cached(db, key, fn)
    except (sqlite3.Error, OSError):
        return {"ok": False}
