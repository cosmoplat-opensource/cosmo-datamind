"""DR-195. Exercise the whole review cycle against isolated source & registry files."""

import sqlite3
from pathlib import Path

import server
import build_evidence
from tests.patching import patch_everywhere
import graph_view
import data_governance as gov
from tests.unit import test_governance as helpers
from tests.unit.test_governance import plan, post, sales_ir

shop = helpers.shop


def save(client, **kw):
    fields = dict(table="orders", column="amount", kind="reference", name="金额", owner="核算组")
    r = post(client, "draft", **{**fields, **kw})
    assert r.status_code == 200, r.get_json()
    return r.get_json()["item"]


def approve(client, **kw):
    draft = save(client, **kw)
    r = post(client, "publish", id=draft["id"], reviewer="业务")
    assert r.status_code == 200, r.get_json()
    return r.get_json()["item"]


def test_cde_review_and_atomic_replacement(shop):
    client, db = shop
    fields = dict(
        kind="minimum",
        value=0,
        cde_code="ORDER.VALUE",
        domain="销售",
        version="1",
        definition="订单含税金额",
        technical="订单币种",
        unit="元",
        source="内部规范",
        data_type="金额",
    )
    missing = post(
        client, "draft", table="orders", column="amount", name="金额", owner="业务", **{**fields, "domain": ""}
    )
    assert missing.status_code == 400
    first = save(client, **fields)

    def publish(card, who="业务"):
        return post(client, "publish", id=card["id"], reviewer=who)

    def sign(card):
        r = post(client, "technical", id=card["id"], reviewer="技术", technical="按订单原值，元")
        assert r.status_code == 200

    assert publish(first).status_code == 400
    sign(first)
    assert publish(first, "技术").status_code == 400
    assert publish(first).status_code == 200
    second = save(client, **{**fields, "version": "2", "replaces": first["id"], "definition": "按有效订单计算"})
    assert publish(second).status_code == 400
    sign(second)
    assert gov.Registry(server.WORK, db).items(True)[0]["version"] == "1"
    assert publish(second).status_code == 200
    records = gov.Registry(server.WORK, db).items()
    assert [(r["version"], r["state"]) for r in sorted(records, key=lambda i: i["version"])] == [
        ("1", "retired"),
        ("2", "published"),
    ]
    current = gov.Registry(server.WORK, db).items(True)[0]
    assert current["technical"] == "按订单原值，元" and current["technical_reviewer"] == "技术"
    dupe = save(client, **fields)
    sign(dupe)
    assert publish(dupe).status_code == 400
    assert "ORDER.VALUE" in server.build_context("金额")


def test_alert_lifecycle_and_server_schedule(shop):
    client, db = shop
    source = Path(db).read_bytes()
    rule = approve(client, kind="required", column="margin", name="毛利", actions=["notify"])

    def overview():
        return client.get("/api/governance").get_json()

    alert = overview()["alerts"][0]
    assert alert["state"] == "open" and alert["rule_id"] == rule["id"]
    assert post(client, "ack", id=alert["id"], reviewer="经办人").status_code == 200
    post(client, "scan")
    assert overview()["alerts"][0]["state"] == "acknowledged"
    assert gov.Registry(server.WORK, db).blocking(action="notify")
    assert Path(db).read_bytes() == source
    assert post(client, "monitor", interval=1).status_code == 400
    assert post(client, "monitor", interval=5).status_code == 200
    reg = gov.Registry(server.WORK, db)
    with sqlite3.connect(db) as con:
        con.execute("UPDATE orders SET margin=0 WHERE margin IS NULL")
    due = overview()["monitor"]["next_run"]
    assert reg.run_due(due - 1) is False and reg.run_due(due) is True and reg.run_due(due) is False
    assert overview()["alerts"][0]["state"] == "resolved"
    assert not reg.blocking(action="notify")
    with sqlite3.connect(db) as con:
        con.execute("UPDATE orders SET margin=NULL WHERE id=2")
    assert reg.blocking(action="notify")
    assert overview()["alerts"][0]["state"] == "open" and len(overview()["alerts"]) == 2
    assert post(client, "monitor", interval=0).status_code == 200 and not reg.run_due(due + 999)
    post(client, "retire", id=rule["id"], reviewer="业务")
    assert all(a["state"] == "resolved" for a in overview()["alerts"])


def test_domain_choice_before_planning_and_wrong_binding_rejected(shop, monkeypatch):
    client, db = shop
    approve(client, name="销售单号", column="id", aliases=["单号"], domain="销售")
    pending = save(client, name="工单号", table="production", column="id", aliases=["单号"], domain="生产")
    assert "销售单号" in server.build_context("单号") and "工单号" not in server.build_context("单号")
    post(client, "publish", id=pending["id"], reviewer="R")
    calls = []

    def wrong(*a, **kw):
        calls.append(a[0])
        return {"analyses": [{"sql": "SELECT id FROM orders"}]}

    monkeypatch.setattr(server, "agent_sql_plan", wrong)

    def ask(q, **kw):
        return client.post("/api/chat", json={"q": q, "nocache": True, **kw}).get_json()

    for path in ("/api/chat", "/api/chat/stream"):
        r = client.post(path, json={"q": "查单号", "nocache": True})
        msg = r.get_json()["narrative"] if path == "/api/chat" else r.get_data(as_text=True)
        assert "业务域" in msg and "销售" in msg and "生产" in msg
    assert not calls
    bad = ask("生产", history=[{"q": "查单号"}])
    assert not bad["results"] and "生产" in bad["narrative"]
    plan(monkeypatch, "SELECT id FROM production")
    assert ask("生产域查单号")["results"]
    assert ask("查单号", tables=["production"])["results"]
    ctx = server.build_context("销售域查单号")
    assert "销售单号" in ctx and "工单号" not in ctx
    same = [t for t in client.get("/api/glossary").get_json()["terms"] if t["cn"] == "单号"]
    assert {t["domain"] for t in same} == {"生产", "销售"} and all(t["ambiguous"] for t in same)


def test_transitive_lineage_action_and_change_alert(shop, monkeypatch):
    client, db = shop
    with sqlite3.connect(db) as con:
        con.executescript(
            "CREATE TABLE raw(n REAL,kind TEXT); INSERT INTO raw VALUES (NULL,'live');"
            "CREATE TABLE stage(total REAL);INSERT INTO stage VALUES (5);"
        )
    approve(client, name="原始数值", table="raw", column="n", kind="required")
    approve(
        client, name="中间汇总", table="stage", column="total", sql="SELECT SUM(n) AS total FROM raw WHERE kind='live'"
    )
    approve(client, name="折算金额", sql="SELECT total*2 AS amount FROM stage", actions=["notify"])
    m = client.get("/api/metric/lineage", query_string={"name": "已交付金额"}).get_json()
    assert set(m["upstream_fields"]) == {"raw.n", "raw.kind", "stage.total", "orders.amount", "orders.state"}
    rows = client.get("/api/governance?field=raw.n").get_json()["impact"]
    assert any(r["name"] == "已交付金额" and "stage.total" in r["path"] for r in rows)
    assert "raw.n" in gov.Registry(server.WORK, db).blocking(action="notify")
    plan(monkeypatch, "SELECT SUM(amount) FROM orders", "SELECT SUM(margin) FROM orders")
    a = client.post("/api/chat", json={"q": "分别取数", "nocache": True}).get_json()
    assert len(a["results"]) == 1 and "raw.n" in a["narrative"]
    with sqlite3.connect(db) as con:
        con.execute("UPDATE raw SET n=5")
    post(client, "scan")
    assert not gov.Registry(server.WORK, db).blocking(action="notify")
    with sqlite3.connect(db) as con:
        con.execute("ALTER TABLE raw RENAME COLUMN kind TO kind_new")
    post(client, "scan")
    assert "stage.total" in gov.Registry(server.WORK, db).blocking(action="notify")
    assert "折算金额" in str(client.get("/api/governance").get_json()["alerts"])


def test_governance_layers_and_build_provenance(shop, monkeypatch, tmp_path):
    import quick_build, cq_check

    client, db = shop
    ir = sales_ir()
    ir["concepts"] = [
        dict(name="订单价款", table="orders", column="amount", aliases=["价款"], binding_status="supported"),
        dict(name="弃用词", table="orders", column="amount", binding_status="stale"),
    ]
    monkeypatch.setattr(server, "_active_ir", lambda: ir)
    patch_everywhere(monkeypatch, "load_ir_edited", lambda k: ir)
    before = client.get("/api/graph/demo").get_json()
    assert before == graph_view.ir_to_graph("demo", ir)
    card = save(
        client,
        name="已完成订单价款",
        kind="minimum",
        value=0,
        source="价款口径",
        version="v1",
        asset_type="数据产品",
        sql="SELECT SUM(amount) AS delivered_value FROM orders WHERE state='done'",
    )
    assert client.get("/api/graph/demo").get_json() == before
    assert "价款" in card["suggested_aliases"] and "弃用词" not in str(card["suggested_aliases"])
    assert post(client, "publish", id=card["id"], reviewer="R", accepted_aliases=["价款"]).status_code == 200
    layer = client.get("/api/graph/demo").get_json()
    assert layer["edges"] == before["edges"] and len(layer["nodes"]) == len(before["nodes"])
    overlay = layer["governance"]
    assert {r["relation_kind"] for r in overlay["edges"]} == {"annotation", "lineage", "constraint"}
    assert all(not cq_check.relation_is_strong({**r, "status": "verified"}) for r in overlay["edges"])
    assert "价款" in str(overlay["nodes"])
    assert not gov.Registry(server.WORK, db).items(True)[0]["aliases"].count("订单价款")
    ev = build_evidence._gather_evidence(db, focus=["orders"])
    assert "SUM(amount)" in ev["schema"] and "价款口径" in ev["schema"]
    built = quick_build.build(db, tmp_path / "built_test.json", "测试", tables=["orders", "production"])
    o = next(o for o in built["objects"] if o["name"] == "orders")
    assert o["evidence"]["field_standards"][0]["id"] == card["id"]
    assert built["governance"]["edges"] and all(
        x.get("relation_kind", "business") == "business" for x in built["relations"]
    )
    assert not client.get("/api/governance?field=orders.pid").get_json()["impact"]


def test_monitor_loop_only_runs_enabled_sources(shop, tmp_path):
    import governance_worker

    client, db = shop
    approve(client, kind="required", column="amount")
    reg = gov.Registry(server.WORK, db)
    assert governance_worker.tick(tmp_path, [db], now=12345) == 0
    due = reg.update("monitor", {"interval": 5})["next_run"]
    assert governance_worker.tick(tmp_path, [db, db, str(tmp_path / "absent")], now=due) == 1
    assert governance_worker.tick(tmp_path, [db], now=due) == 0
    assert reg.monitor()["last_run"] == due
    assert not (tmp_path / "absent").exists()


def test_revision_preserves_reviewed_lineage_and_revalidates_binding(shop):
    client, db = shop
    first = approve(client, version="v1", sql="SELECT SUM(margin) AS margin_total FROM orders WHERE state='done'")
    rev = save(client, replaces=first["id"], version="v2")
    for key in ("inputs", "expression", "conditions_sql", "output", "input_types"):
        assert rev[key] == first[key]
    wrong = post(
        client,
        "draft",
        name="销售",
        kind="reference",
        owner="团队",
        table="orders",
        column="id",
        replaces=first["id"],
        version="v3",
    )
    assert wrong.status_code == 400
    with sqlite3.connect(db) as con:
        con.execute("ALTER TABLE orders RENAME COLUMN margin TO old_margin")
    assert post(client, "publish", id=rev["id"], reviewer="同事").status_code == 400
    assert gov.Registry(server.WORK, db).items(True)[0]["id"] == first["id"]


def test_metric_input_is_not_overwritten_by_its_own_aggregate(shop, monkeypatch):
    client, _ = shop
    patch_everywhere(monkeypatch, "load_ir_edited", lambda k: sales_ir())
    approve(
        client,
        name="已完成订单金额",
        asset_type="指标",
        sql="SELECT SUM(amount) AS paid FROM orders WHERE state='done'",
    )
    g = client.get("/api/graph/demo").get_json()["governance"]
    names = {n["id"]: n["name"] for n in g["nodes"]}
    edges = {(names[e["s"]], e["verb"], names[e["t"]]) for e in g["edges"] if e["relation_kind"] == "lineage"}
    assert edges == {
        ("orders.amount", "计算输入", "已完成订单金额"),
        ("orders.state", "条件", "已完成订单金额"),
        ("已完成订单金额", "计算输出", "paid"),
    }


def test_qualified_homonym_keeps_its_scope_and_explicit_table(shop):
    client, db = shop
    import governance_model

    for t, d in [("orders", "销售"), ("production", "海外销售")]:
        approve(client, table=t, domain=d, column="id", aliases=["编号"])
    cards = gov.Registry(server.WORK, db).items(True)
    resolved = governance_model.resolve(cards, "查看海外销售的编号", {"orders", "production"})
    assert not resolved["issue"] and [r["table"] for r in resolved["required"]] == ["production"]
    # A physical name embedded in another identifier is not a source qualification.
    assert governance_model.resolve(cards, "查看 archived_orders 的编号", {"orders", "production"})["issue"]


def test_same_domain_scope_needs_corresponding_sql_predicate(shop):
    import governance_model

    client, db = shop
    for scope in ("done", "open"):
        approve(client, name="订单金额", scope_column="state", scope_value=scope, domain="销售")
    registry = gov.Registry(server.WORK, db)
    items = registry.items(True)
    both = governance_model.resolve(items, "订单金额", {"orders"})
    assert "state=done" in both["issue"] and "state=open" in both["issue"]
    choice = governance_model.resolve(items, "查 done 的订单金额", {"orders"})
    assert not choice["issue"] and len(choice["required"]) == 1
    sql = "SELECT SUM(amount) FROM orders"
    assert registry.blocking(sql=sql, required=choice["required"])
    assert registry.blocking(sql=sql + " WHERE state='open'", required=choice["required"])
    assert not registry.blocking(sql=sql + " WHERE state='done'", required=choice["required"])


def test_quality_refresh_reconciles_alerts_and_graph_including_upstream(shop, monkeypatch):
    client, db = shop
    ir = sales_ir()
    patch_everywhere(monkeypatch, "load_ir_edited", lambda k: ir)
    approve(client, name="工单数量", table="production", column="pid", kind="minimum", value=1)
    approve(client, name="订单计划量", sql="SELECT SUM(pid) AS amount FROM production")

    def order():
        return client.get("/api/graph/demo").get_json()["nodes"][0]

    assert order()["quality_alerts"] == 0
    with sqlite3.connect(db) as con:
        con.execute("UPDATE production SET pid=0 WHERE id=1")
    assert client.get("/api/quality").get_json()["failed_fields"] == 1
    assert client.get("/api/governance").get_json()["alerts"][0]["state"] == "open"
    assert order()["quality_alerts"] == 1
    assert order()["upstream_alerts"][0]["path"] == ["orders.amount", "production.pid"]
    overlay = client.get("/api/graph/demo").get_json()["governance"]
    rule = next(n for n in overlay["nodes"] if n["category"] == "质量规则")
    assert rule["value"] == 1 and rule["owner"] == "核算组"
    with sqlite3.connect(db) as con:
        con.execute("UPDATE production SET pid=2 WHERE id=1")
    assert client.get("/api/quality").get_json()["failed_fields"] == 0
    assert client.get("/api/governance").get_json()["alerts"][0]["state"] == "resolved"
    assert order()["quality_alerts"] == 0


def test_metric_paths_include_nested_metrics_and_flag_unbound_inputs(shop, monkeypatch):
    client, db = shop
    ir = sales_ir()
    ir["metric_layers"]["atomic"][0]["id"] = "metric.01"
    ir["metric_layers"]["derived"] = [
        {"name": "销售汇总", "inputs": [{"id": "metric.01"}]},
        {"name": "日均汇总", "inputs": ["销售汇总", "未知分母", "日均汇总"]},
    ]
    patch_everywhere(monkeypatch, "_metric_graph_ir", lambda: ir)
    monkeypatch.setattr(server, "_active_ir", lambda: ir)
    resp = client.get("/api/metric/lineage", query_string={"name": "日均汇总"}).get_json()
    assert set(resp["upstream_fields"]) == {"orders.amount", "orders.state"}
    assert ["日均汇总", "销售汇总", "已交付金额", "orders.amount"] in resp["metric_paths"]
    assert set(resp["unresolved_inputs"]) == {"未知分母", "日均汇总"}
    impact = client.get("/api/governance?field=orders.amount").get_json()["impact"]
    assert any(r["path"] == ["orders.amount", "已交付金额", "销售汇总", "日均汇总"] for r in impact)


def test_profile_recommends_cde_from_local_evidence_and_etl_offers_editable_calibers(shop):
    client, _ = shop

    def profile(t, c):
        return post(client, "profile", table=t, column=c).get_json()

    amount = profile("orders", "amount")["cde_candidate"]
    assert "已交付金额" in str(amount["reasons"]) and amount["data_type"] == "金额"
    assert amount["unit"] == "元" and not amount.get("cde_code")
    assert profile("orders", "margin")["cde_candidate"] is None
    assert "主键" in str(profile("products", "pid")["cde_candidate"]["reasons"])
    line = post(
        client, "lineage", sql="SELECT SUM(amount) AS paid, MAX(margin) AS high FROM orders WHERE state='done'"
    ).get_json()
    draft = line["calibers"]["paid"]
    assert "SUM(amount)" in draft["technical"] and "state = 'done'" in draft["technical"]
    assert "求和" in draft["definition"] and "orders.amount" in draft["definition"]
    assert "margin" not in str(draft)
    assert "最大值" in line["calibers"]["high"]["definition"]
    assert client.get("/api/governance").get_json()["items"] == []
    # A complex expression must not be mislabelled as the first nested aggregate.
    line = post(client, "lineage", sql="SELECT SUM(amount)/SUM(margin) AS ratio FROM orders").get_json()
    assert "求和" not in line["calibers"]["ratio"]["definition"]


def test_offline_domain_followup_and_listing_limits(shop, monkeypatch):
    client, _ = shop
    approve(client, name="销售单号", column="id", aliases=["单号"], domain="销售")
    approve(client, name="工单号", table="production", column="id", aliases=["单号"], domain="生产")
    monkeypatch.setattr(server, "agent_sql_plan", lambda *a, **kw: None)
    patch_everywhere(monkeypatch, "_drv_order", lambda: [])
    for domain, label, table in [("销售", "销售单号", "orders"), ("生产", "工单号", "production")]:
        data = client.post("/api/chat", json={"q": domain, "history": [{"q": "查单号"}], "nocache": True}).get_json()
        result = data["results"][0]
        assert result["data"]["rows"] == [{label: 1}, {label: 2}]
        assert table in result["title"] and "50" in result["title"]
    record = dict(name="单号", table="orders", column="id", scope_column="state", scope_value="done")
    sql = server._term_listing("查询单号", {"items": [record]})["analyses"][0]["sql"]
    assert "done" in sql and "DISTINCT" in sql and sql.endswith(" LIMIT 50")
    assert server._term_listing("上月的单号", {"items": [record]}) is None
    assert server._term_listing("查单号", {"items": [dict(record, expression="sum(id)")]}) is None
