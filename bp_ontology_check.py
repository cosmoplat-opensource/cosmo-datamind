#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本体检查接口(DR-259):结构漂移、规则、健康度、兼容性、模块划分、验收问题、使用情况、审计和完备度。"""
import json
import os
import time
from types import SimpleNamespace
from typing import Any

from flask import Blueprint, jsonify, request

import ir_shape
import metric_contract
import observability
import sql_structure
from bp_ontology_annotate import _open_writable
from ontology_shacl import _shacl_report
from srv_context import _WRITE_LOCK, WORK, sql_is_readonly
from srv_graph_edits import _load_edits, load_ir_edited
from graph_view import _obj_key, ir_to_graph
from srv_graph_store import _bad_gkey, load_ir
from srv_state import _load_json, _public_error, _read_state, _ReadProblem

bp_ontology_check = Blueprint("ontology_check", __name__)
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_ontology_check


def configure_ontology_check(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


_RULES_F = os.path.join(WORK, "ont_rules.json")


def _explicit_graph_request():
    body = request.get_json(silent=True) or {}
    graph = body.get("graph")
    key = graph.strip() if isinstance(graph, str) else ""
    if not key:
        raise _ReadProblem("请指定图谱键 graph", 400)
    if _bad_gkey(key):
        raise _ReadProblem("非法图谱键", 400)
    return body, key


@bp_ontology_check.post("/api/ont/chain")
def ont_chain():
    """穿透链路核验(DR-025):逐段判定一条业务追溯链路通不通。

    《本体智能研究报告》四个行业案例方法同构——定义 5-6 类核心实体后,
    关键在建立一条纵向穿透链路(停电事件—设备—线路—用户 / 订单—资源—工单—用户 /
    飞机—子系统—零部件—供应商 / 客户—账户—交易—关联方)。本体的价值不在对象多,
    而在能否从一端穿到另一端;首尾通但中段断的链路在业务上是断的,故逐段判定。

    请求: {"graph": "<键>", "chain": ["停电事件", "配电设备", "线路", "用户"]}
    """
    body, key = _explicit_graph_request()
    chain = body.get("chain") or []
    if not isinstance(chain, list) or len(chain) < 2:
        return jsonify({"error": "缺 chain(至少 2 个节点的对象名列表)"}), 400
    if len(chain) > 20: return jsonify({"error": "chain 过长(上限 20 节点)"}), 400
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    try:
        import cq_check
        if body.get("directed"):                      # DR-116 按方向核验:不借道、看方向与角色
            roles = body.get("roles") if isinstance(body.get("roles"), list) else None
            rep = cq_check.check_route([str(x) for x in chain], ir, roles)
            rep["graph"] = key
            return jsonify(rep)
        rep = cq_check.check_chain(chain, ir)
        rep["graph"] = key
        rep["gaps"] = cq_check.chain_gaps(rep)
        return jsonify(rep)
    except Exception as e:
        return jsonify({"error": _public_error(e, "链路核验失败")}), 500


@bp_ontology_check.get("/api/ont/drift/<key>")
def ont_drift(key):
    """概念漂移与关系断裂检测(DR-025):本体还对不对得上数据源。

    《本体智能研究报告》阶段六点名「引入自动化检测工具监控本体与数据源的一致性,
    及时发现概念漂移与关系断裂」。本体建成之日与库一致,但库会继续演进——
    表改名、列删除、主键换名,此时本体不报错,只在问数时静默产出错误 SQL。

    确定性 schema 比对,不调 LLM;只报事实不自动修复(漂移的正解可能是改本体、
    也可能是数据源回滚,须人判断)。
    """
    if _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    db = _host.source_graph_path(ir) or _host.active_db()
    if not os.path.exists(db):
        return jsonify({"error": "数据源不可用,无法比对", "checked": False}), 503
    try:
        import drift_check
        rep = drift_check.check(ir, db)
        rep["graph"] = key
        rep["gaps"] = drift_check.gaps_from(rep)
        return jsonify(rep)
    except Exception as e:
        return jsonify({"error": _public_error(e, "漂移检测失败")}), 500


@bp_ontology_check.post("/api/ont/drift/<key>/downgrade")
def ont_drift_downgrade(key):
    """按漂移检测撤回认证(DR-216):已认证/已核验的指标引用的表或列不存在时,撤回为候选。
    只动指标状态并留痕,计算规则、对象与关系都不改;检测本身(GET)仍只报告。"""
    if _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    import drift_check
    with _WRITE_LOCK:
        ir, wp, err = _open_writable(key)
        if err:
            return err
        db = _host.source_graph_path(ir) or _host.active_db()
        if not os.path.exists(db):
            return jsonify({"error": "数据源不可用,无法比对", "checked": False}), 503
        rep = drift_check.check(ir, db)
        if not rep.get("checked"):
            return jsonify({"error": "数据源不可读,无法比对", "checked": False}), 503
        done = drift_check.downgrade_metrics(ir, rep)
        if done:
            _host.atomic_json(wp, ir)
    return jsonify({"graph": key, "downgraded": done, "counts": metric_contract.counts(ir)})


def _load_rules(key):
    d = _load_json(_RULES_F)
    return d.get(key, []) if isinstance(d, dict) else []


def _save_rules(key, rules):
    with _WRITE_LOCK:
        d = _read_state(_RULES_F, "本体规则")       # 读不出就中止:否则保存一张图的规则会清掉其余图谱的规则
        d[key] = rules
        _host.atomic_json(_RULES_F, d)


@bp_ontology_check.get("/api/ont/rulebook/<key>")
def ont_rulebook(key):
    """业务规则与约束清单(DR-028 · 报告语义层第四要素)+ 静态一致性校验。"""
    if _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    import rule_engine
    rules = _load_rules(key)
    return jsonify({"graph": key, "rules": rules,
                    "consistency": rule_engine.consistency_check(rules)})


@bp_ontology_check.post("/api/ont/rulebook/<key>")
def ont_rulebook_save(key):
    """新增/更新一条业务规则。结构非法一律拒收——规则是逻辑边界,带病入库会污染全部下游判定。"""
    if _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    import rule_engine
    r = (request.get_json(silent=True) or {}).get("rule") or {}
    err = rule_engine.validate_rule(r)
    if err: return jsonify({"error": f"规则非法: {err}"}), 400
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    keys = {o.get("id") or o.get("name") for o in ir.get("objects", [])}
    if r["on"] not in keys:
        return jsonify({"error": f"作用对象 {r['on']} 不在本体中 —— 规则须锚定到已建模的对象"}), 400
    r["ts"] = time.strftime("%Y-%m-%d %H:%M")
    who = ((request.get_json(silent=True) or {}).get("author") or "").strip()[:40]
    if who: r["author"] = who
    rules = [x for x in _load_rules(key) if x.get("id") != r["id"]] + [r]
    if len(rules) > 500: return jsonify({"error": "规则过多(上限 500)"}), 400
    _save_rules(key, rules)
    return jsonify({"ok": True, "total": len(rules),
                    "consistency": rule_engine.consistency_check(rules)})


@bp_ontology_check.post("/api/ont/rulebook/<key>/delete")
def ont_rulebook_del(key):
    if _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    rid = (request.get_json(silent=True) or {}).get("id", "")
    rules = _load_rules(key)
    left = [x for x in rules if x.get("id") != rid]
    if len(left) == len(rules): return jsonify({"error": "规则不存在"}), 404
    _save_rules(key, left)
    return jsonify({"ok": True, "total": len(left)})


@bp_ontology_check.post("/api/ont/decide/<key>")
def ont_decide(key):
    """决策层求值(DR-028):由规则推导隐含结论,每条结论可回溯至具体规则依据。

    报告决策层要求「逻辑推理基于语义层的概念关系与业务规则,推导出未显式记录的
    隐含结论」「形成完整可追溯的决策路径——每一条结论均可回溯至具体规则依据」。
    确定性求值,不调 LLM:规则是业务写死的逻辑边界,用模型推理会把概率当逻辑。
    """
    if _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    body = request.get_json(silent=True) or {}
    obj = (body.get("object") or "").strip()
    facts = body.get("facts")
    if not obj: return jsonify({"error": "缺 object(作用对象)"}), 400
    if not isinstance(facts, dict) or not facts:
        return jsonify({"error": "缺 facts(该实例的字段字典)"}), 400
    import rule_engine
    res = rule_engine.evaluate(_load_rules(key), obj, facts)
    res["graph"] = key
    return jsonify(res)


@bp_ontology_check.get("/api/ont/health/<key>")
def ont_health(key):
    """本体图结构检查(DR-030 · 报告阶段六「异常关系检测」与「定期评审结构一致性」)。

    与既有三项检测互补——它们都不看图结构本身:
      验收问题答「够不够用」· 漂移答「还对不对得上数据」· 元数据覆盖答「定义填没填全」
    而一个三项全过的本体,结构上仍可能是病的:一半对象是孤岛、存在自反关系、
    同一对语义重复连了多条边。这些不会让任何现有检查报错,却会让问数召回选错表。

    分级:dangling/self_loop/status_conflict 是阻断问题(IR 不自洽);
    isolated/hub/duplicate/bidirectional 是待核查信号。结构一致性分只由阻断问题扣分——
    否则业务枢纽对象会被不恰当地扣分，导致评分失去区分度。
    """
    if _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    try:
        import health_check
        rep = health_check.check(ir)
        rep["graph"] = key
        rep["gaps"] = health_check.gaps_from(rep)
        return jsonify(rep)
    except Exception as e:
        return jsonify({"error": _public_error(e, "图结构检查失败")}), 500


@bp_ontology_check.get("/api/ont/compat/<key>")
def ont_compat(key):
    """向后兼容性检查(DR-031 · 报告阶段五/六「版本管理与向后兼容性保障」)。

    比较**基线 IR** 与**当前编辑后 IR**:发布这批草案编辑会破坏什么。

    本体是语义契约——问数靠它召回表与计算规则、规则靠它锚定对象、动作靠它绑表、
    穿透链路靠它连通。删掉一个对象可能让几条规则失效、几个动作绑不到表,
    而这些往往直到线上报错才被发现。

    重点在**下游影响**而非结构 diff:只报「删了 3 个对象」没有决策价值,
    报「删掉的对象上挂着 2 条规则和 1 个动作」才让人知道该不该删。
    不阻断变更——兼容性是决策依据不是权限,判断权在人。

    可选 ?against=<另一图谱键> 改为与另一图谱比较。
    """
    if _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    against = (request.args.get("against") or "").strip()
    if against and _bad_gkey(against): return jsonify({"error": "非法对比图谱键"}), 400
    new_ir = load_ir_edited(key)
    if not new_ir: return jsonify({"error": "图谱不存在"}), 404
    base_ir = load_ir_edited(against) if against else load_ir(key)
    if not base_ir: return jsonify({"error": "基线图谱不存在"}), 404
    try:
        import compat_check
        rules = _load_rules(key)
        try:
            actions = json.load(open(os.path.join(WORK, "action_types.json"), encoding="utf-8"))
            actions = actions if isinstance(actions, list) else []
        except Exception:
            actions = []
        try:
            qas = json.load(open(os.path.join(WORK, "qa_skills.json"), encoding="utf-8"))
            qas = qas if isinstance(qas, list) else []
        except Exception:
            qas = []
        rep = compat_check.check(base_ir, new_ir, rules, actions, qas)
        rep["graph"] = key
        rep["baseline"] = against or f"{key}(未编辑基线)"
        return jsonify(rep)
    except Exception as e:
        return jsonify({"error": _public_error(e, "兼容性检查失败")}), 500


@bp_ontology_check.get("/api/ont/modules/<key>")
def ont_modules(key):
    """本体模块化划分建议(DR-031 · 报告阶段二「模块化策略:按领域或按层次拆分」)。

    我们的本体是一张平图,108 个对象平铺没有模块边界。后果很具体:
    改一处不知影响范围、想按域交给不同团队维护无从下手、新人打开图谱建立不了认知。

    ?strategy=by_domain(默认,连通分量+词根聚类)或 by_layer(数仓分层)。
    只建议不落盘:模块边界最终是业务决策,算法只给结构上的自然分界——
    自动切分会把一个错误的边界固化进本体。
    """
    if _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    st = (request.args.get("strategy") or "by_domain").strip()
    if st not in ("by_domain", "by_layer"):
        return jsonify({"error": "strategy 需为 by_domain 或 by_layer"}), 400
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    try:
        import module_split
        rep = module_split.suggest(ir, st)
        rep["graph"] = key
        return jsonify(rep)
    except Exception as e:
        return jsonify({"error": _public_error(e, "模块划分失败")}), 500


_STATUS_RANK = {"verified": 3, "asserted": 2, "candidate": 1}


def _relation_status_index(ir):
    """(子表, 子键, 父表, 父键) → 关系状态,两个方向都登记;复合键逐列登记。"""
    o2t = {}
    for i, o in enumerate(ir.get("objects", [])):
        for k in (o.get("id"), o.get("name"), _obj_key(o, i)):
            if k: o2t[str(k)] = (o.get("table") or "").lower()
    rels, ks, kt = ir_shape.rels(ir)
    out: dict = {}
    for rel in rels or []:
        ev = rel.get("evidence") or {}
        st, tt = o2t.get(str(rel.get(ks))), o2t.get(str(rel.get(kt)))
        cks = str(ev.get("child_key") or "").lower().split(",")
        pks = str(ev.get("parent_key") or "").lower().split(",")
        if not (st and tt) or len(cks) != len(pks):
            continue
        for c, pk in zip(cks, pks):
            c, pk = c.strip(), pk.strip()
            if c and pk:
                status = rel.get("status") or "candidate"
                for key in ((st, c, tt, pk), (tt, pk, st, c)):       # 同一对键有多条关系时,取最强的状态
                    if _STATUS_RANK.get(status, 0) > _STATUS_RANK.get(out.get(key), -1):  # type: ignore[arg-type]
                        out[key] = status
    return out


@bp_ontology_check.post("/api/ont/check")
def ont_check():
    """对外的 SQL 本体检查(DR-134):与问数执行前的校验相同(只读、范围、表白名单、连接键、重复计数、表与列存在),
    只检查不执行。返回结论、原因,以及语句读到的表和每个连接条件对应的关系状态。"""
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    sql = str(body.get("sql") or "").strip()
    if not sql or len(sql) > 20000:
        return jsonify({"error": "sql 不能为空,且不超过 20000 个字符", "code": "invalid_param", "field": "sql"}), 400
    raw = body.get("graphs") if isinstance(body.get("graphs"), list) else []
    if any(_bad_gkey(str(k or "")) for k in raw if k):  # type: ignore[union-attr]
        return jsonify({"error": "非法图谱键", "code": "invalid_graph_key", "field": "graphs"}), 400
    focus_tables, graph_keys = _host.qa_scope(body)
    if not graph_keys:                           # 不带来源头和 graphs 时(如 MCP 工具)按当前数据库的默认本体检查
        key = _host.active_graph_key()
        graph_keys = [key] if key else []
    if not graph_keys:
        return jsonify({"error": "当前数据库尚未构建本体，请先构建", "code": "ontology_unavailable"}), 422
    report: dict = {"tables": [], "joins": [], "parsed": False}
    try:
        parsed = sql_structure.analyze(sql)
        report["parsed"] = True
        report["tables"] = sorted(set(parsed["tables"]))
    except sql_structure.ParseError:
        parsed = None
    if not sql_is_readonly(sql):
        return jsonify({"ok": False, "reason": "只读检查不通过:只接受单条 SELECT / WITH 查询", "graphs": graph_keys, **report})
    token = _host.with_qa_source(graph_keys)
    try:
        ir_gate, gate_keys, fallback, profile = _host.qa_anchor_ir(graph_keys)
        scope_error = _host.qa_scope_error(graph_keys, gate_keys, fallback, profile)
        if scope_error:
            return jsonify({"error": scope_error, "code": "ontology_not_queryable"}), 422
        strict = bool(graph_keys and gate_keys != ["demo"] and not fallback)
        ok, reason = _host.qa_validate_sql(sql, ir_gate, strict=strict, focus_tables=focus_tables)
        if parsed:
            index = _relation_status_index(ir_gate)
            seen = set()
            for pr in parsed["pairs"]:
                if not (pr["on"] or pr["joined"]) or (pr["a"] == pr["b"] and pr["ca"] == pr["cb"]):
                    continue
                key = (pr["ta"], pr["ca"], pr["tb"], pr["cb"])
                if key in seen:
                    continue
                seen.add(key)
                report["joins"].append({"left": f"{pr['ta']}.{pr['ca']}", "right": f"{pr['tb']}.{pr['cb']}",
                                        "relation": index.get(key)})
        observability.count("ont.check", ok=str(bool(ok)).lower())
        return jsonify({"ok": bool(ok), "reason": reason or "", "graphs": gate_keys, "strict": strict, **report})
    finally:
        _host.reset_qa_source(token)


@bp_ontology_check.post("/api/ont/cq")
def ont_cq():
    """验收问题核验(DR-024):在已建成的本体上判定「这些业务问题答不答得了」。

    验收问题即学界所称「能力问题 / Competency Questions」。对外文案一律用
    「验收问题」——CQ 是行话,业务方看不懂;字段名 cq/cqs 保持不变。

    与元数据覆盖率互补：覆盖率只反映定义等字段是否存在，验收问题检查业务问题所需对象和关系是否可达。
    定义和标准关系映射覆盖率为 100% 的本体，仍可能缺少业务问题所需关系。

    判定为确定性图计算(对象锚定 + 路径可达 + 边状态),不调 LLM:
    让模型自评「能不能答」会把「看起来能答」当成「能答」,与证据状态规范相悖。

    请求: {"graph": "<键>", "cqs": ["问题…", {"q": "问题…", "expect": ["对象名"]}]}
    """
    body, key = _explicit_graph_request()
    cqs = body.get("cqs") or []
    if not isinstance(cqs, list) or not cqs: return jsonify({"error": "缺 cqs(能力问题列表)"}), 400
    if len(cqs) > 100: return jsonify({"error": "cqs 过多(上限 100)"}), 400
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    try:
        import cq_check
        rep = cq_check.check_all(cqs, ir)
        rep["graph"] = key
        rep["gaps"] = cq_check.gaps_from(rep)      # 供人审队列/构建下一轮消费
        return jsonify(rep)
    except Exception as e:
        return jsonify({"error": _public_error(e, "验收问题核验失败")}), 500


@bp_ontology_check.get("/api/ont/usage/<key>")
def ont_usage(key):
    """本体使用度与建模优先级(DR-026):以使用数据驱动建模迭代。

    报告阶段六:「定期评估本体的业务调用频次与决策支撑效果,以使用数据驱动优化迭代」。
    统计本身不是目的——把调用频次与证据状态交叉,直接产出优先级:
    高频却仍有候选关系 → 优先补裁决;零调用 → 疑似建模过度(须先确认统计窗口够长)。
    """
    if _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    try:
        import usage_stat
        return jsonify(usage_stat.report(WORK, ir, key))
    except Exception as e:
        return jsonify({"error": _public_error(e, "使用度统计失败")}), 500


@bp_ontology_check.get("/api/ont/audit/<key>")
def ont_audit(key):
    """本体变更审计(DR-027):谁在何时改了什么,以及哪些改动值得复核。

    与 /api/ont/edits 的区别:后者是原始日志(给回放用),这里是**审计视图**——
    按人/类型/来源聚合,并主动标出风险项。报告阶段六要求「明确本体治理的责任主体」,
    责任要能追溯到人,就必须能回答「这条改动是谁做的、依据什么、AI 建议还是人自己定的」。
    """
    if _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    ed = _load_edits(key)
    ops = ed.get("ops", [])
    by_person: dict = {}
    by_op: dict = {}
    by_src: dict = {}
    no_reviewer, no_reason, risky = [], [], []
    for i, o in enumerate(ops):
        who = (o.get("reviewer") or "").strip() or "(未署名)"
        kind = o.get("op", "?")
        src = o.get("source", "api")
        by_person[who] = by_person.get(who, 0) + 1
        by_op[kind] = by_op.get(kind, 0) + 1
        by_src[src] = by_src.get(src, 0) + 1
        if not (o.get("reviewer") or "").strip():
            no_reviewer.append(i)
        if not (o.get("reason") or "").strip():
            no_reason.append(i)
        # 风险项:删除类不可逆影响面大;人审试图直接指定 verified 违反证据状态规范
        if kind in ("remove_object", "remove_relation", "reject_relation"):
            risky.append({"idx": i, "op": kind, "target": o.get("target"),
                          "by": who, "ts": o.get("ts"), "level": "destructive",
                          "why": "删除/否决类操作影响面大且需级联,建议复核"})
        if str((o.get("params") or {}).get("status", "")).lower() == "verified":
            risky.append({"idx": i, "op": kind, "target": o.get("target"),
                          "by": who, "ts": o.get("ts"), "level": "discipline",
                          "why": "人审试图直接指定 verified —— 违反证据状态规范"
                                 "(verified 只能由数据裁决产生,人只产生 asserted)"})
    return jsonify({
        "graph": key, "total": len(ops),
        "by_person": by_person, "by_op": by_op, "by_source": by_src,
        "unsigned": len(no_reviewer), "no_reason": len(no_reason),
        "risky": risky,
        "recent": [{"idx": i, "op": o.get("op"), "target": o.get("target"),
                    "by": o.get("reviewer") or "(未署名)", "ts": o.get("ts"),
                    "source": o.get("source", "api"), "reason": o.get("reason", ""), "params": o.get("params") or {}}
                   for i, o in list(enumerate(ops))[-20:]][::-1],
        # DR-103 构建记录与编辑记录并列:谁、经什么渠道、凭哪个请求号发起了每一轮构建
        "builds": [{"round": h.get("round"), "at": h.get("at"), "request": str(h.get("request") or "")[:200],
                    "method": h.get("method"), "initiated_by": h.get("initiated_by") or {"actor": "", "request_id": ""}}
                   for h in ((load_ir(key) or {}).get("build_history") or []) if isinstance(h, dict)][-20:],
        "note": "审计视图基于编辑日志;日志是回放的单一真相,撤销会同步移除条目——"
                "故本视图反映的是当前生效的变更集,不是历史全量操作流水",
    })


@bp_ontology_check.get("/api/ont/completeness/<key>")
def ont_completeness(key):
    """本体元数据覆盖情况:定义、示例、反例、上层类别和标准关系映射。

    该指标只用于定位待补元数据，不代表本体语义完备性或业务正确性。
    """
    from collections import Counter
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    g = ir_to_graph(key, ir)
    nodes, edges = g["nodes"], g["edges"]
    cnt = lambda pred: sum(1 for n in nodes if pred(n))
    has = lambda f: cnt(lambda n: bool(str(n.get(f) or "").strip()))
    obj = {"total": len(nodes),
           "withDefinition": has("definition"), "withExample": has("example"),
           "withCounterExample": has("counterExample"), "primitive": cnt(lambda n: n.get("isPrimitive") is True),
           "bound": cnt(lambda n: any(n.get("tables") or [])), "withBFO": has("bfo"), "withMaturity": has("maturity"),
           "byBFO": dict(Counter((n.get("bfo") or "—") for n in nodes)),
           "byMaturity": dict(Counter((n.get("maturity") or "—") for n in nodes))}
    grounded = sum(1 for e in edges if e.get("grounding_status") == "mapped")
    rel = {"total": len(edges), "grounded": grounded,
           "verified": sum(1 for e in edges if e.get("status") == "verified"),
           "candidate": sum(1 for e in edges if e.get("status") == "candidate"),
           "semanticReviewed": sum(1 for e in edges if ir_shape.semantic_status(e) in ir_shape.SEMANTIC_REVIEWED),
           "semanticDisputed": sum(1 for e in edges if ir_shape.semantic_status(e) in ir_shape.SEMANTIC_DISPUTES),
           "byTemporal": dict(Counter((e.get("temporal") or "—") for e in edges))}
    frac = lambda x, d: (x / d) if d else 0
    nn = len(nodes)
    # 元数据覆盖率:默认 Provisional 不作为质量加分项，避免把系统默认值误当成人工验收。
    score = round(100 * (0.50 * frac(obj["withDefinition"], nn) + 0.15 * frac(obj["withCounterExample"], nn) +
                         0.15 * frac(obj["withBFO"], nn) +
                         0.20 * frac(grounded, len(edges))), 1) if nn else 0.0
    gaps = [n["name"] for n in nodes if not (n.get("definition") or "").strip()][:20]   # 待补定义清单
    names = {n["id"]: n["name"] for n in nodes}
    relation_gaps = [{"source": names.get(e["s"], e["s"]), "target": names.get(e["t"], e["t"]), "verb": e.get("verb") or ""}
                     for e in edges if e.get("grounding_status") != "mapped"][:20]     # 还没有标准映射的关系
    out = {"key": key, "metric": "metadata_coverage", "score": score,
           "objects": obj, "relations": rel, "gaps": gaps, "relation_gaps": relation_gaps,
           "note": "覆盖率用于元数据补全排查，不等同于本体完备性或正确性"}
    if request.args.get("shacl"):                  # 形状校验按需执行:要生成并解析整张图,不随每次覆盖率请求跑
        out["shacl"] = _shacl_report(key, ir)
    return jsonify(out)
