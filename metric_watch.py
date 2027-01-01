#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""指标预警与变化拆解(DR-265)。

取数全部经 metric_options.query 按登记的计算规则编译,不另算一套;只做比较和汇总,不调用大模型。"""
import calendar
import re
from typing import Any

import metric_contract
import metric_options

KINDS = ("below", "above", "drop", "rise")       # 低于、高于某个值;比上月下降、上升超过某个百分比
MAX_RULES = 100
MAX_DIMENSIONS = 8
MAX_VALUES = 300                                   # 取值更多的维度(如订单号)拆开看没有意义
MOVERS = 5


def clean(body):
    """页面提交的内容 → 一条规则;不合要求时抛 Refused。"""
    kind, value = body.get("kind"), body.get("value")
    if kind not in KINDS:
        raise metric_options.Refused("请选择预警条件。")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not -1e15 < value < 1e15:
        raise metric_options.Refused("请填写有效的数值。")
    if kind in ("drop", "rise") and not 0 < value <= 10000:
        raise metric_options.Refused("变化幅度请填 0 到 10000 之间的百分数。")
    metric, scope = body.get("metric"), body.get("scope")
    if not isinstance(metric, str) or not metric:
        raise metric_options.Refused("请选择指标。")
    return {"graph": str(body.get("graph") or ""), "metric": metric, "scope": scope if isinstance(scope, str) and scope else None,
            "kind": kind, "value": value, "note": str(body.get("note") or "").strip()[:200]}


def _rows(run, db, analysis):
    """→ [(分组, 数值)]。结果超过上限时返回 None。"""
    data = run(analysis["sql"], db=db)
    if data.get("truncated"):
        return None
    columns = data["columns"]
    value = next(iter(analysis["measures"].values()))
    label = next(c for c in columns if c != value)
    return [(row[label], row[value]) for row in data["rows"]]


def _previous(month):
    year, number = map(int, month.split("-"))
    return f"{year - (number == 1)}-{(number - 2) % 12 + 1:02d}"


def _complete(month, last_day):
    """这个月的数据是否到了月底。月中的数不能拿来和整月比。"""
    year, number = map(int, month.split("-"))
    return last_day >= f"{month}-{calendar.monthrange(year, number)[1]:02d}"


def monthly(run, db, ir, metric, scope=None, english=False):
    """按月的数值,以及最近一个完整的月份。"""
    picked = metric_options.query(db, ir, {"metric": metric, "by": "time:month", "scope": scope}, english)
    if picked["needs_scope"]:
        raise metric_options.Refused("这个指标有几种统计范围，请先选定一种。" if not english else "This metric has several scopes. Choose one first.")
    series = [(str(m), v) for m, v in _rows(run, db, picked["analysis"]) or [] if re.fullmatch(r"\d{4}-\d{2}", str(m)) and v is not None]
    covered = picked["analysis"]["explain"]["range"]
    if covered and series and not _complete(series[-1][0], covered[1]):
        partial, series = series[-1][0], series[:-1]
    else:
        partial = None
    return {"series": series, "partial": partial, "name": picked["contract"]["name"], "unit": picked["contract"].get("unit") or ""}


def check(rule, result):
    """规则对照最近一个完整月份;规则自己的阈值是 value,当前数值是 current。state:alert 触发、ok 未触发、unknown 数据不足。"""
    series = dict(result["series"])
    if not series:
        return {"state": "unknown", "reason": "no_data"}
    month = result["series"][-1][0]
    now, before = series[month], series.get(_previous(month))
    change = 100.0 * (now - before) / abs(before) if before else None
    out = {"month": month, "current": now, "before": before, "change": change}
    if rule["kind"] in ("below", "above"):
        hit = now < rule["value"] if rule["kind"] == "below" else now > rule["value"]
    elif change is None:
        return {**out, "state": "unknown", "reason": "no_previous"}
    else:
        hit = change <= -rule["value"] if rule["kind"] == "drop" else change >= rule["value"]
    return {**out, "state": "alert" if hit else "ok"}


def breakdown(run, db, ir, metric, month, scope=None, english=False):
    """这个月比上月的变化按各维度拆开:哪些取值变得最多。

    只有求和、计数的指标才给出占总变化的比例;比率和平均值各部分不能相加,只列各自的变化。"""
    before = _previous(month)
    entry = next((m for m in metric_options.catalog(db, ir, english) if m["id"] == metric), None)
    if not entry:
        raise metric_options.Refused("指标不存在或已停用。" if not english else "This metric does not exist or is retired.")
    total: dict[str, Any] = {}
    out: list[dict[str, Any]] = []
    seen: list[list[float]] = []
    additive = False
    for m in (before, month):
        picked = metric_options.query(db, ir, {"metric": metric, "by": "time:month", "period": [m, m], "scope": scope}, english)
        additive = metric_contract.algebra(picked["contract"])["kind"] == "additive"
        total[m] = next((v for _k, v in _rows(run, db, picked["analysis"]) or []), None)
    delta = total[month] - total[before] if None not in total.values() else None
    for dim in [d for d in entry["dims"] if not d["id"].startswith("time:")][:MAX_DIMENSIONS]:
        values = []
        try:
            for m in (before, month):
                picked = metric_options.query(db, ir, {"metric": metric, "by": dim["id"], "period": [m, m], "scope": scope}, english)
                values.append(_rows(run, db, picked["analysis"]))
        except metric_options.Refused:
            continue
        if None in values or max(map(len, values)) > MAX_VALUES:
            continue
        old, new = dict(values[0]), dict(values[1])
        moves: list[dict[str, Any]] = [{"value": "" if k is None else str(k), "before": old.get(k), "now": new.get(k),
                  "delta": (new.get(k) or 0) - (old.get(k) or 0)} for k in {**new, **old}
                 if additive or (old.get(k) is not None and new.get(k) is not None)]
        spread = sum(abs(x["delta"]) for x in moves)
        if len(moves) < 3 or not spread:                     # 只有两种取值的维度几乎总是“集中”,说明不了问题
            continue
        moves.sort(key=lambda x: -abs(x["delta"]))
        if additive and delta:
            for x in moves:
                x["share"] = 100.0 * x["delta"] / delta
        # 变化越集中在少数取值上,这个维度越能说明问题;扣除取值少的维度天然偏高的部分
        shape = sorted(round(x["delta"], 6) for x in moves)
        if shape in seen:                                    # 与前面的维度一一对应(如产品和规格),不重复列
            continue
        seen.append(shape)
        focus = abs(moves[0]["delta"]) / spread - 1 / len(moves)
        out.append({"id": dim["id"], "label": dim["label"], "focus": focus, "moves": moves[:MOVERS], "values": len(moves)})
    out.sort(key=lambda d: -d["focus"])
    return {"month": month, "previous": before, "now": total[month], "before": total[before], "delta": delta, "additive": additive,
            "name": entry["name"], "unit": entry["unit"], "dimensions": out}
