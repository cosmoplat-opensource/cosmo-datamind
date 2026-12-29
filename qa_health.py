#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""问数质量:从运行记录汇总回答情况,并收集本体里没有的说法(DR-242)。

汇总只读 observability 写下的结束事件,其中没有问题原文。没听懂的说法单独存放:只存词,
不存整句问题;一个词至少在两次未答成的提问里出现才列出来,由人决定是否登记为别名。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
from collections import Counter

import intent_check
import ir_shape

STATES = ("answered", "partial", "unanswered", "awaiting_choice", "unconfirmed", "error", "aborted", "unrecorded")
MAX_DAYS = 90
MAX_TERMS = 500
MIN_TIMES = 2
# 中文问句的常用词。只收语言层面的说法,不收任何业务词。
_ASK = re.compile(
    r"请问|帮我|麻烦|想要|想|知道|查询|查看|查一下|看一下|看看|统计|汇总|合计|总计|总共|一共|共有|展示|列出|给出|分析|计算|对比|比较|"
    r"如何|怎么样|怎么|怎样|为什么|为何|是多少|有多少|多少|哪些|哪个|哪几|哪一|哪|什么|几个|几|是否|有没有|有无|能否|可以|可不可以|"
    r"情况|数据|分别|一下|所有|全部|每个|每|各个|各|按照|按|根据|其中|以及|并且|或者|之间|以来|关于|对于|属于|"
    r"最高|最低|最多|最少|最大|最小|最近|最|排名|排行|前|后|大于|小于|超过|低于|高于|不足|至少|至多|以上|以下|"
    r"今天|昨天|明天|本周|上周|下周|本月|上月|上个月|下个月|去年|今年|明年|前年|季度|上半年|下半年|年|月|日|周|天|"
    r"平均|数量|总数|占比|比例|趋势|变化|增长|下降|我们|这个|那个|的|了|和|与|及|或|是")
# 单字虚词可能是业务词的一部分(下料、中间品),只从两端去掉
_EDGE = "有在被把从到中里上下个这那我你它请年月日周天前后总每各按吗呢吧为给对让向由"
_CJK = re.compile(r"[\u3400-\u9fff]+")
# 英文问句里问数量、时间和次序的常用词
_ASK_EN = frozenset("""many much number total overall average sum count list show give find tell get compare trend please last first next past
    today yesterday week month quarter year day date time per top highest lowest largest smallest best worst rate share data""".split())
_WORD = re.compile(r"[A-Za-z][A-Za-z]{2,}")


def _bigrams(text):
    return {text[i:i + 2] for run in _CJK.findall(text) for i in range(len(run) - 1)}


def vocabulary(ir):
    """本体里已有的名称:对象及别名、字段、指标、概念。→ (中文相邻两字的集合, 英文词的集合)"""
    names: list = []
    for o in (ir or {}).get("objects") or []:
        names += ir_shape.obj_names(o)
        for a in o.get("attrs") or []:
            names += [a.get("cn"), a.get("col")]
    for layer in ((ir or {}).get("metric_layers") or {}).values():
        for m in layer or []:
            names += [m.get("name"), *(m.get("synonyms") or [])]
    for c in (ir or {}).get("concepts") or []:
        names += [c.get("name"), *(c.get("aliases") or [])] if isinstance(c, dict) else []
    texts = [str(n) for n in names if n]
    return {b for t in texts for b in _bigrams(t)}, {w for t in texts for w in intent_check.name_words(t)}


def unknown_terms(question, vocab):
    """问题里去掉常用词和数字后,本体名称没有覆盖到的说法。

    中文不分词:相邻两字出现在任一名称里就算认识,剩下连续两个字以上的部分才算不认识。"""
    pairs, words = vocab
    text = _ASK.sub(" ", str(question or ""))
    out = []
    for run in _CJK.findall(text):
        known = [False] * len(run)
        for i in range(len(run) - 1):
            if run[i:i + 2] in pairs:
                known[i] = known[i + 1] = True
        # 紧挨着已知名称的两个字多半是被切开的半个词,不要
        rest = [(m[0].strip(_EDGE), len(m[0]) < len(run)) for m in re.finditer(r"\S+", "".join(" " if k else ch for ch, k in zip(run, known)))]
        out += [t for t, cut in rest if (3 if cut else 2) <= len(t) <= 12]
    for word in _WORD.findall(text):
        base = next(iter(intent_check.name_words(word.lower())), "")
        if base and base not in _ASK_EN and base not in intent_check.FUNCTION_WORDS and word.lower() not in intent_check.FUNCTION_WORDS and base not in words:
            out.append(base)
    return list(dict.fromkeys(out))


def note_terms(rows, terms, **scope):
    """把一次提问里不认识的说法记入列表(原列表不改动)。scope 是图谱和数据源标识。"""
    rows = [dict(r) for r in rows if isinstance(r, dict) and r.get("term")]
    now = time.strftime("%Y-%m-%d %H:%M")
    index = {(r["term"], r.get("graph"), r.get("source")): r for r in rows}
    for term in terms:
        key = (term, scope.get("graph"), scope.get("source"))
        row = index.get(key)
        if row is None:
            row = index[key] = {"term": term, **scope, "n": 0, "first": now}
            rows.append(row)
        row.update(n=int(row.get("n") or 0) + 1, last=now)
    # 超过上限时先去掉出现少、时间早的;忽略过的保留,免得同一个词反复出现
    rows.sort(key=lambda r: (bool(r.get("ignored")), r.get("n") or 0, r.get("last") or ""), reverse=True)
    return rows[:MAX_TERMS]


def pending_terms(rows, source, vocab_of):
    """当前数据源下待处理的说法。登记为别名之后本体已经认识它,自然不再列出。"""
    out, vocabs = [], {}
    for r in rows:
        if r.get("ignored") or r.get("source") != source or int(r.get("n") or 0) < MIN_TIMES:
            continue
        graph = r.get("graph") or ""
        if graph not in vocabs:
            vocabs[graph] = vocab_of(graph)
        if vocabs[graph] is not None and r["term"] in unknown_terms(r["term"], vocabs[graph]):
            out.append({k: r.get(k) for k in ("term", "graph", "n", "first", "last")})
    return out


def _finished(path):
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if '"finish"' not in line or '"qa"' not in line:      # 先按文字筛,再解析
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if isinstance(ev, dict) and ev.get("kind") == "qa" and ev.get("event") == "finish":
                    yield ev
    except OSError:
        return


def _percentile(values, share):
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, round(share * (len(ordered) - 1)))] / 1000, 1) if ordered else None


def summarize(directory, days=14, source=None, today=None):
    """最近若干天的回答情况。source 给定时只统计该数据源;早先没有记录数据源的事件只在 source 为空时计入。"""
    today = today or dt.date.today()
    daily, seconds = [], []
    total: Counter = Counter()
    reasons: Counter = Counter()
    for back in range(max(1, min(int(days), MAX_DAYS)) - 1, -1, -1):
        day = today - dt.timedelta(days=back)
        states: Counter = Counter()
        for ev in _finished(os.path.join(directory, day.strftime("events-%Y%m%d.jsonl"))):
            if source is not None and ev.get("source") != source:
                continue
            state = ev.get("state") if ev.get("state") in STATES else ev.get("status") if ev.get("status") in ("error", "aborted") else "unrecorded"
            states[state] += 1
            reasons.update(r for r in ev.get("reasons") or [] if isinstance(r, str))
            total["cached"] += bool(ev.get("cached"))
            total["partial_data"] += bool(ev.get("partial_data"))
            if not ev.get("cached") and isinstance(ev.get("ms"), (int, float)) and state != "aborted":
                seconds.append(ev["ms"])
        daily.append({"date": day.isoformat(), "total": sum(states.values()), **{s: states[s] for s in STATES}})
    counts = {s: sum(d[s] for d in daily) for s in STATES}
    return {"days": daily, "total": sum(counts.values()), "states": counts, "cached": total["cached"],
            "partial_data": total["partial_data"], "reasons": [{"reason": k, "n": n} for k, n in reasons.most_common()],
            "seconds": {"p50": _percentile(seconds, .5), "p95": _percentile(seconds, .95)}}
