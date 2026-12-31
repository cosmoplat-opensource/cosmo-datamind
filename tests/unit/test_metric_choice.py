# -*- coding: utf-8 -*-
"""问数前的口径确认(DR-204):本体登记了可选口径或统计范围、问题没说清时先问,回复合进上一问。"""
import sqlite3

import pytest

import metric_choice as choice
import server
from tests.patching import patch_everywhere

DELIVERED = {"name": "已交付订单", "synonyms": ["已交付"], "filters": [{"col": "status", "op": "=", "value": "done"}]}
ALL = {"name": "全部订单", "synonyms": ["全部"], "filters": []}


def _ir(default_sales=True):
    base = {"table": "orders", "time": {"col": "day", "grain": "month"}}
    margin = {**base, "unit": "%", "family": "毛利率", "scopes": [ALL, DELIVERED]}
    return {
        "objects": [{"id": "orders", "table": "orders"}, {"id": "line", "cn": "产品线", "table": "line"}],
        "relations": [{"source_concept": "orders", "target_concept": "line", "status": "verified",
                       "evidence": {"child_key": "line_id", "parent_key": "id"}}],
        "metric_layers": {"atomic": [
            {**base, "id": "s", "name": "销售额", "unit": "元", "measure": {"col": "amount", "agg": "sum"},
             "scopes": [{**ALL, "default": default_sales}, DELIVERED]},
            {**base, "id": "p", "name": "毛利", "measure": {"col": "actual", "agg": "sum"}},
            {**margin, "id": "a", "name": "实际毛利率",
             "measure": {"col": "actual", "agg": "ratio", "denominator": "amount", "basis": "订单"}},
            {**margin, "id": "b", "name": "标准毛利率",
             "measure": {"col": "standard", "agg": "ratio", "denominator": "amount", "basis": "订单"}},
            {**base, "id": "x", "name": "坏范围", "measure": {"col": "amount", "agg": "sum"},
             "scopes": [{"name": "坏", "default": True, "filters": [{"col": "a b", "op": "="}]}, {"bad": 1}]},
        ]},
    }


@pytest.fixture
def shop(tmp_path, monkeypatch):
    db = str(tmp_path / "shop.db")
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE orders(day, line_id, status, amount, actual, standard);
            CREATE TABLE line(id, line_name);
            INSERT INTO line VALUES (1, '甲线'), (2, '乙线');
            INSERT INTO orders VALUES ('2025-01-01', 1, 'done', 100, 20, 30), ('2025-02-01', 1, 'open', 100, 10, 30),
                                      ('2025-03-01', 2, 'done', 50, 5, 10), ('2026-01-01', 2, 'done', 999, 1, 1);
        """)
    patch_everywhere(monkeypatch, "DB", db)
    monkeypatch.setattr(server, "_qa_db", lambda: db)
    server._COLS_CACHE.clear()
    return db


def test_needs_ask_for_unchosen_variants_and_ranges_only():
    ir = _ir()
    q = "2025年各产品线的销售额和毛利率"
    assert choice.needs(q, ir) == [{"kind": "family", "term": "毛利率", "options": ["实际毛利率", "标准毛利率"]},
                                   {"kind": "scope", "term": "统计范围", "options": ["全部订单", "已交付订单"]}]
    assert choice.prompt(choice.needs(q, ir), q) == (
        "请确认2025年统计口径，选择实际毛利率或标准毛利率、全部订单或已交付订单。可直接回复“实际毛利率，已交付订单”。")
    assert choice.needs("各产品线已交付的实际毛利率", ir) == []
    assert choice.needs("各产品线的标准毛利率", ir)[0]["kind"] == "scope"
    assert choice.needs("各产品线已交付订单的毛利率", ir)[0]["kind"] == "family"
    assert choice.needs("各产品线的销售额", ir) == []                       # 有默认范围,不问
    assert choice.needs("各产品线的销售额", _ir(default_sales=False))[0]["kind"] == "scope"
    assert choice.needs("毛利是多少", ir) == []                             # 「毛利」不是「毛利率」
    assert choice.needs("", None) == []


def test_followup_merges_a_reply_and_ignores_anything_else():
    ir = _ir()
    q = "2025年各产品线的销售额和毛利率是多少？"
    assert choice.followup(q, "已交付订单，实际毛利率", ir) == "2025年各产品线的销售额和实际毛利率是多少，已交付订单"
    assert choice.followup(q, "按标准、全部", ir) == "2025年各产品线的销售额和标准毛利率是多少，全部订单"
    assert choice.followup(q, "只看已交付", ir) == "2025年各产品线的销售额和毛利率是多少，已交付订单"
    assert choice.followup(q, "看看2024年", ir) == ""
    assert choice.followup(q, "实际毛利率和库存", ir) == ""
    assert choice.followup("各产品线的销售额", "实际", ir) == ""


def test_scoped_contracts_add_the_chosen_filters():
    ir = _ir()
    pairs = [(raw, c) for raw, c in server.metric_contract.registered(ir) if c["name"] in ("销售额", "实际毛利率")]
    scoped, words, bad = choice.scoped("各产品线已交付的销售额和实际毛利率", pairs, ir)
    assert bad == []
    assert words == ["已交付"]
    assert [(c["scope"], c["filters"]) for c in scoped] == [("已交付订单", DELIVERED["filters"])] * 2
    default, words, _bad = choice.scoped("各产品线的销售额", pairs[:1], ir)
    assert words == [] and default[0]["scope"] == "全部订单" and default[0]["filters"] == []
    broken = [(raw, c) for raw, c in server.metric_contract.registered(ir) if c["name"] == "坏范围"]
    out, _words, bad = choice.scoped("坏范围合计", broken, ir)
    assert out == [] and len(bad) == 1 and bad[0].startswith("「坏范围」")


def test_direct_plan_asks_and_the_reply_is_answered_from_contracts(shop, monkeypatch):
    ir = _ir()
    asked = server._direct_plan("2025年各产品线的销售额和毛利率", ir)
    assert asked["analyses"] == [] and asked["choices"] == ["实际毛利率", "标准毛利率", "全部订单", "已交付订单"]
    merged, note = server._carryover("已交付，实际", [{"q": "2025年各产品线的销售额和毛利率"}], ir)
    assert merged == "2025年各产品线的销售额和实际毛利率，已交付订单" and note == "指标口径与统计范围"
    plan = server.fallback_plan(merged, ir)
    [analysis] = plan["analyses"]
    assert analysis["title"] == "2025年已交付订单 · 产品线销售额、实际毛利率"
    assert analysis["chart"]["y"] == ["销售额_元", "实际毛利率_pct"]
    assert analysis["contracts"] == ["s", "a"] and analysis["scope"] == "2025年、已交付订单"
    with sqlite3.connect(shop) as con:
        assert sorted(con.execute(analysis["sql"]).fetchall()) == [("乙线", 50, 10.0), ("甲线", 100, 20.0)]
    monthly = server.fallback_plan("按月统计已交付订单的销售额", ir)["analyses"][0]
    assert monthly["title"] == "已交付订单月度销售额" and "'done'" in monthly["sql"]
    assert "未覆盖" in server.fallback_plan("2025年各产品线已交付订单的销售额，前天", ir)["unavailable"]
    assert "起点晚于终点" in server.fallback_plan("2026年至2025年各产品线的销售额", ir)["unavailable"]
    assert "不合法" in server.fallback_plan("各产品线的坏范围", ir)["unavailable"]
    assert "不合法" in server.fallback_plan("按月统计坏范围", ir)["unavailable"]
    untimed = _ir()
    untimed["metric_layers"]["atomic"][0].pop("time")
    assert "未登记时间列" in server.fallback_plan("2025年各产品线的销售额", untimed)["unavailable"]


def test_a_default_range_is_disclosed_and_a_stated_one_is_not(shop):
    ir = _ir()
    [grouped] = server.fallback_plan("2025年各产品线的销售额", ir)["analyses"]
    assert grouped["title"] == "2025年 · 产品线销售额（默认范围：全部订单）" and grouped["scope"] == "2025年、全部订单（默认范围）"
    [monthly] = server.fallback_plan("按月统计销售额", ir)["analyses"]
    assert monthly["title"] == "月度销售额（默认范围：全部订单）" and monthly["scope"] == "全部订单（默认范围）"
    card = server._compiled_cards(ir, [{"sql": "q", **{k: monthly[k] for k in ("contracts", "scope")}}])[0]
    assert card["caliber"].endswith("。统计范围：全部订单（默认范围）。")
    [said] = server.fallback_plan("按月统计全部订单的销售额", ir)["analyses"]
    assert said["title"] == "全部订单月度销售额" and said["scope"] == "全部订单"
    [plain] = server.fallback_plan("按月统计毛利", ir)["analyses"]         # 没有登记范围的指标,标题照旧
    assert plain["title"] == "月度毛利" and plain["scope"] == ""
    assert choice.scope_texts([{"scope": "All orders"}], english=True) == (
        "", " (default scope: All orders)", "All orders (default)")


def test_rule_cards_come_from_the_compiled_contracts():
    ir = _ir()
    results = [{"sql": "q", "contracts": ["s", "a", "missing"], "scope": "已交付订单"}, {"sql": "q2", "unverified": True,
                                                                                    "contracts": ["b"]}]
    cards = server._compiled_cards(ir, results)
    assert [(c["name"], c["col"]) for c in cards] == [("销售额", "amount"), ("实际毛利率", "actual")]
    assert cards[0]["caliber"].endswith("。统计范围：已交付订单。")
    assert server._compiled_cards(ir, [{"sql": "q"}]) is None
    assert server._compiled_from({"sql": "a", "contracts": ["s"], "scope": ""}, "a") == {"contracts": ["s"], "scope": ""}
    assert server._compiled_from({"sql": "a", "contracts": ["s"]}, "b") == {}


def test_members_blocked_by_quality_rules_and_merge_mismatches(shop, monkeypatch):
    ir = _ir()
    ir["metric_layers"]["atomic"][0]["synonyms"] = ["额"]                  # 单字叫法不参与匹配
    assert [c["name"] for _r, c in choice.asked("各产品线的额和销售额", ir)] == ["销售额"]

    class Strict:
        def blocking(self, **_kw):
            return "数据质量规则未通过。"

    monkeypatch.setattr(server, "_governance", lambda: Strict())
    plan = server._grouped_plan("各产品线已交付订单的销售额和实际毛利率", ir, set())
    assert plan == {"analyses": [], "unavailable": "数据质量规则未通过。"}
    sales, margin = [c for _r, c in server.metric_contract.registered(ir) if c["name"] in ("销售额", "实际毛利率")]
    with pytest.raises(ValueError, match="不能合并查询"):
        server.metric_contract.compile_sql(sales, also=[{**margin, "filters": [{"col": "status", "op": "=", "value": 1}]}])


def test_catalog_check_reports_unreadable_databases(tmp_path):
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not a database" * 100)
    entry = {"path": [{"table": "line", "child_key": "line_id", "parent_key": "id"}]}
    dim = server.metric_contract.joined_dimension(entry, "line_name", "产品线")
    problems = server.metric_contract.dimension_problems(str(broken), {"table": "orders"}, [dim])
    assert problems and problems[0].startswith("读取表结构失败")
