# -*- coding: utf-8 -*-
"""给模型漏写引号的表名、列名补上引号(DR-235)。

以数字开头、带括号或空格的名称必须加引号,否则语句无法解析。这里只认当前库里实际存在的名称,
只在原语句不能准备、补上引号后能准备时才改;能运行的语句一律保持原样。
"""
import re
import sqlite3

_PLAIN = re.compile(r"[A-Za-z_\u0080-\U0010ffff][\w$\u0080-\U0010ffff]*")
_SKIP = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`[^`]*`|\[[^\]]*\]|--[^\n]*|/\*.*?\*/", re.S)
MAX_TABLES = 2000


def special_names(con):
    """库里必须加引号才能引用的表名和列名。"""
    names = set()
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view') LIMIT ?", (MAX_TABLES,)).fetchall():
        quoted = str(table).replace('"', '""')
        names.add(str(table))
        names.update(str(r[1]) for r in con.execute(f'PRAGMA table_info("{quoted}")'))
    return {n for n in names if n and not _PLAIN.fullmatch(n)}


def quote_names(sql, names):
    """在字符串、注释和已有引号之外,给这些名称加上双引号。较长的名称优先。"""
    if not names:
        return sql
    word = re.compile(r"(?<![\w$])(?:%s)(?![\w$])" % "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)), re.I)
    out, pos = [], 0
    for m in [*_SKIP.finditer(sql), None]:
        end = m.start() if m else len(sql)
        out.append(word.sub(lambda w: '"' + w.group(0).replace('"', '""') + '"', sql[pos:end]))
        if m:
            out.append(m.group(0))
            pos = m.end()
    return "".join(out)


def _prepares(con, sql):
    try:
        con.execute("EXPLAIN " + sql).fetchone()
        return True
    except (sqlite3.Error, ValueError):
        return False


def repair(con, sql):
    """con 是只读连接。返回可以准备的语句;补引号也无济于事时返回原语句。"""
    if not sql or _prepares(con, sql):
        return sql
    fixed = quote_names(sql, special_names(con))
    return fixed if fixed != sql and _prepares(con, fixed) else sql
