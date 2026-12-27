"""存成文本的数值(DR-224):「$1,200」「3.5M」「10亿」「9」。

SQLite 对这类列直接求和、比较或排序不会报错:「$140」按 0 计算,「10亿」按 10 计算,'9' 排在 '10' 之后。
是不是这类列只看库里的实际取值,不看列名;查询里有没有先换算,按语法树判断。只读,不调模型。
"""
from __future__ import annotations

import re
import unicodedata

import sqlglot
from sqlglot import exp

SAMPLE = 200                 # 判断一列时最多看多少个不同的取值
_SHARE = 0.95                # 至少这个比例的取值能读成数,才算数值列(其余是「N/A」「未公布」之类)
_MAX_SUFFIXES = 6            # 后缀种类再多就不是计量单位,而是编号或说明文字
_NUMBER = re.compile(r"(?P<head>[^\w.]*)(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(?P<unit>[^\d]*)")


def _read(text):
    """一个取值 → (数字前的符号, 数字, 后缀);读不成数时返回 None。数字前只允许正负号、空白和货币符号(按 Unicode 类别认定)。"""
    m = _NUMBER.fullmatch(text.strip())
    if not m or any(c not in "+- " and unicodedata.category(c) != "Sc" for c in m["head"]):
        return None
    return {c for c in m["head"] if c not in "+- "}, m["num"], m["unit"].strip()


def describe(values, complete=False):
    """列的取值 → {"marks": 要去掉的符号, "units": 数字后面出现的各种单位, "mixed": 单位是否不一致, "uneven": 位数是否不同,
    "measured": 有没有证据说明它是计量值(符号、千分位或小数;「1995JA」「2a」「42 某街」这类编号、等级、地址没有。
    单位不一致时还要求多数取值带单位:「6.01」「6.041」「1.27J」这样只有少数带后缀的是编号),
    "whole": complete(调用方已读到这一列的全部取值)且都是整数, "example": 取值};不是文本数值列时返回 None。符号和单位都取自这一列的实际取值,不预设清单。"""
    texts = [v for v in values if isinstance(v, str) and v.strip()]
    hits = [(v.strip(), *r) for v in texts if (r := _read(v))]
    if len(texts) < 2 or len(hits) < _SHARE * len(texts):
        return None
    suffixes = {unit for _v, _m, _n, unit in hits}
    if len(suffixes) > _MAX_SUFFIXES:
        return None
    marks = set().union(*(m for _v, m, _n, _u in hits)) | ({","} if any("," in n for _v, _m, n, _u in hits) else set())
    mixed = len(suffixes) > 1
    marked = [v for v, m, n, unit in hits if m or "," in n or (mixed and unit)]
    return {"marks": sorted(marks), "units": sorted(suffixes - {""}), "mixed": mixed,
            "uneven": len({len(n.replace(",", "").split(".")[0]) for _v, _m, n, _u in hits}) > 1,
            "measured": bool(marks) or (any("." in n for _v, _m, n, _u in hits) and (not mixed or sum(bool(u) for *_x, u in hits) * 2 >= len(hits))),
            "whole": bool(complete) and len(hits) == len(texts) and all("." not in n for _v, _m, n, _u in hits),
            "example": (marked or [hits[0][0]])[0][:24]}


def _lossy(found):
    """直接转成数会得到错误的数:前面有符号、有千分位,或各行单位不同。"""
    return bool(found["marks"] or found["mixed"])


def advice(found, integer=False):
    """怎样换算成数。integer:取值确知都是整数,换算后只用来比较先后。"""
    steps = []
    if found["marks"]:
        steps.append("用 REPLACE 去掉 " + "、".join(f"'{m}'" for m in found["marks"]))
    if found["mixed"]:
        steps.append("各行单位不一致(" + "、".join(f"'{u}'" for u in found["units"]) + ");是计量单位时按含义换算到同一量级,是等级或编号时不要换算")
    return ",".join([*steps, "再 CAST 成 REAL"]) if steps else f"先 CAST 成 {'INTEGER' if integer else 'REAL'}"


def column_hint(found):
    """写进列说明的提示。只提示确知是计量值、直接转换又会出错的列:纯数字和带后缀的整数多是编号,逐列说明只会添乱。"""
    if not found or not (_lossy(found) and found["measured"]):
        return ""
    return f"数值存成了文本,如 '{found['example']}';计算、比较、排序前{advice(found)}"


_CLEANED = (exp.Replace, exp.Substring, exp.Trim, exp.StrPosition, exp.RegexpReplace)
_RANGE = (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between)


def _numeric(node):
    """常量、算式和汇总值;与它们比较大小时另一侧应当是数。"""
    return isinstance(node.unnest(), (exp.Binary, exp.Neg, exp.AggFunc)) or (isinstance(node.unnest(), exp.Literal) and not node.unnest().is_string)


def _use(column):
    """这一列在查询里被怎样当作数使用 → ("arith"|"compare"|"order", 说明);没有当作数、或已经去过符号时返回 None。"""
    node, cast = column, False
    while node.parent is not None and not isinstance(node.parent, (exp.Select, exp.Subquery)):
        up = node.parent
        if isinstance(up, _CLEANED):
            return None
        if isinstance(up, exp.Cast):
            cast = True
        elif isinstance(up, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Neg, exp.Sum, exp.Avg)):
            return "arith", "参与计算"
        elif isinstance(up, (exp.Max, exp.Min, exp.Ordered)):
            return ("arith" if cast else "order"), "取最大、最小或排序"
        elif isinstance(up, _RANGE):
            others = [x for x in (up.args.get(k) for k in ("this", "expression", "low", "high")) if x is not None and x is not node]
            if cast or any(_numeric(x) for x in others):
                return ("arith" if cast else "compare"), "比较大小"
            return None
        elif not isinstance(up, (exp.Paren, exp.Coalesce)):
            return None
        node = up
    return None


def problems(sql, profile):
    """查询直接拿文本数值列计算、比较或排序时的说明。profile(表, 列) → describe() 的结果。"""
    try:
        tree = sqlglot.parse_one(sql, read="sqlite")
    except Exception:                                            # noqa: BLE001
        return []
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    divides = tree.find(exp.Div) is not None                     # 整数相除会舍去小数,有除法的查询一律转成 REAL
    out, seen = [], set()
    for select in tree.find_all(exp.Select):
        sources = [s for s in [select.args.get("from_"), *(select.args.get("joins") or [])] if s is not None]
        tables = {s.this.alias_or_name.lower(): s.this.name for s in sources if isinstance(s.this, exp.Table) and s.this.name.lower() not in ctes}
        for col in select.find_all(exp.Column):
            if col.find_ancestor(exp.Select) is not select:
                continue
            table = tables.get(col.table.lower()) if col.table else (next(iter(tables.values())) if len(tables) == 1 and len(sources) == 1 else None)
            use = _use(col) if table else None
            if use is None or (table.lower(), col.name.lower()) in seen:
                continue
            found = profile(table, col.name)
            if not found:
                continue
            lossy = _lossy(found)
            # 按编号、等级排序是正常用法;没有证据说明是计量值时,只在查询真的拿它计算或与数比较时提醒
            if (lossy and (found["measured"] or use[0] != "order")) or (not lossy and use[0] != "arith" and found["uneven"]):
                seen.add((table.lower(), col.name.lower()))
                wrong = "数据库会把它当成 0 或只取开头的数字" if lossy else "数据库会按文字顺序而不是数值大小处理"
                out.append(f"{table}.{col.name} 的数值存成了文本(如 '{found['example']}'),查询直接用它{use[1]},{wrong};"
                           f"请{advice(found, integer=use[0] == 'order' and found['whole'] and not divides)}。")
    return out
