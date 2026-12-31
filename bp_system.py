#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""术语、质量、路由清单和系统信息接口(DR-259)。"""
import math
import os
from types import SimpleNamespace
from typing import Any

from flask import Blueprint, current_app, jsonify

import data_governance
import governance_model
import metric_contract
import skill_registry
from srv_build_jobs import _BUILD_JOBS
from srv_context import ro_connect
from srv_state import _public_error

bp_system = Blueprint("system", __name__)
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_system


def configure_system(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


@bp_system.get("/api/glossary")
def glossary():
    published=governance_model.glossary(_host.governance().items(True))
    """术语管理:英文↔中文业务词典(来自 translate_cn 词表,对齐平台『术语管理』)"""
    try:
        import translate_cn as T
    except Exception as e:
        return jsonify({"terms": [], "count": 0, "error": _public_error(e, "术语词表不可用")})
    if _host.active_source():
        import data_catalog
        ir = _host.active_ir()
        con = ro_connect(_host.active_db())
        try:
            schema = data_catalog.schema(con)
            docs = data_catalog.doc_dictionary(con)
        finally: con.close()
        terms = list(published)
        objects = {str(o.get('table') or '').lower(): o for o in ir.get('objects', [])}
        for table, cols in schema.items():
            obj = objects.get(table.lower(), {})
            terms.append({'en': table, 'cn': obj.get('cn') or getattr(T, 'TABLE_PHRASE', {}).get(table.lower(), ''), 'type': '表名'})
            attrs = {str(a.get('col') or '').lower(): a.get('cn') or '' for a in obj.get('attrs', [])}
            terms += [{'en': table + '.' + col, 'cn': docs.get(table.lower(), {}).get(col.lower()) or attrs.get(col.lower()) or '', 'type': '列名'} for col, _ in cols]
        return jsonify({'terms': terms, 'count': len(terms)})
    terms = list(published)
    for src, typ in ((getattr(T, "TABLE_PHRASE", {}), "表名"), (getattr(T, "COL_PHRASE", {}), "列名"),
                     (getattr(T, "PHRASE", {}), "短语"), (getattr(T, "TOKEN", {}), "词元")):
        for en, cn in src.items(): terms.append({"en": en, "cn": cn, "type": typ})
    return jsonify({"terms": terms, "count": len(terms)})


@bp_system.get("/api/routes")
def api_routes():
    """API 服务目录(对齐平台『数据服务』):列出本系统全部 HTTP 接口"""
    routes = []
    for r in current_app.url_map.iter_rules():
        if r.endpoint == "static": continue
        methods = sorted(m for m in r.methods if m in ("GET", "POST", "PUT", "DELETE"))  # type: ignore[union-attr]
        grp = "页面/静态"
        if r.rule.startswith("/api/ont"): grp = "本体治理"
        elif r.rule.startswith("/api/chat") or r.rule.startswith("/api/metric"): grp = "智能问数/指标"
        elif r.rule.startswith("/api/graph") or r.rule.startswith("/api/build"): grp = "建模/图谱"
        elif r.rule.startswith("/api/table") or r.rule.startswith("/api/overview") or r.rule.startswith("/api/query"): grp = "数据资产"
        elif r.rule.startswith("/api/skill") or r.rule.startswith("/api/tool") or r.rule.startswith("/api/job") or r.rule.startswith("/api/agent"): grp = "技能/作业"
        elif r.rule.startswith("/api/"): grp = "系统/其它"
        routes.append({"path": r.rule, "methods": methods, "group": grp})
    routes.sort(key=lambda x: (x["group"], x["path"]))
    return jsonify({"routes": routes, "count": len(routes)})


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _contract_quality(ir, db):
    """按本体登记的指标契约做质量检查,不写死表或指标:
    - alert {"below": x} / {"above": x}:按月计算指标,越界的月份告警;
    - reconcile [{"sql", "table", "grain"?, "tol"?}]:与汇总层等参照对账,以契约口径为基准;
      参照带 grain 时按期间逐一比对,只比两边都有数据的期间。任一侧无数据不比较,零值参与对账。"""
    checks: list[dict] = []
    flagged: set[str] = set()
    for raw, c in metric_contract.registered(ir):
        # 先查列:SQLite 会把不存在的双引号列名当成字符串,照样「算」出结果
        if metric_contract.schema_missing(db, c):
            continue
        name, table, unit = c["name"], c["table"], c.get("unit") or ""
        alert = raw.get("alert") if isinstance(raw.get("alert"), dict) else {}
        bounds = [(k, alert[k]) for k in ("below", "above") if _number(alert.get(k)) is not None]
        if bounds and (c.get("time") or {}).get("col"):
            try:
                res = metric_contract.execute(db, metric_contract.compile_sql(c, grain="month"))
            except ValueError:
                res = {}
            for period, value in [r for r in res.get("rows") or [] if len(r) == 2]:
                for kind, limit in bounds:
                    if _number(value) is not None and (value < limit if kind == "below" else value > limit):
                        checks.append({"target": table, "rule": f"{name}预警({'<' if kind == 'below' else '>'}{limit}{unit})",
                                       "level": "warn", "detail": f"{period} {name} {round(value, 2)}{unit}",
                                       "code": "alert", "values": {"name": name, "sign": "<" if kind == "below" else ">", "limit": f"{limit}{unit}",
                                                                   "text": f"{period} {name} {round(value, 2)}{unit}"}})
                        flagged.add(table)
        for ref in (raw.get("reconcile") or [])[:5] if isinstance(raw.get("reconcile"), list) else []:
            if not isinstance(ref, dict) or not isinstance(ref.get("sql"), str):
                continue
            grain = ref.get("grain") if ref.get("grain") in metric_contract.GRAINS else None
            tol = _number(ref.get("tol"))
            tol = tol if tol is not None and 0 <= tol < 1 else 0.05
            target = str(ref.get("table") or table)[:120]
            try:
                mine = metric_contract.execute(db, metric_contract.compile_sql(c, grain=grain))
            except ValueError:
                continue
            theirs = metric_contract.execute(db, ref["sql"])
            if mine.get("error") or theirs.get("error"):
                continue
            ours = {(str(r[0]) if grain else ""): r[-1] for r in mine.get("rows") or [] if r}
            for row in theirs.get("rows") or []:
                if not row:
                    continue
                period = str(row[0]) if grain and len(row) > 1 else ""
                fv, av = _number(ours.get(period)), _number(row[-1])
                if fv is None or av is None:
                    continue
                difference = abs(fv - av)
                warn = difference > abs(fv) * tol
                if warn:
                    flagged.add(target)
                detail = f"{period + ' ' if period else ''}汇总层 {av:,}，明细口径 {fv:,}，"
                detail += (f"差异率 {difference / abs(fv):.2%}" if fv else f"绝对差额 {difference:,}")
                checks.append({"target": target, "rule": f"分层对账({name})", "level": "warn" if warn else "ok",
                               "detail": detail, "code": "reconcile" if fv else "reconcile_zero",
                               "values": {"name": name, "period": period, "summary": f"{av:,}", "base": f"{fv:,}",
                                          "gap": f"{difference / abs(fv):.2%}" if fv else f"{difference:,}"}})
    return checks, flagged


@bp_system.get("/api/quality")
def data_quality():
    """数据质量检查(对齐平台『数据治理/告警中心』):空表/行数/关键指标异常,基于真实数据"""
    checks = []; scanned = 0; flagged = set()
    try:
        tl = _host.table_list(); scanned = len(tl)
        for t in tl:
            if t["rows"] == 0:
                checks.append({"target": t["name"], "rule": "空表检测", "level": "warn", "detail": f'{t["name"]}: 0 行(源头无数据)', "code": "empty", "values": {"name": t["name"]}}); flagged.add(t["name"])
            elif t["cols"] == 0:
                checks.append({"target": t["name"], "rule": "无列检测", "level": "error", "detail": f'{t["name"]}: 无字段', "code": "no_columns", "values": {"name": t["name"]}}); flagged.add(t["name"])
    except Exception as e:
        checks.append({"target": "table_list", "rule": "库连通", "level": "error", "detail": _public_error(e, "数据库不可用")})
    contract_checks, contract_flags = _contract_quality(_host.active_ir(), _host.active_db())
    checks.extend(contract_checks); flagged |= contract_flags
    published=[]
    for item,result in _host.governance().refresh():
        if item["kind"]=="reference" and result["state"]!="error": continue
        published.append(result)
        state=result["state"]
        level={"unchecked":"warn","passed":"ok","failed":"error","error":"error"}[state]
        if level!="ok": flagged.add(item["table"])
        checks.append({"target":result["field"],"rule":item["name"],"level":level,
                       "detail":data_governance.KINDS[item["kind"]]+" · "+
                          {"unchecked":"未检查，范围内无数据","passed":"通过","failed":f"异常 {result.get('invalid')} 行",
                           "error":"执行失败，检查源表与字段"}[state],
                       "code":"field_"+state,"values":{"name":item["name"],"kind":item["kind"],"n":result.get("invalid")}})
    lv = {"error": 0, "warn": 0, "ok": 0}
    for c in checks: lv[c["level"]] = lv.get(c["level"], 0) + 1
    # 旧 passed 字段仅代表未被基础检查标记的表，字段规则覆盖单列统计。
    return jsonify({"checks": checks, "count": len(checks), "levels": lv,
                    "published":published,
                    "field_status":next((state for state in ("error","failed","unchecked","passed")
                                         if any(x["state"]==state for x in published)),"unchecked"),
                    "checked_fields":len({x["field"] for x in published if x["state"] in ("passed","failed")}),
                    "failed_fields":len({x["field"] for x in published if x["state"]=="failed"}),
                    "scanned": scanned, "passed": max(0, scanned - len(flagged))})


@bp_system.get("/api/sysinfo")
def sysinfo():
    """系统管理(对齐平台『系统管理』):健康/引擎/库/作业概况"""
    import platform as _pf
    # 端口取真实监听值(此前写死 8092,改了 DATAMIND_PORT 后这里会报出错误的端口)。
    # 不回 platform() 全串:操作系统版本/内核版本属于对攻击者有用、对使用者无用的系统信息。
    info = {"health": "ok", "port": _host.LISTEN_PORT, "python": _pf.python_version(),
            "platform": _pf.system()}
    try: info["db_ok"] = os.path.exists(_host.active_db())
    except Exception: info["db_ok"] = False
    try:
        from agent_runtime import available
        info["runtimes"] = available()
        info["current_driver"] = os.environ.get("CLAW_DRIVER") or "hermes"
    except Exception: info["runtimes"] = []
    info["jobs"] = sum(1 for j in _BUILD_JOBS.values() if j["state"] == "running")   # 正在执行的构建作业
    info["qa_cache"] = len(_host.QA_CACHE)
    try: info["tables"] = len(_host.table_list())
    except Exception: info["tables"] = 0
    return jsonify(info)


@bp_system.get("/api/agents")
def agents():
    """智能体列表:深度问数内置体 + 已保存技能 + skills_seed(对齐平台『智能体列表』)"""
    out = [{"name": "demo-deep-qa", "desc": "基于示例本体图谱的深度问数编排智能体", "type": "内置", "author": "系统", "ts": ""}]
    try:
        qs = _host.saved_queries()
        for s in qs:
            out.append({"name": (s.get("question") or s.get("id"))[:40], "desc": f'保存的问数 · {len(s.get("analyses",[]))} 条 SQL',
                        "type": "保存", "author": "用户", "ts": s.get("ts", "")})
    except Exception: pass
    try:
        # 与构建页共用注册表，确保本仓技能和可选上游技能的合并、去重与优先级一致。
        for item in skill_registry.discover(_host.BUILTIN_SKILL_ROOTS):
            out.append({"name": item["name"], "desc": "本体构建技能包", "type": "技能包",
                        "author": "本仓" if item["directory"].startswith(_host.LOCAL_SKILL_ROOT) else "上游",
                        "ts": ""})
    except Exception: pass
    return jsonify({"agents": out, "count": len(out)})
