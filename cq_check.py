#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按本体结构核验业务验收问题（Competency Questions）。

检查问题中的对象能否唯一定位，以及对象之间是否有可用的业务关系路径。
结果区分结构可达、证据不足和结构不可达。数据范围和指标口径需要另行核对。
"""
import re
from collections import deque

from ir_shape import bound_relations, obj_names as _obj_names, rel_role, semantic_status

def relation_is_strong(relation):
    """判定业务关系能否用于验收和查询。

    人工确认可覆盖旧模型的 fail 记录。人工否决、语义争议和明确驳回均优先于确认。
    """
    if relation.get("relation_kind", "business") not in ("business", "业务逻辑"):
        return False
    if relation.get("human_review") == "rejected":
        return False
    status = relation.get("status") or relation.get("evidence_status") or ""
    semantic = semantic_status(relation)
    if semantic in {"rejected", "disputed"}:
        return False
    if status == "asserted":
        return True
    if ((relation.get("evidence") or {}).get("cross_check") or {}).get("verdict") == "refuted":
        return False
    return status == "verified" and semantic != "fail"


def object_key(o, idx):
    """对象在关系端点中使用的键:demo 用 id,app 用 name;都缺则退化为序号占位"""
    return o.get("id") or o.get("name") or o.get("cn") or f"_obj{idx}"


def anchor_objects(question, ir):
    """匹配完整名称和别名。同一位置优先采用较长名称，保留其他位置的独立匹配。"""
    q = (question or "").lower()
    candidates = []
    for i, o in enumerate(ir.get("objects", [])):
        key = object_key(o, i)
        for nm in _obj_names(o):
            n = nm.lower()
            # 中文名 ≥2 字、英文标识 ≥3 字符才参与匹配,避免单字/短码误命中
            if not (len(n) >= 2 if re.search(r"[一-鿿]", n) else len(n) >= 3):
                continue
            # 英文标识符可紧邻中文，但 fact_ap 不应命中 fact_ap_archive。
            token = re.escape(n)
            if n.isascii():
                token = r"(?<![a-z0-9_])" + token + r"(?![a-z0-9_])"
            for match in re.finditer(token, q):
                candidates.append({
                    "key": key, "matched": nm, "cn": o.get("cn") or o.get("name") or key,
                    "start": match.start(), "end": match.end(),
                })

    hits, seen = [], set()
    # 按起点升序、终点降序处理。完全重合的别名保留各自的对象，供业务方消歧。
    left = right = -1
    for candidate in sorted(candidates, key=lambda x: (x["start"], -x["end"])):
        start, end = candidate["start"], candidate["end"]
        if end <= right and (start, end) != (left, right):
            continue
        left, right = start, end
        if candidate["key"] in seen:
            continue
        hits.append({k: candidate[k] for k in ("key", "matched", "cn")})
        seen.add(candidate["key"])
    return hits


def _adj(ir, strong_only):
    """无向邻接表。strong_only=True 时只保留证据充分的边。"""
    g: dict = {}
    for r in bound_relations(ir):
        if strong_only and not relation_is_strong(r):
            continue
        s, t = r["source"], r["target"]
        if not s or not t:
            continue
        g.setdefault(s, set()).add(t)
        g.setdefault(t, set()).add(s)
    return g


def _path(g, a, b):
    """按广度优先搜索查找最短路径，不连通时返回 None。"""
    if a == b:
        return [a]
    if a not in g or b not in g:
        return None
    prev, dq = {a: None}, deque([a])
    while dq:
        cur = dq.popleft()
        for nx in sorted(g.get(cur, ()), key=str):
            if nx in prev:
                continue
            prev[nx] = cur
            if nx == b:
                out = [nx]
                while prev[out[-1]] is not None:
                    out.append(prev[out[-1]])
                return list(reversed(out))
            dq.append(nx)
    return None


def check_one(question, ir, expect=None):
    """核验单条验收问题。expect 为可选的期望对象名列表(业务方显式声明该问题应涉及哪些对象)。"""
    anchors = anchor_objects(question, ir)
    resolved, missing_expected, ambiguous_expected = _resolve(expect or [], ir)
    # 同一别名指向多个对象时，以期望清单中的唯一对象消歧。
    declared = {obj["key"] for obj in resolved}
    matches: dict[str, set] = {}
    for hit in anchors:
        matches.setdefault(hit["matched"].lower(), set()).add(hit["key"])
    for term, candidates in matches.items():
        if len(candidates) < 2:
            continue
        selected = candidates & declared
        if not selected:
            if term not in ambiguous_expected:
                ambiguous_expected.append(term)
        else:
            anchors = [a for a in anchors if a["matched"].lower() != term or a["key"] in selected]
    seen_keys = {a["key"] for a in anchors}
    for obj in resolved:
        key = obj["key"]
        if key not in seen_keys:
            anchors.append({"key": key, "matched": str(obj["name"]), "cn": obj["cn"], "declared": True})
            seen_keys.add(key)

    if missing_expected:
        return {"question": question, "verdict": "unanswerable",
                "anchors": anchors, "path": None,
                "reason": "本体中未找到以下期望对象：" + "、".join(missing_expected),
                "fix": "核对名称和别名。确有缺项时，补充对象后重新核验。"}
    if ambiguous_expected:
        return {"question": question, "verdict": "unanswerable",
                "anchors": anchors, "path": None,
                "reason": "以下名称指代不唯一：" + "、".join(ambiguous_expected),
                "fix": "在期望对象清单（expect）中填写唯一的对象标识、名称或表名。"}

    keys = [a["key"] for a in anchors]
    if not anchors:
        return {"question": question, "verdict": "unanswerable",
                "anchors": [], "path": None,
                "reason": "未识别出问题涉及的本体对象。",
                "fix": "核对对象名称和业务别名，或填写期望对象清单。"}
    if len(keys) == 1:
        if expect and len(expect) == 1:
            return {"question": question, "verdict": "answerable",
                    "anchors": anchors, "path": [keys[0]],
                    "reason": "已找到指定的唯一对象，无需检查跨对象关系。",
                    "fix": ""}
        return {"question": question, "verdict": "partial",
                "anchors": anchors, "path": [keys[0]],
                "reason": "只识别出一个对象，尚不能确定问题是否涉及其他对象。",
                "fix": "填写期望对象清单（expect），或补充遗漏的中文名称和业务别名。"}

    g_strong, g_all = _adj(ir, True), _adj(ir, False)
    weak_pairs, broken_pairs, paths = [], [], []
    for i in range(len(keys) - 1):           # 相邻配对连通即可支撑链式追问
        a, b = keys[i], keys[i + 1]
        p = _path(g_strong, a, b)
        if p:
            paths.append(p)
            continue
        p2 = _path(g_all, a, b)
        if p2:
            weak_pairs.append((a, b))
            paths.append(p2)
        else:
            broken_pairs.append((a, b))

    if broken_pairs:
        return {"question": question, "verdict": "unanswerable",
                "anchors": anchors, "path": paths,
                "reason": "以下对象间不连通：" + "、".join(f"{a}↔{b}" for a, b in broken_pairs),
                "fix": "核对对象标识及其关系。确认存在业务联系后，再补录缺失的关系。"}
    if weak_pairs:
        return {"question": question, "verdict": "partial",
                "anchors": anchors, "path": paths,
                "reason": "以下对象之间只有候选、证据不足或语义存疑的关系路径：" +
                          "、".join(f"{a}↔{b}" for a, b in weak_pairs),
                "fix": "核对连接字段、数据验证结果和语义审核记录，确认关系是否适用于本问题。"}
    import query_evidence
    pairs = {(x, y) for path in paths for x, y in zip(path, path[1:])}
    used = [(r["source"], r["target"]) for r in bound_relations(ir) if relation_is_strong(r)
            and ((r["source"], r["target"]) in pairs or (r["target"], r["source"]) in pairs)]
    if query_evidence.trace_conflict(question,used):
        return {"question":question,"verdict":"partial","anchors":anchors,"path":paths,
                "reason":"路径只证明共用上级对象，不能证明逐笔追溯关系",
                "fix":"补充订单分配、批次等直接业务证据"}
    return {"question": question, "verdict": "answerable",
            "anchors": anchors, "path": paths,
            "reason": "已识别的对象之间存在可用的业务关系路径。",
            "fix": ""}


def _resolve(names, ir):
    """按完整名称解析期望对象、路线及链路。唯一标识优先，同名对象须先消歧。"""
    resolved, missing, ambiguous = [], [], []
    for name in names:
        needle = str(name).strip().lower()
        matches = {}
        for i, obj in enumerate(ir.get("objects", [])):
            key = object_key(obj, i)
            if any(n.lower() == needle for n in _obj_names(obj)):
                matches[key] = obj
        ids = {key: obj for key, obj in matches.items() if str(key).lower() == needle}
        matches = ids or matches
        if not matches:
            missing.append(str(name))
        elif len(matches) > 1:
            ambiguous.append(str(name))
        else:
            key, obj = next(iter(matches.items()))
            resolved.append({"name": name, "key": key, "cn": obj.get("cn") or obj.get("name") or key})
    return resolved, missing, ambiguous


def _unresolved(kind, names, missing, ambiguous):
    reasons = []
    if missing:
        reasons.append("本体中未找到以下对象：" + "、".join(missing))
    if ambiguous:
        reasons.append("以下名称指代不唯一：" + "、".join(ambiguous))
    return {kind: list(names), "verdict": "unanswerable", "missing": missing, "ambiguous": ambiguous,
            "segments": [], "reason": "。".join(reasons), "fix": "核对名称和别名，使用唯一的对象标识。"}


def check_route(route, ir, roles=None):
    """按工序顺序逐段核对直接关系的方向、指定角色及审核结果。"""
    if not isinstance(route, (list, tuple)) or len(route) < 2:
        return {"route": route, "verdict": "invalid", "reason": "路线至少需 2 个节点", "segments": []}
    resolved, missing, ambiguous = _resolve(route, ir)
    if missing or ambiguous:
        return _unresolved("route", route, missing, ambiguous)
    rels = list(bound_relations(ir))
    roles = list(roles or [])
    segments = []
    for i in range(len(resolved) - 1):
        a, b = resolved[i], resolved[i + 1]
        want = str(roles[i]).strip() if i < len(roles) and roles[i] else ""
        fwd = [r for r in rels if r["source"] == a["key"] and r["target"] == b["key"]]
        back = [r for r in rels if r["source"] == b["key"] and r["target"] == a["key"]]
        fit = [r for r in fwd if not want or rel_role(r) == want]
        seg = {"from": a["name"], "to": b["name"]}
        if want:
            seg["required_role"] = want
        strong = next((r for r in fit if relation_is_strong(r)), None)
        if strong is not None:
            seg.update(status="ok", role=rel_role(strong), verb=strong.get("verb"))
        elif fit:
            seg.update(status="weak", role=rel_role(fit[0]), verb=fit[0].get("verb"),
                       note="关系方向一致，证据或审核结果尚不满足使用条件。")
        elif fwd:
            seg.update(status="reversed",
                       note=f"所需角色为“{want}”，已登记的角色为" +
                            "、".join(rel_role(r) or "未指定" for r in fwd))
        elif back:
            seg.update(status="reversed", note="仅存在反向关系：" + "、".join(
                f"{b['name']}→{a['name']}" + (f"（{r.get('role')}）" if r.get("role") else "") for r in back))
        else:
            seg.update(status="broken", note="相邻节点之间没有直接关系。")
        segments.append(seg)
    order = ("broken", "reversed", "weak")
    worst = next((s for s in order if any(x["status"] == s for x in segments)), "ok")
    verdict = {"ok": "intact"}.get(worst, worst)
    n = sum(1 for x in segments if x["status"] == worst)
    return {
        "route": list(route), "verdict": verdict, "segments": segments,
        "intact_segments": sum(1 for x in segments if x["status"] == "ok"), "total_segments": len(segments),
        "reason": {"intact": "各段均有符合方向和角色要求的可用关系。",
                   "weak": f"{n} 段的关系方向一致，证据或审核结果尚不满足使用条件。",
                   "reversed": f"{n} 段的方向或角色与路线不符",
                   "broken": f"{n} 段之间没有直接关系"}[verdict],
        "fix": {"intact": "", "weak": "核对相关关系的连接字段、验证结果及审核记录。",
                "reversed": "核对路线顺序和各段关系的业务角色。",
                "broken": "确认相邻工序的业务联系后补录关系。"}[verdict],
    }


def _check_directed(question, route, roles, ir):
    """带路线的验收问题:按方向核验,结果折算成与结构类问题相同的三态。"""
    rep = check_route(route, ir, roles)
    verdict = {"intact": "answerable", "weak": "partial"}.get(rep["verdict"], "unanswerable")
    return {"question": question, "verdict": verdict, "kind": "directed", "route": rep.get("route"),
            "segments": rep.get("segments", []), "anchors": [], "path": None,
            "reason": rep["reason"], "fix": rep.get("fix", "")}


def check_all(cqs, ir):
    """批量核验,返回覆盖报告。cqs 元素可为 str,或 {"q": ..., "expect": [...]};
    带 "route"(按业务顺序的对象名)的问题按方向核验(DR-116),可用 "roles" 逐段指定角色。"""
    items = []
    for c in (cqs or []):
        if isinstance(c, str):
            items.append(check_one(c, ir))
        elif isinstance(c, dict) and (c.get("q") or c.get("question")):
            if isinstance(c.get("route"), list) and len(c["route"]) >= 2:
                items.append(_check_directed(c.get("q") or c.get("question"), c["route"], c.get("roles"), ir))
            else:
                items.append(check_one(c.get("q") or c.get("question"), ir, c.get("expect")))
    n = len(items)
    cnt = {v: sum(1 for i in items if i["verdict"] == v)
           for v in ("answerable", "partial", "unanswerable")}
    return {
        "total": n,
        "counts": cnt,
        # 覆盖率只计 answerable:partial 意味着证据不足,不能算"能答"
        "coverage": round(cnt["answerable"] * 100.0 / n, 1) if n else 0.0,
        "items": items,
        "note": "本项仅核验本体结构。结构可达不代表数据中一定有值，数据范围和查询结果需另行核对。",
    }


def gaps_from(report):
    """把不可答/部分可答的验收问题转成待补条目，回流进 IR 的 gaps 清单。"""
    out = []
    for it in report.get("items", []):
        if it["verdict"] == "answerable":
            continue
        out.append({
            "type": "cq_unanswerable" if it["verdict"] == "unanswerable" else "cq_partial",
            "desc": f"验收问题“{it['question']}”未通过结构核验。{it['reason']}",
            "fix": it["fix"],
        })
    return out


def check_chain(chain, ir):
    """逐段检查无向连通性，允许经过中间对象。工艺顺序和角色由 check_route 核验。"""
    if not isinstance(chain, (list, tuple)) or len(chain) < 2:
        return {"chain": chain, "verdict": "invalid", "reason": "链路至少需要两个节点。", "segments": []}
    resolved, missing, ambiguous = _resolve(chain, ir)
    if missing or ambiguous:
        return _unresolved("chain", chain, missing, ambiguous)

    g_strong, g_all = _adj(ir, True), _adj(ir, False)
    segments, weak, broken = [], 0, 0
    for i in range(len(resolved) - 1):
        a, b = resolved[i], resolved[i + 1]
        p = _path(g_strong, a["key"], b["key"])
        if p:
            seg = {"from": a["name"], "to": b["name"], "status": "ok",
                   "hops": len(p) - 1, "path": p}
        else:
            p2 = _path(g_all, a["key"], b["key"])
            if p2:
                weak += 1
                seg = {"from": a["name"], "to": b["name"], "status": "weak",
                       "hops": len(p2) - 1, "path": p2,
                       "note": "路径中存在证据不足或审核未通过的关系。"}
            else:
                broken += 1
                seg = {"from": a["name"], "to": b["name"], "status": "broken",
                       "hops": None, "path": None,
                       "note": "两个节点之间没有关系路径。"}
        segments.append(seg)

    verdict = "broken" if broken else ("weak" if weak else "intact")
    return {
        "chain": chain, "verdict": verdict, "segments": segments,
        "intact_segments": sum(1 for s in segments if s["status"] == "ok"),
        "total_segments": len(segments),
        "reason": {"intact": "各段均有可用的业务关系路径。",
                   "weak": f"{weak} 段路径的关系证据不足或审核未通过。",
                   "broken": f"{broken} 段的节点之间没有关系路径。"}[verdict],
        "fix": {"intact": "",
                "weak": "核对路径中各条关系的验证结果及审核记录。",
                "broken": "检查节点之间是否存在尚未登记的业务联系。"}[verdict],
    }


def chain_gaps(report):
    """把链路断点转成待补条目。"""
    if report.get("verdict") in ("intact", "invalid"):
        return []
    out = []
    for s in report.get("segments", []):
        if s["status"] == "ok":
            continue
        out.append({
            "type": "chain_broken" if s["status"] == "broken" else "chain_weak",
            "desc": f"{s['from']} → {s['to']}。{s.get('note', '')}",
            "fix": {"broken": "核对节点间的业务联系", "reversed": "核对关系方向和角色"}.get(
                s["status"], "核对数据证据及审核记录"),
        })
    for m in report.get("missing", []):
        out.append({"type": "chain_missing_node",
                    "desc": f"本体中未找到节点“{m}”。", "fix": "核对节点名称及别名"})
    for name in report.get("ambiguous", []):
        out.append({"type": "chain_ambiguous_node",
                    "desc": f"节点“{name}”指代不唯一。", "fix": "填写唯一的对象标识"})
    return out
