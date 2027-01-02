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
SECONDS = 20


def _tables(sql):
    tree = sqlglot.parse_one(sql, read="sqlite")
    named = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    return {t.name for t in tree.find_all(exp.Table) if not t.db and t.name.lower() not in named}


def _run(con, sql):
    cursor = con.execute(sql)
    return [c[0] for c in cursor.description], cursor.fetchmany(5000)


def same_rows(db, sql, reference, tol=0.0):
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
            table = max(sorted(shared), key=lambda t: con.execute(f"SELECT count(*) FROM main.{quoted[t]}").fetchone()[0])
            full, telling = _run(con, reference), False
            for part in range(PARTS):
                con.execute(f"CREATE TEMP VIEW {quoted[table]} AS SELECT * FROM main.{quoted[table]} WHERE rowid % {PARTS} <> {part}")
                try:
                    want, got = _run(con, reference), _run(con, sql)
                finally:
                    con.execute(f"DROP VIEW temp.{quoted[table]}")
                if not (qa_eval_stats.compare(want, got)["columns"] or qa_eval_stats.rows_match(want, got, tol)):
                    return False
                telling = telling or sorted(map(str, want[1])) != sorted(map(str, full[1]))
            return True if telling else None
    except (sqlite3.Error, sqlglot.errors.SqlglotError, OSError, ValueError, RecursionError):
        return None
