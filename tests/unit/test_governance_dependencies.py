"""Distinct paths for physical fields, governance assets and named measures."""

import pytest

import governance_model as model
from tests.unit import test_governance as base
from tests.unit.test_governance_cycle import approve

shop = base.shop


def test_diamond_dependencies_and_cycles_stop_at_known_fields():
    ir = base.sales_ir()
    amount = ir["metric_layers"]["atomic"][0]
    first = {"name": "地区金额", "inputs": [amount["name"], "orders.region", {}, None]}
    second = {"name": "产品金额", "inputs": [{"name": amount["name"]}, "组合金额"]}
    hit = {"name": "组合金额", "inputs": ["地区金额", "产品金额", "未登记指标"]}
    ir["metric_layers"]["derived"] = [hit, first, second]
    info = model.metric_upstream(ir, hit, [])
    assert info["upstream_fields"] == ["orders.amount", "orders.region", "orders.state"]
    assert info["unresolved_inputs"] == ["未登记指标", "组合金额"]
    assert ["组合金额", "地区金额", "orders.region"] in info["metric_paths"]
    assert [r["name"] for r in model.impacts([], "orders.region", ir)] == ["地区金额", "组合金额", "产品金额"]


def test_physical_cycle_and_retired_record(shop):
    a = approve(shop[0], sql="SELECT margin AS amount FROM orders")
    b = approve(shop[0], column="margin", sql="SELECT amount AS margin FROM orders")
    assert model.upstream([a, b], {"orders.amount"}) == {
        "orders.amount": ["orders.amount"],
        "orders.margin": ["orders.amount", "orders.margin"],
    }
    assert [r["id"] for r in model.impacts([a, dict(b, state="retired")], "orders.amount", {})] == [a["id"]]


@pytest.mark.parametrize(
    "declared,expected", [("TEXT", "文本"), ("VARCHAR", "文本"), ("DATE", "日期"), ("BLOB", "")]
)
def test_candidate_never_inherits_units_from_filter_columns(declared, expected):
    ir = base.sales_ir()
    ir["concepts"] = [
        {"table": "orders", "column": "state", "name": "交付状态"},
        {"table": "orders", "column": "region", "name": "经营区域"},
    ]
    c = model.cde_candidate({"table": "orders", "column": "state", "type": declared}, ir)
    assert c["unit"] == "" and c["data_type"] == expected
    assert any("交付状态" in v for v in c["reasons"])
    assert all("经营区域" not in v for v in c["reasons"])


def test_only_published_in_scope_dependencies_are_drawn(shop):
    item = approve(
        shop[0],
        name="订单金额",
        aliases=["额"],
        scope_column="state",
        scope_value="done",
        sql="select line_amount as amount from external_lines",
    )
    rows = model.glossary([dict(item, aliases=["", "订单额"])])
    assert [r["cn"] for r in rows] == ["订单金额", "订单额"]
    result = model.resolve([item], "订单金额", ["orders", "products"], ["products"])
    assert result["items"] == [] and not result["required"]
    assert model.resolve([item], "额", ["orders"])["items"] == []
    broken = dict(item, check={"state": "error"})
    assert not model.evidence([broken], {"orders": ["amount", "state"], "external_lines": ["line_amount"]})
    overlay = model.layers([item, dict(item, id="unused", state="draft")], {"orders"})
    assert "unused" not in str(overlay)
    edges = [e for e in overlay["edges"] if e["relation_kind"] == "lineage"]
    assert any(e["s"].endswith("orders.state") and e["verb"] == "条件" for e in edges)
    assert not any("external_lines" in e["s"] for e in edges)
