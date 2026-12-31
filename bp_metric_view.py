#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""指标查看接口(DR-259):指标清单、血缘和直接计算。"""
import re
from types import SimpleNamespace
from typing import Any

from flask import Blueprint, jsonify, request

import data_governance
import database_scope
import ext_sample
import governance_model
import metric_contract
import observability
import question_text
from srv_context import DB
from srv_graph_edits import load_ir_edited
from srv_graph_store import _bad_gkey, load_ir
from srv_state import _quote_ident, _safe_ident

bp_metric_view = Blueprint("metric_view", __name__)
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_metric_view


def configure_metric_view(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


def _metric_graph_ir():
    """指标类端点的图谱选择:``graph`` 参数缺省为示例;非法键返回 None(调用方回 400)。"""
    key = (request.args.get("graph") or _host.active_graph_key()).strip()
    if _bad_gkey(key): return None
    return load_ir_edited(key) or load_ir(key) or {}


@bp_metric_view.get("/api/metrics")
def metrics():
    ir = _metric_graph_ir()
    if ir is None: return jsonify({"error": "非法图谱键"}), 400
    version = metric_contract.model_version(ir)
    return jsonify({layer:[{**m, "model_version":version, "suspension":metric_contract.suspension(m)}
                           for m in entries or [] if isinstance(m,dict)]
                    for layer,entries in (ir.get("metric_layers") or {}).items()})


def _resolve_metric(ir, name):
    version = metric_contract.model_version(ir)
    if request.args.get("version", version) != version:
        return None, (jsonify(error="指标版本已变化，请刷新后重试。", code="version_changed"), 409)
    try:
        layer, _, m = metric_contract.find_metric(ir, name)
    except ValueError:
        return None, (jsonify(error="指标标识或名称对应多个指标，请按唯一标识查询。", code="metric_ambiguous"), 409)
    if not m: return None, (jsonify({"error": "指标不存在", "code": "metric_not_found"}), 404)
    return {**m, "layer": layer, "model_version":version}, None


@bp_metric_view.get("/api/metric/lineage")
def metric_lineage():
    name = request.args.get("name", "").strip()
    ir = _metric_graph_ir()
    if ir is None: return jsonify({"error": "非法图谱键"}), 400
    # 先按指标主键找,再按名称;名称被多个指标共用时报错,不按排列顺序挑一个(与 /api/metric/contract 一致)
    hit, err = _resolve_metric(ir, name)
    if err: return err
    name = hit.get("name") or name                       # 被引用关系按指标名称登记
    refs = []
    app_ir = (load_ir_edited("app") or {}) if database_scope.same_path(_host.active_db(), DB) else ir
    for o in app_ir.get("objects", []):
        if name in (o.get("indicators") or []):
            refs.append({"object": o["name"], "kind": o.get("kind"), "tables": o.get("tables", [])})
    # 派生/复合的输入指标
    inputs = hit.get("inputs") or []
    fields=data_governance.metric_fields(hit)
    source=_host.source_graph_path(ir)
    cards=_host.governance(source).items(True) if source else []
    lineage=governance_model.metric_upstream(ir,hit,cards)
    history = governance_model.standard_history(ir, lineage["upstream_fields"], cards)
    codes = {r["cde_code"] for r in history["build_standards"] if r.get("cde_code")}
    standards=[{k:r.get(k) for k in ("name","table","column","version","unit","owner","source","effective","expression",
                   "inputs","check","domain","cde_code","technical","conditions_sql","reviewer","actions")}
               for r in cards if data_governance.field(r) in lineage["upstream_fields"] or r.get("cde_code") in codes]
    return jsonify({**lineage, **history, "version":hit["model_version"], "suspension": metric_contract.suspension(hit), "source_fields":sorted(fields),"standards":standards,"metric": hit,
                    "source_table": hit.get("table"), "source_col": hit.get("value_col") or (hit.get("measure") or {}).get("col"),
                    "referenced_by": refs, "inputs": inputs, "formula": hit.get("formula", "")})


@bp_metric_view.get("/api/metric/quick")
def metric_quick():
    """即时问数:指标 → 自动生成月度聚合 SQL → 秒出数据(不走 LLM)

    DR-054:契约指标按契约确定性编译(不猜聚合、不猜日期列);只有旧形状指标才走下面的
    名称启发式,并在响应里标明 status=heuristic。"""
    name = request.args.get("name", "").strip()
    ir = _metric_graph_ir()
    if ir is None: return jsonify({"error": "非法图谱键", "code": "invalid_graph_key"}), 400
    metric_db = _host.source_graph_path(ir) or _host.active_db()
    hit, err = _resolve_metric(ir, name)
    if err: return err
    problem = metric_contract.suspension(hit) or _host.standard_problem(ir, [hit], metric_db)
    if problem: return jsonify({"error":problem, "code": "metric_not_usable"}), 409
    if not hit.get("table"): return jsonify({"error": "指标未绑定表", "code": "metric_unbound"}), 404
    name = hit.get("name") or name
    if metric_contract.is_contract(hit):
        try:
            # 图谱里的粒度可能写成一个字符串("day"),先规范成列表再取;直接取 [0] 得到的是首字母
            _grain = metric_contract.normalize(hit)["time"]["grain"]
            english = request.args.get("lang") == "en"
            sql = metric_contract.compile_sql(hit, grain=_grain[0] if _grain else None, period=question_text.period_name(english))
        except ValueError:
            return jsonify({"error": "指标契约无法编译，请核对度量字段、聚合方式和时间粒度。", "code": "contract_not_compilable"}), 400
        measure = hit["measure"]
        return _execute_metric(metric_db, hit, sql, measure["agg"],
                               "registered metric definition" if english else "契约计算规则(确定性编译)",
                               hit.get("status") or "candidate", measure.get("col") or "*")
    tbl, vcol = _safe_ident(hit["table"]), _safe_ident(hit.get("value_col"))
    if not tbl: return jsonify({"error": "指标绑定的表名非法", "code": "metric_unbound"}), 400
    # 找该表日期列(IR attrs 中 DATE 类型优先,退而求 *date* 命名)
    dcol = None
    for o in ir.get("objects", []):
        if (o.get("table") or "").lower() == tbl.lower():
            dates = [a["col"] for a in o.get("attrs", []) if "DATE" in (a.get("type", "").upper())]
            named = [a["col"] for a in o.get("attrs", []) if "date" in a["col"].lower()]
            dcol = _safe_ident((dates or named or [None])[0])
    if not (vcol and dcol):
        return jsonify({"error": f"缺日期列或取值列(date={dcol}, value={vcol})", "code": "metric_unbound"}), 400
    # 未登记比率和存量规则时，只有明确请求观测均值才计算。
    mtype, unit = (hit.get("type") or ""), (hit.get("unit") or "")
    is_ratio = ("比率" in mtype) or ("占比" in mtype) or unit.strip() == "%" or bool(re.search(r"率|占比|比率|均", name))
    is_stock = bool(re.search(r"余额|库存|在册|期末|存量|头寸|人数|结存|在制", name))
    if (is_ratio or is_stock) and request.args.get("preview") != "mean":
        return jsonify(error="缺少分子、分母或统计对象。" if is_ratio else "缺少期末时点、对象键或缺测处理规则。", code="contract_missing"), 409
    if is_ratio or is_stock:
        name += "（观测均值）"
        hit = {**hit, "name": name}
        agg, agg_note = "avg", "月内各次观测值的算术平均值"
    else:
        agg, agg_note = "sum", "按月求和"
    # 结果列别名直接来自 query string,可含任意字符(中文指标名合法,故不能套 _safe_ident);
    # 用 _quote_ident 把内嵌的 " 成对转义,别名便无法越出引号边界闭合出新的 SQL 片段。
    sql = (f'SELECT substr("{dcol}",1,7) 月, round({agg}("{vcol}"),2) {_quote_ident(name)} '
           f'FROM "{tbl}" GROUP BY 1 ORDER BY 1')
    binding = {"table": tbl, "measure": {"col": vcol}, "time": {"col": dcol}}
    return _execute_metric(metric_db, hit, sql, agg, "启发式计算规则(未核验):" + agg_note,
                           "heuristic", vcol, binding)


def _execute_metric(db, metric, sql, agg, note, status, value_column, binding=None):
    """先核对物理字段，避免 SQLite 将不存在的双引号列名解释为文本常量。"""
    try:
        missing = metric_contract.schema_missing(db, binding or metric)
        if missing:
            return jsonify({"error": "；".join(missing), "code": "column_missing"}), 400
        problem = _host.governance(db).blocking(sql=sql)
        if problem:
            return jsonify({"error": problem, "code": "governance_blocked"}), 409
        partial = _host.checked_partial_tables([sql], db)
        if partial is None:                           # 核对不了不影响取数,但要写明(DR-227)
            observability.count("qa.coverage_check_failed")
            note += "；未能核对所查的表是否取全，可能不代表全量"
        elif partial:                                 # DR-227 界面和 MCP 工具都展示计算规则说明,范围写在这里
            note += "；基于部分数据：" + "；".join(f"{p['table']} {ext_sample.coverage_text(p)}" for p in partial) + "，不代表全量"
        return jsonify({**({"data_coverage": partial} if partial else {}),
                        "version":metric.get("model_version"), "metric_id":metric.get("id"),
                        "metric": metric.get("name") or metric.get("id"), "unit": metric.get("unit") or "",
                        "layer": metric["layer"], "status": status, "sql": sql, "agg": agg,
                        "agg_note": note, "source": f"{metric['table']}.{value_column}", "data": _host.q(sql, db=db)})
    except Exception:
        return jsonify({"error": "指标查询失败，请核对数据源和字段配置。", "code": "query_failed", "sql": sql}), 400
