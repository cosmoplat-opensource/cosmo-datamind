"""安装包冒烟脚本:用替身进程核对它能发现工具列表、说明和示例数据的问题。"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import mcp_wheel_smoke as smoke


@pytest.fixture
def package(tmp_path, monkeypatch):
    """替身安装包:good=False 时工具少一个、没有说明、示例数据没有加载,退出后还留下临时目录。"""
    monkeypatch.setattr(smoke.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["smoke", "/venv/bin"])
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, "reconfigure", lambda **kw: None, raising=False)

    def install(good):
        def run(command, input, **kw):
            assert "encoding" in kw and kw["cwd"] == str(tmp_path)
            tools = smoke.mcp_build_server.TOOLS if "build" in command[0] else smoke.mcp_action_server.TOOLS
            replies = []
            for request in map(json.loads, input.splitlines()):
                if request["method"] == "initialize":
                    result = {"instructions": "先检查" if good else ""}
                elif request["method"] == "tools/list":
                    result = {"tools": tools if good else tools[1:]}
                else:
                    chosen = {k: v for k, v in kw["env"].items() if k.startswith("DATAMIND_")}
                    assert chosen in ({}, {"DATAMIND_MCP_LANG": "en"})            # DR-226 中英文各验证一次
                    text = '[Sample data] ready=true "Sales amount" Failed' if chosen else '示例数据 ready=true "销售额" 不通过'
                    result = {"content": [{"text": text if good else "服务不可达"}]}
                    if not good:
                        (tmp_path / "datamind-sample-left").mkdir(exist_ok=True)
                replies.append(json.dumps({"id": request["id"], "result": result}))
            return SimpleNamespace(stdout="\n".join(replies), stderr="示例数据加载失败")
        monkeypatch.setattr(smoke.subprocess, "run", run)
    return install


def test_a_complete_package_passes(package, capsys):
    package(True)
    assert smoke.main() == 0
    assert "通过" in capsys.readouterr().out


def test_every_kind_of_problem_is_reported(package, capsys):
    package(False)
    assert smoke.main() == 1
    err = capsys.readouterr().err
    assert err.count("与源码") == 2 and err.count("没有 instructions") == 2
    assert err.count("服务不可达") == 6 and "datamind-sample-left" in err and "示例数据加载失败" in err


def test_the_repository_root_is_importable():
    assert str(Path(smoke.__file__).resolve().parents[1]) in sys.path
