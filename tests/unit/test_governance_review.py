"""字段适用范围、术语消歧与查询血缘的边界条件。"""

import sqlite3

import pytest

import data_governance as gov
import governance_model as model
import query_evidence as qe
from tests.unit import test_governance as base
from tests.unit.test_governance_cycle import approve
import server

shop = base.shop


def test_empty_partition_does_not_escape_an_applicable_check(shop):
    client, db = shop
    approve(client, kind="required", scope_column="state", scope_value="missing")
    reg = gov.Registry(server.WORK, db)
    assert "没有数据" in reg.blocking(sql="SELECT sum(amount) FROM orders WHERE state='missing'")
    assert not reg.blocking(sql="SELECT sum(amount) FROM orders WHERE state='done'")


def test_cross_partition_action_only_checks_bound_rule(shop):
    client, db = shop
    approve(
        client, column="margin", kind="required", scope_column="state", scope_value="done", actions=["closed"]
    )
    approve(
        client,
        column="margin",
        kind="required",
        scope_column="state",
        scope_value="pending",
        actions=["open"],
    )
    reg = gov.Registry(server.WORK, db)
    assert reg.blocking(action="open")
    assert not reg.blocking(action="closed")
    assert reg.blocking(sql="SELECT margin FROM orders")


def test_no_physical_backflow_from_a_logical_metric(shop):
    client, db = shop
    approve(
        client,
        name="金额汇总",
        asset_type="指标",
        sql="SELECT SUM(amount) AS total FROM orders WHERE margin>0",
        actions=["report"],
    )
    approve(client, name="毛利", column="margin", kind="required")
    reg = gov.Registry(server.WORK, db)
    assert not reg.blocking(sql="SELECT amount FROM orders")
    assert reg.blocking(action="report")
    impact = model.impacts(reg.items(True), "orders.margin", base.sales_ir())
    assert {"金额汇总", "毛利"} == {r["name"] for r in impact}


def test_cde_metadata_scoped_alias_and_build_require_evidence(shop):
    client, db = shop
    card = approve(
        client,
        name="交付金额",
        aliases=["交付总额"],
        scope_column="state",
        scope_value="done",
        asset_type="指标",
        domain="销售",
    )
    assert not model.evidence([card], {"orders": ["amount"]})
    chosen = model.resolve([card], "销售域交付总额", {"orders"})
    reg = gov.Registry(server.WORK, db)
    assert reg.blocking(sql="SELECT sum(amount) FROM orders", required=chosen["required"])
    assert not reg.blocking(
        sql="SELECT sum(amount) FROM orders WHERE state='done'", required=chosen["required"]
    )


def test_profile_is_not_a_business_dictionary(shop):
    ir = {"objects": [{"table": "orders", "attrs": [{"col": "amount", "cn": "金额"}]}]}
    assert model.cde_candidate(gov.profile(shop[1], "orders", "amount"), ir) is None


def test_lineage_ignores_unused_ctes_and_handles_row_count(shop):
    sql = "WITH unused AS (SELECT margin FROM orders WHERE id=0), paid AS (SELECT amount FROM orders WHERE state='done') SELECT SUM(amount) AS total FROM paid"
    line = qe.lineage(sql)
    assert line["conditions"] == ["orders.state"] and "id = 0" not in str(line["conditions_sql"])
    c = qe.lineage(
        "WITH paid AS (SELECT amount FROM orders WHERE state='done') SELECT COUNT(*) AS n FROM paid"
    )
    assert c["outputs"] == {"n": ["orders.*"]}
    card = approve(shop[0], table="products", column="pid", sql="SELECT count(*) as n FROM orders")
    with sqlite3.connect(shop[1]) as conn:
        conn.execute("ALTER TABLE orders RENAME TO old_orders")
    assert gov.check(shop[1], card)["state"] == "error"


def test_no_stale_or_external_evidence_in_build(shop):
    c = approve(shop[0], sql="SELECT sum(amt) AS total FROM external_feed")
    assert not model.evidence([c], {"orders": ["amount"]})
    with pytest.raises(ValueError):
        qe.lineage("SELECT SUM(DISTINCT amount) FROM orders")


def test_unresolvable_count_and_caliber_are_explicit():
    with pytest.raises(ValueError):
        qe.lineage("SELECT COUNT(*) AS n")
    with pytest.raises(ValueError):
        qe.lineage(
            "WITH x AS (SELECT id FROM orders) SELECT sum(id) AS n FROM x WHERE id IN (SELECT pid FROM products)"
        )
    assert (
        "求和"
        not in qe.lineage("SELECT SUM(DISTINCT amount) AS x FROM orders", suggest=True)["calibers"]["x"][
            "definition"
        ]
    )


def test_scope_comparison_detects_limits_and_join_direction():
    main = "SELECT id FROM orders"
    assert not qe.score_scope(main + " LIMIT 1", main)
    assert not qe.score_scope(main.replace("SELECT", "SELECT DISTINCT"), main)
    assert not qe.score_scope(main + " UNION ALL " + main, main + " UNION " + main)
    assert not qe.score_scope(
        "SELECT a.id FROM orders a LEFT JOIN products b ON a.pid=b.pid",
        "SELECT a.id FROM products b LEFT JOIN orders a ON a.pid=b.pid",
    )
    assert not qe.score_scope(main + " ORDER BY id LIMIT 1", main + " ORDER BY id DESC LIMIT 1")
    join = "SELECT a.id FROM orders a LEFT JOIN orders b ON a.id=b.parent_id"
    assert not qe.score_scope(join + " AND b.id>2", join + " WHERE b.id>2")
    assert not qe.score_scope(join + " WHERE b.id>2", join + " WHERE a.id>2")
    assert qe.score_scope(join, join.replace(" b", " other").replace("=b.", "=other."))
    assert not qe.score_scope(
        "SELECT SUM(amount) FILTER(WHERE id>2) FROM orders", "SELECT SUM(amount) FROM orders"
    )
    assert not qe.score_scope(
        "SELECT SUM(CASE WHEN id>2 THEN amount END) FROM orders", "SELECT SUM(amount) FROM orders"
    )
    assert not qe.score_scope(
        "SELECT id FROM orders NATURAL JOIN products", "SELECT id FROM orders JOIN products"
    )


def test_required_alias_cannot_be_satisfied_by_disjoint_source(shop):
    client, db = shop
    for t, d in [("orders", "销售"), ("production", "生产")]:
        approve(client, table=t, column="id", name="单号", domain=d)
    cards = gov.Registry(server.WORK, db).items(True)
    issue = model.resolve(cards, "查销售单号", {"orders", "production"}, focus=["production"])["issue"]
    assert issue and "销售" in issue
    issue = model.resolve(cards, "销售 production 单号", {"orders", "production"})["issue"]
    assert issue


def test_contract_rejects_unapproved_group_and_hidden_filter():
    metrics = base.sales_ir()["metric_layers"]["atomic"]
    base_sql = "SELECT SUM(amount) AS paid FROM orders WHERE state='done'"
    for suffix in [" GROUP BY pid", " HAVING SUM(amount)>999999", " LIMIT 0"]:
        assert qe.contract_problem(base_sql + suffix, metrics)
    assert not qe.contract_problem(base_sql, metrics)


def test_parent_conditional_aggregates_follow_values_and_join_keys():
    ir = base.sales_ir()
    join = " FROM orders o JOIN products p ON o.pid=p.pid"
    for expr in ("CASE WHEN p.pid=2 THEN o.amount ELSE 0 END", "o.amount*p.pid"):
        assert server._validate_sql_ontology("SELECT sum(" + expr + ")" + join, ir, True)[0]
    for expr in ("CASE WHEN o.id>0 THEN p.pid END", "CASE WHEN p.pid>0 THEN p.pid END"):
        assert not server._validate_sql_ontology("SELECT sum(" + expr + ")" + join, ir, True)[0]
    derived = "SELECT p.pid,sum(x.v) FROM products p JOIN (SELECT {} AS product_no, sum(amount) AS v FROM orders GROUP BY {}) x ON x.product_no=p.pid GROUP BY p.pid"
    assert server._validate_sql_ontology(derived.format("pid", "pid"), ir, True)[0]
    assert not server._validate_sql_ontology(derived.format("id", "id"), ir, True)[0]


def test_scalar_measure_rejects_unrelated_join_and_filter():
    metrics = base.sales_ir()["metric_layers"]["atomic"]
    sql = "SELECT sum(o.amount) FROM orders o JOIN production p ON p.pid=o.pid WHERE o.state='done'"
    assert qe.contract_problem(sql, metrics)
    assert qe.contract_problem(sql + " AND p.id=1", metrics)


def test_scoped_role_key_needs_the_same_live_row_constraint():
    ir = base.sales_ir()
    ir["links"][0]["evidence"].update(
        role_keys=[{"child_key": "other_pid", "parent_key": "pid"}],
        valid_rows={"state": "support", "rule": "soft_delete", "column": "del", "live_values": [0]},
    )
    sql = "SELECT o.id FROM orders o JOIN products p ON o.other_pid=p.pid"
    assert not server._validate_sql_ontology(sql, ir, strict=True)[0]
    assert server._validate_sql_ontology(sql + " WHERE p.del=0", ir, strict=True)[0]


def test_governance_exposes_only_validation_hints(shop, monkeypatch):
    client, _ = shop
    path = "/api/governance"
    malformed = client.post(path, json={"op": "profile", "table": "orders", "column": "absent"})
    assert malformed.status_code == 400 and malformed.get_json()["error"] == "字段不在当前数据表"
    assert (
        "SELECT" in client.post(path, json={"op": "lineage", "sql": "DELETE FROM orders"}).get_json()["error"]
    )

    def broken(*args, **kwargs):
        raise ValueError("底层驱动消息：内部路径或查询参数")

    monkeypatch.setattr(gov.Registry, "items", broken)
    response = client.get(path)
    assert response.status_code == 400
    assert response.get_json()["error"] == "无法处理治理请求，请核对输入和数据源配置"
