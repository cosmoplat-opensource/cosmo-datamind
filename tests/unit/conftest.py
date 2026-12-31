"""Isolated adapters shared by application tests."""

from collections import deque
import json
import sys
from types import SimpleNamespace

import pytest
from tests.patching import patch_everywhere


@pytest.fixture
def runtime_queue(monkeypatch):
    """Control only the engine boundary. Planning, parsing and persistence run normally."""
    import server

    def configure(*replies, driver="openai"):
        queue = deque(replies)
        calls = []

        def turn(sid, prompt, **kwargs):
            calls.append((prompt, kwargs))
            reply = queue.popleft()
            if isinstance(reply, BaseException):
                raise reply
            if isinstance(reply, tuple):
                return reply
            return True, reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)

        rt = SimpleNamespace(name=driver, run_turn=turn)
        runtime = SimpleNamespace(available=lambda: [driver], get_runtime=lambda name: rt)
        monkeypatch.setitem(sys.modules, "agent_runtime", runtime)
        monkeypatch.setattr(server, "_drv_order", lambda: ["unavailable", driver])
        return rt, calls

    return configure


@pytest.fixture
def connection_workspace(tmp_path, monkeypatch):
    """Keep source definitions and uploaded files in the same test directory."""

    work = tmp_path / "work"
    work.mkdir()
    patch_everywhere(monkeypatch, "WORK", str(work))
    patch_everywhere(monkeypatch, "_BUILD_CONN_F", str(work / "build_connections.json"))
    return work


@pytest.fixture
def isolated_model_caches(monkeypatch):
    """按用例隔离本体适用性缓存。临时模型可能沿用示例库路径和文件指纹。"""
    import server

    for attr in ("_DEMO_FITS", "_SOURCE_KEYS_CACHE"):
        monkeypatch.setattr(server, attr, {})
