# -*- coding: utf-8 -*-
"""概念画像(DR-055):确定性聚合与可回放检索。"""
import concept_profile as CP

IR = {
    "objects": [
        {"id": "order", "name": "fact_sales_order", "cn": "销售订单", "table": "fact_sales_order", "kind": "event",
         "definition": "记录客户购买承诺的业务单据", "aliases": ["订单"],
         "attrs": [{"col": "amount", "cn": "金额"}, {"col": "cust_id", "cn": "客户编号"}]},
        {"id": "customer", "name": "dim_customer", "cn": "客户", "table": "dim_customer", "kind": "object",
         "attrs": [{"col": "region", "cn": "区域"}]},
        {"id": "island", "name": "audit_log", "cn": "审计日志", "table": "audit_log"},
    ],
    "links": [{"source": "order", "target": "customer", "verb": "归属", "status": "verified"},
              {"source": "island", "target": "customer", "verb": "记录", "status": "candidate"}],
    "metric_layers": {"atomic": [{"name": "销售金额", "table": "fact_sales_order", "status": "certified",
                                  "measure": {"col": "amount", "agg": "sum"}, "value_col": "amount"}]},
}


def test_build_is_deterministic_and_only_uses_strong_relations():
    a, b = CP.build(IR), CP.build(IR)
    assert a == b
    order = next(p for p in a if p["key"] == "order")
    assert order["relations"] == [{"object": "customer", "cn": "客户", "verb": "归属", "direction": "out", "status": "verified"}]
    customer = next(p for p in a if p["key"] == "customer")
    assert [r["object"] for r in customer["relations"]] == ["order"]      # candidate 边不进画像
    assert order["metrics"][0]["caliber"].startswith("SUM(amount)")


def test_search_ranks_name_hits_above_column_hits_and_is_stable():
    profiles = CP.build(IR)
    hits = CP.search(profiles, "各区域的订单金额是多少")
    assert [h["key"] for h in hits] == ["order", "customer"]
    assert hits[0]["score"] > hits[1]["score"] and "订单" in hits[0]["hits"]
    assert CP.search(profiles, "") == []


def test_render_contains_relations_and_metrics():
    text = CP.render(CP.build(IR)[2])
    assert "销售订单 归属 客户[verified]" in text and "销售金额[certified]" in text


def test_profile_matches_metric_relation_and_definition_independently():
    ir = dict(
        IR,
        links=IR["links"] + [{"source": "missing", "target": "customer", "status": "verified"}],
        metric_layers={"atomic": IR["metric_layers"]["atomic"] + [{}, None]},
    )
    hits = CP.search(CP.build(ir), "销售金额 客户 购买承诺")
    order = next(item for item in hits if item["key"] == "order")
    assert {"销售金额", "客户", "购买承诺"} <= set(order["hits"])


def test_profile_language_preserves_business_text():
    profile = CP.build(IR)[2]
    zh = """对象 销售订单(fact_sales_order,表 fact_sales_order)
别名:订单
定义:记录客户购买承诺的业务单据
属性:金额(amount)、客户编号(cust_id)
关系:销售订单 归属 客户[verified]
指标:销售金额[certified] SUM(amount) · 汇总:可以相加"""
    assert CP.render(profile) == CP.render(profile, lang="fr") == zh
    assert CP.render(profile, lang="en") == """Object 销售订单(fact_sales_order, table fact_sales_order)
Aliases: 订单
Definition: 记录客户购买承诺的业务单据
Columns: 金额(amount), 客户编号(cust_id)
Relations: 销售订单 归属 客户[verified]
Metrics: 销售金额[certified] SUM(amount) · 汇总:可以相加"""


def test_profile_language_on_both_routes(monkeypatch):
    from flask import Flask

    import bp_agents
    import bp_semantic

    app = Flask(__name__)
    app.register_blueprint(bp_agents.bp_agents)
    app.register_blueprint(bp_semantic.bp_semantic)
    monkeypatch.setitem(bp_semantic._deps, "load_graph", lambda key: IR)
    monkeypatch.setattr(bp_agents, "_graph_options", lambda: [{"id": "demo"}])
    monkeypatch.setattr(bp_agents, "_brief", lambda agent: ("", IR))
    monkeypatch.setitem(bp_agents._DEPS, "list_docs", lambda: [])
    monkeypatch.setitem(bp_agents._DEPS, "read_doc", lambda name: "")
    client = app.test_client()
    for path in ("/api/ont/profile", "/api/knowledge/search"):
        def result(lang, path=path):
            data = client.get(path, query_string={"graph": "demo", "q": "销售订单", **lang}).get_json()
            return data["rendered"] if isinstance(data["rendered"], str) else data["rendered"][0]

        assert result({}) == result({"lang": "invalid"})
        assert "对象 销售订单" in result({})
        assert "Object 销售订单" in result({"lang": "en"})
