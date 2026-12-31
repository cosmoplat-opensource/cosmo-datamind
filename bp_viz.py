#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图表与看板接口(DR-259)。"""
import os
import time
import uuid
from types import SimpleNamespace
from typing import Any

from flask import Blueprint, jsonify, request

from srv_connections import _ext_query, _find_conn, _resolve_src, _single_statement
from srv_context import _WRITE_LOCK, WORK, sql_is_readonly
from srv_state import _for_write, _load_json, _own_error_text, _sql_error_text

bp_viz = Blueprint("viz", __name__)
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_viz


def configure_viz(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


@bp_viz.post("/api/viz/run")
def viz_run():
    """可视化取数:在指定数据源上执行只读 SELECT/WITH,返回列与行(供前端 ECharts 出图)"""
    body = request.json or {}
    src = body.get("src") or (_host.active_source() or {}).get('id') or 'demo'; sql = (body.get("sql") or "").strip()
    if not sql: return jsonify({"error": "请输入查询 SQL"}), 400
    if not sql_is_readonly(sql): return jsonify({"error": "仅允许只读 SELECT/WITH 查询"}), 400
    # 本端点的 SQL 由使用者直接给出(SQL 工作台/看板取数是产品能力,不是注入),
    # 因此防线不在"过滤参数"而在"限制能力":只读 + 单语句 + 只读连接三重约束。
    if not _single_statement(sql): return jsonify({"error": "仅允许单条查询语句"}), 400
    db, nm = _resolve_src(src)
    if not db:
        conn = _find_conn(src)
        if conn and conn.get("kind") not in ("sqlite", "api"):    # C7 外部库:真连取数
            try:
                return jsonify({"source": nm, "live": True, **_ext_query(conn, sql)})
            except Exception as e:
                return jsonify({"error": _own_error_text(e, "外部库取数失败，请检查连接和查询语句")})
        return jsonify({"error": f"「{nm}」不可取数(外部库离线,需内网与驱动)"})
    try:
        data = _host.q(sql, db=db)
        return jsonify({"source": nm, **data})
    except Exception as e:
        return jsonify({"error": _sql_error_text(e)})


_VIZ_BOARDS_F = os.path.join(WORK, "viz_boards.json")


def _load_boards():
    v = _load_json(_VIZ_BOARDS_F)
    return v if isinstance(v, list) else []


def _boards_for_write():
    return _for_write(_VIZ_BOARDS_F, "看板记录", list, _load_boards)


@bp_viz.get("/api/viz/boards")
def viz_boards():
    return jsonify(_load_boards())


@bp_viz.post("/api/viz/delete")
def viz_delete():
    bid = (request.json or {}).get("id")
    with _WRITE_LOCK:
        _host.atomic_json(_VIZ_BOARDS_F, [b for b in _boards_for_write() if b.get("id") != bid])
    return jsonify({"ok": True})


MAX_BOARDS = 50


@bp_viz.post("/api/viz/save")
def viz_save():
    """保存/更新数据看板(一组图表卡片规格)"""
    body = request.json or {}
    name = (body.get("name") or "").strip()
    charts = body.get("charts") or []
    if not name: return jsonify({"error": "需要看板名称"}), 400
    if not isinstance(charts, list) or not charts: return jsonify({"error": "看板至少含一张图表"}), 400
    if len(charts) > 24: return jsonify({"error": "每个看板最多可保存 24 张图表"}), 400
    bid = body.get("id") or ("board_" + uuid.uuid4().hex[:6])
    board = {"id": bid, "name": name, "charts": charts, "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    with _WRITE_LOCK:
        existing = _boards_for_write()
        boards = [b for b in existing if b.get("id") != bid]
        # 新看板在已满时拒绝,不悄悄删掉最早的看板;更新已有看板不受上限影响
        if len(boards) == len(existing) and len(existing) >= MAX_BOARDS:
            return jsonify({"error": f"已保存 {MAX_BOARDS} 个看板(上限),请先删除不再使用的看板"}), 409
        boards.insert(0, board); _host.atomic_json(_VIZ_BOARDS_F, boards)
    return jsonify({"ok": True, "id": bid})
