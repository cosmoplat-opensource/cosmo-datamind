"""服务、命令行和验收脚本共用的路径与地址。读取配置时不创建目录或打开数据库。"""

from __future__ import annotations

import ipaddress
import logging
import os
from pathlib import Path

_LOG = logging.getLogger("datamind")

ROOT = Path(__file__).resolve().parent
PATH_DEFAULTS = {
    "DATAMIND_DB": "examples/demo_metrics.db",
    "DATAMIND_WORKDIR": "workdir",
    "DATAMIND_ENGINE_DIR": "../ontology-engine",
    "DATAMIND_OUTPUTS_DIR": "../outputs",
}


def configured_path(key, env=None, root=ROOT):
    """相对路径以仓库根目录为准。保留显式文件名，不因路径不存在而切换到示例库。"""
    # 去掉首尾空白和成对引号:DATAMIND_DB=" /data/prod.db" 原样使用会变成仓库下的相对路径
    value = _unquoted((os.environ if env is None else env).get(key))
    if not value:
        value = PATH_DEFAULTS[key]
    return os.path.abspath(root / Path(value).expanduser())


def _unquoted(value):
    value = (value or "").strip()
    while len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1].strip()
    return value


def bracket_host(host):
    """拼 host:port 时 IPv6 地址要加方括号,否则 ::1:8092 无法解析。"""
    host = (host or "").strip()
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def is_loopback_host(host):
    """监听地址是否只对本机开放。主机名只认 localhost,其余一律按对外开放处理。"""
    host = (host or "").strip().strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def listen_port():
    try:
        port = int(os.environ.get("DATAMIND_PORT") or "8092")
    except ValueError:
        return 8092
    return port if 1 <= port <= 65535 else 8092


def int_env(name, default, minimum=1, maximum=None):
    """整数环境变量。未设置或空白用默认值且不告警;写错或越界时记警告并回退,不夹到边界上。"""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    text = raw.strip()
    try:
        value = int(text)
    except ValueError:
        _LOG.warning("环境变量 %s=%r 不是整数,改用默认值 %s", name, text, default)
        return default
    if value < minimum or (maximum is not None and value > maximum):
        _LOG.warning("环境变量 %s=%s 超出允许范围,改用默认值 %s", name, value, default)
        return default
    return value


def _default_base():
    host = os.environ.get("DATAMIND_HOST") or "localhost"
    if host in ("0.0.0.0", "::", "[::]"):
        host = "localhost"
    return f"http://{bracket_host(host)}:{listen_port()}"


def service_url():
    return (os.environ.get("DATAMIND_URL") or _default_base()).rstrip("/")
