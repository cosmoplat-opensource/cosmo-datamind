#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据源连接 blueprint(DR-259)。

路由(8):GET /api/build/sources 数据源清单,POST /api/build/connect 登记、connect/sample 只读抽样、
connect/full_table 全表查询开关、connect/delete 移除,POST /api/conn/api_fetch 读取 API 数据,
GET /api/conn/tables 表清单、GET /api/conn/preview 预览。底层函数在 srv_connections。"""
import collections
import glob
import hashlib
import json
import logging
import os
import queue
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing

from flask import Blueprint, Response, jsonify, request, stream_with_context

import database_scope
import ext_sample
import observability
import sql_stats
import srv_connections
from srv_connections import (MAX_CONNS, _api_bound_tables, _conn_sqlite_path, _conns_for_write, _ext_connect, _ext_kind,
                             _ext_query, _ext_tables, _find_conn, _load_conns, _mask_conn, _parse_dsn, _resolve_src,
                             _save_conn_secret, _single_postgres, _split_dsn_creds, _sqlite_path_allowed, _sqlite_tables)
from srv_context import DB, UPLOAD_DB, WORK, _WRITE_LOCK, _atomic_json, confine, ro_connect
from srv_fetch import _check_fetch_url, _open_api_url
from srv_state import _own_error_text, _public_error, _quote_ident, _safe_argv, _sql_error_text, _sqlite_table

_LOG = logging.getLogger("datamind")
bp_connections = Blueprint("connections", __name__)
_deps: dict = {}


def configure_connections(**deps):
    """由主应用注入:上传文件与表的对应、当前数据源、查询函数和回答缓存的清除。"""
    _deps.update(deps)


_MOD_MAP = {"csv": "表格", "tsv": "表格", "xlsx": "表格", "xls": "表格", "json": "结构", "xml": "结构",
            "pdf": "文档", "docx": "文档", "doc": "文档", "txt": "文本", "md": "文本",
            "png": "图像", "jpg": "图像", "jpeg": "图像", "gif": "图像", "svg": "图像",
            "sql": "代码", "py": "代码", "ddl": "代码", "wav": "音频", "mp3": "音频",
            "zip": "代码包", "java": "代码", "js": "代码", "ts": "代码", "vue": "代码"}


@bp_connections.get("/api/build/sources")
def build_sources():
    """构建数据源清单:内置库 + 已连接库 + 已上传多源资产"""
    srcs = [{"id": "demo", **database_scope.main_source(DB), "kind": "sqlite", "builtin": True,
             "tables": len(_sqlite_tables(DB)), "desc": "配置的只读 SQLite 数据源", "ready": os.path.exists(DB)}]
    utabs = _sqlite_tables(UPLOAD_DB) if os.path.exists(UPLOAD_DB) else []
    srcs.append({"id": "uploads", "name": "上传数据库", "kind": "sqlite", "builtin": True,
                 "tables": len(utabs), "desc": "CSV、TSV 和 Excel 上传自动建表", "ready": bool(utabs), "table_names": utabs[:50]})
    all_conns = _load_conns()
    upload_files = sorted(glob.glob(os.path.join(WORK, "uploads_*")))
    file_tables = _deps["uploaded_tables"](upload_files)
    bindings = collections.Counter(c["table"].casefold() for c in all_conns if c.get("kind") == "api" and c.get("table"))
    for c in all_conns:
        ready, tabs = False, 0
        if c.get("kind") == "sqlite" and (path := _conn_sqlite_path(c)):
            t = _sqlite_tables(path); ready, tabs = bool(t), len(t)
        elif c.get("kind") == "api":             # API 源:已物化(up.api_*)即就绪
            table = c.get("table")
            ready = bool(table and table in utabs and table.casefold() not in file_tables
                         and bindings[table.casefold()] == 1)
            tabs = int(ready)
        srcs.append({**_mask_conn(c), "tables": tabs, "ready": ready, "can_full_table": bool(_single_postgres(c))})   # DSN 里的残留凭据不回显
    assets = []
    for p in upload_files:
        fn = os.path.basename(p)[8:]
        ext = fn.rsplit(".", 1)[-1].lower() if "." in fn else ""
        # usable 与 _gather_evidence 的读取范围保持同一判据：
        # 可文本化(_TEXT_EXT)与 Excel 会作为证据文本注入构建，其余仅登记来源
        assets.append({"name": fn, "modality": _MOD_MAP.get(ext, "其它"),
                       "kb": round(os.path.getsize(p) / 1024, 1),
                       "usable": ext in _deps["text_types"] or ext in ("xlsx", "xls")})
    return jsonify({"sources": srcs, "assets": assets})


@bp_connections.post("/api/build/connect")
def build_connect():
    """登记数据源连接:sqlite(校验文件可读)或外部库(mysql/doris/hive,登记连接串)"""
    body = request.json or {}
    kind = body.get("kind", "sqlite"); name = (body.get("name") or "").strip()
    if not name: return jsonify({"error": "需要连接名"}), 400
    user = password = ""
    conn = {"id": "conn_" + uuid.uuid4().hex[:16], "name": name, "kind": kind, "builtin": False}
    if kind == "sqlite":
        path = (body.get("path") or "").strip()
        # 「不存在」和「不在允许目录内」给同一句话:否则可以借报错的差别探测服务器上有哪些文件
        if not path or not _sqlite_path_allowed(path) or not os.path.exists(path):
            return jsonify({"error": "SQLite 文件不存在，或不在允许登记的目录内"}), 400
        # 存解析后的真实路径:之后读取时据此发现被换成链接或换到别处的文件
        path = os.path.realpath(path)
        if not _sqlite_tables(path): return jsonify({"error": "该文件无可读表(非 SQLite?)"}), 400
        conn["path"], conn["resolved"] = path, True
        dialect = str(body.get("dialect") or "").strip().lower()      # 文件从别的数据库导出时写明来源,同名函数按它的口径计算
        if dialect and dialect not in sql_stats.DIALECTS:
            return jsonify({"error": "不认识的来源数据库，可选 " + "、".join(sorted(sql_stats.DIALECTS))}), 400
        if dialect: conn["dialect"] = dialect
    elif kind == "api":                          # C8 API 型数据源:REST 端点 → 取数物化进上传库(up.api_*)
        url = (body.get("url") or "").strip()
        if not re.match(r"^https?://", url): return jsonify({"error": "API 地址须以 http(s):// 开头"}), 400
        bad = _check_fetch_url(url)                   # SSRF:登记时就挡,别等取数才发现
        if bad: return jsonify({"error": bad}), 400
        conn["url"] = url[:500]
        conn["json_path"] = (body.get("json_path") or "").strip()[:120]
        conn["note"] = "API 源已登记;「取数」将结果物化为 up.api_* 表,问数/SQL 即可用"
    else:
        # DSN 里内嵌的 user:pass 一并摘出:连接清单会把 dsn 回给前端,凭据留在里面
        # 就等于回显了密码(与"只写不回显"自相矛盾)。显式传入的 user/password 优先。
        clean_dsn, dsn_user, dsn_pwd = _split_dsn_creds(body.get("dsn"))
        conn["dsn"] = clean_dsn
        conn["note"] = "外部库已登记(取数需网络连通与驱动;凭据只写不回显)"
        if not conn["dsn"]: return jsonify({"error": "需要连接串 DSN"}), 400
        user = body.get("user") or dsn_user
        password = body.get("password") or dsn_pwd
    # 幂等:同一物理源(sqlite 按 path、api 按 url、外部库按 dsn)已登记则复用,避免重复连接堆叠成脏列表
    def _same_source(c):
        if c.get("kind") != kind: return False
        if kind == "sqlite": return c.get("path") == conn.get("path")
        if kind == "api": return c.get("url") == conn.get("url")
        return c.get("dsn") == conn.get("dsn")
    with _WRITE_LOCK:
        conns = _conns_for_write()
        dup = next((c for c in conns if _same_source(c)), None)
        if dup:
            if conn.get("dialect") and conn["dialect"] != dup.get("dialect"):
                dup["dialect"] = conn["dialect"]
                _atomic_json(srv_connections._BUILD_CONN_F, conns)
            return jsonify({"ok": True, "conn": _mask_conn(dup), "deduped": True})
        # 已满时拒绝新登记,不悄悄挤掉最早的连接:已登记成功的数据源不能在下一次登记后消失
        if len(conns) >= MAX_CONNS:
            return jsonify({"error": f"已登记 {MAX_CONNS} 个数据源(上限),请先移除不再使用的连接"}), 409
        saved_secret = False
        try:
            if user or password:
                _save_conn_secret(conn["id"], user, password)
                saved_secret = True
            conns.insert(0, conn)
            _atomic_json(srv_connections._BUILD_CONN_F, conns)
        except (OSError, ValueError):
            if saved_secret:
                _save_conn_secret(conn["id"], "", "")
            return jsonify({"error": "无法保存数据源，请检查凭据密钥和存储目录。"}), 503
    return jsonify({"ok": True, "conn": _mask_conn(conn)})


# ── 构建前预处理(DR-060):外部库只读抽样 + 构建前检查 / 分轮计划 ──
_SAMPLE_BUSY = set()
_SAMPLE_LOCK = threading.Lock()


@bp_connections.post("/api/build/connect/sample")
def build_connect_sample():
    """外部 MySQL/Doris/PostgreSQL 只读抽样到本地 SQLite,登记为可构建的数据源。SSE 流式报告进度。

    多个外部库可合并进同一个抽样库(表名加「库名__」前缀),跨库关系因此也能被数据验证。
    只读由 ext_sample 三层保证;凭据取自加密的连接凭据存储,不回显、不落进抽样库。"""
    body = request.json or {}
    ids = body.get("ids") or ([body["id"]] if body.get("id") else [])
    if not isinstance(ids, list) or not 1 <= len(ids) <= 10 or not all(isinstance(x, str) for x in ids):
        return jsonify({"error": "ids 须为 1~10 个外部连接 id"}), 400
    conns = []
    for cid in ids:
        c = _find_conn(cid)
        if not c or c.get("kind") in ("sqlite", "api"):
            return jsonify({"error": f"「{cid}」不是外部库连接"}), 400
        if _ext_kind(c) not in ("mysql", "doris", "postgres"):
            return jsonify({"error": f"「{c.get('name')}」类型为 {_ext_kind(c)},只读抽样目前支持 MySQL/Doris/PostgreSQL"}), 400
        conns.append(c)
    name = _safe_argv(body.get("name") or (conns[0]["name"] + (" 等" if len(conns) > 1 else "")) + " · 只读抽样",
                      cap=60, default="只读抽样")
    key = "smp_" + hashlib.md5("|".join(sorted(ids)).encode()).hexdigest()[:10]
    sdir = os.path.join(WORK, "samples"); os.makedirs(sdir, exist_ok=True)
    out = confine(sdir, key + ".db")
    with _SAMPLE_LOCK:
        if key in _SAMPLE_BUSY:
            return jsonify({"error": "这组外部库正在抽样中,请稍候"}), 409
        _SAMPLE_BUSY.add(key)

    def register(total):
        """抽样库登记为可构建的数据源(同一路径复用原登记)。"""
        with _WRITE_LOCK:
            cl = _conns_for_write()
            cur = next((c for c in cl if c.get("kind") == "sqlite" and c.get("path") == out), None)
            if not cur:
                if len(cl) >= MAX_CONNS:            # 已满:不挤掉已登记的连接,抽样库照常生成,只是不登记
                    return None
                cur = {"id": "conn_" + uuid.uuid4().hex[:6], "kind": "sqlite", "builtin": False, "path": out}
                cl.insert(0, cur)
            cur.update(name=name, sampled_from=ids, sampled_at=time.strftime("%Y-%m-%d %H:%M"),
                       sample_stats={k: total[k] for k in ("tables", "rows", "incomplete")})
            kinds = {_ext_kind(c) for c in conns}
            cur.update(dialect=kinds.pop() if len(kinds) == 1 else "")      # 来自几种数据库时口径不一,不指定
            _atomic_json(srv_connections._BUILD_CONN_F, cl)
        return cur

    def work(qq):
        # 抽样与登记都在工作线程里完成:客户端中途断开不影响结果;任何出口都释放占用标记并向队列报告
        dst = None
        try:
            total: dict = {"tables": 0, "rows": 0, "failed": [], "sampled": [], "truncated": [], "foreign_keys_unread": []}
            dst = ext_sample.open_target(out)
            for c in conns:
                db_name = _parse_dsn(c.get("dsn"))["db"]
                prefix = (re.sub(r"[^A-Za-z0-9_]", "_", db_name or c["name"]) + "__") if len(conns) > 1 else ""
                qq.put(("status", f"连接「{c['name']}」(只读会话)…"))
                con = _ext_connect(c, connect_timeout=8, read_timeout=120)
                try:
                    ro = ext_sample.open_readonly(con, kind=_ext_kind(c))
                    st = ext_sample.sample_into(ro, dst, prefix=prefix,
                                                progress=lambda i, n, t, nm=c["name"]: qq.put(("progress", nm, i, n, t)))
                finally:
                    con.close()
                for k in ("tables", "rows"): total[k] += st[k]
                total["failed"] += st["failed"]; total["sampled"] += st["sampled"]
                total["truncated"] += st.get("truncated", [])
                if st["foreign_keys_error"]:
                    total["foreign_keys_unread"].append(c["name"])
                    observability.count("ext_sample.foreign_keys_unread", error=st["foreign_keys_error"])
            if not total["tables"] and not total["failed"]:
                raise RuntimeError("没有可读取的表,请检查连接的库名,以及账号是否有查询权限")
            total["incomplete"] = len(ext_sample.incomplete_tables(dst))
            ext_sample.finish_target(dst, out)
            dst = None
            qq.put(("done", total, register(total)))
        except Exception as exc:
            if dst is not None:
                try: dst.close()
                except Exception: pass
            # 驱动的报错可能带主机地址,回显前去掉
            qq.put(("error", _own_error_text(exc, "只读抽样失败，请检查连接、账号权限和网络")))
        finally:
            with _SAMPLE_LOCK:
                _SAMPLE_BUSY.discard(key)

    qq: queue.Queue = queue.Queue()
    try:
        threading.Thread(target=work, args=(qq,), daemon=True).start()
    except Exception:
        with _SAMPLE_LOCK:
            _SAMPLE_BUSY.discard(key)
        raise

    def gen():
        while True:
            try:
                item = qq.get(timeout=15)
            except queue.Empty:
                yield ": keep-alive\n\n"; continue
            kind = item[0]
            if kind == "status":
                yield _deps["sse_event"]({"type": "status", "text": item[1]})
            elif kind == "progress":
                _, nm, i, n, t = item
                if i == n or i % 10 == 0 or i == 1:
                    yield _deps["sse_event"]({"type": "progress", "source": nm, "done": i, "total": n, "table": t})
            elif kind == "error":
                yield _deps["sse_event"]({"type": "error", "error": item[1]}); return
            elif kind == "done":
                _, total, cur = item
                if cur is None:
                    yield _deps["sse_event"]({"type": "error", "error": f"抽样库已生成,但已登记 {MAX_CONNS} 个数据源(上限),"
                                                         "未登记为新数据源;请先移除不再使用的连接后重试"}); return
                yield _deps["sse_event"]({"type": "done", "conn": _mask_conn(cur), "tables": total["tables"], "rows": total["rows"],
                           "sampled_tables": len(total["sampled"]), "truncated": total["truncated"][:20],
                           "failed": total["failed"][:20], "incomplete_tables": total["incomplete"],
                           "foreign_keys_unread": total["foreign_keys_unread"]})
                return
    return Response(stream_with_context(gen()), mimetype="text/event-stream")


@bp_connections.post("/api/build/connect/full_table")
def build_connect_full_table():
    """开启或关闭「在源库全表上核对和查询」(DR-244)。默认关闭:开启后会给源库增加只读查询。"""
    body = request.json or {}
    if not isinstance(body.get("enabled"), bool):
        return jsonify({"error": "enabled 须为 true 或 false"}), 400
    with _WRITE_LOCK:
        conns = _conns_for_write()
        cur = next((c for c in conns if c.get("id") == body.get("id")), None)
        if not cur or not _single_postgres(cur):
            return jsonify({"error": "只有从单个 PostgreSQL 连接抽样得到的数据源可以开启"}), 400
        cur["full_table"] = body["enabled"]
        _atomic_json(srv_connections._BUILD_CONN_F, conns)
    _deps["clear_answers"]()
    return jsonify({"ok": True, "enabled": body["enabled"]})


@bp_connections.post("/api/build/connect/delete")
def build_connect_del():
    cid = (request.json or {}).get("id")
    with _WRITE_LOCK:
        conns = _conns_for_write()
        # 先清凭据再改清单:任一文件读不出都在动手前中止,不会出现清单已删、凭据文件被覆盖的半截状态
        _save_conn_secret(cid, "", "")
        _atomic_json(srv_connections._BUILD_CONN_F, [c for c in conns if c.get("id") != cid])
    return jsonify({"ok": True})


def _api_slug_table(conn):
    slug = re.sub(r"[^a-z0-9_]+", "_", (conn.get("name") or "").lower()).strip("_")[:24]
    return "api_" + slug if slug else ""


def _api_conn_table(conn, conns, occupied, file_tables):
    """API 源物化目标表名,每个连接独占一张表。
    已登记的独占表可以刷新。首次取数避开已有的物理表、文件和其他连接，
    有重名或空 slug 时用连接编号的摘要生成新表名。"""
    others = [c for c in conns if c.get("kind") == "api" and c.get("id") != conn.get("id")]
    recorded = conn.get("table")
    claimed = _api_bound_tables(others) | file_tables
    if recorded and recorded.casefold() not in claimed:
        return recorded
    base = _api_slug_table(conn)
    claimed.update(occupied)
    claimed.update(_api_slug_table(c) for c in others)
    if base and base not in claimed:
        return base
    tag = hashlib.sha1(str(conn.get("id") or "").encode()).hexdigest()[:8]
    stem = f"{base or 'api_src'}_{tag}"
    table, suffix = stem, 2
    while table in claimed:
        table = f"{stem}_{suffix}"
        suffix += 1
    return table


@bp_connections.post("/api/conn/api_fetch")
def conn_api_fetch():
    """C8 API 源取数:拉取 JSON → json_path 下钻 → 对象数组物化为 uploads.db 表(up.api_*)。
    上限 2MB / 5000 行;仅 http(s);物化后 深度问数/SQL 工作台/可视化 直接可用。"""
    cid = (request.json or {}).get("id")
    conn = _find_conn(cid)
    if not conn or conn.get("kind") != "api": return jsonify({"error": "API 连接不存在"}), 404
    url = conn.get("url") or ""
    if not re.match(r"^https?://", url): return jsonify({"error": "非法 API 地址"}), 400
    # 取数时重判一次:登记后 DNS 可能改指内网(DNS rebinding),旧记录也可能是加固前存下的
    bad = _check_fetch_url(url)
    if bad: return jsonify({"error": bad}), 400
    try:
        with _open_api_url(url, timeout=12) as r:
            raw = r.read(2_000_001)
        if len(raw) > 2_000_000:
            return jsonify({"error": "API 返回内容超过 2 MB 上限"}), 502
        data = json.loads(raw)
    except Exception as e:
        return jsonify({"error": _public_error(e, "API 拉取失败，请检查地址、返回格式和网络")}), 502
    try:
        for part in (conn.get("json_path") or "").split("."):
            if not part: continue
            data = data[int(part)] if re.match(r"^\d+$", part) and isinstance(data, list) else data[part]
    except Exception:
        return jsonify({"error": f"json_path「{conn.get('json_path')}」在返回结构中不存在"}), 400
    if isinstance(data, dict):                   # 单对象 → 单行
        data = [data]
    if not (isinstance(data, list) and data and all(isinstance(x, dict) for x in data)):
        return jsonify({"error": "json_path 需指向对象数组(list of objects)"}), 400
    total_rows = len(data)
    all_keys = {key for row in data for key in row}
    data = data[:5000]
    cols: list[str] = []
    source_cols: list[str] = []
    seen, used_names = set(), set()
    for row in data:
        for k in row.keys():
            if k not in seen and len(cols) < 40:
                # 列名消毒后才可进 DDL:去除引号等可越出标识符边界的字符(与 CSV 上传同规则)
                safe = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff]", "_", str(k))[:64] or f"c{len(cols)}"
                if safe[0].isdigit():
                    safe = "c_" + safe[:62]
                base, suffix = safe, 2
                while safe.casefold() in used_names:
                    tail = f"_{suffix}"
                    safe = base[:64 - len(tail)] + tail
                    suffix += 1
                seen.add(k); used_names.add(safe.casefold())
                source_cols.append(k); cols.append(safe)
    if not cols:
        return jsonify({"error": "API 对象至少需要一个可用字段"}), 400
    # Read values using original JSON keys, never their normalized SQL names.
    rows = [tuple("" if row.get(k) is None else str(row[k]) for k in source_cols) for row in data]
    with _WRITE_LOCK:
        conns = _conns_for_write()
        current = next((c for c in conns if c.get("id") == cid), None)
        if current is None:
            return jsonify({"error": "API 连接已移除"}), 404
        con = sqlite3.connect(UPLOAD_DB)
        try:
            # sqlite3 does not implicitly BEGIN for DDL: without this explicit
            # transaction a later CREATE/INSERT failure permanently loses the old table.
            con.execute("BEGIN IMMEDIATE")
            occupied = {row[0].casefold() for row in con.execute("SELECT name FROM sqlite_master")}
            file_tables = _deps["uploaded_tables"](glob.glob(os.path.join(WORK, "uploads_*")))
            table = _api_conn_table(current, conns, occupied, file_tables)
            con.execute(f'DROP TABLE IF EXISTS "{table}"')
            con.execute(f'CREATE TABLE "{table}" ({", ".join(chr(34)+c+chr(34)+" TEXT" for c in cols)})')
            con.executemany(f'INSERT INTO "{table}" VALUES ({", ".join("?" for _ in cols)})',
                            rows)
            binding = dict(current, last_fetch=time.strftime("%Y-%m-%d %H:%M:%S"), last_rows=len(data),
                           table=table, last_total_rows=total_rows, last_total_columns=len(all_keys))
            _atomic_json(srv_connections._BUILD_CONN_F, [binding if c is current else c for c in conns])
            try:
                con.commit()
            except sqlite3.Error:
                _atomic_json(srv_connections._BUILD_CONN_F, conns)
                raise
        except (OSError, sqlite3.Error) as exc:
            con.rollback()
            _LOG.warning("API 数据物化失败:%s", type(exc).__name__)
            return jsonify({"error": "API 数据写入失败，原数据已保留"}), 502
        finally:
            con.close()
    # 超出 5000 行 / 40 列上限时如实报告:实际导入的范围与原始总数,不静默截断
    truncated = total_rows > len(data) or len(all_keys) > len(cols)
    return jsonify({"ok": True, "table": "up." + table, "rows": len(data), "columns": cols,
                    "total_rows": total_rows, "total_columns": len(all_keys), "truncated": truncated})


@bp_connections.get("/api/conn/tables")
def conn_tables():
    """浏览某数据源的表清单(表名/行数/列数)"""
    src = request.args.get("src") or (_deps["active_source"]() or {}).get("id") or "demo"
    db, nm = _resolve_src(src)
    if not db:
        conn = _find_conn(src)
        if conn and conn.get("kind") not in ("sqlite", "api"):    # C7 外部库:真连取表清单
            try:
                return jsonify({"source": nm, "live": True, "tables": _ext_tables(conn)})
            except Exception as e:
                return jsonify({"source": nm, "error": _own_error_text(e, "外部库连接失败，请检查地址、账号和网络"), "tables": []})
        return jsonify({"source": nm, "error": f"「{nm}」不可浏览(外部库离线,需内网与驱动)", "tables": []})
    out = []
    try:
        with closing(ro_connect(db)) as c:
            for (t,) in c.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name"
            ):
                try: n = c.execute(f'SELECT COUNT(*) FROM {_quote_ident(t)}').fetchone()[0]
                except Exception: n = 0
                try: cols = sum(1 for r in c.execute(f'PRAGMA table_xinfo({_quote_ident(t)})') if r[6] in (0, 2, 3))
                except Exception: cols = 0
                out.append({"name": t, "rows": n, "cols": cols})
    except Exception as e:
        return jsonify({"source": nm, "error": _sql_error_text(e, 120), "tables": []})
    return jsonify({"source": nm, "tables": out})


@bp_connections.get("/api/conn/preview")
def conn_preview():
    """预览某数据源某表前 100 行"""
    src = request.args.get("src") or (_deps["active_source"]() or {}).get("id") or "demo"; table = request.args.get("table", "")
    db, nm = _resolve_src(src)
    if not db:
        conn = _find_conn(src)
        if conn and conn.get("kind") not in ("sqlite", "api"):    # C7 外部库:真连预览
            # 外部库的表名进标识符位,只能白名单;长度也限住,避免超长串灌进外部库
            # PostgreSQL 不在当前 schema 的表,清单里写作「schema.表名」
            scoped = r"(?:[A-Za-z0-9_]{1,64}\.)?" if _ext_kind(conn) == "postgres" else ""
            if not re.match(rf"^{scoped}[A-Za-z0-9_]{{1,64}}$", table): return jsonify({"error": "非法表名"}), 400
            try:
                # 按方言加标识符引号(MySQL/Doris 用反引号——默认配置下双引号是字符串字面量,
                # 一律用 " 会让预览直接语法错)。表名已过 ^[A-Za-z0-9_]{1,64}$,引号内不可能出现
                # 引号字符,故这里是纯粹的边界加固,不引入新的转义问题。
                qt = "`" if _ext_kind(conn) in ("mysql", "doris", "hive") else '"'
                return jsonify({"live": True, **_ext_query(conn, f"SELECT * FROM {qt}{table.replace('.', qt + '.' + qt)}{qt} LIMIT 100", limit=100)})
            except Exception as e:
                return jsonify({"error": _own_error_text(e, "外部库预览失败，请检查连接和表名")})
        return jsonify({"error": f"「{nm}」不可预览(外部库离线)"})
    # SQLite:表名可以是中文、带空格或引号,只要库里确有此表即可,SQL 中按规范加引号
    try:
        con = ro_connect(db)
        try: real = _sqlite_table(con, table)
        finally: con.close()
        if not real: return _deps["missing_table"](table)
        return jsonify(_deps["run_sql"](f'SELECT * FROM {_quote_ident(real)} LIMIT 100', db=db))
    except Exception as e:
        return jsonify({"error": _sql_error_text(e, 120)})
