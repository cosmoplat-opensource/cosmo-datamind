#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""外部 MySQL/Doris/PostgreSQL 只读抽样到本地 SQLite:让外部库也能进入半自动构建的数据验证。

背景:构建取证与关系裁决只读 SQLite。外部库登记后只能浏览,不能构建;而关系能否从
「待取证」升到「已验证」,取决于有没有真实数据——只凭设计文档提出的关系无法做取值重叠验证,
抽样到本地后才能逐条裁决。

只读由三层保证(账号本身可能有写权限):
  1. 语句白名单,只放行 SELECT / SHOW(并拒绝 INTO OUTFILE / DUMPFILE 等写文件子句);
  2. 会话级只读事务(SET SESSION TRANSACTION READ ONLY),即便白名单被绕过,服务端也拒写;
  3. 单条查询超时(MySQL 5.7+ max_execution_time),不给源库加压。

抽样规则:≤FULL 行的表全量导出(作为被引用方时取值完整);更大的表按主键倒序取最新
SAMPLE 行。行数来自 information_schema 的估计值,可能偏小,因此全量导出也设 FULL 行上限,
触顶的表记入 truncated。大文本/二进制列不导出。表与字段注释写入 _dm_tables / _dm_columns,构建时作为
数据字典证据检索——实库注释往往是最完整的中文语义。

取全记录(DR-227):估计行数只用来决定取多少行,不用来判断取没取全。每张表多取一行,看有没有被截断,
结果写入 _dm_tables 的 rows_local / coverage;裁决与问数经 incomplete_tables 读取,不自行推断。
源库声明的外键一并写进本地表结构,SQLite 不强制执行,只作为结构依据。外键两端的文本列在源库不区分大小写时,本地同样不区分。

目录查询、标识符引号和类型判断由游标类给出:MySQL/Doris 在本模块,PostgreSQL 在 ext_sample_postgres(DR-228)。
连接由调用方建立后传入,本模块不读取、不保存凭据。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
import time

FULL, SAMPLE = 50_000, 20_000
_ALLOW = re.compile(r"^\s*(select|show)\b", re.I)
_DENY = re.compile(r"\b(insert|update|delete|replace|alter|drop|create|truncate|grant|rename|lock|call|load|handler|set|"
                   r"outfile|dumpfile)\b", re.I)
_SKIP_TYPE = re.compile(r"(blob|binary|longtext|mediumtext|json|geometry)", re.I)
COMPLETE, TRUNCATED, FAILED = "complete", "truncated", "failed"      # _dm_tables.coverage 的取值


class ReadOnlyCursor:
    """只放行查询语句的游标包装,并给出源库的表、列、外键。这里是 MySQL/Doris,其他数据库继承后改写。"""
    deny = _DENY
    quoted = re.compile(r"'[^']*'|`[^`]*`")               # 引号/反引号内的内容不参与关键字判定
    folds_names = True                                  # 列名不区分大小写

    def __init__(self, con):
        self.con = con

    def _run(self, cur, sql, args):
        cur.execute(sql, args)

    def q(self, sql, args=None):
        if not _ALLOW.match(sql) or self.deny.search(self.quoted.sub("", sql)):
            raise PermissionError("只读抽样拒绝了非查询语句")
        cur = self.con.cursor()
        try:
            self._run(cur, sql, args)
            cols = [d[0] for d in cur.description or []]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
        finally:
            cur.close()

    def quote(self, name):
        return "`" + str(name).replace("`", "``") + "`"

    def affinity(self, t):
        return _affinity(t)

    def skipped(self, t):
        return bool(_SKIP_TYPE.search(t or ""))

    def tables(self):
        """→ [{t: 源库内的唯一标识, name: 本地表名(不含前缀), source: 记录用的源表名, from: 查询用的表名, n: 估计行数, c: 注释}]。

        filtered 为真表示源库可能只让这个账号看到部分行。"""
        rows = self.q("SELECT TABLE_NAME t, TABLE_ROWS n, TABLE_COMMENT c FROM information_schema.TABLES "
                      "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME")
        return [{**r, "name": r["t"], "source": r["t"], "from": self.quote(r["t"])} for r in rows]

    def columns(self):
        """→ [{t: 所属表的标识, c: 列名, ty: 类型, k: 主键列为 PRI, cm: 注释}],按表和列的顺序。"""
        return self.q("SELECT TABLE_NAME t, COLUMN_NAME c, COLUMN_TYPE ty, COLUMN_KEY k, COLUMN_COMMENT cm "
                      "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME, ORDINAL_POSITION")

    def foreign_keys(self, columns):
        """源库声明的外键 → ([(子表, [子列], 父表, [父列])], 比较时不区分大小写的列 {(表, 列名小写)})。只取同一个库内的引用。"""
        groups = group_keys(self.q(
            "SELECT TABLE_NAME t, CONSTRAINT_NAME n, COLUMN_NAME c, REFERENCED_TABLE_NAME rt, REFERENCED_COLUMN_NAME rc "
            "FROM information_schema.KEY_COLUMN_USAGE WHERE TABLE_SCHEMA=DATABASE() AND REFERENCED_TABLE_SCHEMA=DATABASE() "
            "AND REFERENCED_TABLE_NAME IS NOT NULL ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION"))
        if not groups:
            return [], set()
        return groups, {(r["t"], r["c"].lower()) for r in self.q(
            "SELECT TABLE_NAME t, COLUMN_NAME c, COLLATION_NAME co FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA=DATABASE() AND COLLATION_NAME IS NOT NULL") if str(r["co"] or "").lower().endswith("_ci")}


def open_readonly(con, statement_ms=15000, kind="mysql"):
    """把一个已建立的 DB-API 连接切到只读会话。失败即中止,不退化为可写会话。"""
    if kind == "postgres":
        import ext_sample_postgres
        return ext_sample_postgres.open_readonly(con, statement_ms)
    cur = con.cursor()
    try:
        cur.execute("SET SESSION TRANSACTION READ ONLY")
        try:
            cur.execute(f"SET SESSION max_execution_time={int(statement_ms)}")
        except Exception:
            pass                                               # Doris/老版本无此变量:只读事务仍生效
    finally:
        cur.close()
    return ReadOnlyCursor(con)


def _affinity(t):
    t = (t or "").lower()
    if re.match(r"(tiny|small|medium|big)?int|bit|bool", t):
        return "INTEGER"
    if re.match(r"(decimal|numeric|double|float|real)", t):
        return "REAL"
    return "TEXT"


def _qi(name):
    return '"' + str(name).replace('"', '""') + '"'


def _conv(v):
    """驱动返回值 → SQLite 可存的标量。BIT 列以 bytes 返回:≤8 字节按大端整数存,更长的存十六进制。"""
    if v is None or isinstance(v, (int, float, str)):
        return v
    if isinstance(v, (bytes, bytearray)):
        return int.from_bytes(v, "big") if len(v) <= 8 else bytes(v).hex()
    if isinstance(v, (list, tuple, dict)):                      # PostgreSQL 数组:存 JSON,SQLite 的 json 函数可以读
        return json.dumps(v, ensure_ascii=False, default=str)
    return str(v)


def open_target(out_path):
    """新建抽样目标库(写到 .part,全部完成后再 finish 替换,半截产物不会被当成数据源)。"""
    tmp = out_path + ".part"
    if os.path.exists(tmp):
        os.remove(tmp)
    dst = sqlite3.connect(tmp)
    dst.execute("CREATE TABLE _dm_tables (table_name TEXT PRIMARY KEY, source_table TEXT, comment TEXT, rows_est INTEGER, "
                "rows_local INTEGER, coverage TEXT)")
    dst.execute("CREATE TABLE _dm_columns (table_name TEXT, column_name TEXT, type TEXT, comment TEXT)")
    return dst


def finish_target(dst, out_path):
    dst.commit()
    dst.execute("VACUUM")
    dst.close()
    os.replace(out_path + ".part", out_path)


def sample(ro, out_path, prefix="", **kw):
    """单库抽样:ro 为 open_readonly 返回的只读游标。→ 统计字典。out_path 若存在会被替换。"""
    dst = open_target(out_path)
    try:
        stats = sample_into(ro, dst, prefix=prefix, **kw)
        finish_target(dst, out_path)
    finally:
        dst.close()
        Path(out_path + ".part").unlink(missing_ok=True)
    return stats


def group_keys(rows):
    """逐列的外键声明(t、n 约束、c、rt、rc,已按列序排好)→ [(子表, [子列], 父表, [父列])]。"""
    groups: dict = {}
    for r in rows:
        _child, child_cols, _parent, parent_cols = groups.setdefault((r["t"], r["n"]), (r["t"], [], r["rt"], []))
        child_cols.append(r["c"])
        parent_cols.append(r["rc"])
    return list(groups.values())


def _local_keys(declared, columns, exported, folds_names=True):
    """能写进本地表结构的外键 → {子表: [([子列], 父表, [父列])]}。

    按源库的原始表名匹配:源库里只差大小写的两张表,在本地只留得下一张,不能把一张表的外键挂到另一张上。
    两端的表都要导出、列都要存在,否则不写。"""
    fold = str.lower if folds_names else str
    out: dict = {}
    for child, child_cols, parent, parent_cols in declared:
        if child not in exported or parent not in exported:
            continue
        ends = []
        for table, cols in ((child, child_cols), (parent, parent_cols)):
            names = {fold(c["c"]): c["c"] for c in columns.get(table, [])}
            ends.append([names.get(fold(c)) for c in cols])
        if all(ends[0]) and all(ends[1]):
            out.setdefault(child, []).append((ends[0], parent, ends[1]))
    return out


def sample_into(ro, dst, prefix="", full=FULL, sample_rows=SAMPLE, progress=None, table_filter=None):
    """把一个只读源库抽样写入已打开的目标库(多库合并时表名加 prefix 区分)。"""
    by: dict = {}
    clashing: dict = {}                                # 只差大小写的列:SQLite 放不下,保留第一列
    cols = ro.columns()
    for c in cols:
        kept = by.setdefault(c["t"], [])
        (clashing.setdefault(c["t"], []) if c["c"].lower() in {k["c"].lower() for k in kept} else kept).append(c)
    tabs = [t for t in ro.tables() if by.get(t["t"])]
    if table_filter:
        tabs = [t for t in tabs if table_filter(t["name"])]
    stats = {"tables": 0, "rows": 0, "failed": [], "sampled": [], "truncated": [], "foreign_keys": 0,
             "foreign_keys_error": "", "started": time.time()}
    existing = {r[0].lower() for r in dst.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    exported = set()                                   # 本次能导出的表(源库内的标识);重名的只有第一张
    local = {t["t"]: prefix + t["name"] for t in tabs}
    for t in tabs:
        if (prefix + t["name"]).lower() not in existing:
            existing.add((prefix + t["name"]).lower())
            exported.add(t["t"])
    try:
        declared, folded = ro.foreign_keys(cols)
    except PermissionError:
        raise
    except Exception as exc:                           # 账号没有权限或引擎不支持:外键只是补充依据,不中断抽样,但要报告
        declared, folded, stats["foreign_keys_error"] = [], set(), type(exc).__name__
    keys = _local_keys(declared, by, exported, ro.folds_names)
    # 源库按不区分大小写的规则比较的外键列,本地也这样比较;否则 c001 引用 C001 会被当成孤儿,连接时也连不上
    nocase = {(table, c) for child, group in keys.items() for child_cols, parent, parent_cols in group
              for table, cols in ((child, child_cols), (parent, parent_cols)) for c in cols if (table, c.lower()) in folded}
    for i, t in enumerate(tabs, 1):
        name = local[t["t"]]
        if t["t"] not in exported:                     # 多库合并时前缀相同,或源库表名只差大小写:跳过并记录,不中断整批
            stats["failed"].append({"table": name, "error": "duplicate_name"})
            continue
        cs = by[t["t"]]
        for c in clashing.get(t["t"], []):
            stats["failed"].append({"table": f"{name}.{c['c']}", "error": "duplicate_column"})
        keep = [c for c in cs if not ro.skipped(c["ty"])]
        pk = [c["c"] for c in cs + clashing.get(t["t"], []) if c["k"] == "PRI"]
        ddl = ", ".join(f"{_qi(c['c'])} {ro.affinity(c['ty'])}" + (" COLLATE NOCASE" if (t["t"], c["c"]) in nocase else "") for c in cs)
        if pk and set(pk).issubset(c["c"] for c in keep):
            ddl += ", PRIMARY KEY (" + ", ".join(_qi(p) for p in pk) + ")"
        for child_cols, parent, parent_cols in keys.get(t["t"], []):
            ddl += (f", FOREIGN KEY ({', '.join(map(_qi, child_cols))}) REFERENCES "
                    f"{_qi(local[parent])} ({', '.join(map(_qi, parent_cols))})")
            stats["foreign_keys"] += 1
        dst.execute(f"CREATE TABLE {_qi(name)} ({ddl})")
        est = int(t["n"] or 0)
        dst.execute("INSERT INTO _dm_tables (table_name, source_table, comment, rows_est) VALUES (?,?,?,?)",
                    (name, t["source"], t["c"] or "", est))
        dst.executemany("INSERT INTO _dm_columns VALUES (?,?,?,?)",
                        [(name, c["c"], c["ty"], c["cm"] or "") for c in cs])
        coverage = FAILED                              # 没有可导出的列、读取出错时都没有取到数据
        if keep:
            sql = f"SELECT {', '.join(ro.quote(c['c']) for c in keep)} FROM {t['from']}"
            order = (" ORDER BY " + ", ".join(f"{ro.quote(p)} DESC" for p in pk)) if pk else ""
            cap = int(sample_rows) if est > full else int(full)
            sql += f"{order} LIMIT {cap + 1}"              # 多取一行,只用来判断后面还有没有
            try:
                rows = ro.q(sql)
                more = len(rows) > cap
                rows = rows[:cap]
                if more:                                 # est <= full 时是估计行数偏小,全量导出触顶
                    stats["sampled" if est > full else "truncated"].append(name)
                stored = 0
                if rows:
                    names = [c["c"] for c in keep]
                    inserted = dst.executemany(
                        f"INSERT OR IGNORE INTO {_qi(name)} ({', '.join(_qi(n) for n in names)}) "
                        f"VALUES ({', '.join('?' * len(names))})",
                        [tuple(_conv(r[n]) for n in names) for r in rows])
                    stored = inserted.rowcount
                    stats["rows"] += stored
                coverage = TRUNCATED if more or stored < len(rows) or t.get("filtered") else COMPLETE
            except PermissionError:
                raise
            except Exception as exc:
                stats["failed"].append({"table": name, "error": type(exc).__name__})
        dst.execute(f"UPDATE _dm_tables SET coverage=?, rows_local=(SELECT COUNT(*) FROM {_qi(name)}) WHERE table_name=?",
                    (coverage, name))
        dst.commit()
        stats["tables"] += 1
        if progress:
            progress(i, len(tabs), name)
    stats["seconds"] = round(time.time() - stats.pop("started"), 1)
    return stats


def _inferred(local, est):
    """旧抽样库没有取全记录:按保守规则推断。恰好停在上限、估计行数明显更多、有数据却一行没取到,都不当作取全。"""
    capped = local >= FULL or local == SAMPLE
    return TRUNCATED if capped or est > local * 1.05 else COMPLETE


def incomplete_tables(con, tables=None):
    """抽样库中没有取全的表 → {表名: {"state", "local_rows", "source_rows"(源库估计行数,没有时为 None)}}。

    不是抽样库(没有 _dm_tables)时返回空字典。tables 给出时只看这些表(不分大小写)。"""
    fields = {r[1] for r in con.execute("PRAGMA table_info(_dm_tables)")}
    if not {"table_name", "rows_est"} <= fields:
        return {}
    recorded = "rows_local, coverage" if {"rows_local", "coverage"} <= fields else "NULL, NULL"
    wanted = None if tables is None else {str(t).casefold() for t in tables}
    out = {}
    for name, est, local, state in con.execute(f"SELECT table_name, rows_est, {recorded} FROM _dm_tables").fetchall():
        if wanted is not None and str(name).casefold() not in wanted:
            continue
        est = est if isinstance(est, (int, float)) else 0
        if state is None:
            try:
                local = con.execute(f"SELECT COUNT(*) FROM {_qi(name)}").fetchone()[0]
            except sqlite3.OperationalError:
                continue                               # 记录里有、库里已没有的表
            state = _inferred(local, est)
        if state != COMPLETE:
            out[name] = {"state": state, "local_rows": local, "source_rows": int(est) or None}
    return out


def coverage_text(item):
    """一张没有取全的表的说明。估计行数不大于本地行数时已知不准,不写出来。"""
    local, source, failed = item["local_rows"], item["source_rows"], item["state"] == FAILED
    parts = ["未能读取"] if failed else []
    parts.append(f"本地 {local:,} 行")
    if source and source > local:
        parts.append(f"源库约 {source:,} 行")
    elif not failed:
        parts.append("源库行数更多")
    return "，".join(parts)
