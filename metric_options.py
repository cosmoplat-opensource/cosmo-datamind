# -*- coding: utf-8 -*-
"""指标选项(DR-249):把本体登记的指标和可用的分组变成可以点选的选项,把一句话对应到这些选项,再按选择编译 SQL。

- 选项全部来自本体、登记的指标和数据本身,这里不认识任何具体的表名、指标名或业务词。
- 不调用模型。一句话里有对不上的词,或者缺了要统计的数,就返回可以点选的内容,不猜、不丢掉条件。
- 分组只用本体里已验证的关系,计算由 ``metric_contract.compile_sql`` 编译。本模块不执行查询,
  编译结果交给问数流程,同样要过本体校验、数据质量规则和取数依据记录。专业版与简易版共用。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from typing import Any

import ir_shape
import metric_choice
import metric_contract
import question_text
import translate_cn
from srv_context import ro_connect

GRAINS = ("month", "quarter", "year", "day")
AGGS = ("sum", "avg", "max", "min", "count_distinct")
MAX_GROUPS = 50            # 取值更多的列不当作分组
MAX_SPLIT = 12             # 登记指标时,取值不超过这么多的列才提供“只算其中一部分”
ROW_LIMIT = 1000
CACHE_SIZE = 4000
PREFIX = "custom."
SCALES = {"万": 1e4, "亿": 1e8}
_KEY = re.compile(r"(?:^|_)(?:id|code|no|key|sn|uuid)$|(?:[a-z])Id$|(?:编号|编码|代码|序号|单号|号)$", re.I)
_DATE = re.compile(r"\d{4}-\d{2}(?:-\d{2}(?:[ T].*)?)?\Z")
_NOTE = re.compile(r"\s*[（(][^（）()]*[）)]$")          # 字段说明末尾括号里的取值列表,不放进叫法
_CACHE: dict = {}


def _q(name):
    return '"' + str(name).replace('"', '""') + '"'


def _cached(db, key, read):
    """同一个库文件没有变化时,列的取值情况只读一次。"""
    try:
        at = os.stat(db)
        stamp = (os.path.realpath(db), at.st_mtime_ns, at.st_size, key)
    except OSError:
        return read()
    if stamp not in _CACHE:
        if len(_CACHE) >= CACHE_SIZE:
            _CACHE.clear()
        _CACHE[stamp] = read()
    return _CACHE[stamp]


def _profile(con, db, table, col):
    """一列的概况:至多 MAX_GROUPS+1 个取值、是不是 ISO 日期、是不是数值。"""
    def read():
        t, c = _q(table), _q(col)
        values = [r[0] for r in con.execute(f"SELECT DISTINCT {c} FROM {t} WHERE {c} IS NOT NULL LIMIT {MAX_GROUPS + 1}")]

        def every(bad):                                  # 前面的取值都符合时,再确认整列没有例外
            return not con.execute(f"SELECT 1 FROM {t} WHERE {c} IS NOT NULL AND {bad} LIMIT 1").fetchone()
        return {"values": values,
                "date": bool(values) and all(isinstance(v, str) and _DATE.match(v) for v in values)
                and every(f"{c} NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]*'"),
                "number": bool(values) and all(isinstance(v, (int, float)) for v in values) and every(f"typeof({c}) NOT IN ('integer','real')")}
    return _cached(db, ("col", table, col), read)


class Names:
    """表和列给人看的叫法,以及一句话里可以用来指它们的词。有登记的中文名就用;否则用原名,不替使用者改名。"""

    def __init__(self, ir, english):
        self.english = english
        self.objects: dict[str, tuple] = {}
        for i, o in enumerate((ir or {}).get("objects") or []):
            table = ir_shape.single_table(o) if isinstance(o, dict) else ""
            if table:
                self.objects.setdefault(table.lower(), (o.get("id") or o.get("name") or f"o{i}", o, table))
        raw = [t for _k, o, t in self.objects.values() if not self._fits(o.get("cn"), t)]
        shared = os.path.commonprefix(raw)
        self.prefix = shared[:shared.rfind("_") + 1] if len(raw) > 1 and "_" in shared else ""

    def _fits(self, cn, raw):
        return bool(cn) and cn != raw and (not self.english or cn.isascii())

    def table(self, table):
        _key, o, _t = self.objects.get(str(table).lower(), ("", {}, table))
        if self._fits(o.get("cn"), table):
            return ir_shape.strip_cn_suffix(o["cn"])
        return table[len(self.prefix):] or table

    def _attr(self, table, col):
        _key, o, _t = self.objects.get(str(table).lower(), ("", {}, table))
        return next((a for a in o.get("attrs") or [] if a.get("col") == col), {})

    def col(self, table, col):
        cn = self._attr(table, col).get("cn")
        return (_NOTE.sub("", cn) or cn) if self._fits(cn, col) else str(col)

    def table_words(self, table):
        _key, o, _t = self.objects.get(str(table).lower(), ("", {}, table))
        short = table[len(self.prefix):]
        return _words([self.table(table), short, *ir_shape.name_variants(o), translate_cn.tr_table(table), *_translated(short)])

    def col_words(self, table, col):
        return _words([self.col(table, col), col, str(col).replace("_", " "), *_translated(col)])


def _translated(name):
    """英文名的中文叫法,只用来听懂问题,不显示。复数按单数查。"""
    return [translate_cn.tr_col(name), translate_cn.tr_col(re.sub(r"ies$", "y", name) if name.endswith("ies") else re.sub(r"s$", "", name))]


def _words(names):
    return list(dict.fromkeys(str(n).strip() for n in names if n and len(str(n).strip()) >= 2))


def _keys(ir):
    """参与表间关系的列:它们是编号,不拿来求和或分组。"""
    out = set()
    tables: dict[str, str] = {}
    for i, o in enumerate((ir or {}).get("objects") or []):
        for name in (o.get("id"), o.get("name"), f"o{i}"):
            if name:
                tables.setdefault(name, ir_shape.single_table(o) or "")
    for r in ir_shape.bound_relations(ir):
        s, t, _role = ir_shape.rel_id(r)
        ev = r.get("evidence") or {}
        out |= {(tables.get(s, "").lower(), ev.get("child_key")), (tables.get(t, "").lower(), ev.get("parent_key"))}
    return out


def _columns(con, table):
    return [(r[1], r[5]) for r in con.execute(f"PRAGMA table_info({_q(table)})")]


def _own_kinds(con, db, table, keys):
    """一张表里哪些列可以分组、哪些是日期、哪些是可计算的数。"""
    groups, dates, numbers = [], [], []
    for col, pk in _columns(con, table):
        if not metric_contract._ident(col):
            continue
        p = _profile(con, db, table, col)
        if p["date"]:
            dates.append(col)
        elif pk or (table.lower(), col) in keys or _KEY.search(col):
            continue
        elif p["number"]:
            numbers.append(col)
        elif 2 <= len(p["values"]) <= MAX_GROUPS:
            groups.append(col)
    return groups, dates, numbers


def _label_column(con, table, names):
    """一个对象显示哪一列:登记为名称的列,或列名、叫法表明是名称的列。"""
    cols = [c for c, _pk in _columns(con, table)]
    _key, o, _t = names.objects.get(table.lower(), ("", {}, table))
    named = [a["col"] for a in o.get("attrs") or [] if a.get("col") in cols and str(a.get("role") or "").lower() in ("name", "label")]
    named += [c for c in cols if re.search(r"(?:^|_)(?:name|title|nm)$|name$", c, re.I)
              or str(names._attr(table, c).get("cn") or "").endswith("名称") or str(c).endswith(("名称", "姓名"))]
    return named[0] if named else ""


def _dimensions(con, db, contract, ir, names, keys) -> list[dict[str, Any]]:
    """这个指标可以按什么分:时间、本表的分类列、关联对象,以及关联对象的分类列。"""
    en, out = names.english, []  # type: bool, list[dict[str, Any]]
    if (contract.get("time") or {}).get("col") and contract["measure"]["agg"] != "period_end":
        labels = {"month": "月份", "quarter": "季度", "year": "年份", "day": "日期"}
        out += [{"id": f"time:{g}", "label": g.capitalize() if en else labels[g], "words": []} for g in GRAINS]
    table = contract["table"]
    for col in _own_kinds(con, db, table, keys)[0]:
        out.append({"id": f"col:{col}", "label": names.col(table, col), "words": names.col_words(table, col), "col": col})
    if contract["measure"]["agg"] == "period_end":
        return [d for d in out if d["id"].startswith("time")]
    for key, entry in metric_contract.dimension_paths(contract, ir).items():
        if entry.get("problem"):
            continue
        parent = entry["table"]
        if not _columns(con, parent):                    # 表已删除,本体还没有更新
            continue
        shown = _label_column(con, parent, names) or entry["path"][-1]["parent_key"]
        out.append({"id": f"obj:{key}", "label": names.table(parent), "words": names.table_words(parent), "entry": entry, "col": shown})
        for col in _own_kinds(con, db, parent, keys)[0]:
            if col != shown:
                out.append({"id": f"obj:{key}:{col}", "label": f"{names.table(parent)} {names.col(parent, col)}" if en else
                            f"{names.table(parent)}{' ' if names.table(parent)[-1:].isascii() else ''}的{' ' if names.col(parent, col)[:1].isascii() else ''}{names.col(parent, col)}",
                            "words": _words([*(f"{t}{link}{w}" for t in names.table_words(parent) for w in names.col_words(parent, col) for link in ("的", "", " ")), *names.col_words(parent, col)]),
                            "entry": entry, "col": col, "merge": True})
    return out


def _counts(con, db, ir, names):
    """“有多少个某某”不需要登记指标:数行数没有第二种算法。"""
    out = []
    for _key, _o, table in names.objects.values():
        dates = _own_kinds(con, db, table, set())[1]
        label = names.table(table)
        out.append({"id": f"count:{table}", "name": f"Number of {label}" if names.english else f"{label}{' ' if label[-1:].isascii() else ''}数",
                    "table": table, "measure": {"col": "", "agg": "count"},
                    **({"time": {"col": dates[0], "grain": "month"}} if len(dates) == 1 else {})})
    return out


def contracts(db, ir, names):
    """可以统计的数:登记的指标在前,各表的数量在后。来源列已不存在的不列出。"""
    with closing(ro_connect(db)) as con:
        tables = {r[0].lower() for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        pairs = [(raw, c) for raw, c in metric_contract.registered(ir)
                 if not metric_contract.suspension(raw) and not metric_contract.schema_missing(db, c, connection=con)]
        for raw in _counts(con, db, ir, names):
            if raw["table"].lower() in tables:
                pairs.append((raw, metric_contract.normalize(raw)))
    return pairs


def _col_text(names, table, col):
    return f"“{names.col(table, col)}”"


def explain(contract, names):
    """一句话说明这个数怎么来的。"""
    en, m, t = names.english, contract["measure"], contract["table"]
    agg = m.get("agg")
    table, col = f"“{names.table(t)}”", _col_text(names, t, m.get("col")) if m.get("col") else ""
    if agg == "ratio":
        below = _col_text(names, t, m.get("denominator"))
        text = f"Total {col} ÷ total {below} in {table}" if en else f"{table}里{col}的合计 ÷ {below}的合计"
    elif agg == "formula":
        text = f"{contract.get('formula')} ({table})" if en else f"{contract.get('formula')}（来自{table}）"
    elif agg == "period_end":
        text = metric_contract.describe_en(contract) if en else metric_contract.describe(contract)
        return f"{text} ({table})" if en else f"{text}（来自{table}）"
    elif en:
        text = {"sum": f"Adds up {col}", "avg": f"Averages {col}", "max": f"Takes the largest {col}", "min": f"Takes the smallest {col}",
                "count_distinct": f"Counts the different values of {col}", "count": "Counts the rows"}[agg] + f" in {table}"
    else:
        text = {"sum": f"把{table}里的{col}加起来", "avg": f"求{table}里{col}的平均值", "max": f"取{table}里{col}的最大值",
                "min": f"取{table}里{col}的最小值", "count_distinct": f"数{table}里有多少个不同的{col}", "count": f"数{table}有多少行"}[agg]
    limits = [_filter_text(f, names, t) for f in contract.get("filters") or []]
    if limits:
        text += (", only where " + " and ".join(limits)) if en else "，只算" + "、".join(limits) + "的行"
    return text


def _filter_text(f, names, table):
    en, col, op, v = names.english, _col_text(names, table, f["col"]), f.get("op") or "=", f.get("value")
    values = (" or " if en else "或").join(map(str, v)) if isinstance(v, list) else v
    if op in ("is_null", "not_null"):
        return f"{col} is {'not ' if op == 'not_null' else ''}empty" if en else f"{col}{'不' if op == 'not_null' else ''}为空"
    if op in ("=", "in"):
        return f"{col} is {values}" if en else f"{col}是{values}"
    if op in ("!=", "not_in"):
        return f"{col} is not {values}" if en else f"{col}不是{values}"
    return f"{col} {op} {values}"


def _span(con, contract):
    """数据覆盖的起止日期。"""
    col = (contract.get("time") or {}).get("col")
    if not col:
        return None
    lo, hi = con.execute(f"SELECT MIN(substr({_q(col)},1,10)), MAX(substr({_q(col)},1,10)) FROM {_q(contract['table'])} "
                         f"WHERE {_q(col)} IS NOT NULL AND {_q(col)} <> ''").fetchone()
    return [lo, hi] if lo and hi else None


def catalog(db, ir, english=False):
    """点选界面需要的全部选项。"""
    names, keys = Names(ir, english), _keys(ir)
    out = []
    pairs = contracts(db, ir, names)
    with closing(ro_connect(db)) as con:
        for raw, c in pairs:
            scopes = metric_choice._scopes(raw)
            out.append({"id": c["id"], "name": c["name"], "unit": c.get("unit") or "", "count": c["id"].startswith("count:"),
                        "how": explain(c, names), "own": c["id"].startswith(PREFIX), "range": _cached(db, ("span", c["table"], (c.get("time") or {}).get("col")), lambda c=c: _span(con, c)),
                        "scopes": [{"name": s["name"], "default": bool(s.get("default"))} for s in scopes],
                        "dims": [{"id": d["id"], "label": d["label"]} for d in _dimensions(con, db, c, ir, names, keys)]})
    return out


# ── 一句话 → 选项 ────────────────────────────────────────────────────
_GRAIN_WORDS = (("day", r"(?:按|每|逐|各)(?:天|日)|\bdaily\b|\b(?:by|per|each)\s+(?:day|date)\b"),
                ("month", r"(?:按|每个?|逐|各个?)月份?|月度|哪个月|" + question_text.MONTHLY_EN + r"|\bwhich month\b"),
                ("quarter", r"(?:按|每个?|逐|各个?)季度?|哪个季度|\bquarterly\b|\b(?:by|per|each|which)\s+quarter\b"),
                ("year", r"(?:按|每|逐|各)年份?|年度|哪一?年|\b(?:yearly|annual(?:ly)?)\b|\b(?:by|per|each|which)\s+year\b"))
_SINGLE = re.compile(r"(?:哪|那)一?(?:个|家|位|条|台|种|款)(?!些)|(?:是|叫)(?:谁|什么名字)|\bwhich (?!\w+s\b)", re.I)
_LOW = re.compile(r"最(?:低|少|差|小)的?|倒数|\b(?:lowest|least|smallest|worst|fewest|bottom)\b", re.I)
_HIGH = re.compile(r"排名|排行榜?|名次|最(?:高|多|大|好)的?|" + question_text.RANK_EN, re.I)
_TOP = re.compile(r"(?:前|后|top|bottom)\s*(\d{1,3})(?:名|位|个|条)?|(?:前|后)([一二三四五六七八九十])(?:名|位|个)?", re.I)
# 要带量词才是问个数:「库存还有多少」问的是数量,数行数会答错
_HOW_MANY = re.compile(r"(?:多少|几)(?:个|位|条|张|家|笔|种|名|台|件)|\bhow many\b|\bnumber of\b|\bcount(?: of)?\b", re.I)
_FILL = re.compile(r"请问|请|帮我|我想|想要|想|要|查询|查看|查一下|看一下|看看|查|看|统计|汇总|合计|总共|一共|总|展示|显示|列出|分析|计算|对比|比较|"
                   r"如何|怎么样|是多少|多少|哪一?个|哪些|哪|什么|情况|数据|分别|一下|按照?|根据|每个?|各个?|是|有|的|了|呢|吗|在|从|与|和|及|卖得|做得|"
                   r"\bwhich\b|\bby\b|\bper\b|\beach\b|\bin\b|\bthere\b|\bsells?\b|\bsold\b|[，、,。.？?！!:：\s]|" + question_text.FILLER_EN, re.I)
_CN_DIGIT = {c: i for i, c in enumerate("一二三四五六七八九十", 1)}


def _take(pattern, text):
    hit = re.search(pattern, text, re.I) if isinstance(pattern, str) else pattern.search(text)
    return (hit, text[:hit.start()] + "\0" + text[hit.end():]) if hit else (None, text)


def _month_back(day, n):
    y, m = divmod(day.year * 12 + day.month - 1 - n, 12)
    return f"{y}-{m + 1:02d}"


_PART = re.compile(r"(\d{4}|今|本|去|上)年度?的?(?:(上|下)半年|第?([一二三四1-4])季度)(?!至|到|~|～|比)|\b(?:(first|second) half|Q([1-4])) (?:of )?(\d{4})\b", re.I)


def _period(text, today):
    """写明的或相对今天的期间 → ([起, 止], 剩下的文字)。起晚于止时为 False。"""
    part, rest = _take(_PART, text)
    if part:                                                    # 「2026年上半年」「去年第三季度」
        year = part[1] or part[6]
        year = year if year.isdigit() else str(today.year - (year in "去上"))
        if part[2] or part[4]:
            first, size = (1 if part[2] == "上" or (part[4] or "").lower() == "first" else 7), 6
        else:
            n = part[3] or part[5]
            first, size = 3 * ("一二三四".find(n) + 1 or int(n)) - 2, 3
        return [f"{year}-{first:02d}", f"{year}-{first + size - 1:02d}"], rest
    for pattern, span in ((r"上个?月|\blast month\b", [_month_back(today, 1)] * 2), (r"这个月|本月|当月|\bthis month\b", [_month_back(today, 0)] * 2),
                          (r"今年|本年度?|\bthis year\b", [str(today.year)] * 2), (r"去年|上一?年度?|\blast year\b", [str(today.year - 1)] * 2)):
        hit, rest = _take(pattern, text)
        if hit:
            month = re.match(r"\0(1[0-2]|0?[1-9])月份?", rest[hit.start():])
            if month and len(span[0]) == 4:                     # 「今年3月」
                at = hit.start()
                return [f"{span[0]}-{int(month[1]):02d}"] * 2, rest[:at] + rest[at + month.end():]
            return span, rest
    span, rest = question_text.period_span(text, years=True)
    return (list(span) if span else span), rest


def _find(words, text):
    """最长的一个词在文字里的位置。"""
    for w in sorted(words, key=len, reverse=True):
        hit = question_text.term(w).search(text)
        if hit:
            return hit
    return None


def _narrower(con, dim, owners, value):
    """同一对象的几列都有这个取值(省份和城市都叫「上海」):按哪一列筛选得到的记录不同时,不能替使用者选。"""
    table = _q(dim["entry"]["table"])
    return any(con.execute(f"SELECT 1 FROM {table} WHERE ({_q(dim['col'])} = ?) IS NOT ({_q(o['col'])} = ?) LIMIT 1", (value, value)).fetchone()
               for o in owners if o["col"] != dim["col"])


def _linked(con, dims, text, rest, named):
    """关联对象的取值(「广东客户的」「合金线的」)→ ([{"dim","value"}], 剩下的文字)。
    取值到关联表里查,不限个数。同一个词在几个对象里都有时,取问题里点了名的那个;仍不唯一就不认,留给使用者说明。"""
    found: dict[str, list] = {}
    for d in dims:
        table, col = _q(d["entry"]["table"]), _q(d["col"])
        for (v,) in con.execute(f"SELECT DISTINCT {col} FROM {table} WHERE typeof({col}) = 'text' AND length({col}) >= 2 AND instr(lower(?), lower({col})) > 0 LIMIT 20", (rest,)):
            if not re.fullmatch(r"[\d.:\-/ ]+", v):
                found.setdefault(v, []).append(d)
    out = []
    for v in sorted(found, key=len, reverse=True):
        hit = question_text.term(v).search(rest)
        if not hit:
            continue
        owners = found[v]
        if len(owners) > 1:
            owners = [d for d in owners if any(w in text for w in named(d["entry"]["table"]))]
        if len({d["entry"]["table"] for d in owners}) == 1 and len({str(d["entry"]["path"]) for d in owners}) == 1:
            owners = [d for d in owners if not _narrower(con, d, owners, v)][:1]
        if len(owners) != 1:
            continue
        tail = rest[hit.end():]
        cut = next((n for n in (2, 1) if len(tail) >= n and "\0" not in tail[:n] and any(tail[:n] in w for w in owners[0]["words"])), 0)    # 「广东省」的「省」是「所在省份」的一部分
        tail = tail[cut:]
        owner = max((w for w in named(owners[0]["entry"]["table"]) if tail.startswith(w)), key=len, default="")     # 「广东客户按月的销售额」:客户说明取值属于谁
        rest = rest[:hit.start()] + "\0" + tail[len(owner):]
        out.append({"dim": owners[0]["id"], "value": v})
    return out, rest


def _covered(rest, raw, contract, names, said, dim, by, out):
    """去掉已经由所选指标和分组表达了的文字:指标所在对象的名称、分组的重复说法、与指标一致的单位、表示全部的词。
    只去掉意思没有变化的部分;可能是条件的词原样留下,由调用方说明没有对上。"""
    own = sorted(names.table_words(contract["table"]), key=len, reverse=True)
    for w in own:                                               # 「销售订单总金额」认出「订单总金额」后剩下「销售」
        for k in range(len(w) - 1, 0, -1):
            if any(s.startswith(w[k:]) for s in said):
                rest = rest.replace(w[:k] + "\0", "\0")
        rest = re.sub(rf"以?{question_text.term(w).pattern}(?:明细)?(?:记录|数据)?(?:为准)?", "\0", rest, flags=re.I)
    rest = re.sub(r"(?<=\0)(?:明细)?(?:记录|数据)", "\0", rest)
    for w in sorted((dim or {}).get("words") or [], key=len, reverse=True):
        rest = question_text.term(w).sub("\0", rest)
    if dim:
        label = "\n".join(dim["words"])
        rest = re.sub(r"(?<=\0)的?(?:名称|名字)", "\0", rest)
        rest = re.sub(r"(各个?|每个?)([^\0的]{1,8})(?=的|\0)", lambda m: "\0" if m[2] in label else m[0], rest)
    if contract.get("unit"):
        scaled = re.search(rf"(?:多少|几|单位是?为?|以|按)({'|'.join(SCALES)}){re.escape(contract['unit'])}(?![\u4e00-\u9fffA-Za-z])", rest)
        if scaled and contract["unit"] != "%" and contract["measure"]["agg"] != "period_end":
            out["scale"] = scaled[1]                            # 「多少万元」:按登记单位换算
            rest = rest[:scaled.start()] + "\0" + rest[scaled.end():]
        rest = re.sub(rf"(?:多少|几){re.escape(contract['unit'])}(?![\u4e00-\u9fffA-Za-z])", "\0", rest)
    default = next((s for s in metric_choice._scopes(raw) if s.get("default")), None)
    if not metric_choice._scopes(raw) or default and not default.get("filters"):
        rest = re.sub(r"全部|所有", "\0", rest)
    if not str(by or "").startswith("time:"):                   # 按时间分时「累计」是逐期累加,不能去掉
        rest = re.sub(r"累计", "\0", rest)
    if out["top"] == 1:
        rest = re.sub(r"是?谁", "\0", rest)
    return re.sub(r"(?:系统|数据库|库)(?:里|中)|叫什么(?:名字)?|什么名字|各(?:是|有|为)|目前|现在", "\0", rest)


def understand(db, ir, text, english=False, today=None):
    """一句话 → {"metric","by","period","rank","top","where","choices","unknown"}。没有认出的部分写在 unknown,不丢掉。"""
    names, keys = Names(ir, english), _keys(ir)
    rest = whole = question_text.squeeze(question_text.canonical(text or ""))
    out: dict[str, Any] = {"metric": None, "by": None, "period": None, "rank": None, "top": None, "where": [], "scope": None, "choices": [], "unknown": []}
    pairs = contracts(db, ir, names)
    named = [(raw, c) for raw, c in pairs if not c["id"].startswith("count:")]
    terms = [(w, c["id"]) for _raw, c in pairs for w in _words([c["name"], *(c.get("synonyms") or [])])]
    families: dict[str, list] = {}
    for raw, c in named:
        for w in metric_choice._family(raw):
            families.setdefault(w, []).append(c["id"])
    hits: list[str] = []
    said: list[str] = []
    for tried in (rest, rest.replace("的", "")):                # 「订单的总金额」与「订单总金额」是同一个说法
        for word in sorted({w for w, _i in terms} | set(families), key=lambda w: (-len(w), w)):      # 等长的词也要有固定顺序,否则同一问题时答时不答
            hit = question_text.term(word).search(tried)
            if hit:
                tried = tried[:hit.start()] + "\0" + tried[hit.end():]
                said.append(word)
                exact = [c["id"] for _raw, c in pairs if c["name"] == word]
                hits += exact or [i for w, i in terms if w == word] or families[word]
        if hits:
            rest = tried
            break
    hits = list(dict.fromkeys(hits))
    out["period"], rest = _period(rest, today or datetime.date.today())
    top, rest = _take(_TOP, rest)
    if top:
        out["top"] = int(top[1]) if top[1] else _CN_DIGIT[top[2]]
        out["rank"] = "asc" if re.match(r"后|bottom", top[0], re.I) else "desc"
    single = _SINGLE.search(rest) is not None
    for pattern, order in ((_LOW, "asc"), (_HIGH, "desc")):
        hit, rest = _take(pattern, rest)
        if hit:
            out["rank"] = order
    many = None
    if not hits:
        many, _ = _take(_HOW_MANY, rest)
        if many:
            found = sorted(((m, c) for _raw, c in pairs if c["id"].startswith("count:")
                            if (m := _find(names.table_words(c["table"]), rest))), key=lambda x: -len(x[0][0]))
            if found:
                hit, c = found[0]
                same = [x["id"] for m, x in found if m.span() == hit.span()]
                rest = rest[:hit.start()] + "\0" + rest[hit.end():]
                _, rest = _take(_HOW_MANY, rest)
                hits = same
    out["metric"], out["choices"] = (hits[0], []) if len(hits) == 1 else (None, hits)
    for grain, words in _GRAIN_WORDS:
        hit, rest = _take(words, rest)
        if hit and not out["by"]:
            out["by"] = f"time:{grain}"
    pool = [c for _raw, c in pairs if c["id"] in hits] or [c for _raw, c in named]
    with closing(ro_connect(db)) as con:
        dims: dict[str, dict] = {}
        for c in pool:
            for d in _dimensions(con, db, c, ir, names, keys):
                dims.setdefault(d["id"], {**d, "table": c["table"]})
        found_dims = sorted(((hit, d) for d in dims.values() if d["words"] and (hit := _find(d["words"], rest))),
                            key=lambda x: (-len(x[0][0]), x[1].get("merge", False)))
        if found_dims and not found_dims[0][1]["id"].startswith("col:"):       # 客户和供应商都有「所在省份」、问题又没点名时,不替使用者挑
            best = found_dims[0][0]
            if len({d["entry"]["table"] for hit, d in found_dims if hit.span() == best.span() and "entry" in d}) > 1:
                found_dims = []
        if found_dims and not out["by"]:
            hit, d = found_dims[0]
            out["by"] = d["id"]
            rest = rest[:hit.start()] + "\0" + rest[hit.end():]
        if out["metric"]:                                       # 「已付款的销售额」:取值能对上本表的一列时,作为条件
            raw, contract = next((raw, c) for raw, c in pairs if c["id"] == out["metric"])
            for s in metric_choice._scopes(raw):
                hit = _find(metric_choice._words(s), rest)
                if hit and not out["scope"]:
                    out["scope"] = s["name"]
                    rest = rest[:hit.start()] + "\0" + rest[hit.end():]
            for d in dims.values():
                if not d["id"].startswith("col:") or d["id"] == out["by"]:
                    continue
                for v in sorted((v for v in _profile(con, db, contract["table"], d["col"])["values"] if isinstance(v, str) and len(v) >= 2), key=len, reverse=True):
                    hit = question_text.term(v).search(rest)
                    if hit:
                        out["where"].append({"col": d["col"], "value": v})
                        rest = rest[:hit.start()] + "\0" + rest[hit.end():]
                        break
    if single and out["rank"] and out["by"] and not out["top"]:       # 「哪个月最高」只问一个
        out["top"] = 1
    if out["metric"]:
        raw, contract = next((raw, c) for raw, c in pairs if c["id"] == out["metric"])
        rest = _covered(rest, raw, contract, names, said, dims.get(out["by"] or ""), out["by"], out)
        linked = [d for d in dims.values() if d["id"].startswith("obj:")]
        with closing(ro_connect(db)) as con:
            values, rest = _linked(con, linked, whole, rest, names.table_words)
        out["where"] += values
        # 「广东客户的销售额」里的客户只说明取值属于谁;写了「各客户」「按客户」或排名时才是分组
        if values and str(out["by"] or "").startswith("obj:") and not out["rank"]:
            d = dims[out["by"]]
            grouped = any(re.search(rf"(?:各个?|每个?|按照?|哪些|哪个?|\b(?:by|per|each)\s){question_text.term(w).pattern}", whole, re.I) for w in d["words"])
            if not grouped and any(dims[v["dim"]]["entry"]["table"] == d["entry"]["table"] for v in values):
                out["by"] = None
    left = _FILL.sub("\0", rest)
    out["unknown"] = [w for w in left.split("\0") if w.strip()]
    return out


# ── 选项 → 结果 ──────────────────────────────────────────────────────
class Refused(ValueError):
    """选择不能计算,``message`` 直接给使用者看。"""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _next(period):
    """期间之后的第一个月:2026 → 2027-01,2026-12 → 2027-01。只写年份时 DATE 类型的列会按数字比较,所以总是写到月。"""
    y, m = map(int, period.split("-")) if "-" in period else (int(period), 12)
    return f"{y + m // 12}-{m % 12 + 1:02d}"


def _month(text):
    """请求里的年或年月,写法不对时返回 None。"""
    hit = re.fullmatch(r"(\d{4})(?:-(0[1-9]|1[0-2]))?", text, re.A) if isinstance(text, str) else None
    return None if not hit else f"{int(hit[1]):04d}-{int(hit[2]):02d}" if hit[2] else f"{int(hit[1]):04d}"


def _where(db, contract, names, keys, asked):
    """请求里的条件 → 过滤条件。列和取值都从数据里取,对不上时返回 None。"""
    out = []
    with closing(ro_connect(db)) as con:
        groups = _own_kinds(con, db, contract["table"], keys)[0]
        for w in asked:
            w = w if isinstance(w, dict) else {}
            col = next((g for g in groups if g == w.get("col")), None)
            value = next((v for v in _profile(con, db, contract["table"], col)["values"] if v == w.get("value")), None) if col else None
            if value is None:
                return None
            out.append({"col": col, "op": "=", "value": value})
    return out


def query(db, ir, pick, english=False):
    """按选择编译一条 SQL。返回 {"analysis": 问数计划中的一项, "needs_scope","scopes","pick","contract"}。"""
    def say(zh, en):
        return en if english else zh
    names, keys = Names(ir, english), _keys(ir)
    pair = next(((raw, c) for raw, c in contracts(db, ir, names) if c["id"] == pick.get("metric")), None)
    if not pair:
        raise Refused(say("这个数已经不在列表里，请重新选择。", "That number is no longer in the list. Please choose again."))
    raw, contract = pair
    scopes = metric_choice._scopes(raw)
    chosen = next((s for s in scopes if s["name"] == pick.get("scope")), None) or next((s for s in scopes if s.get("default")), None)
    if pick.get("scope") and (not chosen or chosen["name"] != pick["scope"]):
        raise Refused(say("没有这个统计范围。", "That scope is not available."))
    filters = [*(contract.get("filters") or []), *((chosen or {}).get("filters") or [])]
    asked = [w if isinstance(w, dict) else {} for w in pick.get("where") or []]
    where = _where(db, contract, names, keys, [w for w in asked if "dim" not in w])
    linked = [w for w in asked if "dim" in w]
    if where is None:
        raise Refused(say("条件不能用于计算，请重新选择。", "That condition cannot be used. Please choose again."))
    filters += where
    shown = {**contract, "filters": filters}
    span, time_col = pick.get("period"), (contract.get("time") or {}).get("col")
    title, between = [contract["name"]], None
    if span:
        span = [_month(p) for p in span] if isinstance(span, list) and len(span) == 2 else [None]
        if None in span or span[0] > span[1]:
            raise Refused(say("起止时间写反了或格式不对，请重新选择。", "The dates are reversed or not valid. Please choose again."))
        if not time_col:
            raise Refused(say(f"“{contract['name']}”没有对应的日期列，不能限定时间。", f"“{contract['name']}” has no date column, so it cannot be limited by date."))
        if pick.get("by", "") and str(pick["by"]).startswith("time:") or len(span[0]) != len(span[1]):
            filters = [*filters, {"col": time_col, "op": ">=", "value": span[0] if len(span[0]) > 4 else span[0] + "-01"}, {"col": time_col, "op": "<", "value": _next(span[1])}]
        else:                                                # 不按时间分时与内置查询写法一致,取数核对才认得出期间
            between = span
    ready = metric_contract.normalize({**contract, "filters": filters})      # 组合指标的输入已经解析好,条件对各项输入同样生效
    by, grain, dims, limit, label = pick.get("by") or "", None, [], pick.get("top"), ""
    rank = {"asc": "asc", "desc": "desc"}.get(str(pick.get("rank")))
    if pick.get("rank") and not rank or limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= ROW_LIMIT):
        raise Refused(say(f"最多看前 {ROW_LIMIT} 个。", f"You can list at most {ROW_LIMIT}."))
    times = SCALES.get(str(pick.get("scale") or ""))
    if pick.get("scale") and (not times or not contract.get("unit") or contract["unit"] == "%"):
        raise Refused(say("这个数不能换算成所选的单位。", "This number cannot be converted to that unit."))
    scale = (times, f"{contract['name']}_{pick['scale']}{contract['unit']}") if times else None
    with closing(ro_connect(db)) as con:
        if by:
            d = next((d for d in _dimensions(con, db, contract, ir, names, keys) if d["id"] == by), None)
            if not d:
                raise Refused(say(f"“{contract['name']}”不能这样分，请换一种。", f"“{contract['name']}” cannot be split that way. Please choose another."))
            label = d["label"]
            if by.startswith("time:"):
                grain = d["id"][5:]
            elif by.startswith("col:"):
                dims = [d["col"]]
            else:
                dims = [{**metric_contract.joined_dimension(d["entry"], d["col"], label), "merge": bool(d.get("merge"))}]
                problems = metric_contract.dimension_problems(db, contract, dims, connection=con)
                if problems:
                    raise Refused(say("不能这样分：", "Cannot split that way: ") + "；".join(problems[:2]))
        only = []
        for w in linked:                                 # 关联对象的取值:维度要在可用的范围里,取值要真实存在
            d = next((d for d in _dimensions(con, db, contract, ir, names, keys) if d["id"] == w.get("dim") and d["id"].startswith("obj:")), None)
            value = w.get("value")
            if not d or not isinstance(value, str) or not con.execute(f"SELECT 1 FROM {_q(d['entry']['table'])} WHERE {_q(d['col'])} = ? LIMIT 1", (value,)).fetchone():
                raise Refused(say("条件不能用于计算，请重新选择。", "That condition cannot be used. Please choose again."))
            only.append((metric_contract.joined_dimension(d["entry"], d["col"], d["label"]), value))
        covered = _span(con, contract)
    if contract["measure"]["agg"] == "period_end" and not grain:
        grain, label = "month", say("月份", "Month")
    if not grain and not dims:
        rank = limit = None
    elif dims and not rank:
        rank = "desc"                                    # 分类默认从大到小,时间默认按先后
    try:
        sql = metric_contract.compile_sql(ready, grain=grain, dimensions=dims or None, rank=rank, limit=limit, units=True, period=label if grain else "期间", only=only, between=between, scale=scale)
    except ValueError as exc:
        raise Refused(say("这样选不能计算，请换一种。", "That choice cannot be calculated. Please try another.")) from exc
    period = "" if not span else span[0] if span[0] == span[1] else say("至", " to ").join(span)
    if label:
        title.append(say(f"按{' ' if label[:1].isascii() else ''}{label}", f"by {label}"))
    title += [str(w["value"]) for w in [*where, *linked]] + ([period] if period else [])
    if limit:
        title.append(say(f"{'后' if rank == 'asc' else '前'} {limit} 个", f"{'bottom' if rank == 'asc' else 'top'} {limit}"))
    column = scale[1] if scale else metric_contract.labelled(contract["name"], contract.get("unit"))
    scope = (chosen or {}).get("name") or ""
    picked = {"metric": contract["id"], "by": by or None, "period": span, "rank": rank if limit or pick.get("rank") else None, "top": limit,
              "where": [*({"col": w["col"], "value": w["value"]} for w in where), *({"dim": w["dim"], "value": w["value"]} for w in linked)], "scope": scope or None, **({"scale": pick["scale"]} if scale else {})}
    return {"needs_scope": bool(scopes) and not chosen, "scopes": [s["name"] for s in scopes], "pick": picked, "contract": raw,
            "analysis": {"title": " · ".join(title), "sql": sql, "measures": {contract["name"]: column}, "scope": scope,
                         "contracts": [] if contract["id"].startswith("count:") else [contract["id"]],
                         "chart": {"type": "line" if grain and not rank else "bar", "x": label, "y": [column]} if label else {},
                         "explain": {"how": explain(shown, names), "range": covered, "scope": scope, "time": bool(grain), "pick": picked}}}


# ── 自己的表格:看懂了什么、可以统计什么 ─────────────────────────────
def overview(db, ir, english=False):
    """表、表之间怎么对上,以及可以登记成指标的列。"""
    names, keys = Names(ir, english), _keys(ir)
    out: dict[str, Any] = {"tables": [], "links": [], "numbers": []}
    objects = {k: t for k, _o, t in names.objects.values()}
    with closing(ro_connect(db)) as con:
        for _key, _o, table in names.objects.values():
            try:
                rows = con.execute(f"SELECT COUNT(*) FROM {_q(table)}").fetchone()[0]
            except sqlite3.Error:
                continue
            out["tables"].append({"table": table, "label": names.table(table), "rows": rows})
            groups, dates, numbers = _own_kinds(con, db, table, keys)
            splits = [{"col": g, "label": names.col(table, g), "values": sorted(map(str, _profile(con, db, table, g)["values"]))}
                      for g in groups if len(_profile(con, db, table, g)["values"]) <= MAX_SPLIT]
            if numbers:
                out["numbers"].append({"table": table, "label": names.table(table), "splits": splits,
                                       "columns": [{"col": n, "label": names.col(table, n)} for n in numbers],
                                       "dates": [{"col": d, "label": names.col(table, d)} for d in dates]})
    for r in ir_shape.bound_relations(ir):
        s, t, _role = ir_shape.rel_id(r)
        ev = r.get("evidence") or {}
        # 模型提出、还没找到连接列的关系说不出怎么对上,不列
        if s in objects and t in objects and ev.get("child_key") and ev.get("parent_key"):
            out["links"].append({"from": names.table(objects[s]), "to": names.table(objects[t]), "child": ev["child_key"], "parent": ev["parent_key"],
                                 "overlap": ev.get("overlap", r.get("overlap")), "checked": r.get("status") == "verified"})
    return out


def definition(db, ir, body, english=False):
    """使用者点选的内容 → 一条指标登记。列、日期和取值都要在数据里存在。"""
    def say(zh, en):
        return en if english else zh
    names, keys = Names(ir, english), _keys(ir)
    name = re.sub(r"\s+", " ", str(body.get("name") or "")).strip()
    if not 2 <= len(name) <= 40:
        raise Refused(say("请给它起个 2 到 40 个字的名字。", "Please give it a name of 2 to 40 characters."))
    if any(question_text.squeeze(name).casefold() == question_text.squeeze(w).casefold()
           for m in [*(c for _raw, c in contracts(db, ir, names)),
                     *(m for layer in (ir.get("metric_layers") or {}).values() for m in layer or [] if isinstance(m, dict)
                       and not (metric_contract.suspension(m) and str(m.get("id") or "").startswith(PREFIX)))]
           for w in [m.get("name") or "", *(m.get("synonyms") or [])]):
        raise Refused(say(f"已经有叫“{name}”的数了，请换个名字。", f"There is already a number called “{name}”. Please use another name."))
    table = next((t for _k, _o, t in names.objects.values() if t == body.get("table")), None)
    if not table or body.get("agg") not in AGGS:
        raise Refused(say("请选择要统计的列和算法。", "Please choose a column and how to calculate it."))
    with closing(ro_connect(db)) as con:
        _groups, dates, numbers = _own_kinds(con, db, table, keys)
        columns = [c for c, _pk in _columns(con, table)]
        if body.get("col") not in (columns if body["agg"] == "count_distinct" else numbers):
            raise Refused(say("这一列不是数，不能这样算。", "That column does not hold numbers."))
        if body.get("time") and body["time"] not in dates:
            raise Refused(say("这一列不是日期。", "That column does not hold dates."))
        only = body.get("only") or None
        if only:
            if not isinstance(only, dict) or only.get("col") not in columns or not isinstance(only.get("values"), list) or not only["values"]:
                raise Refused(say("请选择要算哪一部分。", "Please choose which part to include."))
            have = {str(v): v for v in _profile(con, db, table, only["col"])["values"]}
            if any(str(v) not in have for v in only["values"]):
                raise Refused(say("所选的部分在数据里不存在。", "The chosen part is not in the data."))
            only = {"col": only["col"], "op": "in", "value": sorted((have[str(v)] for v in only["values"]), key=str)}
    rule = {"table": table, "measure": {"col": body["col"], "agg": body["agg"]}, "filters": [only] if only else [],
            **({"time": {"col": body["time"], "grain": "month"}} if body.get("time") else {})}
    digest = hashlib.sha256(json.dumps([name, rule], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]
    metric = {"id": PREFIX + digest, "name": name, "layer": "atomic", "status": "candidate", "unit": str(body.get("unit") or "").strip()[:20],
              **rule, "provenance": [{"kind": "user", "source": "metric_define", "note": "在页面上点选登记"}]}
    try:
        metric_contract.normalize(metric, ir)
    except ValueError as exc:
        raise Refused(say("这个数不能这样登记，请换一种选择。", "That number cannot be saved this way. Please change your choices.")) from exc
    return metric
