"""Health and data quality checks over missing, empty and inconsistent sources."""

import sys
from types import SimpleNamespace

import pytest
import server


@pytest.mark.parametrize(
    "fact,total,expected",
    [(0, 8, "warn"), (8, 0, "warn"), (0, 0, "ok"), (100, 105, "ok"), (100, 106, "warn"), (None, 2, None)],
)
def test_reconciliation_distinguishes_null_from_zero(monkeypatch, fact, total, expected):
    tables = [{"name": "empty", "rows": 0, "cols": 1}, {"name": "bad", "rows": 2, "cols": 0}]
    monkeypatch.setattr(server, "table_list", lambda: tables)
    monkeypatch.setattr(server, "_governance", lambda: SimpleNamespace(refresh=lambda: []))
    rows = [[{"m": "2025-02", "mr": 7}], [{"q": fact}], [{"q": total}], [{"q": None}], [{"q": None}]]
    it = iter(rows)
    monkeypatch.setattr(server, "q", lambda sql: {"rows": next(it)})
    result = server.app.test_client().get("/api/quality").json
    checks = {r["target"]: r["level"] for r in result["checks"]}
    assert checks["empty"] == "warn" and checks["bad"] == "error"
    assert checks["fact_sales_order"] == "warn"
    assert checks.get("DWS_PRODUCTION_DAILY") == expected
    assert rows[1] == [{"q": fact}]


def test_runtime_errors_are_reported_without_fabricated_database_results(monkeypatch):
    def unavailable(*args):
        raise OSError("source offline")

    monkeypatch.setattr(server, "_governance", lambda: SimpleNamespace(refresh=lambda: []))
    monkeypatch.setattr(server, "table_list", unavailable)
    monkeypatch.setattr(server, "q", unavailable)
    monkeypatch.setattr(sys.modules["agent_runtime"], "available", unavailable)
    client = server.app.test_client()
    report = client.get("/api/quality").json
    assert report["scanned"] == 0 and report["levels"]["error"] == 1
    assert report["checks"][0]["target"] == "table_list"
    system = client.get("/api/sysinfo").json
    assert not system["runtimes"] and system["tables"] == 0
