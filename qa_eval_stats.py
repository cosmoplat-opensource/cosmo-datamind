# -*- coding: utf-8 -*-
"""问数评测的比对规则与统计(DR-134、DR-232)。只用标准库,不连数据库。

- compare        参考结果与模型结果的比对,同时给出两种口径:
                 strict  按 BIRD 的规则,两边的行作为集合相等(列序有意义,重复行不计);
                 columns 列容忍,模型结果可以多带列、列序可以不同,只要参考答案的每一列都能在模型结果里找到
                         一列与之对应,且按这种对应取出的行集合与参考相等。
                 数值统一保留 6 位小数后比较,整数与小数不区分。
- rows_match     多行答案的判定:行的顺序不限,可以多带列,数值按相对误差比较。
- paired_ci      两组按题配对的差值及其 95% 区间(按题有放回重抽样,固定种子,结果可复现)。
- question_means 重复运行时,先在每道题内求平均,再做配对比较。
- question_changes  两组之间逐题的变化:哪些题变好,哪些题变坏。
- run_health     各组未运行的比例;任一组超过 NOT_RUN_LIMIT 时,本次结果不可引用。
- in_context / reference_columns
                 候选上限:参考答案用到的表和列是否出现在给模型的上下文里。只列出表名、没有给列的不算。
- arm_summary    一组的正确率、候选上限,以及上限内的正确率(上下文里有所需的表和列时,模型选对的比例)。
"""
from __future__ import annotations

import itertools
import random
import re

__all__ = ["compare", "rows_match", "paired_ci", "question_means", "question_changes", "run_health", "in_context",
           "reference_columns", "arm_summary", "NOT_RUN_LIMIT"]

NOT_RUN_LIMIT = 0.05        # 一组里未运行的次数占比超过此值时,剩下的题不能代表整份题集

_SEED = 20261116
_BOOT = 2000


def _norm(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        f = round(float(v), 6)
        return 0.0 if f == 0 else f
    if v is None:
        return None
    s = str(v).strip()
    try:
        return _norm(float(s)) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else s
    except ValueError:
        return s


def _rows(result):
    cols, rows = result
    out = []
    for r in rows or []:
        if isinstance(r, dict):
            out.append(tuple(_norm(r.get(c)) for c in cols))
        else:
            out.append(tuple(_norm(v) for v in r))
    return list(cols or []), out


def compare(gold, pred):
    """gold / pred 为 (列名列表, 行列表);行可以是元组或以列名为键的字典。→ {"strict": bool, "columns": bool}"""
    gcols, grows = _rows(gold)
    pcols, prows = _rows(pred)
    strict = len(gcols) == len(pcols) and set(grows) == set(prows)
    columns = strict
    if not columns and gcols and len(pcols) >= len(gcols) and len(pcols) <= 12:
        gset = set(grows)
        # 先按列的取值集合筛出可能对应的列,再在候选里找一一对应
        gvals = [{r[i] for r in grows} for i in range(len(gcols))]
        pvals = [{r[j] for r in prows} for j in range(len(pcols))]
        options = [[j for j in range(len(pcols)) if pvals[j] == gvals[i]] for i in range(len(gcols))]
        if all(options):
            for pick in itertools.product(*options):
                if len(set(pick)) == len(pick) and {tuple(r[j] for j in pick) for r in prows} == gset:
                    columns = True
                    break
    return {"strict": strict, "columns": columns}


def _near(a, b, tol):
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) <= max(tol * abs(a), 1e-6)
    return a == b


def rows_match(gold, pred, tol=0.0):
    """多行答案是否相符:行数相同,参考的每一列都能在结果里找到对应的一列,且各行能一一对上。
    数值允许 tol 的相对误差,文字须相等;行的顺序不限,结果可以多带列。参考为空时返回 False。"""
    def cells(result):
        cols, rows = _rows(result)
        return cols, [tuple(float(v) if isinstance(v, (int, float)) else v for v in r) for r in rows]

    def pairs(row, other, pick):
        return all(_near(a, other[j], tol) for a, j in zip(row, pick, strict=True))
    (gcols, grows), (pcols, prows) = cells(gold), cells(pred)
    if not grows or len(grows) != len(prows) or len(pcols) > 12:
        return False
    key = lambda v: (v is None, isinstance(v, str), v if v is not None else 0)      # noqa: E731
    column = lambda rows, i: sorted((r[i] for r in rows), key=key)                  # noqa: E731
    right = [column(prows, j) for j in range(len(pcols))]
    options = [[j for j in range(len(pcols)) if all(_near(a, b, tol) for a, b in zip(column(grows, i), right[j], strict=True))]
               for i in range(len(gcols))]
    for pick in itertools.islice(itertools.product(*options), 200):
        if len(set(pick)) < len(pick):
            continue
        left = list(prows)
        for row in grows:
            hit = next((k for k, other in enumerate(left) if pairs(row, other, pick)), None)
            if hit is None:
                break
            left.pop(hit)
        else:
            return True
    return False


def paired_ci(a, b, level=0.95):
    """a、b 为同一批题目上两组的得分(0/1 或按题的平均)。→ {"n", "diff", "lo", "hi"}"""
    n = min(len(a), len(b))
    if not n:
        return {"n": 0, "diff": 0.0, "lo": 0.0, "hi": 0.0}
    d = [float(a[i]) - float(b[i]) for i in range(n)]
    mean = sum(d) / n
    rng = random.Random(_SEED)
    boots = sorted(sum(d[rng.randrange(n)] for _ in range(n)) / n for _ in range(_BOOT))
    k = int((1 - level) / 2 * _BOOT)
    return {"n": n, "diff": mean, "lo": boots[k], "hi": boots[_BOOT - 1 - k]}


def question_means(runs_by_question):
    """{题号: [每次运行是否正确]} → {题号: 平均正确率}"""
    return {q: (sum(1 for x in runs if x) / len(runs) if runs else 0.0) for q, runs in runs_by_question.items()}


def question_changes(a, b, ids):
    """a、b 为两组的 {题号: 平均正确率},ids 为两组都运行过的题。→ {"fixed": [题号], "broke": [题号]},按 ids 的顺序。
    重复运行中过半数答对才算这道题答对,恰好一半不算。fixed 为 a 答对而 b 没有答对的题,broke 相反。"""
    return {"fixed": [q for q in ids if a[q] > 0.5 >= b[q]],
            "broke": [q for q in ids if b[q] > 0.5 >= a[q]]}


def run_health(rows, arms):
    """逐组统计未运行(state 为 not_run)的次数占比。→ {"healthy", "not_run_share": {组: 比例}},不可引用时另有 "note"。
    按组而不是按总数判断:未运行的次数集中在一组时,占总数的比例不高,这一组剩下的题却已偏向容易的。"""
    shares = {}
    for arm in arms:
        runs = [r for row in rows for r in ((row.get("arms") or {}).get(arm) or {}).get("runs") or []]
        shares[arm] = sum(1 for r in runs if r.get("state") == "not_run") / len(runs) if runs else 1.0      # 一次记录都没有,等同于全部未运行
    over = [arm for arm in arms if shares[arm] > NOT_RUN_LIMIT]
    out: dict = {"healthy": not over, "not_run_share": shares}
    if over:
        out["note"] = ("本次结果不可引用：" + "、".join(f"{arm} 组有 {shares[arm]:.1%}" for arm in over)
                       + f" 的运行未生成 SQL，超过 {NOT_RUN_LIMIT:.0%} 的上限，不给出组间比较。")
    return out


def run_outcome(run, refuse=False):
    """一次运行的结局。未运行返回 None。没有给出数值的运行分为拒答和执行失败,不算答错。
    refuse 为真表示库里没有回答所需的数据:这类题拒答才算答对,给出任何结果都算答错。"""
    if run.get("state") == "not_run":
        return None
    if run.get("refused") or run.get("gate_block"):
        return "refused"
    if not run.get("exec"):
        return "failed"
    return "correct" if run.get("correct") and not refuse else "wrong"


def refusal_summary(rows, arm):
    """按题平均后的三个比例,没有对应题目时为 None。
    wrong_rate 全部题中给出错误结果的比例;over_refusal 能回答的题中拒答的比例;refusal_hit 应当拒答的题中拒答的比例。"""
    shares: dict = {"wrong": [], "over": [], "hit": []}
    for row in rows or []:
        refuse = bool(row.get("refuse"))
        runs = [o for r in ((row.get("arms") or {}).get(arm) or {}).get("runs") or [] if (o := run_outcome(r, refuse))]
        if not runs:
            continue
        shares["wrong"].append(runs.count("wrong") / len(runs))
        shares["hit" if refuse else "over"].append(runs.count("refused") / len(runs))
    mean = lambda xs: (sum(xs) / len(xs)) if xs else None      # noqa: E731
    return {"wrong_rate": mean(shares["wrong"]), "over_refusal": mean(shares["over"]), "refusal_hit": mean(shares["hit"]),
            "answerable": len(shares["over"]), "unanswerable": len(shares["hit"])}


def _word(name, text):
    return re.search(r"(?<![\w.])" + re.escape(name) + r"(?![\w])", text, re.I) is not None


def in_context(context, tables, columns):
    """参考答案用到的表和列是否都在上下文里:表名作为整词出现;每一列在某一行里与它所在的表一起出现。"""
    text = context or ""
    if not all(_word(t, text) for t in tables or []):
        return False
    lines = [ln for ln in text.splitlines() if any(_word(t, ln) for t in tables or [])]
    body = "\n".join(lines)
    return all(_word(c, body) for c in columns or [])


def reference_columns(sql, table_columns):
    """参考 SQL 里出现的、属于所用表的列名(按整词、去重、保持出现顺序)。table_columns: {表: [列]}"""
    known = {c.lower(): c for cols in (table_columns or {}).values() for c in cols}
    stripped = re.sub(r"'(?:[^']|'')*'", " ", sql or "")
    out = []
    for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", stripped):
        c = known.get(tok.lower())
        if c and c not in out:
            out.append(c)
    return out


def arm_summary(rows, arm):
    """rows: 评测结果的逐题记录;每题 arms[arm] = {"runs": [{"correct": bool}], "ceiling": bool}。"""
    accs, ceil, inside = [], [], []
    for row in rows or []:
        rec = (row.get("arms") or {}).get(arm) or {}
        runs = rec.get("runs") or []
        if not runs:
            continue
        acc = sum(1 for r in runs if r.get("correct")) / len(runs)
        accs.append(acc)
        if rec.get("ceiling") is not None:
            ceil.append(bool(rec["ceiling"]))
            if rec["ceiling"]:
                inside.append(acc)
    mean = lambda xs: (sum(xs) / len(xs)) if xs else None      # noqa: E731
    return {"n": len(accs), "accuracy": mean(accs), "ceiling": mean([1.0 if c else 0.0 for c in ceil]),
            "accuracy_given_ceiling": mean(inside)}
