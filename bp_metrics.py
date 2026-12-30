#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""指标契约 blueprint(DR-054)。

路由(5):GET /api/metric/contract(含可用维度)、GET /api/metric/options、POST /api/metric/define、
POST /api/metric/status、POST /api/metric/adjudicate。
人工只能授予 certified / deprecated;verified 只能由核验产生,
本 blueprint 不提供把指标直接置为 verified 的途径。
"""
import time
from copy import deepcopy

from flask import Blueprint, jsonify, request

import metric_contract
import metric_options
import metric_pipeline

bp_metrics = Blueprint("metrics", __name__)
_deps: dict = {}


def configure_metrics(load_graph, open_writable, db_for_source, write_json, write_lock, default_graph=lambda: 'demo'):
    """注入主应用的图谱读写与数据源解析,避免 blueprint 反向导入 ``server``。"""
    _deps.update(load_graph=load_graph, open_writable=open_writable, db_for_source=db_for_source,
                 write_json=write_json, write_lock=write_lock, default_graph=default_graph)


def _ambiguity(ir, name):
    """名称被多个指标共用时的提示,直接由图谱数据生成(不回显异常文本)。"""
    ids = [str(m.get("id") or "?") for arr in ((ir or {}).get("metric_layers") or {}).values()
           for m in (arr or []) if isinstance(m, dict) and name in (m.get("name"),m.get("id"))]
    if len(ids) != len(set(ids)):
        return "指标标识重复，请核对模型中的指标定义。"
    return f"名称「{name}」对应多个指标,请用指标主键指明:" + "、".join(ids)


@bp_metrics.get("/api/metric/contract")
def metric_contract_view():
    key = (request.args.get("graph") or _deps['default_graph']()).strip()
    name = (request.args.get("name") or "").strip()
    ir = _deps["load_graph"](key)
    if ir is None: return jsonify({"error": "非法图谱键", "code": "invalid_graph_key"}), 400
    if not ir: return jsonify({"error": "图谱不存在", "code": "graph_not_found"}), 404
    try:
        layer, _, m = metric_contract.find_metric(ir, name)
    except ValueError:
        return jsonify({"error": _ambiguity(ir, name), "code": "metric_ambiguous"}), 409
    if not m: return jsonify({"error": "指标不存在", "code": "metric_not_found"}), 404
    version = metric_contract.model_version(ir)
    if request.args.get("version", version) != version:
        return jsonify(error="指标版本已变化，请刷新后重试。", code="version_changed"), 409
    out = {"graph": key, "version": version, "layer": layer, "metric": m, "is_contract": metric_contract.is_contract(m)}
    if metric_contract.is_contract(m):
        try: out["compiled_sql"] = metric_contract.compile_sql(m)
        except ValueError as e: out["compile_error"] = str(e)
        out["caliber"] = metric_contract.describe_en(m) if request.args.get("lang") == "en" else metric_contract.describe(m)
        out["allowed_dimensions"] = metric_contract.allowed_dimensions(m, ir)
    return jsonify(out)


def _source_db(ir):
    """图谱构建时使用的数据源;没有记录时是主库。"""
    return _deps["db_for_source"](((ir.get("build_manifest") or {}).get("source") or {}).get("id") or "demo")


@bp_metrics.get("/api/metric/options")
def metric_option_list():
    """一张本体里可以统计的数、各自能按什么分,以及可以登记成指标的列(DR-249)。"""
    key = (request.args.get("graph") or _deps["default_graph"]()).strip()
    ir = _deps["load_graph"](key)
    if ir is None: return jsonify({"error": "非法图谱键", "code": "invalid_graph_key"}), 400
    if not ir: return jsonify({"error": "图谱不存在", "code": "graph_not_found"}), 404
    db, english = _source_db(ir), request.args.get("lang") == "en"
    if not db: return jsonify({"error": "数据源不可用(外部库或不存在)", "code": "source_unavailable"}), 400
    return jsonify({"graph": key, "metrics": metric_options.catalog(db, ir, english),
                    "unavailable": [c["name"] for raw, c in metric_contract.registered(ir) if c["id"].startswith(metric_options.PREFIX)
                                    and not metric_contract.suspension(raw) and metric_contract.schema_missing(db, c)], **metric_options.overview(db, ir, english)})


@bp_metrics.post("/api/metric/define")
def metric_define():
    """按点选的列、算法、日期和范围登记一个指标,状态为候选(DR-249)。同名的已停用指标由新登记替换,保留状态记录。"""
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    with _deps["write_lock"]:
        ir, wp, err = _deps["open_writable"](str(body.get("graph") or "").strip())
        if err:
            return err
        db = _source_db(ir)
        if not db: return jsonify({"error": "数据源不可用(外部库或不存在)", "code": "source_unavailable"}), 400
        try:
            metric = metric_options.definition(db, ir, body, body.get("lang") == "en")
        except metric_options.Refused as exc:
            return jsonify({"error": exc.message, "code": "invalid_metric"}), 400
        layer = ir.setdefault("metric_layers", {}).setdefault("atomic", [])
        for old in [m for m in layer if m.get("name") == metric["name"] and str(m.get("id") or "").startswith(metric_options.PREFIX)]:
            metric["status_history"] = [*(old.get("status_history") or []), *metric.get("status_history", [])]
            layer.remove(old)
        layer.append(metric)
        _deps["write_json"](wp, ir)
    return jsonify({"ok": True, "id": metric["id"], "name": metric["name"]})


@bp_metrics.post("/api/metric/status")
def metric_status():
    """人工确认计算规则:certified(等价于关系的 asserted)/ deprecated / 撤回到 candidate。
    不接受 verified——那只能由核验产生。"""
    body = request.json or {}
    key = str(body.get("graph") or "").strip()
    name = str(body.get("metric") or "").strip()
    status = str(body.get("status") or "").strip()
    reviewer = str(body.get("reviewer") or "").strip()[:40]
    reason = str(body.get("reason") or "").strip()[:200]
    if status not in ("certified", "deprecated", "candidate"):
        return jsonify({"error": "status 只能是 certified / deprecated / candidate;verified 只能由核验产生", "code": "invalid_param"}), 400
    if status == "certified" and not reviewer:
        return jsonify({"error": "certified 须记录确认人(reviewer)", "code": "reviewer_required"}), 400
    with _deps["write_lock"]:
        ir, wp, err = _deps["open_writable"](key)
        if err:
            return err
        try:
            layer, idx, m = metric_contract.find_metric(ir, name)
        except ValueError:
            return jsonify({"error": _ambiguity(ir, name), "code": "metric_ambiguous"}), 409
        if not m:
            return jsonify({"error": "指标不存在", "code": "metric_not_found"}), 404
        if "version" in body and body["version"] != metric_contract.model_version(ir):
            return jsonify(error="指标已变更，请重新核对当前版本。", code="version_changed"), 409
        if status == "certified":
            if not metric_contract.is_contract(m):
                return jsonify({"error": "旧形状指标没有可编译的计算规则,不能确认为 certified;先补契约", "code": "contract_missing"}), 400
            try:
                metric_contract.compile_sql(m)
            except ValueError as exc:
                return jsonify({"error": f"计算规则无法编译:{exc}", "code": "contract_not_compilable"}), 400
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        previous = m.get("status") if m.get("status") in metric_contract.STATUSES else "candidate"
        # 每次人工改状态都追加一条留痕(谁、何时、从什么改到什么、理由);停用和撤回目前页面
        # 不强制填写操作人,没填时如实记为空,不拦截
        history = m["status_history"] if isinstance(m.get("status_history"), list) else []
        history.append({"by": reviewer, "at": now, "from": previous, "to": status, "reason": reason})
        m["status_history"] = history[-metric_contract.STATUS_HISTORY_LIMIT:]
        m["status"] = status
        m["candidate"] = status == "candidate"
        if status == "certified":
            m["certified_by"], m["certified_at"] = reviewer, now
        elif m.get("certified_by"):
            # 停用或撤回后不再显示为「现任确认人」,但是谁确认过不能抹掉
            m["previous_certified_by"] = m.pop("certified_by")
            m["previous_certified_at"] = m.pop("certified_at", "")
        if reason: m["review_reason"] = reason
        _deps["write_json"](wp, ir)
    return jsonify({"graph": key, "metric": name, "layer": layer, "status": status})


@bp_metrics.post("/api/metric/adjudicate")
def metric_adjudicate():
    """对图谱里的契约重跑执行核验(不新增候选);证据里保存的参照复用。"""
    body = request.json or {}
    key = str(body.get("graph") or "").strip()
    with _deps["write_lock"]:
        ir, wp, err = _deps["open_writable"](key)
        if err:
            return err
        ir = deepcopy(ir)
    previous_version = metric_contract.model_version(ir)
    # 数据源取构建清单记录的来源,没有记录时是主库;外部库或不存在则如实拒绝。
    # 请求里的 source 只能与之一致:拿别的库的数据核验这张图谱的指标,结论会被当成它自己的保存下来
    source = ((ir.get("build_manifest") or {}).get("source") or {}).get("id") or "demo"
    if body.get("source") not in (None, "", source):
        return jsonify({"error": "指定的数据源与该图谱构建时使用的数据源不一致，不能用它核验", "code": "source_mismatch"}), 400
    db = _deps["db_for_source"](source)
    if not db: return jsonify({"error": f"数据源「{source}」不可用(外部库或不存在)", "code": "source_unavailable"}), 400
    out = metric_pipeline.readjudicate(db, ir)
    with _deps["write_lock"]:
        latest, wp, err = _deps["open_writable"](key)
        if err:
            return err
        if metric_contract.model_version(latest) != previous_version:
            return jsonify({"error": "核验期间指标已修改，请重新核验", "code": "version_changed"}), 409
        latest["metric_layers"] = out["metric_layers"]
        _deps["write_json"](wp, latest)
    return jsonify({"graph": key, **out["report"], "counts": metric_contract.counts(latest)})
