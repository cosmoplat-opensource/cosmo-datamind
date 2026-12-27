# -*- coding: utf-8 -*-
"""标准差与方差函数(DR-231)。

SQLite 没有这些函数,查询只能手写公式,容易写错,也说不清用的是总体口径还是样本口径。
这里在只读连接上补齐它们:带 _POP / _SAMP 的名称口径固定;不带后缀的 STDDEV、VARIANCE 在各数据库里口径不同,
按数据来自哪种数据库取相同的口径,不清楚来源时按样本口径。
"""
import math
import re
import sqlite3

# 不带后缀的函数名按总体口径计算的数据库;其余(PostgreSQL、Oracle、Spark、DuckDB 等)按样本口径
POPULATION_DIALECTS = frozenset({"mysql", "mariadb", "doris", "starrocks", "hive"})
DIALECTS = POPULATION_DIALECTS | {"sqlite", "postgres", "oracle", "spark", "duckdb"}
PLAIN = ("STDDEV", "STD", "VARIANCE")
FIXED = {"STDDEV_POP": (True, True), "VAR_POP": (False, True), "VARIANCE_POP": (False, True),
         "STDDEV_SAMP": (True, False), "VAR_SAMP": (False, False), "VARIANCE_SAMP": (False, False)}   # 名称 → (开方, 总体口径)
NAMES = (*PLAIN, *FIXED)
_CALL = re.compile(r"\b(%s)\s*\(" % "|".join(sorted(NAMES, key=len, reverse=True)), re.I)
_ASKED = re.compile(r"标准差|方差|离散程度|变异系数|离散系数|\bstd\b|\bstd\s?dev\w*|\bstandard deviations?\b|\bvariances?\b|"
                    r"\bcoefficients? of variation\b", re.I)


class _Spread:
    """逐个取值累计均值与离差平方和;窗口移动时可以减去离开的取值。"""
    root = population = False

    def __init__(self):
        self.n, self.mean, self.m2 = 0, 0.0, 0.0

    @staticmethod
    def _number(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return 0.0                       # 与 SQLite 的 SUM、AVG 一致:不是数字的文本按 0

    def step(self, x):
        if x is None:
            return
        x = self._number(x)
        self.n += 1
        d = x - self.mean
        self.mean += d / self.n
        self.m2 += d * (x - self.mean)

    def inverse(self, x):
        if x is None:
            return
        if self.n <= 1:
            self.n, self.mean, self.m2 = 0, 0.0, 0.0
            return
        x = self._number(x)
        d = x - self.mean
        self.n -= 1
        self.mean -= d / self.n
        self.m2 = max(0.0, self.m2 - d * (x - self.mean))

    def value(self):
        below = self.n if self.population else self.n - 1
        if below <= 0:
            return None
        var = self.m2 / below
        return math.sqrt(var) if self.root else var

    finalize = value


def _function(root, population):
    return type("Spread", (_Spread,), {"root": root, "population": population})


def is_population(dialect):
    return str(dialect or "").lower() in POPULATION_DIALECTS


def install(con, dialect=None):
    """在一条连接上登记这些函数。Python 3.10 没有窗口函数接口,只登记普通聚合。"""
    pop = is_population(dialect)
    table = {"STDDEV": (True, pop), "STD": (True, pop), "VARIANCE": (False, pop), **FIXED}
    for name, spec in table.items():
        fn = _function(*spec)
        try:
            con.create_window_function(name, 1, fn)
        except (AttributeError, sqlite3.NotSupportedError):
            con.create_aggregate(name, 1, fn)
    return con


def asked(question):
    """问题问到离散程度。"""
    return bool(_ASKED.search(question or ""))


def guidance(question, dialect=None):
    """问到标准差、方差时补进规划提示的一句话;没问到时不加,不影响其他问题。"""
    if not asked(question):
        return ""
    kind = "总体口径" if is_population(dialect) else "样本口径"
    return (f"\n标准差和方差直接用函数,不要手写公式:STDDEV(x)、VARIANCE(x) 按{kind}计算;"
            "问题写明总体或样本口径时用 STDDEV_POP、VAR_POP 或 STDDEV_SAMP、VAR_SAMP。")


def used(sql):
    """语句里用到的这些函数名(大写)。字符串和注释里的不算。"""
    code = re.sub(r"'(?:[^']|'')*'|--[^\n]*|/\*.*?\*/", " ", sql or "", flags=re.S)
    return {m.group(1).upper() for m in _CALL.finditer(code)}


def note(sqls, dialect=None, english=False):
    """答案里写明口径。同时用到两种口径时两种都写。"""
    names = set().union(*(used(s) for s in sqls)) if sqls else set()
    pops = {FIXED[n][1] if n in FIXED else is_population(dialect) for n in names}
    if not pops:
        return ""
    if english:
        kinds = [t for p, t in ((True, "population (divide by n)"), (False, "sample (divide by n - 1)")) if p in pops]
        return "[Statistics] Standard deviation and variance use the " + " and ".join(kinds) + " formula."
    kinds = [t for p, t in ((True, "总体口径(除以 n)"), (False, "样本口径(除以 n-1)")) if p in pops]
    return "【统计口径】标准差和方差按" + "、".join(kinds) + "计算。"
