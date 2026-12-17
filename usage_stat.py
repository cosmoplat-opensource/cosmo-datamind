#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按本体记录对象和指标使用情况（DR-026）。

统计从开始记录时累计，不保存问题原文。对象在统计期内没有调用记录，
可能与统计时长、业务周期或对象匹配规则有关。
"""
import json
import logging
import os
import tempfile
import threading
import time

_LOCK = threading.Lock()


def _path(workdir):
    return os.path.join(workdir, "ont_usage.json")


class _Unreadable(Exception):
    """统计文件存在但读不出来。"""


def _load(workdir, strict=False):
    """文件不存在 → 空统计。文件存在却读不出:报表按空统计展示;strict(读了要写回)时抛出,
    由 record 放弃这一次记录——照空统计写回会把累计的数字清零。utf-8-sig:带 BOM 的文件照常读。"""
    try:
        with open(_path(workdir), encoding="utf-8-sig") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except FileNotFoundError:
        return {}
    except Exception:
        pass
    logging.getLogger(__name__).warning("使用统计文件无法读取,原文件未改动;修复或移走后恢复记录")
    if strict:
        raise _Unreadable()
    return {}


def record(workdir, graph, object_keys, kind="query"):
    """记录一次本体调用。object_keys 为本次真实触达的对象键列表。

    失败静默:统计不可用不应导致问数失败——这是旁路,不是主路。
    """
    if not object_keys:
        return
    try:
        with _LOCK:
            d = _load(workdir, strict=True)
            g = d.setdefault(graph or "_", {})
            for k in set(object_keys):
                e = g.setdefault(k, {"query": 0, "diagnose": 0, "action": 0, "last": ""})
                if kind in e:
                    e[kind] += 1
                e["last"] = time.strftime("%Y-%m-%d %H:%M:%S")
            # 临时文件名每次不同:固定的 .tmp 名字可能被预先放好的文件或链接占用
            fd, tmp = tempfile.mkstemp(prefix="ont_usage.", suffix=".tmp", dir=workdir)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(d, f, ensure_ascii=False, indent=1)
                os.replace(tmp, _path(workdir))      # 原子替换,避免读到半截文件
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
    except Exception:
        pass


def report(workdir, ir, graph):
    """使用度报告 + 建模优先级建议。"""
    usage = _load(workdir).get(graph or "_", {})
    objs = ir.get("objects", [])

    # 关系证据强度按对象聚合:一个对象参与的关系里有多少是已核验的
    if "links" in ir:
        rels, sk, tk = ir["links"], "source", "target"
    else:
        rels, sk, tk = ir.get("relations", []), "source_concept", "target_concept"
    strong: dict = {}
    weak: dict = {}
    for r in rels:
        st = (r.get("status") or "")
        counts = strong if st in ("verified", "asserted") else weak
        for side in (r.get(sk), r.get(tk)):
            if not side:
                continue
            counts[side] = counts.get(side, 0) + 1
    rows = []
    for i, o in enumerate(objs):
        key = o.get("id") or o.get("name") or f"_obj{i}"
        u = usage.get(key, {})
        total = sum(u.get(k, 0) for k in ("query", "diagnose", "action"))
        rows.append({
            "key": key, "cn": o.get("cn") or o.get("name") or key,
            "table": o.get("table") or "",
            "calls": total, "detail": {k: u.get(k, 0) for k in ("query", "diagnose", "action")},
            "last": u.get("last", ""),
            "strong_rels": strong.get(key, 0), "weak_rels": weak.get(key, 0),
        })
    rows.sort(key=lambda x: -x["calls"])

    called = [r for r in rows if r["calls"] > 0]
    hi = called[:max(1, len(called) // 3)] if called else []      # 使用频次前三分之一视为高频
    advice = []
    for r in hi:
        if r["weak_rels"] > 0:
            advice.append({
                "priority": "high", "object": r["key"], "cn": r["cn"],
                "reason": f"高频使用({r['calls']} 次)但仍有 {r['weak_rels']} 条候选关系",
                "action": "优先核对该对象的候选关系，补充数据验证或人工评审记录。",
            })
    zero = [r for r in rows if r["calls"] == 0]
    if zero and called:
        advice.append({
            "priority": "low", "object": None, "cn": None,
            "reason": f"{len(zero)}/{len(rows)} 个对象自统计以来零调用",
            "action": "结合统计窗口和业务周期核对未调用原因。",
        })
    # 指标使用度(DR-054):键以 metric: 开头;高频 × candidate 的指标优先补核验/人工确认计算规则
    mstat, labels, legacy_names = {}, {}, {}
    for arr in ((ir.get("metric_layers") or {}).values() if isinstance(ir.get("metric_layers"), dict) else []):
        for m in (arr or []):
            if isinstance(m, dict) and m.get("name"):
                code = m.get("id") or m["name"]
                mstat[code] = m.get("status") or ("candidate" if m.get("candidate", True) else "")
                labels[code] = m["name"]
                legacy_names[m["name"]] = code if m["name"] not in legacy_names else None
    mrows = []
    for k, u in usage.items():
        if not k.startswith("metric:"):
            continue
        code = k[7:] if k[7:] in labels else legacy_names.get(k[7:]) or k[7:]
        mrows.append({"name": labels.get(code, k[7:]), **({"id":code} if code in labels and labels[code] != code else {}),
                      "calls": sum(u.get(x, 0) for x in ("query", "diagnose", "action")),
                      "status": mstat.get(code, "unknown"), "last": u.get("last", "")})
    mrows.sort(key=lambda x: -x["calls"])
    for r in mrows[:max(1, len(mrows) // 3)] if mrows else []:
        if r["status"] in ("candidate", "unknown") and r["calls"] > 0:
            advice.append({
                "priority": "high", "object": None, "cn": r["name"], "metric": r["name"],
                "reason": f"指标「{r['name']}」被问到 {r['calls']} 次,计算规则状态仍为 {r['status']}",
                "action": "补参照 SQL/参考基准重跑核验,或由业务确认计算规则后置 certified——计算规则未核验却高频使用,风险最高",
            })
    return {
        "graph": graph, "objects": len(rows),
        "metrics": mrows[:20],
        "called": len(called), "uncalled": len(rows) - len(called),
        "coverage": round(len(called) * 100.0 / len(rows), 1) if rows else 0.0,
        "top": rows[:20], "advice": advice,
        "note": "调用次数自启用统计时起累计。请结合统计窗口和业务周期核对未调用的对象。",
    }
