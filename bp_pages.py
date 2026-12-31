#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""页面与静态文件(DR-259)。"""
import hashlib
import os
import re
from pathlib import Path

from flask import Blueprint, jsonify, send_file, send_from_directory

from srv_context import HERE
from srv_state import _stat_sig

bp_pages = Blueprint("pages", __name__)


# ══════════ 路由 ══════════
def _uncached_ui(response):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@bp_pages.get("/")
def index():
    response = send_from_directory(os.path.join(HERE, "ui"), "index.html")
    # 单页应用与后端必须作为同一版本加载。曾出现旧进程仍在、index.html 已更新，
    # 浏览器拿到新版 HTML 后却请求了旧进程尚未注册的模块路由，最终只剩一个不能
    # 正常新建问数的半渲染页面。入口和自研模块都禁止中间缓存，重启后立即收敛。
    return _uncached_ui(response)


@bp_pages.get("/simple")
def simple_index():
    """简易版页面(DR-249):只换界面,构建、指标和问数都调用与专业版相同的接口。"""
    return _uncached_ui(send_from_directory(os.path.join(HERE, "ui"), "simple.html"))


@bp_pages.get("/api/uiver")
def ui_version():
    """检测整个界面的变更，包括子目录中的模块、样式和被删除的文件。"""
    root = Path(HERE) / "ui"
    version = 0
    if (root / "index.html").is_file():
        paths = sorted(str(p) for p in root.rglob("*") if p.suffix in (".js", ".css", ".html"))
        # 保持正整数协议，限制在 JavaScript 的安全整数范围内。
        digest = hashlib.blake2b(repr(_stat_sig(*paths)).encode(), digest_size=6)
        version = int.from_bytes(digest.digest(), "big") or 1
    response = jsonify({"v": version})
    response.headers["Cache-Control"] = "no-store"
    return response


@bp_pages.get("/vendor/<path:f>")
def vendor(f):
    """本地静态库(echarts 等),不依赖外网 CDN"""
    # source map 一律不提供:压缩包里带着 //# sourceMappingURL 注释,浏览器会顺手来取。
    # 本仓不含 .map,但只要有人把构建产物整目录拷进来,前端库(乃至将来自研前端)的
    # 完整源码就会经这条路径泄露 —— 与其依赖"文件恰好不在",不如把这条路堵死。
    if f.lower().endswith(".map"): return "not found", 404
    base = os.path.join(HERE, "ui", "vendor")
    rp = os.path.realpath(os.path.join(base, f))
    if not rp.startswith(os.path.realpath(base) + os.sep) or not os.path.exists(rp): return "not found", 404
    return send_file(rp)


@bp_pages.get("/assets/<path:f>")
def ui_asset(f):
    """自研前端模块；仅开放 modules/*.js 与 styles/*.css，不暴露 ui 下其它文件。"""
    if ".." in f or not re.match(r"^(modules|styles)/[A-Za-z0-9_./-]+\.(js|css)$", f):
        return "not found", 404
    base = os.path.realpath(os.path.join(HERE, "ui"))
    path = os.path.realpath(os.path.join(base, f))
    if not path.startswith(base + os.sep) or not os.path.isfile(path):
        return "not found", 404
    response = send_file(path)
    return _uncached_ui(response)
