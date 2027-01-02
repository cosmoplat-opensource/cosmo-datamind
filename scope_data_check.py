# -*- coding: utf-8 -*-
"""两条查询的取数范围是否相同,用数据判断(DR-270)。

写法不同的两条查询,语句比不出范围是否一致。这里在同一个库上临时隐去一部分明细,各算几次:
取的是同一批记录时,每次结果都相同;只是碰巧得到同一个数时,隐去不同的记录后就会分开。
用连接内的临时视图遮住原表,不复制、不修改数据。"""
import sqlite3
import time
from contextlib import closing

import sqlglot
from sqlglot import exp

import qa_eval_stats
from srv_context import ro_connect, sql_is_readonly

PARTS = 3
ROUNDING = 1e-5            # 只容许舍入造成的误差;题目自己的误差更宽,会掩盖少量记录的差别
SECONDS = 20


def _tables(sql):
    tree = sqlglot.parse_one(sql, read="sqlite")
    named = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    return {t.name for t in tree.find_all(exp.Table) if not t.db and t.name.lower() not in named}


def _condition_columns(sql, known):
    """条件里与取值比较的列。多出一个条件而现有数据恰好不受影响时,只看数据分不出来,所以列也要一致。
    表之间的关联(列与列相等、外键 IN 子查询)不算条件;只看库里真实的列,不看查询里起的别名。"""
    found = set()
    for node in sqlglot.parse_one(sql, read="sqlite").find_all(exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between, exp.In, exp.Like, exp.Is):
        if not node.find_ancestor(exp.Where, exp.Having, exp.Join, exp.Case) or node.args.get("query"):
            continue
        sides = [node.this, *(node.args.get(k) for k in ("expression", "low", "high")), *node.expressions]
        columns = [list(side.find_all(exp.Column)) if isinstance(side, exp.Expression) else [] for side in sides]
        if sum(bool(c) for c in columns) == 1:
            found |= {c.name.lower() for side in columns for c in side}
    return found & known


def _run(con, sql):
    cursor = con.execute(sql)
    return [c[0] for c in cursor.description], cursor.fetchmany(5000)


def same_rows(db, sql, reference):
    """→ True 每次都一致;False 出现不一致;None 无法判断(语句不支持,或隐去明细后参考结果没有变化)。"""
    if not sql_is_readonly(sql) or not sql_is_readonly(reference):
        return None
    try:
        shared = _tables(reference) & _tables(sql)
        if not shared:
            return None
        with closing(ro_connect(db)) as con:
            deadline = time.monotonic() + SECONDS
            con.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
            quoted = {t: '"' + t.replace('"', '""') + '"' for t in shared}
            # 只隐去行数最多的表,也就是明细;隐去维表的行会把内联接和左联接的差别当成范围不同
            known = {r[1].lower() for t in _tables(reference) | _tables(sql) for r in con.execute("SELECT * FROM pragma_table_info(?)", (t,))}
            if _condition_columns(sql, known) != _condition_columns(reference, known):
                return False
            table = max(sorted(shared), key=lambda t: con.execute(f"SELECT count(*) FROM main.{quoted[t]}").fetchone()[0])
            full, telling = _run(con, reference), False
            for part in range(PARTS):
                con.execute(f"CREATE TEMP VIEW {quoted[table]} AS SELECT * FROM main.{quoted[table]} WHERE rowid % {PARTS} <> {part}")
                try:
                    want, got = _run(con, reference), _run(con, sql)
                finally:
                    con.execute(f"DROP VIEW temp.{quoted[table]}")
                if not (qa_eval_stats.compare(want, got)["columns"] or qa_eval_stats.rows_match(want, got, ROUNDING)):
                    return False
                telling = telling or sorted(map(str, want[1])) != sorted(map(str, full[1]))
            return True if telling else None
    except (sqlite3.Error, sqlglot.errors.SqlglotError, OSError, ValueError, RecursionError):
        return None
