#!/usr/bin/env python3
"""Gunicorn defaults for COSMO DataMind.

One worker is deliberate: runtime sessions, job state and locks are currently process-local.
Concurrency is provided by gthread until those states are externalized.
"""
import os

from runtime_settings import bracket_host, is_loopback_host, listen_port


def _bounded_env(name, default, low, high):
    try:
        value = int((os.environ.get(name) or str(default)).strip())
    except (TypeError, ValueError):
        value = default
    return value if low <= value <= high else default


_host = (os.environ.get("DATAMIND_HOST") or "").strip() or "127.0.0.1"
_port = listen_port()

bind = f"{bracket_host(_host)}:{_port}"
workers = 1
worker_class = "gthread"
threads = _bounded_env("DATAMIND_GUNICORN_THREADS", 8, 2, 64)

# 构建/技能对比可持续数分钟；该超时仍是有限上限，可由运维按模型时延收紧。
timeout = _bounded_env("DATAMIND_GUNICORN_TIMEOUT", 1800, 60, 3600)
graceful_timeout = _bounded_env("DATAMIND_GUNICORN_GRACEFUL_TIMEOUT", 30, 10, 300)
keepalive = 5

# 默认不按请求数回收 worker(0=关闭)：构建、评测等后台任务跑在 worker 进程内的线程里，
# worker 一被回收，正在跑的任务就立刻中断且没有任何提示。确认没有长任务在跑的部署
# 才把它设成正数，用来控制第三方解析库的内存积累。
max_requests = _bounded_env("DATAMIND_GUNICORN_MAX_REQUESTS", 0, 0, 100000)
if 0 < max_requests < 100:
    # 误填过小的值会让 worker 频繁回收、反复打断后台任务:按关闭处理
    max_requests = 0
max_requests_jitter = _bounded_env("DATAMIND_GUNICORN_MAX_REQUESTS_JITTER", 500, 0, 10000)

accesslog = os.environ.get("DATAMIND_GUNICORN_ACCESS_LOG") or "-"
errorlog = os.environ.get("DATAMIND_GUNICORN_ERROR_LOG") or "-"
_loglevel = (os.environ.get("DATAMIND_LOG_LEVEL") or "info").lower()
loglevel = _loglevel if _loglevel in {"debug", "info", "warning", "error", "critical"} else "info"
capture_output = True
preload_app = False


def on_starting(server):
    """本服务自身没有登录和权限控制。监听地址不是本机时，在启动日志里明确提醒。"""
    if not is_loopback_host(_host):
        server.log.warning(
            "DATAMIND_HOST=%s 不是本机地址：本服务的接口没有身份认证，任何能连到 %s 的人都可以读写数据。"
            "请只在带身份认证的反向代理之后使用，或把 DATAMIND_HOST 改回 127.0.0.1。", _host, bind)
