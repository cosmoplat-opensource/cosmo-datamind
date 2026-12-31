# -*- coding: utf-8 -*-
"""跨表维度(DR-203):指标沿已验证的多对一关系按关联对象分组或排名,不放大行数。"""
import sqlite3

import pytest

import metric_contract as mc
import server
from tests.patching import patch_everywhere


def _rel(source, target, child, parent, role=""):
    rel = {"source_concept": source, "target_concept": target, "status": "verified",
           "evidence": {"child_key": child, "parent_key": parent}}
    return {**rel, "role": role} if role else rel


def _ir(*extra):
    sales = {"id": "s", "name": "销售额", "table": "orders", "unit": "元", "time": {"col": "day", "grain": "month"},
             "measure": {"col": "amount", "agg": "sum"}}
    return {
        "objects": [{"id": "orders", "cn": "订单表", "table": "orders"},
                    {"id": "customer", "cn": "客户表", "table": "customer"},
                    {"id": "region", "cn": "大区", "table": "region",
                     "attrs": [{"col": "label", "role": "name"}]},
                    {"id": "refunds", "cn": "退款", "table": "refunds"}],
        "relations": [_rel("orders", "customer", "cust", "id"), _rel("customer", "region", "region", "code"),
                      _rel("refunds", "orders", "order_id", "id"), *extra],
        "metric_layers": {"atomic": [sales]},
    }


@pytest.fixture
def shop(tmp_path, monkeypatch):
    db = str(tmp_path / "shop.db")
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE orders(id, day, cust, payer, amount);
            CREATE TABLE customer(id, cust_name, region);
            CREATE TABLE region(code, label);
            CREATE TABLE refunds(id, order_id, amount);
            INSERT INTO customer VALUES (1, '同名', 'E'), (2, '同名', 'W'), (3, '乙', 'E');
            INSERT INTO region VALUES ('E', '东区'), ('W', '西区');
            INSERT INTO orders VALUES (1, '2026-01-01', 1, 1, 10), (2, '2026-01-02', 2, 1, 20),
                                      (3, '2026-02-01', 3, 3, 30), (4, '2026-02-02', 9, 3, 5);
        """)
    patch_everywhere(monkeypatch, "DB", db)
    monkeypatch.setattr(server, "_qa_db", lambda: db)
    server._COLS_CACHE.clear()
    return db


def _sales(ir):
    return next(c for _raw, c in mc.registered(ir) if c["name"] == "销售额")


def test_paths_follow_many_to_one_relations_up_to_two_hops():
    ir = _ir()
    paths = mc.dimension_paths(_sales(ir), ir)
    assert paths["customer"]["path"] == [{"table": "customer", "child_key": "cust", "parent_key": "id"}]
    assert [step["table"] for step in paths["region"]["path"]] == ["customer", "region"]
    assert paths["refunds"]["problem"] == "fan_out"
    assert mc.dimension_paths(_sales(ir), ir, hops=1).keys() == {"customer", "refunds"}
    assert mc.dimension_paths({"table": "absent"}, ir) == {}
    twice = _ir(_rel("orders", "customer", "payer", "id", "付款方"))
    assert mc.dimension_paths(_sales(twice), twice)["customer"]["problem"] == "ambiguous"
    for entry, reason in ((paths["refunds"], "放大行数"), (mc.dimension_paths(_sales(twice), twice)["customer"], "多条关系"),
                          (None, "没有可用的关系路径")):
        with pytest.raises(ValueError, match=reason):
            mc.joined_dimension(entry, "x", "维度")
    with pytest.raises(ValueError, match="不合法"):
        mc.joined_dimension(paths["customer"], "a b;", "客户")


def test_grouping_keeps_totals_and_separates_members_with_the_same_name(shop):
    ir = _ir()
    sales, paths = _sales(ir), mc.dimension_paths(_sales(ir), ir)
    by_customer = mc.joined_dimension(paths["customer"], "cust_name", "客户")
    by_region = mc.joined_dimension(paths["region"], "label", "大区")
    assert mc.dimension_problems(shop, sales, [by_customer, by_region, "day"]) == []
    with sqlite3.connect(shop) as con:
        rows = con.execute(mc.compile_sql(sales, dimensions=[by_customer])).fetchall()
        assert sorted(rows, key=str) == sorted([("同名", 10), ("同名", 20), ("乙", 30), (None, 5)], key=str)
        ranked = con.execute(mc.compile_sql(sales, dimensions=[by_region], rank="asc", limit=2)).fetchall()
        assert ranked == [(None, 5), ("西区", 20)]
        monthly = con.execute(mc.compile_sql(sales, grain="month", dimensions=[by_region], rank="desc")).fetchall()
        assert sum(r[2] for r in monthly) == 65
    for rank, limit in (("up", None), (None, 0), (None, True), (None, 1001)):
        with pytest.raises(ValueError, match="排序方向"):
            mc.compile_sql(sales, dimensions=[by_region], rank=rank, limit=limit)


def test_catalog_checks_reject_duplicate_parent_keys_and_missing_columns(shop):
    ir = _ir()
    sales, paths = _sales(ir), mc.dimension_paths(_sales(ir), ir)
    with sqlite3.connect(shop) as con:
        con.execute("INSERT INTO region VALUES ('E', '东区二')")
    region = mc.joined_dimension(paths["region"], "label", "大区")
    assert mc.dimension_problems(shop, sales, [region]) == ["region.code 有重复值,按「大区」分组会重复计数"]
    assert mc.dimension_problems(shop, sales, [mc.joined_dimension(paths["region"], "nope", "大区")]) == [
        "列不存在:region.nope"]
    broken = {**paths["customer"], "path": [{**paths["customer"]["path"][0], "child_key": "gone"}]}
    assert mc.dimension_problems(shop, sales, [mc.joined_dimension(broken, "cust_name", "客户")]) == [
        "列不存在:orders.gone"]
    assert mc.dimension_problems(shop, sales, ["day"]) == []
    assert mc.dimension_problems(shop + ".absent/x", sales, [region])[0].startswith("打开数据库失败")


def test_offline_plan_groups_or_explains_why_it_cannot(shop):
    ir = _ir()
    plan = server.fallback_plan("各客户的销售额排名", ir)
    assert [a["title"] for a in plan["analyses"]] == ["客户销售额排名"]
    assert plan["analyses"][0]["rows_are"] == "客户" and plan["analyses"][0]["chart"]["x"] == "客户"
    assert [a["title"] for a in server.fallback_plan("按大区和客户的销售额", ir)["analyses"]] == ["大区、客户销售额"]
    assert server.fallback_plan("销售额前3名的大区", ir)["analyses"][0]["sql"].endswith("LIMIT 3")
    assert "放大行数" in server.fallback_plan("按退款统计销售额", ir)["unavailable"]
    assert "未覆盖" in server.fallback_plan("各客户上月的销售额", ir)["unavailable"]
    assert "未覆盖" in server.fallback_plan("各客户的销售额前0名", ir)["unavailable"]
    # 维度表不在所选范围内时不按它分组
    assert not server.fallback_plan("各客户的销售额", ir, focus_tables=["orders"])["analyses"]
    twice = _ir(_rel("orders", "customer", "payer", "id", "付款方"))
    assert "多条关系" in server.fallback_plan("各客户的销售额", twice)["unavailable"]
    with sqlite3.connect(shop) as con:
        con.execute("INSERT INTO region VALUES ('E', '东区二')")
    assert "重复计数" in server.fallback_plan("各大区的销售额", ir)["unavailable"]
    ir["metric_layers"]["atomic"][0]["measure"]["col"] = "missing"
    assert "无法计算" in server.fallback_plan("各客户的销售额", ir)["unavailable"]


def test_label_column_prefers_declared_names_then_falls_back_to_the_key(shop):
    with sqlite3.connect(shop) as con:
        con.execute("CREATE TABLE plant(pid, kind)")
    assert server._dimension_label({"cn": "大区", "attrs": [{"col": "label", "role": "name"}]}, "region") == ("label", "大区")
    assert server._dimension_label({"attrs": [{"col": "kind", "cn": "工厂名称"}]}, "plant") == ("kind", "plant")
    assert server._dimension_label({"cn": "客户表"}, "customer") == ("cust_name", "客户")
    assert server._dimension_label({}, "plant") == ("", "plant")
    ir = _ir()
    ir["objects"].append({"id": "plant", "cn": "工厂", "table": "plant"})
    ir["relations"].append(_rel("orders", "plant", "payer", "pid"))
    assert '"pid" AS "__d0"' in server.fallback_plan("各工厂的销售额", ir)["analyses"][0]["sql"]


def test_partial_groups_are_named_by_what_the_rows_are():
    plan = {"analyses": [{"sql": "q", "measures": {"毛利率": "m"}, "rows_are": "客户"}]}
    status = server._contract_status("各客户毛利率", plan, [{"sql": "q", "data": {"rows": [{"m": 1}, {"m": None}]}}], {})
    assert status["computed"] == ["部分客户毛利率"] and status["state"] == "partial"
