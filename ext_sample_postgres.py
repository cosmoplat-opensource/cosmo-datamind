#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PostgreSQL 源库的只读抽样方言(DR-228)。抽样规则、取全记录与本地表结构都在 ext_sample,这里只负责读目录和取数。

与 MySQL 的不同:
  - 每条查询各自在 BEGIN READ ONLY 事务里执行并回滚。会话级设置经连接池(事务级复用)可能落到别的连接上,
    事务级不会;某张表读取失败也不会让后面的查询都停在「事务已中止」;
  - 一个库有多个 schema:当前 schema(search_path 中的第一个)的表用原名,其他的用「schema__表名」;
  - 分区表按父表取一次,分区本身不单独导出;扩展自带的表(如 PostGIS 的坐标系表)不是业务数据,不导出;
  - 行级安全策略会让查询悄悄少返回行,受其约束的表不记为取全;
  - 标识符区分大小写;reltuples 在从未 ANALYZE 时没有值,改用活动行统计。
"""
from __future__ import annotations

import re

import ext_sample

_USER_SCHEMA = "n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'"
_ROWS = "CASE WHEN c.reltuples > 0 THEN c.reltuples::bigint ELSE pg_catalog.pg_stat_get_live_tuples(c.oid) END"
_TABLES = f"""
SELECT c.oid::bigint AS t, n.nspname AS s, c.relname AS r, c.relkind::text AS kind, {_ROWS} AS n,
       pg_catalog.obj_description(c.oid, 'pg_class') AS c, pg_catalog.row_security_active(c.oid) AS filtered,
       COALESCE(n.nspname = pg_catalog.current_schema(), false) AS home
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p') AND c.relpersistence <> 't' AND {_USER_SCHEMA}
  AND pg_catalog.has_schema_privilege(n.oid, 'USAGE') AND pg_catalog.has_any_column_privilege(c.oid, 'SELECT')
  AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_inherits i JOIN pg_catalog.pg_class p ON p.oid = i.inhparent
                  WHERE i.inhrelid = c.oid AND p.relkind = 'p')
  AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_depend d WHERE d.classid = 'pg_catalog.pg_class'::regclass
                  AND d.objid = c.oid AND d.deptype = 'e')
ORDER BY home DESC, n.nspname, c.relname"""
_PARTITIONS = f"""
SELECT i.inhparent::bigint AS parent, i.inhrelid::bigint AS child, {_ROWS} AS n
FROM pg_catalog.pg_inherits i JOIN pg_catalog.pg_class c ON c.oid = i.inhrelid"""
# 域类型按其基础类型处理
_COLUMNS = f"""
SELECT a.attrelid::bigint AS t, a.attname AS c, pg_catalog.col_description(a.attrelid, a.attnum) AS cm,
       CASE WHEN y.typtype = 'd' THEN pg_catalog.format_type(y.typbasetype, y.typtypmod)
            ELSE pg_catalog.format_type(a.atttypid, a.atttypmod) END AS ty,
       EXISTS (SELECT 1 FROM pg_catalog.pg_constraint k
               WHERE k.conrelid = a.attrelid AND k.contype = 'p' AND a.attnum = ANY (k.conkey)) AS pk,
       pg_catalog.has_column_privilege(a.attrelid, a.attnum, 'SELECT') AS readable
FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace JOIN pg_catalog.pg_type y ON y.oid = a.atttypid
WHERE c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped AND {_USER_SCHEMA}
ORDER BY a.attrelid, a.attnum"""
# NOT VALID 的外键没有核对过已有数据,不能当作依据
_FOREIGN_KEYS = """
SELECT k.oid::bigint AS n, k.conrelid::bigint AS t, k.confrelid::bigint AS rt, a.attname AS c, b.attname AS rc
FROM pg_catalog.pg_constraint k CROSS JOIN LATERAL unnest(k.conkey, k.confkey) WITH ORDINALITY AS u(child, parent, pos)
JOIN pg_catalog.pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = u.child
JOIN pg_catalog.pg_attribute b ON b.attrelid = k.confrelid AND b.attnum = u.parent
WHERE k.contype = 'f' AND k.convalidated
ORDER BY k.oid, u.pos"""

_INTEGER = {"smallint", "integer", "bigint", "boolean", "oid"}
_REAL = {"real", "double precision", "numeric"}
_SKIP = {"bytea", "json", "jsonb", "xml", "tsvector", "geometry", "geography", "raster"}


def _base(t):
    """类型名去掉长度、数组标记和 schema:「public.geometry(Point,4326)」→「geometry」。"""
    return re.sub(r"\(.*?\)|\[\]", "", t or "").strip().rsplit(".", 1)[-1].strip('"').lower()


class PostgresCursor(ext_sample.ReadOnlyCursor):
    deny = re.compile(ext_sample.ReadOnlyCursor.deny.pattern + r"|\binto\b", re.I)      # SELECT … INTO 会建表
    quoted = re.compile(r"'[^']*'|\"[^\"]*\"")
    folds_names = False

    def __init__(self, con, statement_ms=15000):
        super().__init__(con)
        self.statement_ms = int(statement_ms)

    def _run(self, cur, sql, args):
        cur.execute(f"SET LOCAL statement_timeout = {self.statement_ms}")
        cur.execute(sql, args)

    def q(self, sql, args=None):
        try:
            return super().q(sql, args)
        finally:
            self.con.rollback()

    def rows(self, sql, args=None):
        """执行由 source_query 生成的查询 → 元组列表。同样只读、限时、执行后回滚。"""
        if not re.match(r"\s*(select|with)\b", sql, re.I) or self.deny.search(self.quoted.sub("", sql)):
            raise PermissionError("只读查询拒绝了非查询语句")
        cur = self.con.cursor()
        try:
            self._run(cur, sql, args)
            return cur.fetchall()
        finally:
            cur.close()
            self.con.rollback()

    def row_filtered(self, tables):
        """这些表里有没有受行级安全策略约束的:有的话,在源库查到的也不是全部行。"""
        return any(self.rows("SELECT pg_catalog.row_security_active(%s::regclass)", (t,))[0][0] for t in tables)

    def quote(self, name):
        return ext_sample._qi(name)

    def affinity(self, t):
        base = "" if (t or "").endswith("[]") else _base(t)
        return "INTEGER" if base in _INTEGER else "REAL" if base in _REAL else "TEXT"

    def skipped(self, t):
        return _base(t) in _SKIP

    def tables(self):
        rows = self.q(_TABLES)
        parts: dict = {}
        for p in self.q(_PARTITIONS):
            parts.setdefault(p["parent"], []).append((p["child"], p["n"]))

        def total(oid):                                # 父表自身没有行,估计行数取各级分区之和
            return sum(total(child) if child in parts else int(n or 0) for child, n in parts.get(oid, []))

        for r in rows:
            r["name"] = r["r"] if r["home"] else f"{r['s']}__{r['r']}"
            r["source"] = r["r"] if r["home"] else f"{r['s']}.{r['r']}"
            r["from"] = f"{self.quote(r['s'])}.{self.quote(r['r'])}"
            if r["kind"] == "p":
                r["n"] = total(r["t"])
        return rows

    def columns(self):
        rows = self.q(_COLUMNS)
        partial_key = {r["t"] for r in rows if r["pk"] and not r["readable"]}       # 主键读不全时不能只用其中几列当主键
        return [{**r, "k": "PRI" if r["pk"] and r["t"] not in partial_key else ""} for r in rows if r["readable"]]

    def foreign_keys(self, columns):
        folded = {(r["t"], r["c"].lower()) for r in columns if _base(r["ty"]) == "citext"}
        return ext_sample.group_keys(self.q(_FOREIGN_KEYS)), folded


def open_readonly(con, statement_ms=15000):
    con.set_session(readonly=True)                     # 此后驱动发出的每个事务都是 BEGIN READ ONLY
    return PostgresCursor(con, statement_ms)
