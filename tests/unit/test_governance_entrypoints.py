"""Governance checks at application boundaries and on legacy call paths."""

import errno
import json
import sqlite3
from pathlib import Path

import pytest

import bp_actions
import cq_check
import data_governance as gov
import governance_worker
import sales_by_line
import server
from tests.unit import test_governance as base
from tests.unit.test_governance_cycle import approve

shop = base.shop


def test_busy_and_invalid_records_have_distinct_errors(tmp_path, monkeypatch):
    target = tmp_path / "model.js"
    target.write_text('window.graph = {"label":"销售"};\n', encoding="utf-8-sig")
    assert server._read_record(target) == {"label": "销售"}
    target.write_text("window.graph = []")
    with pytest.raises(server._ReadProblem) as problem:
        server._read_record(target)
    assert problem.value.code == 422
    with pytest.raises(server._ReadProblem) as problem:
        server._read_record(tmp_path)
    assert problem.value.code == 503 and "访问权限" in str(problem.value)

    attempts = []

    def locked(*args, **kwargs):
        attempts.append(args[0])
        if len(attempts) == 1:
            raise FileNotFoundError
        raise OSError(errno.EBUSY, "temporary lock")

    monkeypatch.setattr(server, "open", locked, raising=False)
    with pytest.raises(server._ReadProblem) as problem:
        server._read_record(target)
    assert problem.value.code == 503 and "暂时被占用" in str(problem.value)
    # 文件缺失与被占用分开计数：一次缺失重试之后，占用仍有完整的三次机会
    assert attempts == [target] * 4


def test_broken_registry_prevents_query_without_disclosing_source(shop):
    _, db = shop
    Path(gov.Registry(server.WORK, db).path).write_bytes(b"unsupported registry version")
    context = server.build_context("订单明细", focus_tables=["orders"])
    assert "已发布数据元" not in str(context)
    ok, reason = server._checked_plan_sql("订单明细", "select amount from orders", base.sales_ir())
    assert not ok and "术语记录" in reason and db not in reason


def test_table_focus_and_unavailable_source_restrict_plans(shop, monkeypatch):
    _, db = shop
    ir = {"objects": [{"table": t} for t in sorted(sales_by_line.TABLES)]}
    q = "按产品线看已交付订单销售额和实际毛利率"
    assert server._direct_plan(q, ir, ["fact_sales_order"]) is None
    assert server._checked_plan_sql("金额", "SELECT amount FROM orders", base.sales_ir())[0]
    broken = base.sales_ir()
    broken["metric_layers"]["atomic"][0]["measure"]["agg"] = "unsupported"
    assert "无法唯一确定" in server._direct_plan("已交付金额", broken)["unavailable"]
    monkeypatch.setattr(server, "_qa_db", lambda: db + ".absent")
    assert "检查数据源" in server._direct_plan(q, ir)["unavailable"]
    assert server._monthly_sql(db + ".absent") == ""


def test_quick_metrics_apply_the_same_quality_restrictions(shop):
    client, db = shop
    ir = server._metric_graph_ir()
    with sqlite3.connect(db) as con:
        con.execute("ALTER TABLE orders ADD COLUMN order_date DATE DEFAULT '2026-02-10'")
    ir["objects"][0]["attrs"] = [{"col": "order_date", "type": "DATE"}]
    ir["metric_layers"]["atomic"].append({"name": "订单金额", "table": "orders", "value_col": "amount"})

    def lookup(name):
        return client.get("/api/metric/quick", query_string={"name": name})

    assert lookup("订单金额").get_json()["data"]["rows"] == [{"月": "2026-02", "订单金额": 160}]
    assert lookup("已交付金额").status_code == 200
    approve(client, kind="minimum", value=110)
    for name in ["订单金额", "已交付金额"]:
        response = lookup(name)
        assert response.status_code == 409
        assert "质量" in response.get_json()["error"]


def test_graph_snapshot_failure_and_empty_projection(shop, monkeypatch):
    client, db = shop
    url = "/api/graph/built_9abcde"
    assert client.get(url).status_code == 404
    snapshot = Path(server.WORK, "built_9abcde.json")
    snapshot.write_text("invalid")
    assert client.get(url).status_code == 422
    snapshot.write_text("{}")
    assert client.get(url).status_code == 422
    snapshot.write_text('{"objects": []}', encoding="utf-8-sig")
    monkeypatch.setattr(server, "ir_to_graph", lambda *_: {"nodes": [], "edges": []})
    assert client.get(url).get_json() == {"nodes": [], "edges": []}
    approve(client, kind="required")
    monkeypatch.setattr(server, "_source_graph_path", lambda ir: db)
    monkeypatch.setattr(server, "load_ir_edited", lambda key: {"objects": [{"table": "other"}]})
    assert client.get(url).get_json() == {"nodes": [], "edges": []}


def test_configured_catalog_and_monitor_respect_source_types(shop, monkeypatch):
    _, db = shop
    seen = []
    monkeypatch.setattr(
        server,
        "_load_conns",
        lambda: [
            {"kind": "sqlite", "path": db + ".copy"},
            {"kind": "sqlite", "path": None},
            {"kind": "hive", "path": db + ".external"},
            None,
        ],
    )
    monkeypatch.setattr(governance_worker, "start", lambda work, sources: seen.extend(sources()))
    server.start_governance_monitor()
    assert seen == [db, server.UPLOAD_DB, db + ".copy"]
    guard = bp_actions._quality_guard
    with monkeypatch.context() as context:
        for name in ["_table_list_fn", "_scope_fields", "_scope_matches", "_quality_guard"]:
            context.setattr(bp_actions, name, getattr(bp_actions, name))
        bp_actions.configure_actions(lambda: ["orders"])
        assert bp_actions._table_list_fn() == ["orders"]
        assert bp_actions._quality_guard is guard


def test_saved_query_skill_list_is_scoped_to_current_source(shop, monkeypatch, tmp_path):
    src = tmp_path / "questions.json"
    monkeypatch.setattr(server, "_QA_SKILLS_F", str(src))
    assert shop[0].get("/api/chat/skills").get_json() == []
    src.write_text(json.dumps([{"id": "local"}, {"id": "other"}]))
    monkeypatch.setattr(server, "_active_source", lambda: "local")
    monkeypatch.setattr(server, "_source_record_matches", lambda row: row["id"] == "local")
    assert shop[0].get("/api/chat/skills").get_json() == [{"id": "local"}]


@pytest.mark.parametrize("scoped", [True, False])
def test_compound_role_keys_retain_their_effective_row_constraints(scoped):
    ir = base.sales_ir()
    relation = ir["links"][0]
    assert not cq_check.relation_is_strong(dict(relation, human_review="rejected"))
    ev = relation["evidence"]
    ev.update(
        child_key="pid,region",
        parent_key="pid,area",
        role_keys=[{"child_key": "alt_pid,alt_region", "parent_key": "pid,area"}],
    )
    if scoped:
        ev["valid_rows"] = {
            "state": "support",
            "rule": "soft_delete",
            "column": "deleted",
            "live_values": [0],
            "deleted_values": [1],
        }
    for prefix in ["", "alt_"]:
        sql = f"SELECT o.amount FROM orders o JOIN products p ON o.{prefix}pid=p.pid AND o.{prefix}region=p.area"
        assert server._validate_sql_ontology(sql, ir, strict=True)[0] == (not scoped)
        assert server._validate_sql_ontology(sql + " AND p.deleted=0", ir, strict=True)[0]


def test_bad_history_cannot_change_an_order_question(shop):
    question = "这些订单呢"
    for prior in [None, {"q": ["orders"]}, {"q": 123}]:
        assert server._carryover(question, [prior], base.sales_ir()) == (question, "")
    continued, objects = server._carryover(question, [None, {"q": "订单明细 orders"}], base.sales_ir())
    assert objects == "orders" and "orders" in continued
    long_question = "请统计" * 60
    assert server._carryover(long_question, [{"q": "orders"}], base.sales_ir()) == (long_question, "")


@pytest.mark.parametrize("route", ["/api/chat", "/api/chat/stream"])
@pytest.mark.parametrize("blocked", [False, True])
def test_repair_rechecks_the_new_query_before_returning_rows(shop, monkeypatch, route, blocked):
    client, _ = shop
    base.plan(monkeypatch, "SELECT id FROM production")
    replacement = "SELECT amount FROM orders"
    monkeypatch.setattr(server, "_intent_repair", lambda *_: replacement)
    if blocked:
        approve(client, kind="minimum", value=120)
    body = {"q": "请展示 orders 的金额明细", "graphs": ["demo"], "answer_style": "exact", "nocache": True}
    response = client.post(route, json=body)
    assert response.status_code == 200
    if route.endswith("/stream"):
        events = [
            json.loads(line[6:])
            for line in response.get_data(as_text=True).splitlines()
            if line.startswith("data: ")
        ]
        results = [event for event in events if event.get("type") == "result"]
    else:
        results = response.get_json()["results"]
    if blocked:
        assert not results
    else:
        assert len(results) == 1 and replacement in str(results)


def test_role_keys_with_a_shared_component_offer_complete_alternatives():
    from query_evidence import trace_problem

    ir = base.sales_ir()
    ev = ir["links"][0]["evidence"]
    ev.update(
        child_key="pid, region",
        parent_key="pid, area",
        role_keys=[{"child_key": "alternate_pid,region", "parent_key": "pid,area"}],
    )
    query = "SELECT o.amount FROM orders o JOIN products p ON o.region=p.area"
    assert not server._validate_sql_ontology(query, ir, strict=True)[0]
    assert "跨表" in trace_problem("逐单追溯", query, ir)
    for column in ["pid", "alternate_pid"]:
        complete = query + " AND o." + column + "=p.pid"
        assert server._validate_sql_ontology(complete, ir, strict=True)[0]
        assert not trace_problem("逐单追溯", complete, ir)


def test_skipped_standard_from_an_unselected_table(shop, monkeypatch):
    published = approve(shop[0], name="销售收入", definition="限定说明")
    monkeypatch.setattr(gov.Registry, "terms", lambda *_: [published])
    summary = server.build_context("列出产品", focus_tables=["products"])
    assert "限定说明" not in str(summary)


def test_temporary_snapshot_lock_and_invalid_json(shop, monkeypatch):
    client, db = shop
    key = "built_3ed662"
    path = Path(server.WORK, key + ".json")
    path.write_text('{"objects":[]}', encoding="utf-8-sig")
    monkeypatch.setattr(server, "_source_graph_path", lambda ir: db)
    url = "/api/graph/" + key
    reads = []

    def locked(filename, *args, **kwargs):
        if str(filename) == str(path):
            reads.append(filename)
            if len(reads) < 3:
                exc = PermissionError()
                exc.winerror = 32
                raise exc
        return open(filename, *args, **kwargs)

    monkeypatch.setattr(server, "open", locked, raising=False)
    assert client.get(url, headers={"X-DataMind-Source": "demo"}).status_code == 200
    assert len(reads) == 3
    path.write_bytes(b"\xff\xfe")
    assert client.get(url).status_code == 422
    assert client.get("/api/graphs").status_code == 200
