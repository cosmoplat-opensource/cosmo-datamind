#!/usr/bin/env python3
"""DR-212 安装后的 MCP 包与仓库源码一致:两个入口都能握手,工具列表与源码相同,initialize 带 instructions。

用法: python scripts/mcp_wheel_smoke.py <装好包的虚拟环境 bin 目录>
在仓库外的干净虚拟环境里运行入口,确认打包没有漏文件、入口能启动。只用标准库。
"""
import json
import subprocess
import sys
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
    out = subprocess.run([command], input=REQUESTS, capture_output=True, text=True, timeout=30,
                         cwd="/", env={"DATAMIND_URL": "http://127.0.0.1:9"}).stdout
    replies = {r["id"]: r["result"] for r in map(json.loads, out.splitlines())}
    names = [t["name"] for t in replies[2]["tools"]]
    problems = []
    if names != expected:
        problems.append(f"{command}: 工具 {names} 与源码 {expected} 不一致")
    if not replies[1].get("instructions"):
        problems.append(f"{command}: initialize 没有 instructions")
    return problems


def main():
    bin_dir = Path(sys.argv[1])
    problems = check(str(bin_dir / "cosmo-datamind-mcp"), [t["name"] for t in mcp_action_server.TOOLS])
    problems += check(str(bin_dir / "cosmo-datamind-build-mcp"), [t["name"] for t in mcp_build_server.TOOLS])
    for p in problems:
        print(p, file=sys.stderr)
    print("MCP 包冒烟检查:" + ("通过" if not problems else f"{len(problems)} 项不符"))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
