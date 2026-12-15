"""The shipped example, local launcher, server and clients must use the same defaults."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from runtime_settings import PATH_DEFAULTS, ROOT, configured_path, listen_port, service_url
from scripts import service


def test_example_paths_resolve_even_outside_the_checkout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from domain_runs.robotics_build_routing import resolve_route

    example = ROOT / ".env.example"
    offline = resolve_route(config={}, environ=service.read_env(example), registry=SimpleNamespace(available=list))
    assert offline.public()["method"] == "legacy_xml"
    env = service.service_env(example)
    for key in PATH_DEFAULTS:
        assert env[key] == configured_path(key, {}) == configured_path(key, {key: " "})
    assert Path(env["DATAMIND_DB"]) == ROOT / "examples" / "demo_metrics.db"
    assert Path(env["DATAMIND_DB"]).is_file()
    assert configured_path("DATAMIND_DB", {"DATAMIND_DB": "missing.db"}) == str(ROOT / "missing.db")
    assert configured_path("DATAMIND_WORKDIR", {"DATAMIND_WORKDIR": "~/work"}) == str(Path.home() / "work")
    assert configured_path("DATAMIND_DB", {"DATAMIND_DB": str(tmp_path)}) == str(tmp_path)


@pytest.mark.parametrize("value,port", [("", 8092), ("bad", 8092), ("0", 8092), ("65536", 8092),
                                        ("1", 1), ("65535", 65535)])
def test_listen_and_client_ports(monkeypatch, value, port):
    monkeypatch.delenv("DATAMIND_URL", raising=False)
    monkeypatch.setenv("DATAMIND_PORT", value)
    monkeypatch.setenv("DATAMIND_HOST", "127.0.0.1")
    assert listen_port() == port
    assert service_url() == f"http://127.0.0.1:{port}"


def test_wildcard_and_ipv6_client_hosts(monkeypatch):
    monkeypatch.delenv("DATAMIND_URL", raising=False)
    monkeypatch.delenv("DATAMIND_PORT", raising=False)
    for host in ("0.0.0.0", "::", "[::]", ""):
        monkeypatch.setenv("DATAMIND_HOST", host)
        assert service_url() == "http://localhost:8092"
    for host in ("::1", "[::1]"):
        monkeypatch.setenv("DATAMIND_HOST", host)
        assert service_url() == "http://[::1]:8092"
    monkeypatch.setenv("DATAMIND_URL", "https://example.test/app/")
    assert service_url() == "https://example.test/app"
