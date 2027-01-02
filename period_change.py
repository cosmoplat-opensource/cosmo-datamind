# -*- coding: utf-8 -*-
"""同比、环比和两期比较(DR-269):从问题里认出两个期间,各按同一口径算一次,差额和百分比由程序算。

只认句式和日期,不认识任何指标名或业务词。不执行查询,也不调用模型。"""
import re

import metric_options
import question_text

PERCENT = ("%", "pct")
_DIRECTION = r"(?:增长|增加|上涨|上升|提高|下降|减少|降低|下滑|变化|变动|多|少|高|低)"
_ASKED = r"(?:了|率|幅度|情况)?(?:是)?(?:多少(?![万亿])|百分之几|百分之多少|几个百分点|几个点|怎么样|如何)?"
_VERSUS = re.compile(rf"(?:(?<![同环占])比|较|相比|相较于?|对比)(?P<other>[^比较，,。？?]{{2,16}}?)(?:的)?(?:相比)?{_DIRECTION}{_ASKED}|\bcompared (?:with|to) (?P<other_en>[\w ]{{4,24}})", re.I)
_SAME = re.compile(rf"(?:的)?(?P<kind>同比|环比){_DIRECTION}?{_ASKED}|\b(?P<kind_en>year over year|month over month|yoy|mom)\b", re.I)


def _index(month):
    return int(month[:4]) * 12 + int(month[5:7]) - 1


def _shift(span, months):
    """['2026-04','2026-06'] 往前移若干个月;只写年份时按整年移。"""
    if len(span[0]) == 4:
        return [str(int(y) - months // 12) for y in span]
    return ["{}-{:02d}".format(*(lambda n: (n // 12, n % 12 + 1))(_index(m) - months)) for m in span]


def _length(span):
    return 12 * (int(span[1]) - int(span[0]) + 1) if len(span[0]) == 4 else _index(span[1]) - _index(span[0]) + 1


def parse(text, today):
    """→ {"rest": 去掉比较部分的问题, "other": 对比期间或 None, "kind": "yoy"|"prior"|None};没有比较时为 None。"""
    text = question_text.squeeze(question_text.canonical(text or ""))
    hit = _VERSUS.search(text)
    if hit:
        other, left = metric_options._period(hit["other"] or hit["other_en"], today)
        if other and not left.replace("\0", "").strip():
            return {"rest": text[:hit.start()] + text[hit.end():], "other": other, "kind": None}
        return None
    hit = _SAME.search(text)
    if not hit:
        return None
    word = (hit["kind"] or hit["kind_en"]).lower()
    return {"rest": text[:hit.start()] + text[hit.end():], "other": None, "kind": "yoy" if word in ("同比", "year over year", "yoy") else "prior"}


def other_period(asked, span):
    """对比的期间。写明的两个期间长短不同就不比:半年和整年的合计没有可比性。"""
    if asked["other"]:
        return asked["other"] if _length(asked["other"]) == _length(span) else None
    return _shift(span, 12 if asked["kind"] == "yoy" else _length(span))


def _when(span, english):
    return span[0] if span[0] == span[1] else (" to " if english else "至").join(span)


def combine(sqls, column, unit, english):
    """两个期间的单值查询合成一条,一行给出变化、本期和对比期。→ (sql, 列名)。
    指标本身是百分比时给相差的百分点;对比期不大于零时变化率没有意义,留空。"""
    def q(name):
        return '"' + name.replace('"', '""') + '"'
    points = unit in PERCENT
    names = {"change": ("Difference_pct" if english else "相差_pct") if points else ("Change_pct" if english else "变化率_pct"), "now": column,
             "before": ("Earlier " if english else "对比期") + column}
    now, before = f"n.{q(column)}", f"b.{q(column)}"
    value = f"ROUND({now} - {before}, 2) + 0.0" if points else f"CASE WHEN {before} > 0 THEN ROUND(100.0 * ({now} - {before}) / {before}, 2) END"
    return f"SELECT {value} AS {q(names['change'])}, {now} AS {q(names['now'])}, {before} AS {q(names['before'])} FROM ({sqls[0]}) AS n, ({sqls[1]}) AS b", names


def text(change, results, english):
    """两个期间的结果 → 一句结论。缺一个期间时说明缺哪个,不给百分比。"""
    row = (results[0]["data"]["rows"] or [{}])[0]
    values = [v if isinstance(v, (int, float)) and not isinstance(v, bool) else None for v in (row.get(change["columns"][k]) for k in ("now", "before"))]
    now, before = values
    names = [_when(s, english) for s in change["spans"]]
    if now is None or before is None:
        missing = names[0] if now is None else names[1]
        return f"There is no data for {missing}, so the change cannot be calculated." if english else f"{missing} 没有数据，不能计算变化。"
    name, unit, delta = change["name"], change["unit"], round(now - before, 6)
    if not delta:
        return f"{name}: {names[0]} and {names[1]} are equal." if english else f"{name}：{names[0]} 与 {names[1]} 相同。"
    if unit in PERCENT:
        if abs(delta) < 0.005:
            return f"{name}: {names[0]} and {names[1]} differ by less than 0.01 percentage points." if english else f"{name}：{names[0]} 与 {names[1]} 相差不到 0.01 个百分点。"
        size = f"{abs(delta):,.2f}"
        if english:
            return f"{name}: {names[0]} is {size} percentage points {'higher' if delta >= 0 else 'lower'} than {names[1]}."
        return f"{name}：{names[0]} 比 {names[1]} {'高' if delta >= 0 else '低'} {size} 个百分点。"
    size = f"{abs(delta):,.2f}".rstrip("0").rstrip(".") + (f" {unit}" if unit else "")
    if before <= 0:                                          # 基数为零或负数时百分比没有意义
        return f"{name} changed by {'-' if delta < 0 else ''}{size} from {names[1]} to {names[0]}." if english else f"{name}：{names[0]} 比 {names[1]} {'增加' if delta >= 0 else '减少'} {size}。"
    pct = f"{abs(100 * delta / before):.2f}%"
    if english:
        return f"{name}: {names[0]} is {'up' if delta >= 0 else 'down'} {pct} ({size}) from {names[1]}."
    return f"{name}：{names[0]} 比 {names[1]} {'增长' if delta >= 0 else '下降'} {pct}（{size}）。"
