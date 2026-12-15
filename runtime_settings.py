"""服务、命令行和验收脚本共用的路径与地址。读取配置时不创建目录或打开数据库。"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PATH_DEFAULTS = {
    "DATAMIND_DB": "examples/demo_metrics.db",
    "DATAMIND_WORKDIR": "workdir",
    "DATAMIND_ENGINE_DIR": "../ontology-engine",
    "DATAMIND_OUTPUTS_DIR": "../outputs",
}


def configured_path(key, env=None, root=ROOT):
    """相对路径以仓库根目录为准。保留显式文件名，不因路径不存在而切换到示例库。"""
    value = (os.environ if env is None else env).get(key)
    if not value or not value.strip():
        value = PATH_DEFAULTS[key]
    return os.path.abspath(root / Path(value).expanduser())


def listen_port():
    try:
        port = int(os.environ.get("DATAMIND_PORT") or "8092")
    except ValueError:
        return 8092
    return port if 1 <= port <= 65535 else 8092


def _default_base():
    host = os.environ.get("DATAMIND_HOST") or "localhost"
    if host in ("0.0.0.0", "::", "[::]"):
        host = "localhost"
    elif ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{listen_port()}"


def service_url():
    return (os.environ.get("DATAMIND_URL") or _default_base()).rstrip("/")
