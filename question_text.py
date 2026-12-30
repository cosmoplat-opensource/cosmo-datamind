"""离线问数的文字处理:问句归一、名称匹配,以及英文问题对应的固定用语。

内置查询模板按中文句式识别分组、排名和年月。英文问句先统一年月写法,再用下面的说法识别分组和排名,后面的规则只需一份。
这里只认语法词,不认识任何指标名、对象名或业务词。
"""

from __future__ import annotations

import re

_CJK = re.compile(r"[\u3400-\u9fff]")
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
_MONTH = "|".join(m if m == "may" else f"{m}|{m[:3]}" for m in _MONTHS) + "|sept"
_TIME = r"(?:19|20)\d\d(?:-\d{1,2})?\b"
_MOST = r"(?:highest|most|largest|biggest|best|top)"
GROUP_CUE = r"(?:(?:按|各|每个?|分)个?|\b(?:by|per|each|every|across)\s+(?:the\s+|each\s+|every\s+)?)"
ALSO_CUE = r"(?:[和与及、]|(?:[,，&]|\band\b)\s*(?:and\s+)?)"
RANK_EN = rf"\b(?:{_MOST}|rank(?:ing|ed)?)\b"
MONTHLY_EN = r"\b(?:by|per|each|every)\s*month\b|\bmonthly\b|\bmonth by month\b"
# 匹配完指标、对象、年月和统计范围之后,这些词不带查询条件。not、except、over、under 等会改变结果的词不在其中
FILLER_EN = (r"\b(?:please|show|me|give|list|tell|get|display|compare|calculate|summari[sz]e|break|down|broken|split|what|which|is|are|was|were|"
             r"the|a|an|our|we|us|i|of|in|for|during|from|how|much|many|did|do|does|have|has|had|made|make|makes|generated|generates|can|could|you|want|see|to|and|total|overall|"
             r"trend|trends|over time|figures?|numbers?|data)\b|&")


def monthly_en(owners=()):
    """英文的按月说法。owners 是指标日期列的叫法,「by order month」里的 order 由它识别,对不上的词不放行。"""
    names = "|".join(re.escape(w) for w in owners if re.match(r"[A-Za-z]", w))
    return MONTHLY_EN + (rf"|\b(?:by|per|each|every)\s+(?:the\s+)?(?:{names})\s+month\b" if names else "")


def is_english(text):
    """没有中文、且有英文单词的问句。"""
    return bool(text) and not _CJK.search(text) and bool(re.search(r"[A-Za-z]{2}", text))


def squeeze(text):
    """去掉空白,只保留两个英文字符之间的空格:去掉后「sales by salesperson」就分不清词界了。"""
    return re.sub(r"(?<![A-Za-z0-9]) | (?![A-Za-z0-9])", "", " ".join(str(text or "").split()))


def term(word):
    """名称在问句里的匹配式:忽略大小写和空白,英文名称按整词匹配并接受复数。"""
    bare = re.sub(r"\s+", "", str(word))
    body = r"\s*".join(map(re.escape, bare))
    if bare[:1].isascii() and bare[:1].isalnum():
        body = r"(?<![A-Za-z0-9])" + body
    if bare[-1:].isascii() and bare[-1:].isalnum():
        body += (r"(?:e?s)?" if bare[-1:].isalpha() else "") + r"(?![A-Za-z0-9])"
    return re.compile(body, re.I)


def mentions(text, word):
    return bool(term(word).search(text))


def _month_number(name):
    return next(i for i, m in enumerate(_MONTHS, 1) if m.startswith(name.lower()[:3]))


def canonical(question):
    """英文问句里的年月改写成模板认识的写法,其余文字不动。

    指标名里也可能有 by、and、highest 这类词,所以分组和排名的说法由调用方在匹配完指标之后再识别。"""
    if not is_english(question):
        return question
    q = " ".join(question.split()).strip(" .?!")
    q = re.sub(rf"\b({_MONTH})\.?,? (\d{{4}})\b", lambda m: f"{m[2]}-{_month_number(m[1]):02d}", q, flags=re.I)
    q = re.sub(rf"\bbetween ({_TIME}) and ({_TIME})", r"\1至\2", q, flags=re.I)
    q = re.sub(rf"\b(?:in|for|during|from|year) (?={_TIME})", "", q, flags=re.I)
    q = re.sub(rf"({_TIME}) (?:to|through|until) ({_TIME})", r"\1至\2", q, flags=re.I)
    q = re.sub(r"(?<![A-Za-z0-9_-])((?:19|20)\d\d)(?![A-Za-z0-9_-])", r"\1年", q)
    return q


# ── 英文问题的固定用语:指标名、列名和数值保持登记的写法 ──
def period_name(english):
    return "Period" if english else "期间"


def joined(names, english):
    names = list(names)
    if not english or not names:
        return "、".join(names)
    return names[0] if len(names) < 2 else ", ".join(names[:-1]) + " and " + names[-1]


_PERIOD_TEXT = r"(\d{4})\s*(?:年|-)\s*(1[0-2]|0?[1-9])(?:月)?"


def period_span(text, years=False):
    """问题里写明的年月或年月区间 → (('2026-04', '2026-05'), 去掉后的文字)。
    years=True 时也认整年(「2025年」「2024年至2025年」→ ('2025', '2025'))。
    没写返回 (None, 原文);起点晚于终点返回 (False, 去掉后的文字)。"""
    hit = re.search(_PERIOD_TEXT + r"(?:(?:至|到|~|～)" + _PERIOD_TEXT + r")?", text)
    if not hit and years:
        whole = re.search(r"(\d{4})\s*年(?:度)?(?:(?:至|到|~|～)(\d{4})\s*年(?:度)?)?", text)
        if not whole:
            return None, text
        span = (whole[1], whole[2] or whole[1])
        return (span if span[0] <= span[1] else False), text[:whole.start()] + text[whole.end():]
    if not hit:
        return None, text
    y1, m1, y2, m2 = hit.groups()
    span = (f"{y1}-{int(m1):02d}", f"{y2 or y1}-{int(m2 or m1):02d}")
    return (span if span[0] <= span[1] else False), text[:hit.start()] + text[hit.end():]
