#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SPARQL 查询(DR-259):在有时限的子进程里对导出的图谱执行只读查询。"""
import json
import re
import subprocess
import sys
import threading
from types import SimpleNamespace
from typing import Any

from flask import Blueprint, jsonify, request

from ontology_turtle import _ir_to_turtle
from runtime_settings import int_env
from srv_graph_edits import load_ir_edited
from srv_state import _public_error, _strip_paths

bp_sparql = Blueprint("sparql", __name__)
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_sparql


def configure_sparql(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


SPARQL_ROW_LIMIT = 500
SPARQL_SECONDS = 8                # 单条 SPARQL 的总时限(含子进程启动和图谱解析)


# 在子进程里解析图谱并执行查询。rdflib 的查询求值是纯 Python 循环,线程无法从外部中止:
# 原先放在守护线程里「限时」,超时后线程照旧跑下去并一直占着 RDF 锁和 CPU(实测八分钟以上),
# 之后所有 SPARQL 和 SHACL 校验全部排队。子进程超时可以直接杀掉,锁和 CPU 都立即回收;
# 子进程有自己的解析器状态,也就不必再占用进程内的 RDF 锁。
_SPARQL_CHILD = r"""
import json, sys
payload = json.load(sys.stdin)
limit = payload["limit"]
try:
    import rdflib
    g = rdflib.Graph()
    g.parse(data=payload["turtle"], format="turtle")
except Exception as exc:
    json.dump({"fatal": str(exc)[:200]}, sys.stdout)
    sys.exit(0)
# 查询只在已载入的图上求值:主进程按文本拦 SERVICE/FROM 可被 \u 转义等写法绕过,
# 这里在求值层面再关一道——不加载 FROM 指向的图、不执行联邦查询、进程内不允许建立任何网络连接。
import socket
import rdflib.plugins.sparql as _sparql
import rdflib.plugins.sparql.evaluate as _evaluate
from rdflib.plugins.sparql.sparql import QueryContext
def _refuse(*args, **kwargs):
    raise PermissionError("查询不允许访问外部数据")
_sparql.SPARQL_LOAD_GRAPHS = False
_evaluate.evalServiceQuery = _refuse
QueryContext.load = _refuse
socket.socket.connect = _refuse
socket.socket.connect_ex = _refuse
socket.create_connection = _refuse
socket.getaddrinfo = _refuse
try:
    res = g.query(payload["query"])
    if res.type == "ASK":
        out = ["ASK", [], [], bool(res.askAnswer), 1]
    elif res.type in ("CONSTRUCT", "DESCRIBE"):
        rows, n = [], 0
        for s, p, o in res:
            n += 1
            if n <= limit:
                rows.append({"s": str(s), "p": str(p), "o": str(o)})
        out = [res.type, ["s", "p", "o"], rows, None, n]
    else:
        names = [str(v) for v in (res.vars or [])]
        rows, n = [], 0
        for r in res:
            n += 1
            if n <= limit:
                rows.append({v: (str(r[i]) if r[i] is not None else "") for i, v in enumerate(names)})
        out = ["SELECT", names, rows, None, n]
    json.dump({"ok": out}, sys.stdout)
except Exception as exc:
    json.dump({"error": str(exc)[:200]}, sys.stdout)
"""
# 每条 SPARQL 都起一个子进程(可被杀死)。并发子进程数要有上限:否则并发请求可同时拉起任意多个
# 解析整张图的 Python 进程,把主机内存和 CPU 吃满。
_SPARQL_SLOTS = threading.BoundedSemaphore(int_env("DATAMIND_SPARQL_CONCURRENCY", 3))


class _SparqlBusy(RuntimeError):
    pass


def _run_sparql(turtle, query, secs=None):
    """→ (结果, 错误说明, 是否超时)。结果为 [类型, 变量名, 行, ASK 答案, 总行数];超时即终止子进程。
    同时运行的查询已达上限且 5 秒内没有空位时抛 _SparqlBusy。"""
    if not _SPARQL_SLOTS.acquire(timeout=5):
        raise _SparqlBusy()
    try:
        return _run_sparql_child(turtle, query, secs)
    finally:
        _SPARQL_SLOTS.release()


def _run_sparql_child(turtle, query, secs):
    proc = subprocess.Popen([sys.executable, "-c", _SPARQL_CHILD], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    payload = json.dumps({"turtle": turtle, "query": query, "limit": SPARQL_ROW_LIMIT}).encode("utf-8")
    try:
        raw, _ = proc.communicate(payload, timeout=SPARQL_SECONDS if secs is None else secs)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return None, None, True
    try:
        reply = json.loads(raw.decode("utf-8"))
    except ValueError:
        return None, "查询进程异常退出", False
    if "fatal" in reply:
        raise ValueError(reply["fatal"])
    return reply.get("ok"), reply.get("error"), False


@bp_sparql.post("/api/sparql")
def sparql():
    """原生 SPARQL:优先代理经典引擎(rdflib);未就绪时对当前 IR 做轻量三元组匹配(降级)"""
    body = request.json or {}
    query = body.get("query", ""); key = body.get("graph") or _host.active_graph_key()
    if not isinstance(query, str):
        return jsonify({"error": "query 应为文本"}), 400
    # 按解析器的口径先展开 \uXXXX / \UXXXXXXXX 转义再检查,否则转义写法可绕过下面的文本检查
    screened = re.sub(r"\\u([0-9A-Fa-f]{4})|\\U([0-9A-Fa-f]{8})",
                      lambda m: chr(int(m.group(1) or m.group(2), 16)) if int(m.group(1) or m.group(2), 16) <= 0x10FFFF else "", query)
    # 拒绝 SERVICE 联邦子句:rdflib 会向任意 URL 发外连,构成 SSRF
    if re.search(r"\bSERVICE\b", screened, re.I):
        return jsonify({"error": "出于安全,SPARQL SERVICE 联邦查询已禁用"}), 400
    # 拒绝 FROM/FROM NAMED 引外部 IRI(file:///、http(s)://…):防经数据集子句读本地文件或外连(SSRF/LFI)
    if re.search(r"\bFROM\b[\s\w]*<\s*(?:file|https?|ftp)\s*:", screened, re.I):
        return jsonify({"error": "出于安全,SPARQL FROM 外部数据集(file/http)已禁用"}), 400
    try:
        ir = load_ir_edited(key)
        if not ir: return jsonify({"error": f"图谱不存在: {key}"}), 404
        # 用本系统的 IOF 注释化 Turtle 作 substrate:让 iof-av 定义/反例/BFO 归类/关系接地都可被 SPARQL 查询
        # 最多返回 SPARQL_ROW_LIMIT 行,total 始终是完整结果数,超出时标记 truncated
        try:
            out, err, timed_out = _run_sparql(_ir_to_turtle(key, ir), query)
        except _SparqlBusy:
            return jsonify({"error": "同时进行的 SPARQL 查询过多，请稍后重试", "code": "sparql_busy"}), 503
        if timed_out:
            return jsonify({"error": f"SPARQL 执行超时(>{SPARQL_SECONDS}s):查询过重或图谱过大,请增加过滤或 LIMIT"}), 400
        if err is not None:   # 语法/语义错误——如实回报,不再伪装成超时(SPARQL 报错只含查询文本里的内容)
            return jsonify({"error": f"SPARQL 查询错误: {_strip_paths(err)[:200]}"}), 400
        kind, vars_, rows, answer, total = out
        if kind == "ASK":
            return jsonify({"type": "ASK", "boolean": answer, "vars": ["结果"],
                            "rows": [{"结果": "是" if answer else "否"}], "total": 1, "graph": key})
        return jsonify({"type": kind, "vars": vars_, "rows": rows, "total": total,
                        "truncated": total > len(rows), "graph": key})
    except Exception as e:
        return jsonify({"error": _public_error(e, "SPARQL 执行失败，请检查图谱结构")}), 400
