#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据与图谱总览接口(DR-259):总览、数据表、图谱清单和图谱内容。"""
import glob
import os
from types import SimpleNamespace
from typing import Any

from flask import Blueprint, jsonify
from flask import g as _request_g

import data_governance
import database_scope
import governance_model
import ir_shape
import metric_contract
import question_text
import srv_connections
from srv_context import DB, UPLOAD_DB, WORK, ro_connect
from srv_graph_edits import _edits_path, load_ir_edited
from graph_view import ir_to_graph
from srv_graph_store import IR_SOURCES, _bad_gkey, _forged_files, _pinned
from srv_state import _public_error, _quote_ident, _ReadProblem, _sqlite_table, _stat_sig

bp_catalog = Blueprint("catalog", __name__)
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_catalog


def configure_catalog(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


def _overview_charts(ir, db, limit=2, per_chart=3):
    """首页趋势图:本体登记的、带时间列的指标按月计算;来源表与单位相同的指标画在同一张图。
    列不存在或执行失败的指标不画;没有可画的指标时返回空列表,由页面改为展示表规模。"""
    groups: dict[tuple, list] = {}
    for _raw, c in metric_contract.registered(ir):
        if (not (c.get("time") or {}).get("col") or c["measure"]["agg"] == "period_end"
                or metric_contract.schema_missing(db, c)):
            continue
        key = (c["table"].lower(), c.get("unit") or "")
        if key not in groups and len(groups) >= limit * 3:
            continue
        groups.setdefault(key, []).append(c)
    charts = []
    for (_table, unit), contracts in groups.items():
        series: list = []
        rows: dict = {}
        for c in contracts:
            if len(series) >= per_chart or c["name"] in series:
                continue
            try:
                res = metric_contract.execute(db, metric_contract.compile_sql(c, grain="month"), limit=600)
            except ValueError:
                continue
            data = [r for r in res.get("rows") or [] if len(r) == 2 and r[0] is not None]
            if res.get("error") or not data:
                continue
            series.append(c["name"])
            for period, value in data:
                rows.setdefault(str(period), {"m": str(period)})[c["name"]] = (
                    round(value, 2) if isinstance(value, float) else value)
        if series:
            english = all(question_text.is_english(n) for n in series)          # 标题语言跟随登记的指标名
            title = question_text.joined(series, english)
            charts.append({"title": f"{title} by month" + (f" ({unit})" if unit else "") if english else
                           title + "月度趋势" + (f"（{unit}）" if unit else ""),
                           "unit": unit, "series": series, "rows": [rows[k] for k in sorted(rows)]})
        if len(charts) >= limit:
            break
    return charts


@bp_catalog.get("/api/overview")
def overview():
    ir = _host.active_ir()
    ml = ir.get("metric_layers") or {}
    try:
        tabs = _host.table_list()
    except Exception as e:
        # 优雅降级:库不可用时仍返回零值 KPI 让看板可渲染。用 warning 而非 error——
        # error 在全站约定中表示"请求失败",占用它会让前端守卫误判这次成功的降级响应。
        return jsonify({"warning": _public_error(e, "数据库不可用"), "kpi": {"tables": 0, "rows": 0, "metrics": 0, "objects": len(ir.get("objects", [])), "links": len(ir.get("links", []))}, "charts": []}), 200
    kpi = {"tables": len(tabs), "rows": sum(t["rows"] for t in tabs),
           "metrics": sum(len(v) for v in ml.values()),
           "objects": len(ir.get("objects", [])),
           "links": sum(1 for l in (ir.get("links") or ir.get("relations") or []) if l.get("status") != "rejected")}
    return jsonify({"kpi": kpi, "charts": _overview_charts(ir, _host.active_db()),
                    'table_distribution': sorted(tabs, key=lambda t: (-t['rows'], t['name']))[:12]})


@bp_catalog.get("/api/tables")
def tables(): return jsonify(_host.table_list())


@bp_catalog.get("/api/table/<name>")
def table_detail(name):
    con = ro_connect(_host.active_db())
    try:
        real = _sqlite_table(con, name)
        if not real:
            return _host.missing_table(name)
        name = real
        ir = _host.active_ir()
        cn_map = {}
        for o in ir.get("objects", []):
            if (o.get("table") or "").lower() == name.lower():
                cn_map = {a["col"]: a.get("cn", "") for a in o.get("attrs", [])}
        cols = [{"col": r[1], "type": r[2], "pk": bool(r[5]), "cn": cn_map.get(r[1], "")}
                for r in con.execute(f'PRAGMA table_xinfo({_quote_ident(name)})') if r[6] in (0, 2, 3)]
    finally:
        con.close()
    if not cols: return jsonify({"error": "表不存在"}), 404
    prev = _host.q(f'SELECT * FROM {_quote_ident(name)} LIMIT 20')
    return jsonify({"columns": cols, "preview": prev})


# /api/graphs 行级缓存:该端点被前端六处调用(首屏/图谱页/复核页/问数范围/编辑器),
# 每次都对全部图谱源做 解析→净化→编辑回放→转图→执行画像 的完整流水线,耗时随
# built_* 文件数线性增长。每行的输入完全由三样东西决定:IR 文件本身、该图的编辑栈、
# 两个库文件(决定可执行画像),全部以 mtime 指纹作失效键——不引入 TTL,不会读到旧值。
_GRAPH_ROW_CACHE: dict = {}


def _graph_row(k, cat, src_paths, inventory, inv_sig, name=None):
    base_sig = (_stat_sig(*src_paths), _stat_sig(_edits_path(k)), inv_sig, _stat_sig(srv_connections._BUILD_CONN_F))
    hit = None if _pinned(k) else _GRAPH_ROW_CACHE.get(k)
    if hit and hit[0][:4] == base_sig:
        path = hit[2] if len(hit) > 2 else None
        source_sig = _stat_sig(path, path + '-wal') if path else ()
        if hit[0][4:] == (source_sig,): return hit[1]
    ir = load_ir_edited(k)
    if not isinstance(ir, dict): return None
    source_path = _host.source_graph_path(ir) if _host.active_source() else _host.graph_source_db(ir)
    if source_path: inventory = _host.qa_table_inventory(source_path)
    source_sig = _stat_sig(source_path, source_path + '-wal') if source_path else ()
    sig = base_sig + (source_sig,)
    graph = ir_to_graph(k, ir)
    row = {'id': k, 'name': name or ir_shape.scenario(ir).get('name') or k,
           'nodes': len(graph['nodes']), 'edges': len(graph['edges']), 'cat': cat,
           **_host.qa_graph_summary(ir, inventory)}
    if not _pinned(k):
        _GRAPH_ROW_CACHE[k] = (sig, row, source_path)
    return row


@bp_catalog.get("/api/graphs")
def graphs():
    out = []
    inventory = _host.qa_table_inventory()
    inv_sig = _stat_sig(_host.active_db(), UPLOAD_DB)
    seen = set()
    def add(k, cat, paths, name=None):
        import asset_lifecycle
        if asset_lifecycle.deleted(_host.QA_HOST,k): return
        try:
            row = _graph_row(k, cat, paths, inventory, inv_sig, name=name)
            if row and _host.active_source() and not database_scope.same_path(
                _host.source_graph_path(load_ir_edited(k) or {}), _host.active_db()
            ):
                return
        except (_ReadProblem, asset_lifecycle.LifecycleError):
            # 全局目录仍需登记坏文件，供旧本体迁移与清理使用。无法确认来源时不进入分库列表。
            if cat == "built" and not _host.active_source():
                out.append({"id": k, "name": k, "cat": cat, "available": False, "error": "本体暂时无法读取，请检查文件结构、格式及访问权限。",
                            "nodes": None, "edges": None})
            return
        if row: seen.add(k); out.append(row)
    for k, v in IR_SOURCES.items():
        add(k, "curated", v.get("paths", []), name=v["name"])
    for fid, path in _forged_files().items():
        add("forged_" + fid, "scenario", [path])
    for p in sorted(glob.glob(os.path.join(WORK, "built_*.json")), key=os.path.getmtime, reverse=True):
        add(os.path.basename(p)[:-5], "built", [p])
    for stale in set(_GRAPH_ROW_CACHE) - seen:   # 文件删除后条目随之出清,缓存不无界增长
        _GRAPH_ROW_CACHE.pop(stale, None)
    return jsonify(out)


@bp_catalog.get("/api/graph/<key>")
def graph(key):
    # 使用本次请求已核对数据源的同一份快照，避免二次打开时读到另一版本。
    ir = getattr(_request_g, "checked_graph", None) or load_ir_edited(key)
    if ir is None and key.startswith("built_") and not _bad_gkey(key):
        return jsonify(error="图谱文件不存在"), 404
    data=ir_to_graph(key,ir)
    if ir and isinstance(data,dict):
        src=_host.source_graph_path(ir)
        items=_host.governance(src).items(True) if src else []
        # 未登记或仅有草稿时保留原图谱的响应结构。
        if not items:
            return jsonify(data)
        overlay=governance_model.layers(items,governance_model.bindings(ir))
        if not overlay["nodes"]:
            return jsonify(data)
        data["governance"]=overlay
        for card in overlay["nodes"]:
            if card.get("rule"):
                card["rule_label"]=data_governance.KINDS.get(card["rule"])
        for node in data.get("nodes",[]):
            tables={str(t).lower() for t in node.get("tables",[])}
            node.update(governance_model.node_quality(items,tables))
    return jsonify(data)


@bp_catalog.get("/api/table/<name>/info")
def table_info(name):
    """表基本信息:行/列 + 所属本体对象 + 支撑指标(字段组织参照平台的元数据详情页)"""
    con = ro_connect(_host.active_db())
    try:
        real = _sqlite_table(con, name)
        if not real:
            return _host.missing_table(name)
        name = real
        rows = con.execute(f'SELECT count(*) FROM {_quote_ident(name)}').fetchone()[0]
        ncols = sum(1 for r in con.execute(f'PRAGMA table_xinfo({_quote_ident(name)})') if r[6] in (0, 2, 3))
    except Exception:
        return jsonify({"error": "表不存在"}), 404
    finally:
        con.close()
    app_ir = (load_ir_edited("app") or {}) if database_scope.same_path(_host.active_db(), DB) else _host.active_ir()
    objs = [{"name": o["name"], "kind": o.get("kind")} for o in app_ir.get("objects", [])
            if name.lower() in [t.lower() for t in (o.get("tables") or [o.get("table")]) if t]]
    ir = _host.active_ir()
    mets = [{"name": m.get("name"), "layer": k} for k, arr in (ir.get("metric_layers") or {}).items()
            for m in arr if (m.get("table") or "").lower() == name.lower()]
    return jsonify({"table": name, "rows": rows, "cols": ncols, "objects": objs, "metrics": mets})
