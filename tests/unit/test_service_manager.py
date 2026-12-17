"""Deployment controls must not execute dotenv code or signal unrelated processes."""
from types import SimpleNamespace

import pytest

from scripts import service


def _sqlite(path):
    import sqlite3
    from contextlib import closing

    path.unlink(missing_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE t(x)")
        db.commit()
    return path


def test_environment_is_literal_and_error_does_not_disclose_value(tmp_path):
    path = tmp_path / ".env"
    path.write_text('export MODEL="local model" # comment\nKEY=$(touch_marker)\nEMPTY=\n')
    assert service.read_env(path) == {"MODEL": "local model", "KEY": "$(touch_marker)", "EMPTY": ""}
    path.write_text('KEY="secret-with-unclosed-quote\n')
    with pytest.raises(ValueError) as exc:
        service.read_env(path)
    assert "secret" not in str(exc.value)


def test_environment_paths_use_repo_and_cli_overrides_file(tmp_path):
    path = tmp_path / ".env"
    path.write_text("DATAMIND_PORT=8092\nDATAMIND_DB=examples/demo_metrics.db\n")
    env = service.service_env(path, port=18092)
    assert env["DATAMIND_PORT"] == "18092"
    assert env["DATAMIND_DB"] == str(service.ROOT / "examples/demo_metrics.db")


@pytest.mark.parametrize("pid,command", [(0, "gunicorn"), (1, "gunicorn"), (42, "unrelated-server")])
def test_stale_pid_never_authorizes_signalling_unrelated_process(tmp_path, monkeypatch, pid, command):
    path = tmp_path / "gunicorn.pid"
    path.write_text(str(pid))
    monkeypatch.setattr(service, "PIDFILE", path)
    monkeypatch.setattr(service.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=command))
    monkeypatch.setattr(service.os, "kill", lambda *a: pytest.fail("must not signal unrelated process"))
    assert service.owned_pid() is None
    service.stop()


def test_live_gunicorn_requires_exact_pidfile_identity(tmp_path, monkeypatch):
    path = tmp_path / "gunicorn.pid"
    path.write_text("42")
    monkeypatch.setattr(service, "PIDFILE", path)
    monkeypatch.setattr(service.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout=f"python -m gunicorn --pid {path} wsgi:application"))
    assert service.owned_pid() == 42


@pytest.mark.parametrize("invalid", ["malformed_env", "missing_database"])
def test_invalid_restart_configuration_preserves_running_service(tmp_path, monkeypatch, invalid):
    """A rejected restart must leave the currently running service untouched."""
    path = tmp_path / ".env"
    if invalid == "malformed_env":
        path.write_text('DATAMIND_DB="unclosed\n')
    else:
        path.write_text(f'DATAMIND_DB="{tmp_path / "missing.db"}"\n')
    monkeypatch.setattr(service.sys, "argv", ["service.py", "restart", "--env-file", str(path)])
    calls = []
    monkeypatch.setattr(service, "stop", lambda: calls.append("stop"))
    monkeypatch.setattr(service, "start", lambda env: calls.append("start"))
    assert service.main() == 1
    assert calls == []


def test_valid_restart_keeps_configured_target_and_stop_start_order(tmp_path, monkeypatch):
    db = _sqlite(tmp_path / "source.db")
    path = tmp_path / ".env"
    path.write_text(f'DATAMIND_DB="{db}"\nDATAMIND_PORT=18092\n')
    monkeypatch.setattr(service.sys, "argv", ["service.py", "restart", "--env-file", str(path)])
    calls = []
    monkeypatch.setattr(service, "stop", lambda: calls.append("stop"))
    monkeypatch.setattr(service, "start", lambda env, **kw: calls.append(("start", env["DATAMIND_DB"], env["DATAMIND_PORT"], kw)))
    assert service.main() == 0
    assert calls == ["stop", ("start", str(db), "18092", {"env_file_loaded": True})]


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    import socket
    from unittest.mock import MagicMock, Mock

    for name, path in {
        "ROOT": tmp_path,
        "STATE": tmp_path / "state",
        "PIDFILE": tmp_path / "state/pid",
        "MANIFEST": tmp_path / "state/service.json",
    }.items():
        monkeypatch.setattr(service, name, path)
    monkeypatch.setenv("DATAMIND_DB", str(tmp_path / "local.db"))
    monkeypatch.setenv("DATAMIND_HOST", "127.0.0.1")
    monkeypatch.setenv("DATAMIND_PORT", "8092")
    env = service.service_env(tmp_path / ".env")
    _sqlite(tmp_path / "local.db")
    (tmp_path / "server.py").write_text("release=1")
    sock = MagicMock()
    sock.return_value.__enter__.return_value.connect_ex.return_value = 1
    monkeypatch.setattr(socket, "socket", sock)
    monkeypatch.setattr(service, "urlopen", Mock(side_effect=OSError("offline")))
    monkeypatch.setattr(service.subprocess, "run", Mock())
    monkeypatch.setattr(service.os, "kill", Mock())
    return env


def test_invalid_environment_does_not_fall_back_to_defaults(deployment, tmp_path):
    config = tmp_path / ".env"
    for raw in ("# comment\n\nbad.key=invalid", "NAME=has spaces", "DATAMIND_HOST=remote.test", "DATAMIND_PORT=65536"):
        config.write_text(raw)
        with pytest.raises(ValueError):
            service.service_env(config)
    with pytest.raises(ValueError):
        service.service_env(tmp_path / "missing", port=0)


def test_source_changes_include_packages_but_exclude_tests(tmp_path, deployment):
    package = tmp_path / "domains" / "robotics"
    package.mkdir(parents=True)
    (tmp_path / "domains" / "__init__.py").touch()
    initial = service.source_digest()
    (package / "model.py").write_text("revision=2")
    changed = service.source_digest()
    assert changed != initial
    (tmp_path / "test_sample.py").touch()
    assert service.source_digest() == changed


def test_pid_check_rejects_similar_paths_and_unrelated_commands(deployment):
    pid = service.PIDFILE
    assert service.owned_pid() is None
    pid.parent.mkdir()
    pid.write_text("42")
    run = service.subprocess.run
    for command in (f"gunicorn --pid {pid}.other", f"gunicorn --log {pid}", f"othergunicorn --pid {pid}"):
        run.return_value = SimpleNamespace(returncode=0, stdout=command)
        assert service.owned_pid() is None
    run.return_value = SimpleNamespace(returncode=1, stdout="")
    assert service.owned_pid() is None


def test_start_waits_for_database_and_reports_code_changes(deployment, monkeypatch, tmp_path, capsys):
    import io
    import json
    from unittest.mock import Mock

    monkeypatch.setattr(service, "owned_pid", Mock(side_effect=[None, 42, 42]))
    monkeypatch.setattr(
        service,
        "urlopen",
        Mock(
            side_effect=[
                OSError("starting"),
                io.BytesIO(b'{"ok":false}'),
                io.BytesIO(b'{"ok":true}'),
                io.BytesIO(b'{"ok":true}'),
            ]
        ),
    )
    monkeypatch.setattr(service.time, "sleep", lambda _: None)
    service.start(deployment)
    assert json.loads(capsys.readouterr().out)["database_ready"]
    monkeypatch.setattr(service, "owned_pid", lambda: 42)
    service.start(deployment)
    assert not json.loads(capsys.readouterr().out)["env_file_loaded"]
    monkeypatch.setattr(service, "urlopen", Mock(side_effect=OSError("stopped")))
    with pytest.raises(RuntimeError, match="different address"):
        service.start({**deployment, "DATAMIND_PORT": "8093"})
    # 服务是自己的且还活着,只是就绪检查没有答复:重复 start 仍然成功,只给出提醒
    service.start(deployment)
    shown = capsys.readouterr()
    assert not json.loads(shown.out)["database_ready"] and "Warning" in shown.err
    assert not service.get_status()["database_ready"]
    assert service.subprocess.run.call_count == 1
    (tmp_path / "server.py").write_text("release=2")
    with pytest.raises(RuntimeError, match="older"):
        service.start(deployment)


def test_start_prechecks_and_timeout(deployment, monkeypatch, tmp_path):
    from unittest.mock import Mock

    with pytest.raises(ValueError):
        service.start({**deployment, "DATAMIND_DB": str(tmp_path / "absent")})
    probe = service.socket.socket.return_value.__enter__.return_value.connect_ex
    probe.return_value = 0
    with pytest.raises(RuntimeError, match="occupied"):
        service.start(deployment)
    probe.return_value = 1
    monkeypatch.setattr(
        service, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 31]), strftime=lambda _: "time")
    )
    with pytest.raises(RuntimeError, match="ready"):
        service.start(deployment)


def test_stop_waits_only_for_owned_service(deployment, monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 1, 2, 3, 49]), sleep=Mock()))
    monkeypatch.setattr(service, "owned_pid", Mock(side_effect=[42, 42, None, 42]))
    service.stop()
    service.os.kill.assert_called_once_with(42, service.signal.SIGTERM)
    with pytest.raises(RuntimeError, match="timed out"):
        service.stop()
    assert service.os.kill.call_count == 2


@pytest.mark.parametrize(("action", "code"), [("status", 1), ("stop", 0), ("start", 0)])
def test_cli_without_active_service(deployment, monkeypatch, action, code):
    from unittest.mock import Mock

    monkeypatch.setattr(service.sys, "argv", ["service.py", action])
    monkeypatch.setattr(service, "start", Mock())
    assert service.main() == code
    assert service.start.call_count == int(action == "start")


def test_restart_rejects_unreadable_database_or_busy_new_port_before_stop(deployment, tmp_path, monkeypatch):
    database = tmp_path / "local.db"
    monkeypatch.setattr(service, "owned_pid", lambda: 42)
    monkeypatch.setattr(service, "get_status", lambda: {"url": "http://127.0.0.1:8092"})
    monkeypatch.setattr(service.sys, "argv", ["service.py", "restart", "--port", "8093"])
    monkeypatch.setattr(service, "stop", lambda: pytest.fail("must preserve the running service"))
    database.write_bytes(b"invalid sqlite header")
    assert service.main() == 1
    assert database.read_bytes() == b"invalid sqlite header"
    for empty_or_foreign in (b"", b"SQLite format 3"):       # 0 字节文件、头不完整的文件都不算数据库
        database.write_bytes(empty_or_foreign)
        assert service.main() == 1
        with pytest.raises(ValueError, match="empty or not a SQLite"):
            service._check_database(deployment)
    database.write_bytes(b"SQLite format 3\x00" + b"damaged" * 20)
    with pytest.raises(ValueError, match="schema"):
        service._check_database(deployment)
    database.unlink()
    database.mkdir()
    with pytest.raises(ValueError, match="does not exist"):
        service._check_database(deployment)
    database.rmdir()
    _sqlite(database)
    service._check_database(deployment)
    monkeypatch.setattr(service.Path, "open", lambda *a, **k: (_ for _ in ()).throw(PermissionError("denied")))
    with pytest.raises(ValueError, match="Cannot read"):
        service._check_database(deployment)
    monkeypatch.undo()


@pytest.mark.parametrize("resource", ["skills_seed/demo/SKILL.md", "drivers/Bridge.java",
                                     "domains/robotics/resources/input.json", "benchmark/questions.json"])
def test_service_tracks_runtime_resources(deployment, tmp_path, resource):
    before = service.source_digest()
    file = tmp_path / resource
    file.parent.mkdir(parents=True)
    file.write_text("first")
    assert service.source_digest() != before


@pytest.mark.parametrize("line,value", [
    ("K=sk-ab#cd", "sk-ab#cd"),
    ("K=http://h/x#frag", "http://h/x#frag"),
    ("K=value # note", "value"),
    ("K=value\t# note", "value"),
    ("K=# only a comment", ""),
    ("K=  # only a comment", ""),
    ('K="a # b" # note', "a # b"),
    ("K='a # b'#c", "a # b#c"),
    ('K="quote \\" # still inside"', 'quote " # still inside'),
    ("K=a\\ #b", "a #b"),
    ("K='it''s'", "its"),
    ("K=#abc123", "#abc123"),
    ("K=#abc123 # note", "#abc123"),
])
def test_hash_is_a_comment_only_after_unquoted_whitespace(tmp_path, line, value):
    path = tmp_path / ".env"
    path.write_text(line + "\n")
    assert service.read_env(path) == {"K": value}


def test_ipv6_loopback_is_a_local_service_host(deployment, tmp_path):
    config = tmp_path / ".env"
    for host in ("::1", "[::1]", "localhost", "127.0.0.2"):
        config.write_text(f"DATAMIND_HOST={host}")
        assert service.service_env(config)["DATAMIND_HOST"] == host
    for host in ("0.0.0.0", "::", "10.0.0.1"):
        config.write_text(f"DATAMIND_HOST={host}")
        with pytest.raises(ValueError):
            service.service_env(config)
