#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""答案的结果记录与数值匹配(DR-122、DR-128)。

一个答案里,表格、文字说明和依据卡各有各的数字。这里做两件事,让它们对得上:

1. **结果记录**:每个查询结果按「SQL + 返回的数据」得到一个编号,同样的查询在同样的数据上编号相同;
   答案带一份记录,列出用的是哪张图谱、哪个版本状态、哪几个结果。表格、依据卡、导出都引用这个编号。
2. **数值匹配**:文字说明里的数字逐个到查询结果里找对应的数值——结果里的值、行数、合计 / 最大 / 最小 / 平均、
   相邻值的差与增长率。匹配时看三样(DR-128):
   - 符号:写了负号的数字只和负值匹配;没写负号的数字要和负值匹配,前后得有「下降、减少、亏损」这类词。
   - 单位:数字后面写了「万」「亿」时,按这个单位和列的单位换算后比较;没写单位时只按原值比较。
   - 所属行:一句话里点了某一行的名字(如客户名),这句话里的数字就要出自那一行,或者是整张表的汇总值。
   每个匹配上的数字记下它对应结果里的哪一行哪一列,或者哪一种汇总。

这项检查只说明「文字里的数字在结果里有对应的数值」,不说明推理过程正确,所以叫数值匹配,不叫核验。
只做确定性处理,不调模型,不依赖 Web 层。宁可放过也不误报:只检查有小数、带百分号、带千分位或不小于 100 的数字,
问句里出现过的数字、日期、编号里的数字不检查。
"""
from __future__ import annotations

import hashlib
import json
import re
import time

MAX_ROWS = 2000              # 参与核对的行数上限
MAX_PAIR_ROWS = 60           # 计算差与增长率时每列最多取的行数
_DATE = re.compile(r"(?<!\d)\d{4}[-/年]\d{1,2}(?:[-/月]\d{1,2}日?)?|(?<!\d)\d{1,2}月\d{1,2}[日号]?|(?<!\d)\d{1,2}:\d{2}(?::\d{2})?")
# 数字串先整段取出(匹配一旦从数字开始就不会失败,不回溯),再在 _num_spans 里按「后面不能紧跟字母、数字、
# 下划线、斜杠或连字符」取最长的合法前缀。等价于在正则末尾加否定前瞻,但不会因前瞻失败而反复回溯。
_NUM_RUN = re.compile(r"(?<![A-Za-z0-9_.\-/])-?\d[\d,]*(?:\.\d+)?%?")
_NUM_BAD_NEXT = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_/-")


def _num_spans(text):
    """文字里的数字片段 [(起点, 终点, 原文)]。"""
    out, pos = [], 0
    while (m := _NUM_RUN.search(text, pos)):
        tok, start = m.group(0), m.start()
        cut = next((k for k in range(len(tok), 0, -1)
                    if tok[:k] != "-" and tok[k - 1] not in ".-" and (k == len(tok) or tok[k] in ",.%")
                    and (k == len(tok) or tok[k - 1] != "%")
                    and text[start + k:start + k + 1] not in _NUM_BAD_NEXT), 0)
        if cut:
            out.append((start, start + cut, tok[:cut]))
            pos = start + cut
        else:
            pos = start + 1
    return out
_UNITS = {"万": 1e4, "亿": 1e8}
_DOWN = re.compile(r"下降|减少|降低|下滑|下跌|回落|缩减|亏损|提前|不足|缺口|负|跌|降|少|低|早|欠|缺")
_CLAUSE = re.compile(r"[，。；;\n！？!?]|,(?!\d)|(?<=[A-Za-z0-9%])\.(?=\s+[A-Z0-9]|\s{4,}|\s*$)")   # 日期已换成等长空格,句点后的长空格就是以日期开头的下一句
MAX_LABELS = 400             # 参与「所属行」判断的行名个数上限


def result_id(result):
    """查询结果的编号:SQL 与返回数据的摘要。数据或查询变了,编号就变。"""
    data = result.get("data") or {}
    blob = json.dumps([result.get("sql") or "", data.get("columns") or [], data.get("rows") or []],
                      ensure_ascii=False, sort_keys=True, default=str)
    return "r_" + hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


def build(results, graphs=(), release="", source=""):
    """给每个结果写上编号,返回这份答案的结果记录。"""
    items = []
    for r in results or []:
        if not isinstance(r, dict):
            continue
        r["result_id"] = result_id(r)
        data = r.get("data") or {}
        items.append({"result_id": r["result_id"], "title": r.get("title") or "", "row_count": len(data.get("rows") or []),
                      "columns": list(data.get("columns") or [])[:60]})
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    answer = hashlib.sha1(("|".join(i["result_id"] for i in items) + "|" + ",".join(graphs or ())).encode()).hexdigest()[:12]
    return {"answer_id": "a_" + answer, "generated_at": stamp, "graphs": list(graphs or ()), "release": release or "",
            "source": source or "", "results": items}


def _num(text):
    try:
        return float(str(text).replace(",", "").rstrip("%"))
    except ValueError:
        return None


def _decimals(token):
    body = token.rstrip("%").replace(",", "")
    return len(body.split(".")[1]) if "." in body else 0


def numbers_in(text, ignore=""):
    """文字里值得核对的数字。返回 [(原文片段, 数值, 小数位数, 是否百分数)]。"""
    return [(n["token"], n["value"], n["decimals"], n["percent"]) for n in _numbers(text, ignore)]


def _numbers(text, ignore=""):
    """同 numbers_in,另带:紧跟的单位(万 / 亿)、是否写了负号、前后有没有表示减少的词、所在的那一句。"""
    cleaned = _DATE.sub(lambda m: " " * len(m.group(0)), str(text or ""))
    skip = {tok.rstrip("%").replace(",", "") for _s, _e, tok in _num_spans(_DATE.sub(" ", str(ignore or "")))}
    bounds = [0] + [m.end() for m in _CLAUSE.finditer(cleaned)] + [len(cleaned)]
    out, seen = [], set()
    for m_start, m_end, tok in _num_spans(cleaned):
        val = _num(tok)
        body = tok.rstrip("%").replace(",", "")
        if val is None or body in skip or tok in seen:
            continue
        if not ("." in body or tok.endswith("%") or "," in tok or abs(val) >= 100):
            continue
        seen.add(tok)
        after = cleaned[m_end:m_end + 3].lstrip()
        unit = next((u for u in _UNITS if after.startswith(u)), "") if not tok.endswith("%") else ""
        start = max(x for x in bounds if x <= m_start)
        end = min(x for x in bounds if x >= m_end)
        out.append({"token": tok, "value": val, "decimals": _decimals(tok), "percent": tok.endswith("%"), "unit": unit,
                    "negative": tok.startswith("-"),
                    "down": bool(_DOWN.search(cleaned[max(start, m_start - 10):m_start] + cleaned[m_end:min(end, m_end + 5)])),
                    "range": not re.search(r"[从由自]\s{0,3}-?\d[\d,.]{0,30}%?\s{0,3}\S{0,3}?\s{0,3}(?:到|至)", cleaned[start:end])
                             and bool(re.search(r"\d%?\s{0,3}(?:[–—~～-]|至|到)$", cleaned[max(start, m_start - 4):m_start].rstrip())
                                  or re.match(r"(?:[–—~～-]|至|到)\s{0,3}-?\d", cleaned[m_end:m_end + 4].lstrip())),
                    "clause": str(text or "")[start:end], "pos": m_start - start})
    return out


def _col_unit(name):
    """列名里写明的单位(收入_万、金额(亿元))→ 换算系数;没写返回 None。"""
    n = str(name or "")
    return next((f for u, f in _UNITS.items() if re.search(u + r"元?[)）]?$|[_(（]" + u, n)), None)


def _cell_num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str) and len(v) <= 24 and re.fullmatch(r"-?[\d,]+(\.\d+)?%?", v.strip()):
        return _num(v)
    return None


def _known(results, extra=()):
    """查询结果里能当作出处的数值 → ([(数值, 列的单位系数或 None, 出处说明)] 单元格, 同样结构的汇总与推算值)。"""
    cells: list[tuple[float, float | None, str]] = []
    derived: list[tuple[float, float | None, str]] = []
    for v in extra or ():
        n = _num(v) if isinstance(v, str) else (float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None)
        if n is not None:
            derived.append((n, None, "依据卡中的值"))
    for ri, r in enumerate(results or []):
        all_rows = (r.get("data") or {}).get("rows") or []
        name = str(r.get("title") or f"结果{ri + 1}")
        derived.append((float(len(all_rows)), None, f"{name}的行数"))
        cols: dict[str, list[float]] = {}
        for i, row in enumerate(all_rows[:MAX_ROWS]):
            if not isinstance(row, dict):
                continue
            for k, v in row.items():
                n = _cell_num(v) if k != "_row" else None
                if n is not None:
                    cells.append((n, _col_unit(k), f"{name} 第 {row.get('_row', i + 1)} 行「{k}」"))
                    cols.setdefault(str(k), []).append(n)
        for col, series in cols.items():
            if len(series) < 2:
                continue
            u = _col_unit(col)
            total = sum(series)
            derived += [(total, u, f"「{col}」合计"), (max(series), u, f"「{col}」最大值"), (min(series), u, f"「{col}」最小值"),
                        (total / len(series), u, f"「{col}」平均值"), (max(series) - min(series), u, f"「{col}」最大值与最小值之差")]
            head = series[:MAX_PAIR_ROWS]
            pairs = [(i, i + 1) for i in range(len(head) - 1)]
            if len(head) > 2:
                pairs.append((0, len(head) - 1))
            for i, j in pairs:
                x, y = head[i], head[j]
                where = f"「{col}」第 {i + 1} 行与第 {j + 1} 行"
                derived += [(y - x, u, where + "之差"), (x - y, u, where + "之差")]
                if x:
                    derived += [((y - x) / x * 100, None, where + "的增长率"), (y / x * 100, None, where + "之比")]
                if y:
                    derived.append(((x - y) / y * 100, None, where + "的增长率"))
            if total:
                derived += [(x / total * 100, None, f"「{col}」第 {i + 1} 行占合计的比例") for i, x in enumerate(head)]
    return cells, derived


def known_values(results, extra=()):
    """查询结果里能当作出处的数值(不带出处说明)。"""
    cells, derived = _known(results, extra)
    return {v for v, _u, _s in cells + derived}


def _find(n, known):
    """这个数字对应已知数值里的哪一个 → (出处说明, "") | (None, "sign") | (None, "")。允许四舍五入。"""
    tol = 0.5 * 10 ** (-n["decimals"]) + 1e-9
    value, flipped = n["value"], False
    for k, unit, src in known:
        if n["percent"]:
            scales: tuple[float, ...] = (1.0, 100.0)                    # 结果里是百分数,或是 0~1 的比率
        elif n["unit"]:
            f = _UNITS[n["unit"]]
            scales = ((unit / f),) if unit else (1.0 / f, 1.0)             # 列写明了单位:按两个单位换算;没写:原值或已是该单位
        else:
            scales = (1.0,)
        for s in scales:
            if abs(k * s - value) <= tol:
                return src, ""
            if abs(-k * s - value) <= tol and value > 0:               # 结果是负值而文字没写负号:前后要有表示减少的词
                if n["down"]:
                    return src, ""
                flipped = True
    return None, ("sign" if flipped else "")


def _labels(results):
    """结果里可以当作行名的文字 → {文字: [(结果序号, 行)]}。"""
    out: dict[str, list[tuple[int, dict]]] = {}
    for ri, r in enumerate(results or []):
        for i, row in enumerate(((r.get("data") or {}).get("rows") or [])[:MAX_ROWS]):
            if not isinstance(row, dict):
                continue
            for v in row.values():
                if isinstance(v, str) and 2 <= len(v.strip()) <= 40 and _cell_num(v) is None:
                    if v.strip() not in out and len(out) >= MAX_LABELS:
                        continue
                    out.setdefault(v.strip(), []).append((ri, {**row, "_row": i + 1}))
    return out


def _named(clause, labels):
    """这一句里点到的行名。含字母数字的行名要求前后不是字母数字(C1 不算点到 C10)。"""
    return [w for w in labels if (re.search(r"(?<![A-Za-z0-9])" + re.escape(w) + r"(?![A-Za-z0-9])", clause)
                                  if re.search(r"[A-Za-z0-9]", w) else w in clause)]


def _col_names(results):
    """各数值列在文字里可能的叫法 → {叫法: 列名}。列名本身、去掉单位后缀的列名;
    三个字以上的中文列名另认前两个字(「覆盖天数」写成「覆盖」),前提是这两个字只对应一列。"""
    cols: list[str] = []
    for r in results or []:
        for row in ((r.get("data") or {}).get("rows") or [])[:200]:
            for k, v in row.items() if isinstance(row, dict) else ():
                if isinstance(v, (int, float)) and not isinstance(v, bool) and str(k) not in cols and k != "_row":
                    cols.append(str(k))
    names: dict[str, str] = {}
    short: dict[str, list[str]] = {}
    for c in cols:
        bare = re.sub(r"[_(（]?(万|亿)元?[)）]?$", "", c).strip("_ ")
        for n in {c, bare}:
            if len(n) >= 2:
                names[n] = c
        if len(bare) >= 3 and re.fullmatch(r"[\u4e00-\u9fff]+", bare):
            short.setdefault(bare[:2], []).append(c)
    for n, cs in short.items():
        if len(cs) == 1 and n not in names:
            names[n] = cs[0]
    return names


_UNIT_WORDS = "万元|亿元|元|万|亿|天|小时|分钟|秒|个|件|台|套|吨|千克|公斤|kg|人|次|条|单|张|笔|%|％"


def _near_col(n, names):
    """这个数字前面最近点到的列(前面没有就取后面最近的);句子里没点任何列名返回 None。"""
    clause, pos = n["clause"], n.get("pos", 0)
    spans = []
    for name, col in names.items():
        spans += [(m.start(), m.end(), col) for m in re.finditer(re.escape(name), clause)]
    if not spans:
        return None
    before = [s for s in spans if s[1] <= pos]
    if before:
        return max(before, key=lambda s: (s[1], s[1] - s[0]))[2]
    return min(spans, key=lambda s: (s[0], s[0] - s[1]))[2]


def _other_column(n, pool, derived, names):
    """数字对上了单元格,但句子里点的是另一列 → (句子里点的列, 数值实际所在的列);没有问题返回 None。"""
    near = _near_col(n, names)
    if not near:
        return None
    hit_cols = [m.group(1) for c in pool if _find(n, [c])[0] for m in [re.search(r"「([^」]+)」$", c[2])] if m]
    if not hit_cols or near in hit_cols:
        return None
    end = n.get("pos", 0) + len(n["token"])
    for name, col in names.items():                  # 列名紧跟在数字后面,中间只隔一个单位(「5300 元销售额」)
        m = re.match(r"\s*(?:%s)?\s*的?" % _UNIT_WORDS + re.escape(name), n["clause"][end:])
        if m and col in hit_cols:
            return None
    if _find(n, [d for d in derived if d[2].startswith(f"「{near}」")])[0]:      # 是所点那一列的合计、差值等
        return None
    return near, hit_cols[0]


def _share_by_id(n, prefix, names, results):
    """“产线ID 1 为 13.53%”中，编号定位记录，百分数须与该记录的占比列一致。"""
    if not n["percent"]:
        return None
    column = _near_col(n, names)
    if not column or not column.lower().endswith(("id", "编号")):
        return None
    key = re.fullmatch(r"\s*(\d+)\s*(?:为|占|是)", prefix.rpartition(column)[2])
    if not key:
        return None
    candidates = []
    for result in results or []:
        rows = (result.get("data") or {}).get("rows") or []
        for i, row in enumerate(rows[:MAX_ROWS], 1):
            if not isinstance(row, dict) or str(row.get(column)) != key[1]:
                continue
            for field, val in row.items():
                if str(field).endswith(("占比", "百分比")) and (num := _cell_num(val)) is not None:
                    candidates.append((num, None, f"{result.get('title', '')} 第 {i} 行「{field}」"))
    return candidates[0] if len(candidates) == 1 else None


def check_narrative(narrative, results, question="", extra=()):
    """文字说明里的数字逐个找对应的数值。返回
    {"checked": 检查了几个, "unverified": [没通过的原文片段], "issues": [{"token", "kind", "detail"}], "matched": [{"token", "source"}]}。
    kind:no_source 结果里没有这个数值;sign 与结果符号相反;other_row 这个数值在结果里属于另一行;
    other_column 这个数值在结果里属于另一列(句子里点了列名时才检查)。"""
    nums = _numbers(narrative, ignore=question)
    if not nums:
        return {"checked": 0, "unverified": []}
    cells, derived = _known(results, extra)
    single = _known([r for r in results or [] if len((r.get("data") or {}).get("rows") or []) == 1])[0]
    labels = _labels(results)
    names = _col_names(results)
    issues, matched = [], []
    for n in nums:
        # “月度产量趋势”216行指该结果的行数。产量列即使也有216，仍不能据此核实行数。
        prefix = n["clause"][:n["pos"]].rstrip()
        suffix = n["clause"][n["pos"] + len(n["token"]):].lstrip()
        # “共 1200 条”既可能是结果行数，也可能是 COUNT(*) 查出的条数：说“条”且某个单元格正是这个数时按单元格核对。
        # 只认单行结果(COUNT 类)：多行结果里某列恰好等于这个数，不能用来核实“共 N 条”。
        counted = suffix.startswith("条") and _find(n, single)[0]
        if not counted and n["token"].replace(",", "").isdigit() and re.match(r"[行条](?:$|数据|记录|明细|[，,。；;、\s])", suffix):
            label = re.sub(r"(?:共计|共有|共|返回|共返回|查询返回)?\s*$", "", prefix).rstrip(" ”」】")
            every = [d for d in derived if d[2].endswith("的行数")]
            counts = [d for d in every if label.endswith(d[2][:-3])]
            if len(counts) == 1:
                expected, _, source = counts[0]
                if n["value"] == expected:
                    matched.append({"token": n["token"], "source": source})
                else:
                    issues.append({"token": n["token"], "kind": "no_source", "detail": f"{source}为 {int(expected)}，与说明不符"})
                continue
            # “共 216 行”说的是行数，只能与实际行数核对，不能因为某个单元格恰好是 216 就算对上。
            # “前 216 行”“超过 216 条”不是在报行数，仍按普通数值处理。
            if every and not re.search(r"(?:前|后|头|末|第|每|首|超过|不足|至少|最多|大?约|近)\s*$", prefix):
                same = [d for d in every if d[0] == n["value"]]
                if same:
                    matched.append({"token": n["token"], "source": same[0][2]})
                else:
                    actual = "、".join(f"{d[2]}为 {int(d[0])}" for d in every[:3])
                    issues.append({"token": n["token"], "kind": "no_source", "detail": f"{actual}，与说明的 {n['token']} 不符"})
                continue
        share = _share_by_id(n, prefix, names, results)
        if share:
            if _find(n, [share])[0]:
                matched.append({"token": n["token"], "source": share[2]})
            else:
                issues.append({"token": n["token"], "kind": "other_row", "detail": f"{n['token']} 与{share[2]}不符"})
            continue
        named = _named(n["clause"], labels) if labels else []
        src, why = None, ""
        pool = cells
        if named:
            rows: dict[int, list[dict]] = {}
            for w in named:
                for ri, row in labels[w]:
                    if row not in rows.setdefault(ri, []):
                        rows[ri].append(row)
            own = [{"title": (results[ri].get("title") or f"结果{ri + 1}"), "data": {"rows": rs}} for ri, rs in rows.items()]
            own_cells, own_derived = _known(own)
            pool = own_cells
            src, why = _find(n, own_cells + [d for d in own_derived if "行数" not in d[2]])
            if not src and why != "sign":
                # 整张表的汇总值、依据卡里的值;最大 / 最小值本身是别的行的值,句子里说了「最高、最低」才算
                extreme = re.search(r"最[高大低小多少]|峰值|第一|垫底", n["clause"]) is not None
                src, why = _find(n, [d for d in derived if extreme or not d[2].endswith(("最大值", "最小值"))])
            if not src and why != "sign" and n.get("range"):
                src, why = _find(n, cells)             # 区间的两端可以是任何一行的值(DR-131)
            if not src and why != "sign":
                other, _w = _find(dict(n, down=True), cells)
                if other:
                    issues.append({"token": n["token"], "kind": "other_row",
                                   "detail": f"「{named[0]}」这一句里的 {n['token']} 在结果里是{other}"})
                    continue
        else:
            src, why = _find(n, cells + derived)
        wrong = _other_column(n, pool, derived, names) if src else None
        if wrong:                                      # 数值对得上,但是另一列的(DR-129):覆盖天数写成了库存的数
            issues.append({"token": n["token"], "kind": "other_column",
                           "detail": f"{n['token']} 在结果里是「{wrong[1]}」列的值,文字里说的是「{wrong[0]}」"})
        elif src:
            matched.append({"token": n["token"], "source": src})
        elif why == "sign":
            issues.append({"token": n["token"], "kind": "sign", "detail": f"{n['token']} 在结果里是负值,文字里没有写出"})
        else:
            issues.append({"token": n["token"], "kind": "no_source", "detail": f"{n['token']} 在结果里没有匹配的数值"})
    return {"checked": len(nums), "unverified": [i["token"] for i in issues][:8], "issues": issues[:8], "matched": matched[:20]}


def flag_text(check, english=False):
    """给使用者看的提示;没有问题返回空串。"""
    check = check or {}
    issues = check.get("issues") or [{"detail": f"{t} 在结果里没有匹配的数值"} for t in check.get("unverified") or []]
    if not issues:
        return ""
    if english:
        tokens = ", ".join(str(i.get("token") or "") for i in issues) if check.get("issues") else ", ".join(map(str, check["unverified"]))
        return f"Number check: {tokens} in the text could not be matched to the right value in the results. Rely on the table."
    return "数值匹配:文字说明里的 " + ";".join(i["detail"] for i in issues) + "。可能是推算或笔误,请以表格为准"
