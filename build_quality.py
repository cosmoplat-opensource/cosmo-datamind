#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本体构建产物的确定性验收检查。

本模块组合图结构、关系证据契约、定义质量、上层关系映射与验收问题，给出
pass/review/fail 三态结果。它只读 IR、
不调模型、不自动修图,因此可在 quick_build、LLM 构建、API 和测试中复用。
"""
from __future__ import annotations

import cq_check
import ir_shape
import build_references
import ontology_domain
import metric_contract
import ontology_decision
import dao_core
import definition_eval
import health_check
import ontology_grounding


def _relations(ir):
    # 旧版 IR 使用 links，新版使用 relations。部分迁移文件会保留空 links；
    # 此时仍应检查实际有内容的 relations，不能因空兼容字段而漏审。
    if ir.get("links"):
        return ir.get("links", []), "source", "target"
    return ir.get("relations", []), "source_concept", "target_concept"


def audit_verified_evidence(ir):
    """审计 verified 关系是否满足可回放证据契约。人审 asserted 不冒充数据验证。"""
    relations, source_key, target_key = _relations(ir)
    issues = []
    checked = 0
    for index, relation in enumerate(relations):
        if relation.get("status") != "verified":
            continue
        checked += 1
        evidence = relation.get("evidence") or {}
        source = evidence.get("source") or ""
        legacy_sources = evidence.get("sources") or []
        declared_fk = (source == "declared_fk" or evidence.get("declared") is True or
                       (isinstance(legacy_sources, list) and "schema-fk" in legacy_sources))
        label = f"{relation.get(source_key) or '?'}→{relation.get(target_key) or '?'}"
        for role in evidence.get('role_keys') or []:
            if role.get('source') == 'declared_fk' and (
                    (role.get('schema_validated') is not True and role.get('data_validated') is not True)
                    # 父表在抽样库里没有取全时孤儿数未知,改看有没有对得上的行(DR-224)
                    or (role.get('orphan_count') != 0 and not (role.get('parent_incomplete') is True and role.get('matched_rows')))
                    or not role.get('referencing_rows')
                    or not role.get('child_key') or not role.get('parent_key')):
                issues.append({'type': 'verified_invalid_role_key', 'relation': label, 'index': index,
                               'desc': '角色外键缺少独立的完整约束检查，或含孤儿/无实际引用',
                               'fix': '将未通过的角色键移入候选，重新执行完整外键核验'})
        missing_keys = [key for key in ("child_key", "parent_key") if not evidence.get(key)]
        if missing_keys:
            issues.append({"type": "verified_missing_join_key", "relation": label, "index": index,
                           "desc": f"verified 关系缺少结构化连接键:{'、'.join(missing_keys)}",
                           "fix": "重新执行数据裁决并保存 child_key/parent_key;无证据则降为 candidate"})
            continue
        child_columns = dao_core.key_columns(evidence.get("child_key"))
        parent_columns = dao_core.key_columns(evidence.get("parent_key"))
        if not child_columns or not parent_columns or len(child_columns) != len(parent_columns):
            issues.append({"type": "verified_invalid_join_key", "relation": label, "index": index,
                           "desc": "verified 连接键含空列、重复列或两侧列数不一致",
                           "fix": "按真实列顺序重新保存完整的联合键，不能把复合键拆开验证"})
        if evidence.get("evidence_complete") is False:
            issues.append({"type": "verified_incomplete_evidence", "relation": label, "index": index,
                           "desc": "verified 关系的取证被截断或未完成",
                           "fix": "用完整值域重新取证；样本重叠不得冒充全量验证"})
        if declared_fk:
            if ((evidence.get("schema_validated") is False and evidence.get("data_validated") is not True) or
                    (isinstance(evidence.get("orphan_count"), (int, float)) and evidence["orphan_count"] > 0)):
                issues.append({"type": "verified_invalid_declared_fk", "relation": label, "index": index,
                               "desc": "声明外键的约束校验失败或存在孤儿引用",
                               "fix": "修复外键或引用数据后重新核验；当前关系应为 candidate"})
            continue

        # DR-069 多态引用:按判别列取值的重叠率达标,判别列代替键名证据
        cond_ov = evidence.get("condition_overlap")
        cond_ok = (isinstance(evidence.get("condition"), dict) and dao_core.valid_percentage(cond_ov)
                   and cond_ov >= dao_core.MIN_OVERLAP)
        overlap = cond_ov if cond_ok else evidence.get("overlap", relation.get("overlap"))
        # DR-100 孤儿记录不再放宽阈值:重叠率未达固定阈值的关系不能是 verified(此前标了 orphan_tolerant 即按达标处理)
        if not dao_core.valid_percentage(overlap) or overlap < dao_core.MIN_OVERLAP:
            issues.append({"type": "verified_overlap_below_threshold", "relation": label, "index": index,
                           "desc": f"verified 关系重叠率 {overlap!r} 未达到固定阈值 {dao_core.MIN_OVERLAP:g}%",
                           "fix": "降为 candidate,或用可回放数据重新取证"})
        # DR-065:父键在「有效行」上唯一也算;认可的规则见 specs/models/valid_rows_rules.json(经 ontology_domain 读取)
        valid_rows_ok = ontology_domain.is_valid_rows(evidence)
        if evidence.get("parent_unique") is not True and not valid_rows_ok:
            issues.append({"type": "verified_parent_not_unique", "relation": label, "index": index,
                           "desc": "verified 关系未记录父键唯一=true,也没有有效行上父键唯一的证据",
                           "fix": "重算父键唯一性;不唯一或无法证明时降为 candidate"})
        if evidence.get("name_ok") is not True and not cond_ok:
            issues.append({"type": "verified_name_unsupported", "relation": label, "index": index,
                           "desc": "verified 关系未记录键名/父表名语义证据",
                           "fix": "用统一 name_ok 复核;无命名证据时降为 candidate"})
        if evidence.get("direction") == "reverse":
            issues.append({"type": "verified_reverse_direction", "relation": label, "index": index,
                           "desc": "verified 关系证据显示方向为反向",
                           "fix": "按唯一侧为父重新定向,原边不得保持 verified"})
    return {"checked": checked, "issue_count": len(issues), "valid": not issues, "issues": issues}


def isolate_contradictions(ir):
    """构建收尾时,把证据与「已验证」矛盾的关系降为候选并写明原因(DR-218),返回条数。

    一条坏边只影响它自己,不应让整张图无法问数。人工确认(asserted)的关系不动;
    已保存的图谱在问数时仍按 audit_verified_evidence 严格检查。"""
    relations, _, _ = _relations(ir)
    found = {}
    for issue in audit_verified_evidence(ir)["issues"]:
        found.setdefault(issue["index"], []).append(issue)
    for index, issues in found.items():
        relation = relations[index]
        relation["status"] = "candidate"
        if "evidence_status" in relation:
            relation["evidence_status"] = "candidate"
        relation["evidence"] = {**(relation.get("evidence") or {}), "isolated": [i["type"] for i in issues]}
        relation["note"] = "；".join(x for x in (
            str(relation.get("note") or ""), "证据与已验证状态矛盾,降为候选:" + "、".join(i["desc"] for i in issues)) if x)
    return len(found)


def audit_grounding(ir):
    """复核已声明的 BFO/IOF 映射是否存在，并满足定义域和值域约束。"""
    manifest_refs = (ir.get("build_manifest") or {}).get("references")
    if isinstance(manifest_refs, dict):
        try:
            selected = build_references.normalize(manifest_refs)["ontology_standard"]
        except ValueError:
            selected = {"id": "none"}
        if selected["id"] != "bfo_iof":
            return {"mapped": 0, "unmapped": 0, "issue_count": 0, "valid": True,
                    "issues": [], "enabled": False,
                    "note": "本轮未选择 BFO/IOF，不执行 BFO/IOF 关系映射审计"}
    relations, source_key, target_key = _relations(ir)
    categories = {}
    for obj in ir.get("objects", []):
        oid = obj.get("id") or obj.get("name")
        if oid:
            categories[oid] = obj.get("bfo") or ontology_grounding.default_category(obj.get("kind"))
    issues = []
    mapped = 0
    for index, relation in enumerate(relations):
        source, target = relation.get(source_key), relation.get(target_key)
        item = ontology_grounding.normalize(
            relation.get("founded_relation"), relation.get("temporal"), relation.get("verb"),
            categories.get(source), categories.get(target),
        )
        mapped += item["status"] == "mapped"
        claimed = bool(relation.get("founded_relation") or relation.get("grounding_iri") or
                       relation.get("grounding_status") == "mapped")
        if claimed and item["status"] != "mapped":
            issues.append({"type": "invalid_upper_relation_mapping", "index": index,
                           "relation": f"{source or '?'}→{target or '?'}",
                           "desc": item["reason"],
                           "fix": "修正实体上层类别或关系方向；无法确认时保留为本地对象属性"})
    return {"mapped": mapped, "unmapped": len(relations) - mapped,
            "issue_count": len(issues), "valid": not issues, "issues": issues,
            "enabled": True}


RESULT_TEXT = {"pass": "通过", "review": "待复核", "fail": "不通过"}


def result_text(result):
    """验收结果的中文名。

    pass/review/fail 是字段值,面向用户的文案不该直接摆英文。字段值本身不动:
    它进产物、进接口、进既有断言,改了会波及一片;此处只提供展示层译名。
    """
    return RESULT_TEXT.get(result, result or "—")


def cq_status_text(cq):
    """把验收问题报告转成不夸大结论的短文案。

    对外一律称「验收问题」:CQ / Competency Questions 是学界行话,业务方看不懂。
    字段名 cq/cqs 保持不变,只改展示文案,避免破坏既有接口与产物。"""
    if not isinstance(cq, dict) or not cq.get("provided"):
        return "验收问题 未提供"
    total = int(cq.get("total") or 0)
    counts = cq.get("counts") or {}
    answerable = int(counts.get("answerable") or 0)
    partial = int(counts.get("partial") or 0)
    unanswerable = int(counts.get("unanswerable") or 0)
    return (f"验收问题 可回答 {answerable}/{total} · 部分支持 {partial} · "
            f"不可回答 {unanswerable}")


def _diverse(items, per_type=20, total=100):
    """按类型限流后再截断:一种信号刷屏(如上百个孤岛对象)会把其它待审项挤出上限,
    结果是「指标待核验」这类关键项在报告里凭空消失。保持首见顺序,只做限流不做排序。"""
    seen, out, dropped = {}, [], {}
    for item in items:
        key = item.get("type") or "_"
        seen[key] = seen.get(key, 0) + 1
        if seen[key] <= per_type:
            out.append(item)
        else:
            dropped[key] = dropped.get(key, 0) + 1
    for key, n in sorted(dropped.items()):
        out.append({"type": "review_truncated", "count": n,
                    "desc": f"「{key}」另有 {n} 项未在此列出(同类限流 {per_type} 项)",
                    "fix": "先处理已列出的同类问题,或按类型单独查询完整清单"})
    return out[:total]


def evaluate(ir, cqs=None, definition_threshold=0.6):
    """执行验收检查，返回 ``result ∈ {pass, review, fail}`` 的结构化报告。"""
    ir = ir if isinstance(ir, dict) else {}
    health = health_check.check(ir)
    evidence = audit_verified_evidence(ir)
    grounding = audit_grounding(ir)
    raw_references = (ir.get("build_manifest") or {}).get("references")
    if not isinstance(raw_references, dict):
        raw_references = ir_shape.scenario(ir).get("build_references")
    try:
        reference_profile = build_references.normalize(raw_references, legacy_default=False)
    except ValueError:
        reference_profile = build_references.normalize(None, legacy_default=False)
    reference_quality = build_references.evaluate(ir, reference_profile, grounding)
    definitions_full = definition_eval.score_ontology(ir, weak_threshold=definition_threshold)
    definitions = {key: definitions_full[key] for key in ("scored", "mean_score", "weak", "weak_threshold")}
    definitions["weakest"] = definitions_full.get("rows", [])[:20]

    blocking_issues = []
    gaps = []
    if not ir.get("objects"):
        item = {"type": "empty_ontology", "desc": "构建产物没有对象", "fix": "检查数据源与抽取结果后重新构建"}
        blocking_issues.append(item); gaps.append(item)
    for item in health_check.gaps_from(health):
        blocking_issues.append(item); gaps.append(item)
    for item in evidence["issues"]:
        gap = {"type": "evidence_" + item["type"], "desc": item["desc"], "fix": item["fix"]}
        blocking_issues.append(item); gaps.append(gap)
    blocking_issues.extend(reference_quality["blocking_issues"])
    gaps.extend(reference_quality["gaps"])
    # 指标证据契约(DR-054):verified 指标须携带「编译 SQL + 执行成功 + 与参照一致」;certified 须有确认人。
    metric_issues = metric_contract.audit(ir)
    for item in metric_issues:
        blocking_issues.append(item)
        gaps.append({"type": "metric_" + item["type"], "desc": item["desc"], "fix": item["fix"]})
    metric_counts = metric_contract.counts(ir)

    review_queue = []
    proposals = [c for k in ('concepts', 'themes', 'derived', 'caveats') for c in ir.get(k) or []
                 if c.get('status') not in ('asserted', 'certified', 'rejected')]
    if proposals:
        review_queue.append({'type': 'semantic_proposals', 'count': len(proposals),
                             'desc': f'{len(proposals)} 项业务概念、主题或计算建议的含义尚待确认',
                             'fix': '检查取数证据并确认定义、单位和计算规则；查询有数据不等于语义认证'})
    unavailable = [c for k in ('concepts', 'themes', 'derived', 'caveats') for c in ir.get(k) or []
                   if c.get('status') != 'rejected' and c.get('binding_status') in ('stale', 'unresolved')]
    if unavailable:
        review_queue.append({'type': 'semantic_bindings_unavailable', 'count': len(unavailable),
                             'desc': f'{len(unavailable)} 项取数对应失效或尚未重新核验，包括此前已人工确认的条目',
                             'fix': '重新检查当前来源；保留人工语义结论，取数对应恢复前不用于回答'})
    review_queue.extend(reference_quality["review_queue"])
    for signal in health.get("signals", []):
        review_queue.append({"type": "health_" + signal["type"], "desc": signal["desc"], "fix": signal["fix"]})
    relations, _sk, _tk = _relations(ir)
    candidates = [r for r in relations if r.get("status") in ("candidate", "gap")]
    if candidates:
        review_queue.append({"type": "candidate_relations", "count": len(candidates),
                             "desc": f"{len(candidates)} 条候选或待补关系尚无可复核证据",
                             "fix": "补数据窗口、文档依据或人审;不要直接升级为 verified"})
    semantic_disputes = [r for r in relations
                         if ir_shape.semantic_status(r) in ir_shape.SEMANTIC_DISPUTES]
    if semantic_disputes:
        review_queue.append({"type": "semantic_disputes", "count": len(semantic_disputes),
                             "desc": f"{len(semantic_disputes)} 条关系的数据证据与语义复审存在争议",
                             "fix": "进入人审；争议关系不计入验收问题的强路径，人工确认后再置为 asserted"})
    if metric_counts["candidate"]:
        review_queue.append({"type": "candidate_metrics", "count": metric_counts["candidate"],
                             "desc": f"{metric_counts['candidate']} 个指标尚未通过执行核验或未绑定计算规则",
                             "fix": "补参照 SQL/参考基准后重跑指标核验;计算规则经业务确认后人工置 certified"})
    query_errors = list(ir_shape.scenario(ir).get("query_errors") or [])
    if query_errors:
        review_queue.append({"type": "adjudication_query_errors", "count": len(query_errors),
                             "desc": f"构建取证过程中有 {len(query_errors)} 项查询失败，不能解释为没有证据",
                             "fix": "修复数据库/表结构/查询问题后重新取证；失败项不得升级为 verified"})
    for item in grounding["issues"]:
        review_queue.append(item)
        gaps.append(item)
    if definitions["weak"]:
        item = {"type": "weak_definitions", "count": definitions["weak"],
                "desc": f"{definitions['weak']} 个对象的定义质量低于 {definition_threshold:g}",
                "fix": "补非循环的属加种差定义与反例"}
        review_queue.append(item); gaps.append(item)

    # DR-117 图谱上声明的工艺路线每次都按方向核验;决策层里还等人处理的事项并入待评审清单
    cqs = list(cqs or []) + ontology_decision.route_cqs(ir)
    review_queue.extend(ontology_decision.review_items(ir))
    if cqs:
        cq = cq_check.check_all(cqs, ir)
        cq["provided"] = True
        cq_gaps = cq_check.gaps_from(cq)
        gaps.extend(cq_gaps)
        review_queue.extend(cq_gaps)
    else:
        cq = {"provided": False, "total": 0, "counts": {}, "coverage": None, "items": [],
              "note": "未提供验收问题,不生成虚假的覆盖率"}
        review_queue.append({"type": "cq_not_provided",
                             "desc": "本轮未提供验收问题,尚未做业务适用性验收",
                             "fix": "补充 3~10 个本体应当能回答的关键业务问题后重新执行验收检查"})

    result = "fail" if blocking_issues else ("review" if review_queue else "pass")
    return {
        "result": result,
        "gate": result,  # 兼容 0.1 版 API；新代码应读取 result。
        "blocking_pass": not blocking_issues,
        "hard_pass": not blocking_issues,  # 兼容旧客户端。
        "summary": {"blocking_issues": len(blocking_issues), "hard_errors": len(blocking_issues),
                    "review_items": len(review_queue),
                    "verified_checked": evidence["checked"], "candidate_relations": len(candidates)},
        "health": health,
        "evidence": evidence,
        "grounding": grounding,
        "references": reference_quality,
        "semantic": {"disputed": len(semantic_disputes),
                     "strong_for_cq": sum(1 for r in relations if cq_check.relation_is_strong(r))},
        "definitions": definitions,
        "metrics": {"counts": metric_counts, "issues": metric_issues},
        "cq": cq,
        "blocking_issues": blocking_issues,
        "hard_errors": blocking_issues,  # 兼容旧客户端。
        "review_queue": _diverse(review_queue, per_type=20, total=100),
        "gaps": gaps[:200],
        "note": "确定性验收检查：fail 表示结构或 verified 证据契约不满足；review 表示仍需人工复核",
    }
