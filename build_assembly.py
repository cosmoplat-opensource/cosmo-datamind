#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建产物的整理(DR-260):补齐模型提议、并入已有本体、码表关系、抽样标记和构建记录。

这些函数只读数据库、只改传入的图谱,不调用大模型,也不依赖 Web 层。"""
import json
import re
import sqlite3
import time

import build_inputs
import build_references
import dao_core
import ext_sample
import ir_shape
import key_links
from key_values import _CODE_VALUE, _comment_core
from srv_context import ro_connect
from srv_state import _safe_ident


_REL_RANK: dict = {"asserted": 3, "verified": 2, "inferred": 1, "candidate": 0}


def _keep_reviewed(ir, snapshot):
    """继续构建收尾时的保底(DR-097):人工做过决定的关系必须仍在图谱里,且不被后续步骤改写。

    snapshot 是并入本轮结果之后、复核/码表/去重/分流之前这些关系的副本。之后:
    - 关系被移出图谱 → 放回,并从驳回/暂缓列表里取出;
    - 取证的键被换成另一组,或状态被降级 → 恢复为副本;
    - 同一组键上状态升级(本轮拿到更强的数据证据)→ 保留本轮结果。
    返回 {"restored": 放回条数, "reverted": 恢复条数}。"""
    rels, ks, kt = ir_shape.rels(ir, create=True)
    cur = {ir_shape.rel_id(l): l for l in rels if isinstance(l, dict)}
    stat = {"restored": 0, "reverted": 0}
    def keys(l):
        ev = l.get("evidence") or {}
        return ev.get("child_key"), ev.get("parent_key")
    for rid, snap in snapshot.items():
        if len(rid) == 2: rid = (*rid, ir_shape.rel_role(snap))          # 旧调用方按一对对象给键
        l = cur.get(rid)
        if l is None:
            rels.append(json.loads(json.dumps(snap))); stat["restored"] += 1
            for side in ("rejected_relations", "deferred_relations"):
                if isinstance(ir.get(side), list):
                    ir[side] = [x for x in ir[side]
                                if not (isinstance(x, dict) and ir_shape.rel_id(x) == rid)]
        elif keys(l) != keys(snap) or _REL_RANK.get(l.get("status"), 0) < _REL_RANK.get(snap.get("status"), 0):
            l.clear(); l.update(json.loads(json.dumps(snap))); stat["reverted"] += 1
    return stat


def _build_rule_summary(name, ir):
    """按模型记录汇总，未记录的验证方法、业务用途和服务状态不作推断。"""
    objs = ir.get("objects") or []
    rels, _, _ = ir_shape.rels(ir)
    events = sum(o.get("kind") == "event" for o in objs)
    verified = sum(r.get("status") == "verified" for r in rels)
    disputed = sum(ir_shape.semantic_status(r) in ir_shape.SEMANTIC_DISPUTES for r in rels)
    examples = "、".join(str(o.get("cn") or o.get("name")) for o in objs[:8] if o.get("cn") or o.get("name"))
    description = f"对象类型包括{examples}。" if examples else ""
    return (f"本体“{name}”包含 {len(objs)} 个对象类型，其中 {events} 个为事件类型。{description}"
            f"共记录 {len(rels)} 条关系，标为已通过数据验证的有 {verified} 条。"
            f"语义审核存疑或否决的关系有 {disputed} 条。")


def _proposal_identity(relation):
    """规范化端点标识，区分同一对对象的业务角色和关系动词。"""
    source, target, role = ir_shape.rel_id(relation)
    return (str(source or "").strip().lower(), str(target or "").strip().lower(),
            role, str(relation.get("verb") or "").strip())


def _stability_annotate(first, second):
    """按两次提议的交集和并集计算 Jaccard 相似度，保留原有验证状态。"""
    def identities(proposal):
        keys = map(_proposal_identity, (proposal or {}).get("relations") or [])
        return {key for key in keys if key[0] and key[1]}

    a, b = identities(first), identities(second)
    inter, union = a & b, a | b
    jac = round(len(inter) / len(union), 4) if union else 0.0
    for r in (first or {}).get("relations") or []:
        r["stable"] = _proposal_identity(r) in inter
    return {"jaccard": jac, "run1": len(a), "run2": len(b), "both": len(inter), "union": len(union)}, len(inter)


def _used_child_keys(extracted):
    """模型提议里已明确用作子键的 (表, 列)。"""
    n2t = {o.get("name"): o.get("table") for o in extracted.get("objects") or [] if isinstance(o, dict)}
    out = set()
    for r in extracted.get("relations") or []:
        if isinstance(r, dict) and n2t.get(r.get("source")) and r.get("child_key"):
            for c in str(r["child_key"]).split(","):
                out.add((n2t[r["source"]], c.strip()))
    return out


def _mark_sample_limited(ir, db):
    """只读抽样时有的表没有取全:涉及这类表的关系,重叠率与孤儿比例可能是抽样造成的,写进证据并在说明里注明(DR-073)。
    是否取全以抽样时的记录为准,不看源库的估计行数(DR-227)。返回标注条数。"""
    try:
        con = ro_connect(db)
    except (sqlite3.Error, OSError):
        return 0
    try:
        partial = ext_sample.incomplete_tables(con)
    finally:
        con.close()
    if not partial:
        return 0
    o2t = {o.get("name"): o.get("table") for o in ir.get("objects") or [] if isinstance(o, dict)}
    n = 0
    for r in ir_shape.rels(ir, create=True)[0]:
        ct, pt = o2t.get(r.get("source_concept")), o2t.get(r.get("target_concept"))
        sides = {k: ext_sample.coverage_text(partial[t]) for k, t in (("child", ct), ("parent", pt)) if t in partial}
        if not sides:
            continue
        ev = r.setdefault("evidence", {})
        ev["sample_limited"] = sides
        if "parent" in sides and (ev.get("orphans") or ev.get("orphan_tolerant") or r.get("status") != "verified"):
            r["note"] = str(r.get("note") or "") + f"(父表为抽样截断,{sides['parent']};孤儿比例可能偏高,全量数据上可能成立)"
        # DR-100 抽样库上算出的重叠率与父键唯一性不是完整证据。数据库声明的外键是模式层面的事实,不受抽样影响;
        # 其余关系如实标为证据不完整,已判 verified 的转为候选,等全量数据核对。
        if ev.get("source") != "declared_fk" and ev.get("declared") is not True:
            ev["evidence_complete"] = False
            if r.get("status") == "verified":
                r["status"] = r["evidence_status"] = "candidate"
                ev["verified_on_sample"] = True
                r["note"] = str(r.get("note") or "") + "(在抽样数据上成立;" + "、".join(
                    ("子表" if k == "child" else "父表") + v for k, v in sides.items()) + ",须在全量数据上核对后才能认定)"
        n += 1
    return n


def _dedupe_parents(ir):
    """同一子表的同一子键被验证指向多张父表时(设备编码同时连到设备主表与网关下挂设备),
    只保留父表核心名与键词根最吻合的一条,其余降为候选(DR-072)。多态引用(带判别条件)不在此列。返回降级条数。"""
    o2t = {o.get("name"): o.get("table") for o in ir.get("objects") or [] if isinstance(o, dict)}
    groups: dict = {}
    for r in ir_shape.rels(ir, create=True)[0]:
        ev = r.get("evidence") or {}
        if r.get("status") != "verified" or ev.get("condition") or not ev.get("child_key") or "," in str(ev["child_key"]):
            continue
        groups.setdefault((o2t.get(r.get("source_concept")), str(ev["child_key"]).lower()), []).append(r)
    n = 0
    for (_ct, ck), rs in groups.items():
        if len(rs) < 2:
            continue
        stem = dao_core.expand(dao_core.key_stem(ck))
        def fit(r, stem=stem):
            core = key_links.table_core(o2t.get(r.get("target_concept")) or "")
            return (2 if core == stem else 1 if core.endswith("_" + stem) or stem.endswith("_" + core) else 0,
                    (r.get("evidence") or {}).get("overlap") or 0)
        rs.sort(key=fit, reverse=True)
        if fit(rs[0])[0] == fit(rs[1])[0]:
            continue                                     # 分不出谁更贴切,留给人工
        for r in rs[1:]:
            r["status"] = r["evidence_status"] = "candidate"
            r["note"] = (f"同一子键 {ck} 已验证指向更贴切的 {o2t.get(rs[0].get('target_concept'))},此条改为候选;原裁决:"
                         + str(r.get("note") or ""))
            n += 1
    return n


def _scope_table_gaps(objects, scope, base):
    """本轮表清单与对象绑定的表的出入 → (清单外多出的表, 清单里没有对象的表)。口径与 build_inputs.verify 的表名部分一致。"""
    previous = [o for o in (base or {}).get("objects") or [] if isinstance(o, dict)]
    seen = {t.casefold(): t for o in objects if isinstance(o, dict) for t in ir_shape.table_bindings(o)}
    allowed = {t.casefold() for t in scope} | {t.casefold() for o in previous for t in ir_shape.table_bindings(o)}
    extra = sorted(name for key, name in seen.items() if key not in allowed)
    missing = [t for t in scope if t.casefold() not in seen and not build_inputs.is_metadata_table(t)]
    return extra, missing


def _fill_uncovered_tables(extracted, scope_tables, base_ir, comments):
    """本轮范围内既没被本轮对象、也没被已有本体对象覆盖的表,补建基础对象;返回补建个数(DR-072)。"""
    if not scope_tables:
        return 0
    covered = set()
    for o in list(extracted.get("objects") or []) + list((base_ir or {}).get("objects") or []):
        if isinstance(o, dict):
            covered |= {t for t in [o.get("table")] + list(o.get("tables") or []) if t}
    names = {o.get("name") for o in extracted.get("objects") or [] if isinstance(o, dict)}
    names |= {o.get("name") for o in (base_ir or {}).get("objects") or [] if isinstance(o, dict)}
    added = 0
    for t in scope_tables:
        if t in covered or t.split("__")[-1].startswith("_dm_"):
            continue
        nm = t if t not in names else f"{t}_obj"
        cn = _comment_core((comments or {}).get(t, "")) or t.split("__")[-1]
        extracted.setdefault("objects", []).append(
            {"name": nm, "cn": cn, "table": t, "kind": "object", "coverage_fill": True,
             "definition": "", "evidence": f"本轮范围内的表,模型未建对象,按库表注释补建:{(comments or {}).get(t, '')}"[:200]})
        names.add(nm)
        added += 1
    return added


def _value_link_proposals(db, ev, objects, round_tables, used, cap=60):
    """按取值补提(DR-072):负责人、审批人一类列名与父键对不上,但取值是 USER_10411 这类带字母的编码,
    九成以上落在某张表的标识列里。只提候选,裁决仍要数据证明(取值形态证据)。"""
    tc = (ev or {}).get("tab_cols") or {}
    t2o: dict = {}
    for o in objects or []:
        if isinstance(o, dict) and o.get("table") in tc and o.get("name"):
            t2o.setdefault(o["table"], o["name"])
    rnd = set(round_tables or ())
    try:
        con = ro_connect(db)
    except (sqlite3.Error, OSError):
        return []
    try:
        index: dict = {}                                       # 编码 → {(父表, 标识列)}
        for t in t2o:
            core = key_links.table_core(t)
            for c, _ in tc.get(t, []):
                if not key_links._owner_key(core, c) or not _safe_ident(c):
                    continue
                vals = [str(v).strip() for (v,) in con.execute(
                    f'SELECT DISTINCT src."{c}" FROM "{_safe_ident(t)}" AS src WHERE src."{c}" IS NOT NULL LIMIT 20000')]
                coded = [v for v in vals if _CODE_VALUE.match(v)]
                if len(vals) >= 3 and len(coded) >= 0.8 * len(vals):
                    for v in coded:
                        index.setdefault(v, set()).add((t, c))
        out: list = []
        for ct in t2o:
            for cc, _ in tc.get(ct, []):
                if (ct, cc) in used or not _safe_ident(cc) or key_links._owner_key(key_links.table_core(ct), cc):
                    continue
                vals = [str(v).strip() for (v,) in con.execute(
                    f'SELECT DISTINCT src."{cc}" FROM "{_safe_ident(ct)}" AS src WHERE src."{cc}" IS NOT NULL LIMIT 100')]
                vals = [v for v in vals if v]
                if len(vals) < 3 or sum(1 for v in vals if _CODE_VALUE.match(v)) < 0.8 * len(vals):
                    continue
                hits: dict = {}
                for v in vals:
                    for p in index.get(v, ()):
                        if p[0] != ct:
                            hits[p] = hits.get(p, 0) + 1
                good = [p for p, h in hits.items() if h >= 0.8 * len(vals)]   # 实库常有一两个孤儿或非编码值
                if len(good) != 1:
                    continue
                pt, pc = good[0]
                if ct not in rnd and pt not in rnd:
                    continue
                out.append({"source": t2o[ct], "target": t2o[pt], "child_table": ct, "parent_table": pt,
                            "child_key": cc, "parent_key": pc, "verb": "引用", "origin": "key_match",
                            "rationale": f"抽样的 {len(vals)} 个不同取值中，{hits[(pt, pc)]} 个可匹配 {pt}.{pc}（{hits[(pt, pc)] / len(vals):.1%}）"})
                if len(out) >= cap:
                    return out
        return out
    except sqlite3.Error:
        return []
    finally:
        con.close()


def _overlap_probe(db, sample=5000):
    """键名补提用的轻量探测:子列去重值(抽前 sample 个)落在父列里的比例(%)。"""
    def probe(child_table, child_col, parent_table, parent_col):
        ct, cc, pt, pc = (_safe_ident(x) for x in (child_table, child_col, parent_table, parent_col))
        if not all((ct, cc, pt, pc)):
            return None
        try:
            con = ro_connect(db)
            try:
                n, hit = con.execute(
                    f'SELECT COUNT(*), SUM(c.v IN (SELECT p."{pc}" FROM "{pt}" AS p)) FROM '
                    f'(SELECT DISTINCT src."{cc}" AS v FROM "{ct}" AS src WHERE src."{cc}" IS NOT NULL LIMIT {int(sample)}) c').fetchone()
            finally:
                con.close()
            return 100.0 * (hit or 0) / n if n else None
        except (sqlite3.Error, OSError):
            return None
    return probe


def _bind_fallback_objects(ir, ev, comments=None, column_comments=None):
    """降级构建(quick_build)的对象只有 tables 列表:补上 table、字段与中文名,与模型构建的产物同形(DR-070)。
    不补时后续轮次的裁决、键名补提与问数召回都认不出这些对象。"""
    tc = (ev or {}).get("tab_cols") or {}
    for o in ir.get("objects") or []:
        if not isinstance(o, dict) or o.get("table"):
            continue
        t = next((x for x in o.get("tables") or [] if x in tc), None)
        if not t:
            continue
        o["table"] = t
        if not o.get("attrs"):
            ccm = column_comments or {}
            o["attrs"] = [{"col": c, "cn": ccm.get((t, c), ""), "type": ty} for c, ty in tc.get(t, [])]
            o["field_count"] = len(o["attrs"])
        for attr in o["attrs"]:
            if (column_comments or {}).get((t, attr['col'])):
                attr['cn'] = column_comments[t, attr['col']]
        if not o.get("cn"):
            o["cn"] = str((comments or {}).get(t) or o.get("name") or t)[:40]
    return ir


def _head_noun(name):
    """中文名的两字中心词,先去掉「信息」「配置」这类泛化后缀:「设备信息」→「设备」、「设备告警」→「告警」。"""
    t = re.sub(r"[\s()()A-Za-z0-9_]", "", str(name or ""))
    for _ in range(3):
        t2 = re.sub(r"(信息|数据|管理|列表|明细|详情|记录|关系|关联|配置|对应|映射|表)$", "", t)
        if t2 == t or len(t2) < 2:
            break
        t = t2
    head = t[-2:] if len(t) >= 2 else ""
    return head if head and all("\u4e00" <= ch <= "\u9fff" for ch in head) and head not in _GENERIC_HEADS else ""


_GENERIC_HEADS = {"关联", "配置", "明细", "记录", "信息", "数据", "日志", "管理", "列表", "模板", "参数", "类型", "关系",
                  "设置", "结果", "详情", "汇总", "统计", "定义", "目录", "字典", "版本", "副本", "规则", "对象", "名称"}


def _disambiguate_cn(ir):
    """同名概念消歧(DR-071):分轮构建时各轮各自命名,全量本体里常有两三个对象都叫「用能单元」「能耗账单」,
    问数无从区分。已验证关系最多的保留原名,其余在中文名后注明表名并标记待人工确认。返回改名个数。"""
    deg: dict = {}
    for r in ir_shape.rels(ir, create=True)[0]:
        if r.get("status") == "verified":
            for k in (r.get("source_concept"), r.get("target_concept")):
                deg[k] = deg.get(k, 0) + 1
    groups: dict = {}
    for o in ir.get("objects") or []:
        if isinstance(o, dict) and o.get("cn") and o.get("table"):
            groups.setdefault(o["cn"], []).append(o)
    renamed = 0
    for cn, objs in groups.items():
        if len(objs) < 2:
            continue
        objs.sort(key=lambda o: (-deg.get(o.get("name"), 0), str(o.get("table"))))
        keep = objs[0]
        for o in objs[1:]:
            core = key_links.table_core(o["table"])
            o["cn_review"] = {"original": cn, "duplicate_of": keep.get("table"), "status": "pending_review",
                              "reason": "多个对象同名,保留已验证关系最多的一个,其余注明表名"}
            o["cn"] = f"{cn}({core})"
            renamed += 1
    return renamed


def _codebook_relations(ir, db, min_coverage=0.9):
    """清洗规则里的码表判定(字段按字典的哪个分组解释)转成本体关系,返回新增条数(DR-070)。

    条件:规则写明了字典表的分组列与取值列、覆盖率不低于 90%、没有并列可选的码表,且字典分组内取值唯一。
    关系按「码表分组」有效行规则记录,问数关联字典时必须限定该分组。"""
    t2o: dict = {}
    for o in ir.get("objects") or []:
        if o.get("table") and o.get("name"):
            t2o.setdefault(o["table"], o["name"])
    existing = {(r.get("source_concept"), r.get("target_concept")): r for r in ir.get("relations") or []}
    added = 0
    con = ro_connect(db)
    try:
        for o in ir.get("objects") or []:
            for rule in ((o.get("evidence") or {}).get("cleaning") or []):
                if rule.get("kind") != "codebook" or rule.get("ambiguous_with") or \
                        (rule.get("coverage") or 0) < min_coverage or rule.get("table") != o.get("table"):
                    continue
                dt, gc, vc, grp, col = (rule.get(k) for k in ("dict_table", "group_column", "value_column", "group", "column"))
                child, parent = t2o.get(rule.get("table")), t2o.get(dt)
                if not (child and parent and child != parent and all(_safe_ident(x) for x in (dt, gc, vc, col))):
                    continue
                cur = existing.get((child, parent))
                if cur is not None and cur.get("status") == "verified":
                    continue
                n, d = con.execute(f'SELECT COUNT(*), COUNT(DISTINCT "{vc}") FROM "{dt}" WHERE "{gc}" = ?', (grp,)).fetchone()
                if not n or n != d:
                    continue
                book = {str(v).strip() for (v,) in con.execute(f'SELECT "{vc}" FROM "{dt}" WHERE "{gc}" = ?', (grp,))}
                vals = {str(v).strip() for (v,) in con.execute(
                    f'SELECT DISTINCT "{col}" FROM "{_safe_ident(rule["table"])}" WHERE "{col}" IS NOT NULL')} - {""}
                if not vals:
                    continue
                ov = round(100.0 * len(vals & book) / len(vals), 1)
                if ov < dao_core.MIN_OVERLAP:
                    continue
                note = f"码表:{rule['table']}.{col} 的取值按 {dt}.{gc} = '{grp}' 解释(覆盖 {ov:.0f}%),分组内取值唯一"
                rel = {"source_concept": child, "target_concept": parent, "verb": "取值于", "status": "verified",
                       "evidence_status": "verified", "overlap": ov, "note": note,
                       "semantic": "skipped", "semantic_status": "not_reviewed", "proposal": {"origin": "codebook"},
                       "evidence": {"child_key": col, "parent_key": vc, "overlap": ov, "parent_unique": False,
                                    "child_unique": False, "name_ok": True, "name_basis": "codebook",
                                    "source": "codebook", "direction": "child_to_parent", "evidence_complete": True,
                                    "theta": dao_core.MIN_OVERLAP, "matched_distinct": len(vals & book),
                                    "valid_rows": {"state": "support", "rule": "scoped", "column": gc, "group": grp,
                                                   "note": f"{dt}.{vc} 在 {gc} = '{grp}' 组内唯一(数据判定的码表)"}}}
                if cur is not None:
                    cur.update(rel)
                else:
                    ir.setdefault("relations", []).append(rel)
                    existing[(child, parent)] = rel
                added += 1
    finally:
        con.close()
    return added


def _attach_data_catalog(db, ir):
    import data_catalog
    con = ro_connect(db)
    deadline = time.monotonic() + 30
    con.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
    try:
        con.execute("BEGIN")
        return data_catalog.enrich(con, ir)
    finally:
        con.close()


def _attach_arithmetic(db, ir):
    """算术见证(DR-135):本体各表里逐行成立的「一列 = 两列的和、差、积、商」,记入 ir["arithmetic"];
    构建时提出的派生公式与某条见证一致时,标为已核验并附上见证。→ (见证条数, 核验通过的派生公式数)"""
    import arithmetic_witness
    tables = list(dict.fromkeys(o["table"] for o in ir.get("objects") or []
                                if isinstance(o, dict) and o.get("table") and o.get("kind") != "action"))
    con = ro_connect(db)
    deadline = time.monotonic() + 30
    con.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
    found = []
    try:
        for t in tables[:300]:
            if time.monotonic() > deadline:
                break
            found += arithmetic_witness.discover(con, t)
    finally:
        con.close()
    ir["arithmetic"] = found
    verified = 0
    import workload_concepts as _wcm
    index = _wcm._concept_index([c for c in ir.get("concepts") or [] if isinstance(c, dict)])
    for d in ir.get("derived") or []:
        if not isinstance(d, dict):
            continue
        # 输入概念各自绑定到唯一的表.列时,公式按绑定换成列名,且只认那张表上的见证;跨表的公式不用行内见证核验
        uses = [u for u in d.get("uses") or [] if isinstance(u, str)]
        bound = [index[u.casefold()][0] for u in uses if len(index.get(u.casefold(), [])) == 1]
        used_tables: list | None = None
        names: dict = {}
        if uses and len(bound) == len(uses):
            used_tables = sorted({str(c.get("table") or "") for c in bound})
            names = {u: c.get("column") for u, c in zip(uses, bound) if c.get("column")}
        w = arithmetic_witness.supports(d.get("formula"), found, tables=used_tables, names=names) \
            if used_tables is None or len(used_tables) == 1 else None
        ev = d.setdefault("evidence", {})
        if w and w["matched"] == w["rows"]:
            ev["formula_verified"] = True
            ev["arithmetic_witness"] = {k: w[k] for k in ("table", "column", "formula", "rows", "matched")}
            verified += 1
        else:
            ev.setdefault("formula_verified", False)
    return len(found), verified


def _merge_ir(base, new):
    """把新一轮构建结果并入既有本体,返回 (合并后 IR, 变更统计)。

    构建对话原本每轮都新建一张图,已有本体无从迭代——用户提一句「补上客户与工单的
    关系」就会得到一张互不相干的新图。此处按名称归并,并遵守两条不可退让的规则:

    1. **已确立的结论不被新一轮覆盖。** 关系状态按 asserted > verified > inferred >
       candidate 取高者:人审断言与已有数据证据都不因为模型这次没提到而降级或消失。
    2. **新增只做补充,不做删除。** 模型本轮没提到的对象/关系一律保留;要删除得走
       人审编辑(可撤销、有审计),不能由一次自由文本对话静默抹掉。

    这样迭代才是「在原图上继续做」,而不是「重来一遍并丢掉上一轮的人工成果」。
    """
    rank = {"asserted": 3, "verified": 2, "inferred": 1, "candidate": 0}
    out = json.loads(json.dumps(base))
    objs = out.setdefault("objects", [])
    rels = out.setdefault("relations", [])
    by_obj = {o.get("name"): o for o in objs if o.get("name")}
    by_rel = {ir_shape.rel_id(r): r for r in rels}                   # DR-114 身份含角色:同一对对象的另一种关系是新增
    stat = {"objects_added": 0, "objects_enriched": 0, "objects_rebound": 0,
            "relations_added": 0, "relations_upgraded": 0, "relations_kept": 0}
    # DR-069 同名对象两轮绑了不同的表:保留与对象名吻合的那张;按另一张表取的关系证据不能沿用
    stale = set()                                    # 证据所依据的绑定已失效的对象名(基础本体侧或本轮侧)
    stale_new = set()

    for o in new.get("objects", []) or []:
        nm = o.get("name")
        if not nm: continue
        cur = by_obj.get(nm)
        if cur is None:
            objs.append(o); by_obj[nm] = o; stat["objects_added"] += 1
            continue
        ot, nt = cur.get("table"), o.get("table")
        if ot and nt and ot != nt:
            if key_links.binding_score(nm, nt) > key_links.binding_score(nm, ot):
                cur["rebound_from"], cur["table"] = ot, nt
                if o.get("tables"): cur["tables"] = o["tables"]
                stale.add(nm); stat["objects_rebound"] += 1
            else:
                stale_new.add(nm)
        # 只补空字段:已有定义/反例/绑表等人工或前轮成果不被本轮覆盖
        for k in ("definition", "example", "counterExample", "cn", "table", "remark"):
            if not cur.get(k) and o.get(k):
                cur[k] = o[k]; stat["objects_enriched"] += 1
        if not cur.get("attrs") and o.get("attrs"):
            cur["attrs"] = o["attrs"]; cur["field_count"] = len(o["attrs"])

    def _demote(r, why):
        if r.get("status") == "verified":
            r["status"] = r["evidence_status"] = "candidate"
            r["note"] = f"{why};原裁决:" + str(r.get("note") or "")
    for r in rels:                                   # 基础本体里按旧表取证的关系
        if {r.get("source_concept"), r.get("target_concept")} & stale:
            _demote(r, "端点对象已改绑到与名称吻合的表,按原表取的证据作废,须重新取证")
    for r in new.get("relations", []) or []:
        pair = (r.get("source_concept"), r.get("target_concept"))
        if not all(pair): continue
        if set(pair) & stale_new:
            r = json.loads(json.dumps(r))
            _demote(r, "本轮按另一张表取证,与已有对象的绑定不一致,须重新取证")
        rid = ir_shape.rel_id(r)
        cur = by_rel.get(rid)
        if cur is None:
            rels.append(r); by_rel[rid] = r; stat["relations_added"] += 1
            continue
        if rank.get(r.get("status"), 0) > rank.get(cur.get("status"), 0):
            cur.update(r); stat["relations_upgraded"] += 1     # 新一轮拿到更强证据才覆盖
        else:
            stat["relations_kept"] += 1                        # 否则保留原结论,不降级

    # 构建历史:out 从基础本体深拷贝而来,带的是基础本体的历史;本轮的 manifest 挂在 new 上。
    # 若不显式接上,新一轮问了什么就彻底丢失——继续构建将失去可追溯的过程记录。
    new_mf = new.get("build_manifest")
    if isinstance(new_mf, dict):
        hist = out.get("build_history")
        if not isinstance(hist, list): hist = []
        rec = {"round": len(hist) + 1, "at": new_mf.get("created_at"),
               "request": new_mf.get("request"), "source": new_mf.get("source"),
               "skills": new_mf.get("skills"), "cqs": new_mf.get("cqs"),
               "references": new_mf.get("references"),
               "method": new_mf.get("method"), "evidence": new_mf.get("evidence"),
               **({"initiated_by": new_mf["initiated_by"]} if new_mf.get("initiated_by") else {}),
               "merge": dict(stat)}                       # 本轮实际并入了什么,一并留痕
        hist.append(rec)
        out["build_history"] = hist[-50:]
        out["build_manifest"] = new_mf                    # 最近一轮仍指向本轮

    sc = ir_shape.ensure_scenario(out)
    sc["object_count"] = len(objs); sc["relation_count"] = len(rels)
    sc["adjudication_diagnostics"] = ir_shape.scenario(new).get("adjudication_diagnostics") \
        or sc.get("adjudication_diagnostics")
    sc["iterations"] = int(sc.get("iterations") or 1) + 1
    return out, stat


def _normalize_build_cqs(value, limit=30):
    """API/UI 的验收问题输入归一成 cq_check 可消费的 str/dict 列表。"""
    if isinstance(value, str):
        value = value.splitlines()
    if not isinstance(value, list):
        return []
    out: list = []
    for item in value:
        if isinstance(item, str) and item.strip():
            out.append(item.strip()[:500])
        elif isinstance(item, dict):
            qv = str(item.get("q") or item.get("question") or "").strip()
            if qv:
                raw = item.get("expect")
                values = raw if isinstance(raw, list) else [raw]
                expect = [str(x)[:120] for x in values if type(x) in (str, int, float)][:20]
                cq = {"q": qv[:500], "expect": expect}
                # DR-116 带路线的问题按方向核验:route 是按业务顺序排列的对象名,roles 逐段指定角色
                route = item.get("route")
                if isinstance(route, list) and 2 <= len(route) <= 20 and all(isinstance(x, str) and x.strip() for x in route):
                    cq["route"] = [x.strip()[:120] for x in route]
                    roles = item.get("roles")
                    if isinstance(roles, list):
                        cq["roles"] = [str(x or "").strip()[:24] for x in roles][:len(route) - 1]
                out.append(cq)
        if len(out) >= limit: break
    return out


def _attach_build_manifest(ir, *, q, source_id, source_name, skills, cqs,
                           stability, method, evidence, created_at=None, references=None):
    """把本轮构建输入与证据摘要固化进产物，便于复现、人审和验收。

    只保存数据源 id/显示名与证据文件的 basename，不写数据库绝对路径、密钥或文档全文。
    以前这些信息只在 SSE done 事件里存在，一旦刷新页面就无法证明「该产物用了什么」。
    """
    ev = evidence or {}
    manifest_ev = {
        "tables": int(ev.get("tables") or 0),
        "documents": int(ev.get("docs") or 0),
        "references": [str(x)[:180] for x in (ev.get("refs") or [])[:30]],
        "files": [{"name": str(x.get("name") or "")[:180],
                   "type": str(x.get("type") or "其它")[:40],
                   "consumed_as_text": bool(x.get("consumed_as_text"))}
                  for x in (ev.get("files") or [])[:30] if isinstance(x, dict)],
    }
    manifest = {
        "version": 1,
        "created_at": created_at or time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "request": str(q or "")[:2000],
        "source": {"id": str(source_id or "")[:100], "name": str(source_name or "")[:120]},
        "skills": [str(x)[:100] for x in (skills or [])[:20] if isinstance(x, str) and x.strip()],
        "cqs": _normalize_build_cqs(cqs),
        "references": build_references.normalize(references, legacy_default=True),
        "reference_assets": build_references.asset_trace(references),
        "stability_requested": bool(stability),
        "method": str(method or "")[:120],
        "evidence": manifest_ev,
    }
    ir["build_manifest"] = manifest
    # 追加式构建历史:每轮一条,只增不改。build_manifest 保留为「最近一轮」以兼容既有读取方,
    # 但迭代场景下只看最近一轮就无从知道这张图是怎么一步步建起来的——继续构建时要把
    # 历次诉求交给模型,也要在界面上让人看见,所以历史必须留在产物里而不是只存浏览器。
    hist = ir.get("build_history")
    if not isinstance(hist, list): hist = []
    hist.append({"round": len(hist) + 1, "at": manifest["created_at"],
                 "request": manifest["request"], "source": manifest["source"],
                 "skills": manifest["skills"], "cqs": manifest["cqs"],
                 "references": manifest["references"],
                 "reference_assets": manifest["reference_assets"],
                 "method": manifest["method"], "evidence": manifest["evidence"]})
    ir["build_history"] = hist[-50:]           # 只留最近 50 轮,避免产物无限膨胀
    sc = ir_shape.ensure_scenario(ir)
    sc["evidence"] = {"tables": manifest_ev["tables"], "docs": manifest_ev["documents"],
                      "refs": manifest_ev["references"], "files": manifest_ev["files"]}
    return manifest
