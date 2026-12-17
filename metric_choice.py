# -*- coding: utf-8 -*-
"""问数前的口径确认(DR-204):本体登记了「可选口径」或「统计范围」的指标,问题没说清时先问,不替用户选。

两种登记方式,都写在指标契约的原始条目上:

- ``family``:同一个叫法对应几种算法。实际毛利率与标准毛利率都登记 ``"family": "毛利率"``
  (也可写成叫法列表,如 ``["毛利率", "利润率"]``,第一个是确认时展示的叫法),
  问题只说「毛利率」时请用户在两者中选择;说了「实际毛利率」(或「实际」)就不再问。
- ``scopes``:统计范围选项,如 ``[{"name": "全部订单", "filters": []},
  {"name": "已交付订单", "synonyms": ["已交付"], "filters": [...]}]``。
  带 ``"default": true`` 的选项在问题未写明时直接采用;没有默认项时请用户选择。

本模块只做文字与登记项的匹配,不读数据库,也不认识任何具体的指标名或业务词。
"""
from __future__ import annotations

import re

import metric_contract

_GLUE = re.compile(r"[，,、;；。.!！?？\s]|按|只看|看|和|与|及|口径|范围|选择|选|用|的")


def _compact(text):
    return re.sub(r"\s+", "", str(text or ""))


def _words(entry):
    return [w for w in [entry.get("name"), *(entry.get("synonyms") or [])] if isinstance(w, str) and len(w) >= 2]


def _scopes(raw):
    out = []
    for s in raw.get("scopes") or []:
        if isinstance(s, dict) and isinstance(s.get("name"), str) and s["name"].strip():
            out.append(s)
    return out


def _mentioned(text, words):
    return any(w in text for w in words)


def _family(raw):
    """口径叫法列表(第一个用于展示);未登记时为空。"""
    f = raw.get("family")
    names = [f] if isinstance(f, str) else f if isinstance(f, list) else []
    return [n for n in names if isinstance(n, str) and len(n) >= 2]


def asked(question, ir):
    """问题点到的登记指标(原始条目, 归一结果),长词优先;只点到口径叫法时返回该叫法下的全部成员。"""
    text = _compact(question)
    pairs = metric_contract.registered(ir or {})
    terms: dict = {}
    for i, (raw, c) in enumerate(pairs):
        for w in [c["name"], *c.get("synonyms", []), *_family(raw)]:
            if isinstance(w, str) and len(w) >= 2:
                terms.setdefault(w, []).append(i)
    hits, taken = [], text
    # 指标名、同义词与口径叫法一起按长词优先匹配:「毛利率」不能先被「毛利」吃掉一半
    for word in sorted(terms, key=len, reverse=True):
        if word in taken:
            taken = taken.replace(word, "\0")
            hits += [i for i in terms[word] if i not in hits]
    return [pairs[i] for i in hits]


def needs(question, ir):
    """问题还要确认的事项:[{"kind": "family"|"scope", "term": 叫法, "options": [名称...]}]。"""
    text = _compact(question)
    named = asked(question, ir)
    out = []
    families: dict = {}
    for raw, c in named:
        if _family(raw):
            families.setdefault(tuple(_family(raw)), []).append(c["name"])
    for terms, members in families.items():
        family = next((t for t in terms if t in text), terms[0])
        chosen = [m for m in members if m in text or (m.replace(terms[0], "") and m.replace(terms[0], "") in text)]
        if len(members) > 1 and not chosen:
            out.append({"kind": "family", "term": family, "options": members})
    scoped = [_scopes(raw) for raw, _c in named if _scopes(raw)]
    if scoped:
        names = list(dict.fromkeys(s["name"] for group in scoped for s in group))
        said = [s for group in scoped for s in group if _mentioned(text, _words(s))]
        undecided = any(not any(s.get("default") for s in group) for group in scoped)
        if not said and undecided:
            out.append({"kind": "scope", "term": "统计范围", "options": names})
    return out


def prompt(items, question=""):
    """把待确认事项写成一句提问和可直接回复的示例。"""
    year = re.search(r"\d{4}\s*年", question or "")
    parts = ["或".join(i["options"]) for i in items]
    example = "，".join(i["options"][-1] if i["kind"] == "scope" else i["options"][0] for i in items)
    head = f"请确认{year.group(0).replace(' ', '') if year else ''}统计口径"
    return f"{head}，选择{'、'.join(parts)}。可直接回复“{example}”。"


def followup(prior, reply, ir):
    """上一问在等口径确认,这一句只是在作答时,把选择合进上一问;否则返回空串。"""
    pending = needs(prior, ir)
    if not pending:
        return ""
    text = _compact(reply)
    picks, rest = {}, text
    for item in pending:
        for option in item["options"]:
            words = [option]
            if item["kind"] == "family":
                stems = {option.replace(t, "") for raw, c in asked(prior, ir) if c["name"] == option
                         for t in _family(raw)}
                words += [w for w in stems if 2 <= len(w) < len(option)]
            else:
                words += next((_words(s) for raw, _c in asked(prior, ir) for s in _scopes(raw)
                               if s["name"] == option), [])
            hit = next((w for w in sorted(words, key=len, reverse=True) if w in rest), None)
            if hit:
                picks[item["term"]] = (item["kind"], option)
                rest = rest.replace(hit, "")
                break
    if not picks or _GLUE.sub("", rest):
        return ""
    merged = _compact(prior).rstrip("。？?！!")
    for term, (kind, option) in picks.items():
        merged = merged.replace(term, option, 1) if kind == "family" else merged + f"，{option}"
    return merged


def scoped(question, pairs, ir=None):
    """按问题写明(或默认)的统计范围,给登记了范围选项的指标加上对应过滤条件。
    返回 (加了范围的归一指标列表, 问题里用到的范围叫法, 过滤条件不合法的「指标·范围」)。
    不合法的范围只报名称,不带校验异常的原文。"""
    text = _compact(question)
    chosen, words = None, []
    for raw, _c in pairs:
        for s in _scopes(raw):
            hit = next((w for w in sorted(_words(s), key=len, reverse=True) if w in text), None)
            if hit:
                chosen = s["name"]
                words.append(hit)
                break
    out, bad = [], []
    for raw, c in pairs:
        options = _scopes(raw)
        pick = next((s for s in options if s["name"] == chosen), None) or next(
            (s for s in options if s.get("default")), None)
        if pick and pick.get("filters"):
            try:
                c = metric_contract.normalize({**raw, "filters": [*(raw.get("filters") or []), *pick["filters"]]}, ir)
            except ValueError:
                bad.append(f"「{c['name']}」的「{pick['name']}」")
                continue
        out.append({**c, "scope": pick["name"] if pick else "", "scope_said": bool(pick) and pick["name"] == chosen})
    return out, list(dict.fromkeys(words)), bad
