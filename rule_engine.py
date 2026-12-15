#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""业务规则求值、触发依据与冲突检查（DR-028）。

普通比较要求字段有值。缺值由 missing 显式判断，exists 用于核实字段是否有值。
同一规则的所有条件均满足时才记录结论。不同规则对同一动作给出冲突结论时，
保留各自的求值依据，供业务人员复核。

示例
  {
    "id": "r_state",
    "cn": "设备状态检查",
    "on": "machine",
    "when": [{"field": "status", "op": "!=", "value": "运行"}],
    "then": {"decision": "核对设备状态"}
  }
"""
import re

_OPS = {
    ">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b, "<": lambda a, b: a < b,
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b,
    "in": lambda a, b: a in b if isinstance(b, (list, tuple, str)) else False,
    "contains": lambda a, b: str(b) in str(a),
    "exists": lambda a, b: a is not None and a != "",
    "missing": lambda a, b: a is None or a == "",
}

_ALLOWED_SEVERITY = ("low", "medium", "high")


def validate_rule(r):
    """检查业务规则的标识、适用对象、条件和结论。"""
    if not isinstance(r, dict):
        return "规则须为对象"
    rid = str(r.get("id") or "").strip()
    if not re.match(r"^[A-Za-z0-9_\-]{1,40}$", rid):
        return "id 需为 1-40 位字母数字下划线连字符"
    if not str(r.get("cn") or "").strip():
        return "cn（规则中文名）必填"
    if not str(r.get("on") or "").strip():
        return "on(作用对象)必填"
    conds = r.get("when")
    if not isinstance(conds, list) or not conds:
        return "when 需为非空条件列表"
    for c in conds:
        if not isinstance(c, dict) or not isinstance(c.get("field"), str) or not c["field"].strip():
            return "条件需含 field"
        if not isinstance(c.get("op"), str) or c["op"] not in _OPS:
            return f"不支持的运算符: {c.get('op')}(可用: {', '.join(_OPS)})"
    then = r.get("then")
    if not isinstance(then, dict) or not str(then.get("decision") or "").strip():
        return "then.decision(结论)必填"
    if then.get("severity") and then["severity"] not in _ALLOWED_SEVERITY:
        return f"severity 需为 {_ALLOWED_SEVERITY} 之一"
    return None


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _eval_cond(c, facts):
    """单条件求值。返回 (是否满足, 可读的求值轨迹)。"""
    f = c["field"]
    op = c["op"]
    want = c.get("value")
    got = facts.get(f)
    trace = {"field": f, "op": op, "expect": want, "actual": got}
    if op not in ("exists", "missing"):
        if got is None or got == "":
            return False, {**trace, "hit": False, "reason": "missing_input"}
        if want is None:
            return False, {**trace, "hit": False, "reason": "missing_operand"}
    a, b = _num(got), _num(want)
    if a is not None and b is not None and op in (">=", "<=", ">", "<", "==", "!="):
        got_c, want_c = a, b                      # 数值可比时按数值比,避免 "100" < "99" 的字符串陷阱
    else:
        got_c, want_c = got, want
    try:
        hit = bool(_OPS[op](got_c, want_c))
    except Exception:
        hit = False
    return hit, {**trace, "hit": hit}


def evaluate(rules, obj_key, facts):
    """对一个对象实例求值全部规则。

    facts 为该实例的字段字典(如 {"amount": 250000, "region": "华东"})。
    返回触发的结论、逐条求值轨迹、以及冲突提示。
    """
    fired, skipped, traces = [], [], []
    for r in rules:
        if str(r.get("on")) != str(obj_key):
            continue
        conds = []
        all_hit = True
        for c in r.get("when", []):
            hit, tr = _eval_cond(c, facts)
            conds.append(tr)
            if not hit:
                all_hit = False
        item = {"rule": r.get("id"), "cn": r.get("cn"), "conditions": conds,
                "note": r.get("note", "")}
        traces.append({**item, "fired": all_hit})
        if all_hit:
            then = r.get("then") or {}
            fired.append({
                "rule": r.get("id"), "cn": r.get("cn"),
                "decision": then.get("decision"),
                "action": then.get("action"),
                "severity": then.get("severity") or "medium",
                # 决策路径:结论可回溯到"哪条规则、哪个字段、什么阈值、实际值多少"
                "trace": conds, "basis": r.get("note", ""),
            })
        else:
            skipped.append(r.get("id"))

    # 冲突检测:同一 action 被赋予不同 decision,或同一 severity 层级给出相反结论
    conflicts = []
    by_action: dict = {}
    for f in fired:
        if f.get("action"):
            by_action.setdefault(f["action"], []).append(f)
    for act, group in by_action.items():
        decisions = {g["decision"] for g in group}
        if len(decisions) > 1:
            conflicts.append({
                "action": act, "rules": [g["rule"] for g in group],
                "decisions": sorted(decisions),
                "why": "多条规则对同一动作给出不同结论。系统不替业务择一，请业务负责人复核规则并作出决定。",
            })
    return {
        "object": obj_key, "facts": facts,
        "fired": fired, "fired_count": len(fired),
        "skipped_count": len(skipped),
        "conflicts": conflicts,
        "traces": traces,
        "note": "未触发不等于合规。请核对规则的适用范围和字段值。缺值时，普通比较不触发，缺值检查可单独配置。",
    }


def consistency_check(rules):
    """规则集一致性校验(报告决策层要素之一):在**不看数据**的前提下静态查问题。"""
    issues = []
    seen = {}
    for r in rules:
        rid = r.get("id")
        if rid in seen:
            issues.append({"type": "duplicate_id", "rule": rid,
                           "desc": f"规则 id 重复: {rid}",
                           "fix": "规则 id 须唯一,否则回溯时无法定位依据"})
        seen[rid] = r
    # 同对象同字段的阈值区间是否存在矛盾(如 >=100 判 A、>=100 判 B)
    sig: dict = {}
    for r in rules:
        key = (r.get("on"), tuple(sorted(
            (c.get("field"), c.get("op"), str(c.get("value")))
            for c in r.get("when", []))))
        sig.setdefault(key, []).append(r)
    for _key, group in sig.items():
        if len(group) > 1:
            decs = {(g.get("then") or {}).get("decision") for g in group}
            if len(decs) > 1:
                issues.append({
                    "type": "contradiction",
                    "rules": [g.get("id") for g in group],
                    "desc": f"条件完全相同但结论不同: {sorted(d for d in decs if d)}",
                    "fix": "相同条件必须给出相同结论,否则求值结果取决于规则顺序(不可预期)",
                })
    # 空覆盖:规则引用的对象若不在本体中,由调用方补充校验(此处只做规则集自洽)
    return {"total": len(rules), "issues": issues, "healthy": not issues,
            "note": "静态校验:只查规则集自身矛盾,不依赖数据;通过不代表规则业务上正确"}
