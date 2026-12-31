"""漂移检测覆盖指标:已认证/已核验指标引用的表或列不存在时报告,并可显式撤回为候选(DR-215)。"""
from __future__ import annotations

import json

import drift_check
import server
from tests.patching import patch_everywhere


def _ir(status="certified", col="amount"):
    return {
        "objects": [{"id": "sales_order", "cn": "销售订单", "table": "fact_sales_order"}],
        "metric_layers": {"atomic": [
            {"id": "m.sales", "name": "销售金额", "entity": "sales_order", "status": status,
             "measure": {"col": col, "agg": "sum"}, "time": {"col": "order_date", "grain": ["month"]},
             "certified_by": "张三" if status == "certified" else None, "certified_at": "2026-12-01T00:00:00"},
            {"id": "m.count", "name": "订单数", "entity": "sales_order", "status": "certified",
             "measure": {"col": "order_id", "agg": "count"}, "certified_by": "李四"},
        ]},
    }


def _db(make_sqlite, with_amount=True):
    cols = "order_id INTEGER PRIMARY KEY, order_date TEXT" + (", amount REAL" if with_amount else "")
    rows = [(1, "2026-01-01", 5.0)] if with_amount else [(1, "2026-01-01")]
    return make_sqlite({"fact_sales_order": (cols, rows)}, "full.db" if with_amount else "drifted.db")


def test_a_trusted_metric_whose_column_is_gone_is_reported(make_sqlite):
    report = drift_check.check(_ir(), _db(make_sqlite, with_amount=False))
    broken = [i for i in report["issues"] if i["type"] == "metric_broken"]
    assert [i["metric"] for i in broken] == ["m.sales"]
    assert broken[0]["missing"] == ["列不存在:fact_sales_order.amount"]
    assert report["scanned"]["trusted_metrics"] == 2
    assert any(g["type"] == "drift_metric_broken" for g in drift_check.gaps_from(report))


def test_candidates_and_intact_metrics_are_not_reported(make_sqlite):
    assert not [i for i in drift_check.check(_ir(), _db(make_sqlite))["issues"] if i["type"] == "metric_broken"]
    report = drift_check.check(_ir(status="candidate"), _db(make_sqlite, with_amount=False))
    assert not [i for i in report["issues"] if i["type"] == "metric_broken"]


def test_an_unreadable_source_is_not_drift(tmp_path):
    report = drift_check.check(_ir(), str(tmp_path / "missing.db"))
    assert report["checked"] is False


def test_downgrade_keeps_who_certified_and_leaves_the_rule_alone(make_sqlite):
    ir = _ir()
    report = drift_check.check(ir, _db(make_sqlite, with_amount=False))
    assert drift_check.downgrade_metrics(ir, report, now="2026-12-21T00:00:00") == ["m.sales"]
    m, other = ir["metric_layers"]["atomic"]
    assert m["status"] == "candidate" and m["candidate"] is True
    assert "certified_by" not in m and m["previous_certified_by"] == "张三"
    assert m["measure"] == {"col": "amount", "agg": "sum"}
    assert m["status_history"][-1] == {"by": "漂移检测", "at": "2026-12-21T00:00:00", "from": "certified",
                                       "to": "candidate", "reason": report["issues"][0]["desc"]}
    assert other["status"] == "certified" and other["certified_by"] == "李四"
    assert drift_check.downgrade_metrics(ir, {"issues": []}) == []


def test_a_verified_metric_is_also_withdrawn(make_sqlite):
    ir = _ir(status="verified")
    report = drift_check.check(ir, _db(make_sqlite, with_amount=False))
    assert drift_check.downgrade_metrics(ir, report) == ["m.sales"]
    assert ir["metric_layers"]["atomic"][0]["status"] == "candidate"


def test_the_endpoint_writes_only_on_request(make_sqlite, tmp_path, monkeypatch):
    db = _db(make_sqlite, with_amount=False)
    path = tmp_path / "g.json"
    path.write_text(json.dumps(_ir(), ensure_ascii=False), encoding="utf-8")
    patch_everywhere(monkeypatch, "_open_writable", lambda key: (json.loads(path.read_text(encoding="utf-8")), str(path), None))
    monkeypatch.setattr(server, "_source_graph_path", lambda ir: db)
    client = server.app.test_client()
    body = client.post("/api/ont/drift/built_x/downgrade").get_json()
    assert body["downgraded"] == ["m.sales"]
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["metric_layers"]["atomic"][0]["status"] == "candidate"
    again = client.post("/api/ont/drift/built_x/downgrade").get_json()
    assert again["downgraded"] == []                       # 已撤回的不再重复留痕
    assert client.post("/api/ont/drift/..%2Fx/downgrade").status_code in (400, 404)


def test_the_endpoint_refuses_an_unreadable_source(tmp_path, monkeypatch):
    patch_everywhere(monkeypatch, "_open_writable", lambda key: (_ir(), str(tmp_path / "g.json"), None))
    monkeypatch.setattr(server, "_source_graph_path", lambda ir: str(tmp_path / "missing.db"))
    assert server.app.test_client().post("/api/ont/drift/built_x/downgrade").status_code == 503
    bad = tmp_path / "bad.db"
    bad.write_text("not sqlite")
    monkeypatch.setattr(server, "_source_graph_path", lambda ir: str(bad))
    assert server.app.test_client().post("/api/ont/drift/built_x/downgrade").status_code == 503


def test_the_endpoint_rejects_a_bad_key_and_a_read_only_graph(monkeypatch):
    client = server.app.test_client()
    assert client.post("/api/ont/drift/bad%20key/downgrade").status_code == 400
    patch_everywhere(monkeypatch, "_open_writable", lambda key: (None, None, (server.jsonify({"error": "只读"}), 400)))
    assert client.post("/api/ont/drift/built_x/downgrade").status_code == 400
