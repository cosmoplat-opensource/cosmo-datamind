#!/usr/bin/env python3
"""DR-212 安装后的 MCP 包与仓库源码一致:两个入口都能握手,工具列表与源码相同,initialize 带 instructions,
不设地址时能用附带的示例数据取数(DR-223)。

用法: python scripts/mcp_wheel_smoke.py <装好包的虚拟环境 bin 目录>
在仓库外的干净虚拟环境里运行入口,确认打包没有漏文件、入口能启动。本脚本只用标准库。
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import mcp_action_server  # noqa: E402
import mcp_build_server  # noqa: E402

REQUESTS = "\n".join(json.dumps(m) for m in (
    {"jsonrpc": "2.0", "id": 1, "method": "initialize",
     "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "ci", "version": "0"}}},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})) + "\n"


def check(command, expected):
    out = subprocess.run([command], input=REQUESTS, capture_output=True, text=True, encoding="utf-8", timeout=30,
                         cwd=tempfile.gettempdir(), env={**os.environ, "DATAMIND_URL": "http://127.0.0.1:9"}).stdout
    replies = {r["id"]: r["result"] for r in map(json.loads, out.splitlines())}
    names = [t["name"] for t in replies[2]["tools"]]
    problems = []
    if names != expected:
        problems.append(f"{command}: 工具 {names} 与源码 {expected} 不一致")
    if not replies[1].get("instructions"):
        problems.append(f"{command}: initialize 没有 instructions")
    return problems


def check_sample(command, metric="销售额", notice="示例数据", rejected="不通过", **extra):
    """DR-223 不设地址时用附带的示例服务回答:能就绪、能取到指标数据,每次都注明是示例数据。DR-226 英文模式用英文示例。"""
    calls = [("check_readiness", {}), ("query_metric", {"name": metric}), ("check_sql", {"sql": "SELECT * FROM no_such_table"})]
    lines = [json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": n, "arguments": a}})
             for i, (n, a) in enumerate(calls)]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DATAMIND_", "PYTHON"))} | extra
    before = set(Path(tempfile.gettempdir()).glob("datamind-sample-*"))
    done = subprocess.run([command], input="\n".join(lines) + "\n", capture_output=True, text=True, encoding="utf-8",
                          timeout=120, cwd=tempfile.gettempdir(), env=env)
    texts = {r["id"]: r["result"]["content"][0]["text"] for r in map(json.loads, done.stdout.splitlines())}
    expected = ("ready=true", f'"{metric}"', rejected)
    problems = [f"示例数据 {calls[i][0]}: {texts.get(i, '没有回答')[:400]}" for i, want in enumerate(expected)
                if notice not in texts.get(i, "") or want not in texts[i]]
    left = set(Path(tempfile.gettempdir()).glob("datamind-sample-*")) - before
    problems += [f"退出后仍留有临时目录 {p.name}: {[f.name for f in p.rglob('*')][:20]}" for p in left]
    return problems + ([done.stderr[-3000:]] if problems else [])


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")         # Windows 默认编码写不出中文
    bin_dir = Path(sys.argv[1])
    problems = check(str(bin_dir / "cosmo-datamind-mcp"), [t["name"] for t in mcp_action_server.TOOLS])
    problems += check(str(bin_dir / "cosmo-datamind-build-mcp"), [t["name"] for t in mcp_build_server.TOOLS])
    problems += check_sample(str(bin_dir / "cosmo-datamind-mcp"))
    problems += check_sample(str(bin_dir / "cosmo-datamind-mcp"), "Sales amount", "[Sample data]", "rejected", DATAMIND_MCP_LANG="en")
    for p in problems:
        print(p, file=sys.stderr)
    print("MCP 包冒烟检查:" + ("通过" if not problems else f"{len(problems)} 项不符"))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
