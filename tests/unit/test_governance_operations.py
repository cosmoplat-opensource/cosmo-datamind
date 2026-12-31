"""Check restart, partial migrations, offline sources and read-only endpoints."""

import sqlite3
import threading
from pathlib import Path

import pytest
from sqlglot.errors import ParseError

import bp_governance
import data_governance as gov
import governance_reports as reports
import governance_worker as worker
import server
import srv_build_proposals
from tests.patching import patch_everywhere
from tests.unit import test_governance as base
from tests.unit.test_governance_cycle import approve, post

shop = base.shop


def test_monitor_recovers_after_inventory_failure(shop, monkeypatch):
    client, db = shop
    reg = gov.Registry(server.WORK, db)
    post(client, "monitor", interval=5)
    due = reg.monitor()["next_run"]
    stop, started, retry = (threading.Event() for _ in range(3))
    errors = []

    def sources():
        if not started.is_set():
            started.set()
            retry.wait(5)
            raise OSError("source list unavailable")
        stop.set()
        return [db, db, None]

    monkeypatch.setattr(worker, "_worker", None)
    monkeypatch.setattr(worker, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(worker.observability, "count", lambda event, **kw: errors.append(event))
    run = gov.Registry.run_due
    monkeypatch.setattr(gov.Registry, "run_due", lambda self, unused: run(self, due))
    thread = worker.start(server.WORK, sources, stop=stop)
    try:
        assert started.wait(3)
        assert worker.start(server.WORK, sources) is thread
        retry.set()
        thread.join(5)
        assert not thread.is_alive()
        assert reg.monitor()["last_run"] == due
        assert errors.count("governance.inventory_error") == 1
    finally:
        retry.set()
        stop.set()
        thread.join(5)


def test_broken_inventory_entry_does_not_skip_other_schedules(shop, monkeypatch):
    client, db = shop
    reg = gov.Registry(server.WORK, db)
    post(client, "monitor", interval=5)
    due = reg.monitor()["next_run"]
    broken = gov.Registry(server.WORK, db + ".other")
    Path(broken.path).write_bytes(b"corrupt source registry")
    errors = []
    monkeypatch.setattr(worker.observability, "count", lambda event, **kw: errors.append(event))
    assert worker.tick(server.WORK, [db + ".other", db], due) == 1
    assert errors.count("governance.monitor_error") == 1
    assert reg.monitor()["next_run"] == due + 300


def test_older_catalog_and_concurrent_claim(shop, monkeypatch):
    _, db = shop
    reg = gov.Registry(server.WORK, db)
    with sqlite3.connect(reg.path) as con:
        con.execute("create table cards(id text primary key, payload text)")
    assert not reg.alerts([], {}) and not reg.monitor()["interval"]
    reg.update("monitor", dict(interval=5))
    before = reg.monitor()
    assert reg.run_due(before["next_run"])
    stale = gov.Registry(server.WORK, db)
    monkeypatch.setattr(stale, "monitor", lambda: before)
    assert not stale.run_due(before["next_run"])


def test_profile_without_valid_suggestion_preserves_statistics(shop, monkeypatch):
    client, _ = shop
    columns = client.get("/api/governance?table=orders").get_json()["columns"]
    assert "state" in columns and "pid" in columns
    assert client.post("/api/governance", json=[]).status_code == 400
    with server.app.test_request_context("/api/governance", method="POST", json=["draft"]):
        body, status = bp_governance.governance(server._governance, server._active_ir, srv_build_proposals._concept_ask)
        assert status == 400 and "JSON 对象" in body.get_json()["error"]
    for reply in ["{}", "not json", '{"kind":"unsupported"}']:
        patch_everywhere(monkeypatch, "_concept_ask", lambda *_, value=reply: value)
        result = post(client, "profile", table="orders", column="id", model=True).get_json()
        assert result["profile"]["distinct"] == 2
        assert not any(c.get("model") for c in result["candidates"])


@pytest.mark.parametrize("exc,status", [(ParseError, 400), (sqlite3.OperationalError, 503), (OSError, 503)])
def test_storage_or_parse_errors_never_return_private_paths(shop, monkeypatch, exc, status):
    def unavailable():
        raise exc("private-catalog-location")

    monkeypatch.setattr(server, "_governance", unavailable)
    response = shop[0].get("/api/governance")
    assert response.status_code == status
    assert response.get_json()["error"] and "private-catalog-location" not in response.get_data(as_text=True)


def test_broken_version_ancestry_is_reported(shop):
    item = approve(shop[0])
    for link, expected in [(item["id"], "循环"), ("unavailable", "缺少")]:
        with pytest.raises(ValueError, match=expected):
            reports.review([dict(item, replaces=link)], item["id"], {})
