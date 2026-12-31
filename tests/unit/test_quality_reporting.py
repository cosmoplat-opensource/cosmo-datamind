"""Health and data quality checks over missing, empty and inconsistent sources."""

import sys
from types import SimpleNamespace

import pytest
import server
import bp_system
import bp_catalog
from tests.patching import patch_everywhere


def _contract(name, col, **extra):
    return {"id": "t." + name, "name": name, "table": "fact", "measure": {"col": col, "agg": "sum"},
            "time": {"col": "d", "grain": "day"}, "status": "candidate", **extra}


@pytest.mark.parametrize(
    "fact,total,expected",
    [(0, 8, "warn"), (8, 0, "warn"), (0, 0, "ok"), (100, 105, "ok"), (100, 106, "warn"), (None, 2, None)],
)
def test_reconciliation_distinguishes_null_from_zero(monkeypatch, make_sqlite, fact, total, expected):
    """对账与预警都来自本体登记的指标契约:不认识的库、没登记的指标一律不检查。"""
    tables = [{"name": "empty", "rows": 0, "cols": 1}, {"name": "bad", "rows": 2, "cols": 0}]
    db = make_sqlite({"fact": ("d TEXT, q REAL, r REAL", [("2025-02-03", fact, 7)]),
                      "rollup": ("total REAL", [(total,)])})
    ir = {"objects": [], "metric_layers": {"atomic": [
        _contract("产出", "q", reconcile=[{"sql": "SELECT SUM(total) FROM rollup", "table": "rollup"},
                                          {"sql": "DELETE FROM rollup"}, "not a reference"]),
        _contract("比率", "r", alert={"below": 12, "above": "x"}),
        _contract("缺列", "missing", alert={"below": 1}, reconcile=[{"sql": "SELECT 1", "table": "nowhere"}]),
        {**_contract("已停用", "q", alert={"above": -1}), "status": "deprecated"},
    ]}}
    monkeypatch.setattr(server, "table_list", lambda: tables)
    monkeypatch.setattr(server, "_governance", lambda: SimpleNamespace(refresh=lambda: []))
    monkeypatch.setattr(server, "_active_ir", lambda *a: ir)
    monkeypatch.setattr(server, "_active_db", lambda: db)
    result = server.app.test_client().get("/api/quality").json
    checks = {r["target"]: r["level"] for r in result["checks"]}
    assert checks["empty"] == "warn" and checks["bad"] == "error"
    assert {r["target"]: r["code"] for r in result["checks"]}.items() >= {"empty": "empty", "bad": "no_columns"}.items()
    alerts = [c for c in result["checks"] if c["rule"].startswith("比率预警")]
    assert alerts[0]["code"] == "alert" and alerts[0]["values"]["text"] == alerts[0]["detail"]
    assert [(c["target"], c["detail"]) for c in alerts] == [("fact", "2025-02 比率 7.0")]
    assert checks.get("rollup") == expected
    assert "nowhere" not in checks and not any("已停用" in c["rule"] for c in result["checks"])


def test_reconciliation_by_period_compares_only_shared_periods(make_sqlite):
    db = make_sqlite({"fact": ("d TEXT, q REAL", [("2024-05-01", 10), ("2025-01-02", 20)]),
                      "rollup": ("y TEXT, total REAL", [("2025", 20), ("2026", 3)])})
    ir = {"metric_layers": {"atomic": [_contract("产出", "q", unit="件", reconcile=[
        {"sql": "SELECT y, SUM(total) FROM rollup GROUP BY y", "table": "rollup", "grain": "year", "tol": 2},
        {"sql": "SELECT nope FROM rollup", "table": "rollup"}])]}}
    checks, flagged = bp_system._contract_quality(ir, db)
    assert [(c["level"], c["detail"]) for c in checks] == [("ok", "2025 汇总层 20.0，明细口径 20.0，差异率 0.00%")]
    # 页面按 code 和 values 组成当前语言的文字(DR-256)
    assert checks[0]["code"] == "reconcile"
    assert checks[0]["values"] == {"name": "产出", "period": "2025", "summary": "20.0", "base": "20.0", "gap": "0.00%"}
    assert not flagged


def test_overview_charts_group_registered_metrics_by_table_and_unit(make_sqlite):
    db = make_sqlite({"fact": ("d TEXT, q REAL, r REAL", [("2025-01-03", 1.5, 2), ("2025-02-01", 2, None)]),
                      "other": ("d TEXT, v REAL", [("2025-01-09", 4)])})
    def on(table, name, col, **extra):
        return {**_contract(name, col, **extra), "table": table}
    ir = {"metric_layers": {"atomic": [
        on("fact", "甲", "q", unit="件"), on("fact", "乙", "r", unit="件"), on("fact", "甲", "q", unit="件"),
        on("other", "丙", "v"), on("fact", "丁", "q", unit="%"), on("fact", "缺列", "nope"),
        {**on("fact", "期末", "q"), "time": {}},
    ]}}
    charts = bp_catalog._overview_charts(ir, db)
    assert [(c["title"], c["series"]) for c in charts] == [("甲、乙月度趋势（件）", ["甲", "乙"]), ("丙月度趋势", ["丙"])]
    assert charts[0]["rows"] == [{"m": "2025-01", "甲": 1.5, "乙": 2}, {"m": "2025-02", "甲": 2.0, "乙": None}]
    assert bp_catalog._overview_charts({"metric_layers": {"atomic": []}}, db) == []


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


def test_offline_monthly_templates_come_from_registered_contracts(monkeypatch, make_sqlite):
    db = make_sqlite({"fact": ("d TEXT, q REAL", [("2025-01-03", 1.5)])})
    patch_everywhere(monkeypatch, "DB", db)
    ir = {"objects": [{"name": "fact", "table": "fact"}], "metric_layers": {"atomic": [
        _contract("产出", "q", synonyms=["生产量"]), _contract("缺列", "nope"),
        {**_contract("停用", "q"), "status": "deprecated"}]}}
    plan = server.fallback_plan("每月生产量", ir)
    assert [a["title"] for a in plan["analyses"]] == ["月度产出"] and server.q(plan["analyses"][0]["sql"])["rows"]
    # 所问指标的列不在库里、来源表不在所选范围、或问题里还有模板覆盖不了的条件:都不出模板
    assert "「缺列」无法计算：列不存在:fact.nope" in server.fallback_plan("每月缺列", ir)["unavailable"]
    for question, focus in (("每月缺列", None), ("每月产出和缺列", None), ("每月产出", ["other"]),
                            ("华东每月产出", None), ("每月停用", None)):
        assert not server.fallback_plan(question, ir, focus)["analyses"], question
