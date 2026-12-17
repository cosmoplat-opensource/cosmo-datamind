#!/usr/bin/env python3
"""Manage the local persistent Gunicorn service without killing unrelated listeners."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import socket
import sqlite3
from contextlib import closing
import subprocess
import sys
import time
from urllib.request import urlopen

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runtime_settings import PATH_DEFAULTS, ROOT, bracket_host, configured_path, is_loopback_host

STATE = ROOT / ".deploy"
PIDFILE = STATE / "gunicorn.pid"
MANIFEST = STATE / "service.json"


def _strip_comment(value):
    """Drop a trailing comment the way a POSIX shell would: ``#`` starts one only at the beginning of
    after unquoted whitespace. At the very start of the value ``#`` is a comment only when a blank or the end
    follows (``KEY=# note``); ``KEY=#abc123`` keeps ``#abc123`` — secrets may begin with ``#``. A ``#`` inside a
    word (API keys, URL fragments) is data."""
    if value.startswith("#") and value[1:2].strip():
        value, prefix = value[1:], "#"
    else:
        prefix = ""
    return prefix + _strip_trailing_comment(value) if prefix else _strip_trailing_comment(value)


def _strip_trailing_comment(value):
    quote, escaped, previous = "", False, " "
    for index, char in enumerate(value):
        if escaped:
            escaped, char = False, "x"       # an escaped blank is part of the word, not a separator
        elif char == "\\" and quote != "'":
            escaped = True
        elif quote:
            if char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif char == "#" and previous.isspace():
            return value[:index]
        previous = char
    return value


def read_env(path):
    """Read literal dotenv assignments; never execute shell expressions or print secrets."""
    result = {}
    if not path.exists():
        return result
    for number, line in enumerate(path.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f"Invalid environment assignment on line {number}")
        try:
            tokens = shlex.split(_strip_comment(value))
        except ValueError:
            raise ValueError(f"Invalid environment quoting on line {number}") from None
        if len(tokens) > 1:
            raise ValueError(f"Quote values containing spaces on line {number}")
        result[key] = tokens[0] if tokens else ""
    return result


def service_env(env_file, host=None, port=None):
    env = dict(os.environ)
    env.update(read_env(env_file))
    for key in PATH_DEFAULTS:
        env[key] = configured_path(key, env, ROOT)
    env["DATAMIND_HOST"] = host or env.get("DATAMIND_HOST") or "127.0.0.1"
    env["DATAMIND_PORT"] = str(port if port is not None else env.get("DATAMIND_PORT") or "8092")
    if not is_loopback_host(env["DATAMIND_HOST"]):
        raise ValueError("This local service manager requires a loopback host")
    if not env["DATAMIND_PORT"].isdigit() or not 1 <= int(env["DATAMIND_PORT"]) <= 65535:
        raise ValueError("Invalid service port")
    return env


def source_digest():
    files = [p for p in ROOT.glob("*.py") if not p.name.startswith("test_")]
    for directory in ROOT.iterdir():
        if directory.name not in {"tests", "scripts"} and (directory / "__init__.py").is_file():
            files.extend(path for path in directory.rglob("*.py") if "e2e" not in path.relative_to(ROOT).parts)
    files.extend((ROOT / "skills_seed").glob("*/scripts/*.py"))
    files.extend((ROOT / "skills_seed").glob("*/SKILL.md"))
    for folder in ("drivers", "ontology/standards", "domains/robotics/resources", "benchmark"):
        files.extend(p for p in (ROOT / folder).rglob("*")
                     if p.suffix in {".java", ".xml", ".ttl", ".owl", ".json", ".jsonld", ".yaml"} and p.is_file())
    files += [p for p in (ROOT / "ui").rglob("*") if p.suffix in {".js", ".css", ".html"}]
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(str(path.relative_to(ROOT)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def owned_pid():
    try:
        pid = int(PIDFILE.read_text().strip())
    except (OSError, ValueError):
        return None
    if pid <= 1:
        return None
    result = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True)
    if result.returncode != 0:
        return None
    # A stale PID file never authorizes killing a reused PID or another service.
    command = result.stdout
    gunicorn = re.search(r"(?:^|[\s/])gunicorn(?=\s|$)", command)
    pid_arg = re.search(r"(?:^|\s)--pid(?:=|\s+)" + re.escape(str(PIDFILE)) + r"(?=\s|$)", command)
    return pid if gunicorn and pid_arg else None


def get_status():
    data = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}
    pid = owned_pid()
    data.update(running=pid is not None, pid=pid,
                source_changed=data.get("source_sha256") != source_digest())
    if pid and data.get("url"):
        try:
            with urlopen(data["url"] + "/api/db/check", timeout=5) as response:
                data["database_ready"] = json.load(response).get("ok") is True
        except (OSError, ValueError):
            data["database_ready"] = False
    return data


def stop():
    pid = owned_pid()
    if pid is None:
        print("No owned Gunicorn service is running.")
        return
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if owned_pid() is None:
            print("Gunicorn service stopped.")
            return
        time.sleep(0.2)
    raise RuntimeError("Graceful stop timed out; the service was not forcibly killed")


def _check_database(env):
    path = Path(env["DATAMIND_DB"])
    if not path.is_file():
        raise ValueError("Configured SQLite database does not exist")
    try:
        with path.open("rb") as handle:
            header = handle.read(16)
    except OSError as exc:
        raise ValueError("Cannot read the configured SQLite database file") from exc
    if header != b"SQLite format 3\x00":
        # An empty or non-SQLite file opens without error and only fails on the first real query.
        raise ValueError("Configured database file is empty or not a SQLite database")
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlite3.Error as exc:
        raise ValueError("Cannot read the configured SQLite database schema") from exc


def _check_port(env):
    port = int(env["DATAMIND_PORT"])
    host = env["DATAMIND_HOST"].strip().strip("[]")
    family = socket.AF_INET6 if ":" in host else socket.AF_INET     # ::1 要用 IPv6 套接字检查
    with socket.socket(family) as sock:
        sock.settimeout(2)
        if sock.connect_ex((host, port)) == 0:
            raise RuntimeError(f"Port {port} is occupied; no process was stopped")


def start(env, *, env_file_loaded=False):
    host, port = env["DATAMIND_HOST"], int(env["DATAMIND_PORT"])
    url = f"http://{bracket_host(host)}:{port}"
    if owned_pid() is not None:
        status = get_status()
        if status["source_changed"]:
            raise RuntimeError("Service is running older source; use restart")
        if (status.get("url"), status.get("database"), status.get("workdir")) != (
                url, env["DATAMIND_DB"], env["DATAMIND_WORKDIR"]):
            raise RuntimeError("Service is running with a different address, database or workdir; use restart")
        if not status.get("database_ready"):
            # The process is ours and alive; a slow or busy readiness probe is not a reason to fail
            # an idempotent start (callers would otherwise restart a healthy service mid-build).
            print("Warning: the service is running but its database check did not answer in time; "
                  "run `status` again shortly", file=sys.stderr)
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return
    _check_port(env)
    _check_database(env)
    STATE.mkdir(exist_ok=True, mode=0o700)
    os.chmod(STATE, 0o700)
    PIDFILE.unlink(missing_ok=True)
    subprocess.run([sys.executable, "-m", "gunicorn", "-c", str(ROOT / "gunicorn.conf.py"),
                    "wsgi:application", "--daemon", "--pid", str(PIDFILE),
                    "--access-logfile", str(STATE / "access.log"),
                    "--error-logfile", str(STATE / "error.log")],
                   cwd=ROOT, env=env, check=True)
    data = {"url": url, "server": "gunicorn", "workers": 1,
            "workdir": env["DATAMIND_WORKDIR"], "database": env["DATAMIND_DB"],
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "source_sha256": source_digest(), "env_file_loaded": env_file_loaded}
    MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    os.chmod(MANIFEST, 0o600)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            with urlopen(data["url"] + "/api/db/check", timeout=2) as response:
                if json.load(response).get("ok") is True and (pid := owned_pid()):
                    print(json.dumps(dict(data, running=True, pid=pid, database_ready=True, source_changed=False),
                                     ensure_ascii=False, indent=2))
                    return
        except (OSError, ValueError):
            pass
        time.sleep(0.25)
    raise RuntimeError(f"Service did not become ready; inspect {STATE / 'error.log'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "stop", "restart", "status"))
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    try:
        if args.action == "status":
            status = get_status()
            print(json.dumps(status, ensure_ascii=False, indent=2))
            return int(not status["running"])
        env = None
        if args.action in {"start", "restart"}:
            # Reject basic configuration errors before interrupting a live service.
            env = service_env(args.env_file, args.host, args.port)
            if args.action == "restart":
                _check_database(env)
                if owned_pid():
                    current = get_status()
                    if current.get("url", "").rsplit(":", 1)[-1] != env["DATAMIND_PORT"]:
                        _check_port(env)
        if args.action in {"stop", "restart"}:
            stop()
        if args.action in {"start", "restart"}:
            start(env, env_file_loaded=args.env_file.is_file())
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
