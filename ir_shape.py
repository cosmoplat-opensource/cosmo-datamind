#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一读取两种版本的本体模型，保留对象标识、表绑定和关系角色。"""
from __future__ import annotations


SEMANTIC_DISPUTES = ("fail", "rejected", "disputed")
SEMANTIC_REVIEWED = (*SEMANTIC_DISPUTES, "pass", "approved", "model_supported")


def semantic_status(relation):
    """新版语义审核状态优先，旧记录沿用 semantic。"""
    return relation.get("semantic_status") or relation.get("semantic") or ""


def table_bindings(obj):
    """按原顺序保留所有物理表映射，单表字段与列表中的重复项只记一次。"""
    tables = obj.get("tables") or []
    if isinstance(tables, str):
        tables = [tables]
    return list(dict.fromkeys(t.strip() for t in [obj.get("table"), *tables]
                              if isinstance(t, str) and t.strip()))


def field_count(obj):
    """保留旧版模型登记的字段数，只有明细时按明细计数。"""
    return next((n for n in (obj.get("field_count"), obj.get("attr_count"))
                 if type(n) is int and n >= 0), len(obj.get("attrs") or []))


def single_table(obj):
    tables = table_bindings(obj)
    return tables[0] if len(tables) == 1 else ""


def scenario(ir):
    """历史图谱仅保存场景名称，现行格式同时保存说明和构建依据。"""
    value = ir.get("scenario") or {}
    return value if isinstance(value, dict) else {"name": str(value)}


def ensure_scenario(ir):
    """更新构建信息前将旧场景名称转为对象，并保留原有名称。"""
    ir["scenario"] = scenario(ir)
    return ir["scenario"]


def rels(ir, create=False):
    """关系列表 + 端点键名,兼容两种 IR 形状。

    ``create=True`` 时对构建产物形状用 setdefault(server 的编辑回放需要在
    缺 relations 键的旧产物上就地补空列表);检查类调用保持只读,不改动入参。
    """
    if "links" in ir:
        return ir["links"], "source", "target"
    if create:
        return ir.setdefault("relations", []), "source_concept", "target_concept"
    return ir.get("relations", []), "source_concept", "target_concept"


# ── 关系的身份(DR-114) ────────────────────────────────────────────────
# 同一对对象之间可以有多种业务关系(工单→工序:首道工序、末道工序;工序→工序:流转、返工)。
# 关系的身份是(源对象, 目标对象, 角色);不带角色的关系角色为空串,与此前按一对对象识别的行为一致。

def rel_role(r):
    return str(r.get("role") or "").strip()


def rel_id(r):
    """关系的身份三元组,两种 IR 形状通用。"""
    if "source" in r or "target" in r:
        return r.get("source"), r.get("target"), rel_role(r)
    return r.get("source_concept"), r.get("target_concept"), rel_role(r)


def rel_ref(r):
    """评审与编辑里指代一条关系的写法:rel:<源>-><目标>,有角色时追加 #<角色>。"""
    s, t, role = rel_id(r)
    return f"rel:{s}->{t}" + (f"#{role}" if role else "")


def object_aliases(objects):
    """同名对象不能通过名称绑定，明确给出的对象主键优先。"""
    by_name, ids = {}, {}
    for obj in objects:
        key = obj.get("id") or obj.get("name")
        name = obj.get("name")
        if name:
            by_name[name] = key if name not in by_name else None
        if key:
            ids[key] = key
    return {**by_name, **ids}


def bound_relations(ir):
    """把旧记录的名称端点解析为对象主键，不改写原始记录。"""
    aliases = object_aliases(ir.get("objects") or [])
    rows, sk, tk = rels(ir)
    for row in rows:
        source, target = row.get(sk), row.get(tk)
        yield {**row, "source": aliases.get(source, source), "target": aliases.get(target, target)}


def relation_key(r):
    """保留已有关系标识，兼容只有端点、角色或业务动词的历史记录。"""
    return str(r.get("relation_id") or r.get("id") or
               (rel_ref(r) if rel_role(r) or not r.get("verb") else rel_ref(r) + "#" + str(r["verb"])))


def parse_rel_ref(ref):
    """rel:<源>-><目标>[#<角色>] → (源, 目标, 角色或 None);写法不对返回 None。
    角色为 None 表示调用方没有指明角色,由查找方决定是否有歧义。"""
    text = str(ref or "")
    if text.startswith("rel:"):
        text = text[4:]
    body, sep, role = text.partition("#")
    src, arrow, dst = body.partition("->")
    if not arrow or not src or not dst:
        return None
    return src, dst, (role.strip() if sep else None)


# 中文表名后缀:业务人员说「销售订单」,本体里叫「销售订单事实表」。锚定/召回时都要
# 按剥离后的名字匹配,否则最常见的中文命名方式一条都召不回。此前 server 的指代延续与
# 根因诊断各抄一份,现收敛到此处(cq_check 的验收判定刻意保持严格,不用这组变体)。
CN_TABLE_SUFFIXES = ("事实表", "维度表", "汇总表", "明细表", "表")


def strip_cn_suffix(name):
    """剥离一个已知中文表名后缀;剥完少于两字则不剥(「单表」剥成「单」会乱命中)。"""
    n = (name or "").strip()
    for suf in CN_TABLE_SUFFIXES:
        if n.endswith(suf) and len(n) - len(suf) >= 2:
            return n[: -len(suf)]
    return n


def name_variants(o):
    """对象的可指代名称及其剥离后缀后的形式(去重保序)。"""
    out = []
    for n in obj_names(o):
        for v in (n, strip_cn_suffix(n)):
            if v and v not in out:
                out.append(v)
    return out


def obj_names(o):
    """一个对象的全部可指代名称——把自然语言词锚定到对象时用。

    app 形状的对象没有 id、可绑多张表(``tables``);demo 形状则 id/name/cn/table
    都可能被业务人员用来指代;DR-027 的业务别名(``aliases``)两种形状都有。
    统一取超集:少收一个键的后果是「明明存在的对象说找不到」,比多收严重得多。
    """
    out = []
    for k in ("id", "name", "cn", "table"):
        v = o.get(k)
        if isinstance(v, str) and v.strip():
            out.append(v.strip())
    for a in (o.get("aliases") or []):
        if isinstance(a, str) and a.strip():
            out.append(a.strip())
    for t in (o.get("tables") or []):
        if isinstance(t, str) and t.strip():
            out.append(t.strip())
    return out
