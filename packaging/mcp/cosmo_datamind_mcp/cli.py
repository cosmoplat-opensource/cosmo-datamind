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


def _utf8():
    """MCP 规定用 UTF-8 传输;Windows 的标准输入输出默认是本地编码,中文会读错或写不出来。"""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def _run(name, label, purpose, registration, note=""):
    _utf8()
    if sys.argv[1:] == ["--version"]:
        print(_load("mcp_transport").__version__)
        return
    if sys.argv[1:] == ["--help"]:
        print(f"{label} · {purpose}")
        print("不带参数时通过标准输入输出运行 MCP 服务。")
        print("--version  显示版本号。\n--help     显示帮助。")
        print("DATAMIND_URL 指定 DataMind 服务地址，默认为 http://localhost:8092。" + note)
        print(f"在 Claude Code 中注册服务，请运行以下命令。\n{registration}")
        return
    mod = _load(name)
    mod._log(f"{label} MCP server 启动 · BASE=" + mod.BASE)
    mod.main()


def actions():
    _run(
        "mcp_action_server", "datamind-actions", "查询业务概念和指标、检查 SQL 并提交动作。",
        "claude mcp add datamind -- uvx cosmo-datamind-mcp",
        "\n没有设置地址、本机也没有运行 DataMind 时，使用随包附带的示例数据回答，每次回答都会注明。",
    )


def build():
    _run(
        "mcp_build_server", "datamind-build", "启动本体构建并查看构建进度和质量。",
        "claude mcp add datamind-build -- uvx --from cosmo-datamind-mcp cosmo-datamind-build-mcp",
    )
