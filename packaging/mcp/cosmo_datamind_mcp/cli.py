"""命令行入口。

仓库根目录的服务模块彼此用顶层名导入(如 ``from mcp_transport import serve``),
打包时原样复制进本包目录,运行前把本包目录放到 sys.path 最前面即可沿用。
"""
import importlib
import os
import sys


def _load(name):
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    return importlib.import_module(name)


def _run(name, label):
    mod = _load(name)
    mod._log(f"{label} MCP server 启动 · BASE=" + mod.BASE)
    mod.main()


def actions():
    _run("mcp_action_server", "datamind-actions")


def build():
    _run("mcp_build_server", "datamind-build")
