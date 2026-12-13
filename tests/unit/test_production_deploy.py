# -*- coding: utf-8 -*-
"""Production WSGI/reverse-proxy configuration regression tests."""
import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _config():
    return runpy.run_path(str(ROOT / "gunicorn.conf.py"))


def test_gunicorn_defaults_are_bounded_and_threaded(monkeypatch):
    for name in (
        "DATAMIND_HOST", "DATAMIND_PORT", "DATAMIND_GUNICORN_THREADS",
        "DATAMIND_GUNICORN_TIMEOUT", "DATAMIND_GUNICORN_GRACEFUL_TIMEOUT",
        "DATAMIND_GUNICORN_MAX_REQUESTS", "DATAMIND_GUNICORN_MAX_REQUESTS_JITTER",
    ):
        monkeypatch.delenv(name, raising=False)
    cfg = _config()
    assert cfg["bind"] == "127.0.0.1:8092"
    assert cfg["workers"] == 1
    assert cfg["worker_class"] == "gthread"
    assert 2 <= cfg["threads"] <= 64
    assert 60 <= cfg["timeout"] <= 3600


def test_gunicorn_env_overrides_and_invalid_fallback(monkeypatch):
    monkeypatch.setenv("DATAMIND_HOST", "127.0.0.2")
    monkeypatch.setenv("DATAMIND_PORT", "18092")
    monkeypatch.setenv("DATAMIND_GUNICORN_THREADS", "12")
    monkeypatch.setenv("DATAMIND_GUNICORN_TIMEOUT", "900")
    cfg = _config()
    assert cfg["bind"] == "127.0.0.2:18092"
    assert cfg["threads"] == 12
    assert cfg["timeout"] == 900
    monkeypatch.setenv("DATAMIND_PORT", "invalid")
    monkeypatch.setenv("DATAMIND_GUNICORN_THREADS", "999")
    cfg = _config()
    assert cfg["bind"].endswith(":8092")
    assert cfg["threads"] == 8


def test_nginx_template_preserves_host_limits_uploads_and_streams():
    text = (ROOT / "deploy/nginx/cosmo-datamind.conf").read_text(encoding="utf-8")
    assert "server 127.0.0.1:8092" in text
    assert "client_max_body_size 25m" in text
    assert "proxy_set_header Host $host" in text
    assert "proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for" in text
    assert "proxy_buffering off" in text
    assert "proxy_read_timeout 1900s" in text


def test_standalone_server_starts_with_optional_adapters_unavailable(tmp_path):
    import os
    import subprocess
    import sys

    engine = tmp_path / "engine"
    engine.mkdir()
    (engine / "agent_runtime.py").write_text("def available(): return []\n", encoding="utf-8")
    script = """
import runpy
from unittest.mock import patch
import asset_lifecycle, flask, governance_worker, openai_runtime
with (
    patch.object(openai_runtime, "register", side_effect=RuntimeError("private endpoint")) as register,
    patch.object(flask.Flask, "run") as listen,
    patch.object(asset_lifecycle, "initialize", side_effect=OSError("offline")) as init,
    patch.object(governance_worker, "start") as start,
):
    env = runpy.run_path("server.py", run_name="__main__")
    init.assert_called_once()
    register.assert_called_once()
    assert env["ENGINE_AVAILABLE"]
    assert env["DB"] in start.call_args.args[1]()
    listen.assert_called_once()
    assert listen.call_args.kwargs["port"] == 8092
    assert not listen.call_args.kwargs["debug"]
"""
    env = dict(
        os.environ,
        DATAMIND_WORKDIR=str(tmp_path / "work"),
        DATAMIND_ENGINE_DIR=str(tmp_path),
        DATAMIND_PORT="bad",
        DATAMIND_LOG_LEVEL="INFO",
        DATAMIND_LIFECYCLE_ENABLED="1",
    )
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=ROOT, env=env, capture_output=True, text=True, timeout=45
    )
    assert result.returncode == 0, result.stderr
    assert "private endpoint" not in result.stderr
