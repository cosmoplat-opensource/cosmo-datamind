#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本体构建接口(DR-101、DR-259):已建图谱、范围预览、发起构建、作业查询与取消、验收检查。"""
import glob
import os
import re
import time
from types import SimpleNamespace
from typing import Any

from flask import Blueprint, jsonify, request

import build_inputs
import build_quality
import build_references
import database_scope
import ir_shape
import srv_build
import workload_concepts
from build_assembly import _normalize_build_cqs
from qa_application import QAContractError, qa_record_delete
from srv_build_jobs import _build_job_follow, _build_job_lookup, _build_job_start, _build_job_view
from srv_connections import _load_conns, _resolve_src, _sqlite_tables
from srv_context import _WRITE_LOCK, WORK, confine
from srv_graph_edits import load_ir_edited
from graph_view import ir_to_graph
from srv_graph_store import _bad_gkey
from srv_state import _ReadProblem

bp_build = Blueprint("build", __name__)
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_build


def configure_build(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


@bp_build.get("/api/build/built")
def build_built():
    """已构建本体清单(built_*.json),供本体构建页展示历史产物"""
    out = []
    for p in sorted(glob.glob(os.path.join(WORK, "built_*.json")), key=os.path.getmtime, reverse=True):
        import asset_lifecycle
        if asset_lifecycle.deleted(_host.QA_HOST,os.path.basename(p)[:-5]):continue
        k = os.path.basename(p)[:-5]
        try:
            ir = load_ir_edited(k)
        except (_ReadProblem, asset_lifecycle.LifecycleError):
            continue
        if not isinstance(ir, dict) or not ir.get("objects"): continue
        if _host.active_source() and not database_scope.same_path(_host.source_graph_path(ir), _host.active_db()): continue
        g = ir_to_graph(k, ir)
        objs = ir.get("objects", []); rels = ir.get("relations", []) or ir.get("links", [])
        ev = sum(1 for o in objs if o.get("kind") == "event")
        ver = sum(1 for r in rels if r.get("status") == "verified")
        sc = ir_shape.scenario(ir)
        result = ((ir.get("build_quality") or {}).get("result") or
                  (ir.get("build_quality") or {}).get("gate") or "legacy")
        hist: list = ir.get("build_history") if isinstance(ir.get("build_history"), list) else []  # type: ignore[assignment]
        out.append({"key": k, "name": sc.get("name") or k, "style": sc.get("style", ""),
                    "objects": len(g["nodes"]), "events": ev, "links": len(g["edges"]), "verified": ver,
                    "quality_result": result, "quality_gate": result,
                    "rounds": len(hist),          # 构建轮次:让「继续构建」前就看得出这张图迭代过几轮
                    "release": _host.release_state(k, ir),   # DR-115 发布状态:已发布 / 草案 / 不可用于正式问数
                    "ts": time.strftime("%m-%d %H:%M", time.localtime(os.path.getmtime(p)))})
    return jsonify(out)


@bp_build.post("/api/build/delete")
def build_delete():
    """删除一个已构建本体产物"""
    k = str((request.json or {}).get("key") or "")
    if not re.match(r"^built_[\w]+$", k): return jsonify({"error": "非法 key"}), 400
    import asset_lifecycle
    with _WRITE_LOCK:
        logical=asset_lifecycle.legacy_delete(_host.QA_HOST,k,request.json or {})
        if logical is not None:
            return jsonify(logical)
    p = confine(WORK, k + ".json")
    try:
        with _WRITE_LOCK:
            qa_record_delete(_host.QA_HOST, k)
            if os.path.exists(p): os.remove(p)
    except (QAContractError, OSError): return jsonify({"error": "删除记录保存失败，请稍后重试"}), 503
    return jsonify({"ok": True})


@bp_build.post("/api/build/scope")
def build_scope_preview():
    """显示实际表名，构建时根据当时的数据源重新校验。"""
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict) or not isinstance(body.get("q"), str) or not isinstance(body.get("source", ""), str):
        return jsonify(error="请填写建模诉求，数据源应为文本"), 400
    db, _ = _resolve_src(body.get("source") or (_host.active_source() or {}).get("id") or "uploads")
    tables = _sqlite_tables(db) if db else []
    if not tables:
        return jsonify(error="当前数据源没有可用的表"), 400
    try:
        scope = build_inputs.resolve(body["q"], tables, body.get("tables", []))
    except build_inputs.ScopeError as exc:
        return jsonify(error=exc.public_message, field="tables"), 400
    return jsonify(tables=scope, available=len(tables))


def _build_request(body):
    """校验构建请求,返回 BuildRequest;不合格时抛 _BadBuildRequest(返回给调用方的内容)。"""
    if not isinstance(body, dict) or not all(isinstance(body.get(k, ""), str) for k in ("q", "source", "name")):
        raise _BadBuildRequest(error="请填写建模诉求，数据源和名称应为文本")
    cqs = _normalize_build_cqs(body.get("cqs"))
    raw_workload = body.get('workload', [])
    if not isinstance(raw_workload, list) or len(raw_workload) > 10000:
        raise _BadBuildRequest(error='workload 须为业务问题字符串列表，最多 10000 项；本轮最多处理 1000 项', field='workload')
    questions, meta = workload_concepts.normalize_questions(raw_workload)
    cq_texts = {str((c.get('q') or c.get('question') or '') if isinstance(c, dict) else c).strip().casefold()
                for c in cqs}
    workload = [q for q in questions if q.casefold() not in cq_texts]
    meta.update(cq_excluded=len(questions) - len(workload), questions_used=len(workload))
    include_actions = body.get("include_actions", False)
    if not isinstance(include_actions, bool):
        raise _BadBuildRequest(error="是否加入注册动作须为布尔值", field="include_actions")
    tables = body.get("tables", [])
    try:
        build_inputs.validate_tables(tables)
    except build_inputs.ScopeError as exc:
        raise _BadBuildRequest(error=exc.public_message, field="tables") from exc
    explicit = "references" in body
    try:
        references = build_references.normalize(body.get("references"), legacy_default=not explicit)
    except ValueError as exc:
        raise _BadBuildRequest(error=str(exc), field="references") from exc
    # 只接受本仓构建产物 built_*,示例图与应用本体不允许被对话直接改写。
    base_graph = re.sub(r"[^A-Za-z0-9_]", "", str(body.get("base_graph") or ""))[:40]
    if base_graph and not base_graph.startswith("built_"):
        raise _BadBuildRequest(error="只能在自建本体(built_*)上迭代")
    return srv_build.BuildRequest(
        q=(body.get("q") or "").strip(), source=body.get("source") or (_host.active_source() or {}).get('id') or "uploads",
        name=(body.get("name") or "").strip(), skills=body.get("skills") or [], cqs=cqs, workload=workload,
        workload_meta=meta, stability=bool(body.get("stability")), include_actions=include_actions, tables=tables,
        references=references, references_explicit=explicit, base_graph=base_graph)


class _BadBuildRequest(ValueError):
    def __init__(self, **payload):
        super().__init__(payload["error"])
        self.payload = payload


@bp_build.post("/api/build/inquire")
def build_inquire():
    """对话式本体构建:校验请求后交给 srv_build 逐步执行,以 SSE 返回各步骤的进度。"""
    body = request.get_json(silent=True)
    try:
        req = _build_request(body)
    except _BadBuildRequest as exc:
        return jsonify(exc.payload), 400

    # DR-103 发起方留痕:经 ATH 适配层等上游进来的请求带调用方与请求号,记入作业与图谱的构建记录。
    # DataMind 自身不做认证,这两个值是调用方声明的,用来与上游的审计日志对账。
    def printable(name, limit):
        return "".join(ch for ch in str(request.headers.get(name) or "") if ch.isprintable())[:limit]
    req.actor, req.request_id = printable("X-DataMind-Actor", 120), printable("X-Request-Id", 80)
    run = srv_build.BuildRun(req)
    # DR-101 构建由服务端作业持有:本响应只是订阅者。连接断开(浏览器关闭、MCP 进程退出、代理超时)
    # 不再中断构建;作业号写在响应头里,之后可用 /api/build/jobs/<id> 查询或续看。
    from flask import Response
    run.job = job = _build_job_start(run.events, meta={
        "q": req.q[:200], "source": req.source, "base_graph": req.base_graph, "actor": req.actor,
        "request_id": req.request_id, "body": body})     # 原请求留在作业记录里:中断或取消后可据此重新发起
    return Response(_build_job_follow(job), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Build-Job": job["id"]})


@bp_build.post("/api/build/jobs")
def build_job_submit():
    """提交一次构建并立即返回作业号(202)。请求体与 /api/build/inquire 相同;进度用 GET /api/build/jobs/<id> 查。"""
    body = request.json or {}
    if not isinstance(body.get("q"), str) or not body["q"].strip():
        return jsonify({"error": "请输入构建诉求", "field": "q"}), 400
    source = body.get("source") or (_host.active_source() or {}).get("id") or "uploads"
    if source not in ("demo", "uploads") and not any(c.get("id") == source for c in _load_conns()):
        return jsonify({"error": "数据源不存在,请先上传数据或连接库", "field": "source"}), 400
    resp = build_inquire()
    job_id = resp.headers.get("X-Build-Job") if hasattr(resp, "headers") else None
    if not job_id:
        return resp                                              # 参数校验未过:原样返回错误
    return jsonify({"job_id": job_id, "state": "running"}), 202


@bp_build.get("/api/build/jobs/<job_id>")
def build_job_get(job_id):
    """查询构建作业:状态、第 after 条之后的事件、结束时的 done 事件。wait=秒数 时最多等这么久,
    有新事件或作业结束即返回(上限 25 秒)。"""
    job = _build_job_lookup(job_id)
    if job is None:
        return jsonify({"error": "构建作业不存在"}), 404
    try:
        after = max(0, int(request.args.get("after") or 0))
        wait = max(0.0, min(25.0, float(request.args.get("wait") or 0)))
    except ValueError:
        return jsonify({"error": "after 须为非负整数,wait 须为秒数"}), 400
    if wait:
        with job["cond"]:
            if after >= len(job["events"]) and job["state"] == "running":
                job["cond"].wait(wait)
    return jsonify(_build_job_view(job, after))


@bp_build.post("/api/build/jobs/<job_id>/cancel")
def build_job_cancel(job_id):
    """请求取消构建。取消在两个步骤之间生效:正在执行的一步(模型抽取、语义复核可达数分钟)跑完后才停。
    已写入的图谱文件不回滚;继续构建在写入前被取消时,原图谱保持不变。"""
    job = _build_job_lookup(job_id)
    if job is None:
        return jsonify({"error": "构建作业不存在"}), 404
    with job["cond"]:
        if job["state"] != "running":
            return jsonify({"error": "作业已结束,不能取消", "state": job["state"]}), 409
        job["cancel"] = True
    return jsonify({"job_id": job_id, "state": "running", "cancel_requested": True}), 202


@bp_build.post("/api/build/quality")
def build_quality_check():
    """对已有图谱重新执行验收检查；只报告问题，不自动修改图谱。"""
    body = request.json or {}
    key = str(body.get("graph") or "").strip()
    if _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    return jsonify({"graph": key, **build_quality.evaluate(ir, _normalize_build_cqs(body.get("cqs")))})
