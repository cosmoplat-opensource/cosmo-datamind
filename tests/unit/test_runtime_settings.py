"""The shipped example, local launcher, server and clients must use the same defaults."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from runtime_settings import PATH_DEFAULTS, ROOT, configured_path, int_env, listen_port, service_url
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


@pytest.mark.parametrize("raw", [" /data/prod.db", "/data/prod.db ", '"/data/prod.db"', "'/data/prod.db'",
                                 ' " /data/prod.db " ', "\t/data/prod.db\n"])
def test_configured_path_ignores_stray_whitespace_and_quotes(raw):
    assert configured_path("DATAMIND_DB", {"DATAMIND_DB": raw}) == "/data/prod.db"
    for blank in ('""', "' '", " ", "", None):
        assert configured_path("DATAMIND_DB", {"DATAMIND_DB": blank}) == str(ROOT / PATH_DEFAULTS["DATAMIND_DB"])
    assert configured_path("DATAMIND_DB", {"DATAMIND_DB": "it's.db"}) == str(ROOT / "it's.db")


def test_host_helpers():
    from runtime_settings import bracket_host, is_loopback_host

    assert [bracket_host(h) for h in ("::1", "[::1]", "127.0.0.1", " h ", None)] == ["[::1]", "[::1]", "127.0.0.1", "h", ""]
    assert all(is_loopback_host(h) for h in ("127.0.0.1", "127.0.0.2", "::1", "[::1]", "LOCALHOST", " localhost "))
    assert not any(is_loopback_host(h) for h in ("0.0.0.0", "::", "10.0.0.8", "example.test", "", None))


@pytest.mark.parametrize("value", ["abc", "", "  ", "-1", "0", "1.5"])
def test_int_env_falls_back_when_blank_non_numeric_or_below_minimum(monkeypatch, value):
    monkeypatch.setenv("DATAMIND_TEST_INT", value)
    assert int_env("DATAMIND_TEST_INT", 9) == 9


@pytest.mark.parametrize("value,parsed", [("7", 7), (" 7 ", 7)])
def test_int_env_parses_valid_integers(monkeypatch, value, parsed):
    monkeypatch.setenv("DATAMIND_TEST_INT", value)
    assert int_env("DATAMIND_TEST_INT", 9) == parsed


def test_int_env_unset_returns_default(monkeypatch):
    monkeypatch.delenv("DATAMIND_TEST_INT", raising=False)
    assert int_env("DATAMIND_TEST_INT", 9) == 9


def test_int_env_above_maximum_returns_default(monkeypatch):
    monkeypatch.setenv("DATAMIND_TEST_INT", "65536")
    assert int_env("DATAMIND_TEST_INT", 8093, maximum=65535) == 8093


def test_int_env_at_maximum_is_accepted(monkeypatch):
    # `value > maximum` is false here. Without this case that branch stays uncovered.
    monkeypatch.setenv("DATAMIND_TEST_INT", "65535")
    assert int_env("DATAMIND_TEST_INT", 8093, maximum=65535) == 65535


def test_int_env_warns_on_invalid_values_but_not_when_blank(monkeypatch, caplog):
    import logging

    monkeypatch.delenv("DATAMIND_TEST_INT", raising=False)
    with caplog.at_level(logging.WARNING, logger="datamind"):
        assert int_env("DATAMIND_TEST_INT", 9) == 9
        monkeypatch.setenv("DATAMIND_TEST_INT", "")
        assert int_env("DATAMIND_TEST_INT", 9) == 9
        monkeypatch.setenv("DATAMIND_TEST_INT", "  ")
        assert int_env("DATAMIND_TEST_INT", 9) == 9
    assert not caplog.records

    for bad in ("abc", "1.5", "-1", "0"):
        caplog.clear()
        monkeypatch.setenv("DATAMIND_TEST_INT", bad)
        with caplog.at_level(logging.WARNING, logger="datamind"):
            assert int_env("DATAMIND_TEST_INT", 9) == 9
        assert len(caplog.records) == 1
        assert caplog.records[0].name == "datamind"
        assert caplog.records[0].levelno == logging.WARNING

    caplog.clear()
    monkeypatch.setenv("DATAMIND_TEST_INT", "65536")
    with caplog.at_level(logging.WARNING, logger="datamind"):
        assert int_env("DATAMIND_TEST_INT", 8093, maximum=65535) == 8093
    assert len(caplog.records) == 1
    assert caplog.records[0].name == "datamind"
    assert caplog.records[0].levelno == logging.WARNING
