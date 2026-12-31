# -*- coding: utf-8 -*-
"""深度问数的本体约束说明必须区分规划候选与 SQL 执行事实。"""
import re
from pathlib import Path

import server
from ui_source_limits import INDEX_HTML_MAX_LINES
from tests.ui_page import page_source


ROOT = Path(__file__).resolve().parents[2]
UI = page_source()
I18N = (ROOT / "ui" / "modules" / "i18n.js").read_text(encoding="utf-8")
MODULE = (ROOT / "ui" / "modules" / "qa-anchor.js").read_text(encoding="utf-8")
STYLE = (ROOT / "ui" / "styles" / "qa-anchor.css").read_text(encoding="utf-8")


def _anchor():
    return {
        "ontology": {"objects": 108, "relations": 20, "names": ["示例企业数据本体"]},
        "objects": [
            {"table": "fact_sales", "cn": "销售事实", "reason": "关键词命中", "hits": ["销售"]},
            {"table": "dim_region", "cn": "区域", "reason": "沿本体关系召回"},
            {"table": "dim_product", "cn": "产品", "reason": "沿本体关系召回"},
        ],
        "relations": [
            {"s": "fact_sales", "t": "dim_region", "key": "fact_sales.region_id = dim_region.region_id"},
            {"s": "fact_sales", "t": "dim_product", "key": "fact_sales.product_id = dim_product.product_id"},
        ],
    }


def test_backend_explanation_uses_successful_sql_not_relation_candidates():
    anchor = _anchor()
    explanation = server._qa_anchor_explanation(anchor, [{
        "sql": "SELECT month, SUM(amount) FROM fact_sales GROUP BY month"}])
    assert explanation["phase"] == "complete"
    assert explanation["used_tables"] == ["fact_sales"]
    assert explanation["sql_join_count"] == 0
    assert explanation["relation_candidate_count"] == 2
    assert explanation["context_only_tables"] == ["dim_region", "dim_product"]


def test_backend_explanation_counts_real_join_keywords_and_deduplicates_tables():
    anchor = _anchor()
    explanation = server._qa_anchor_explanation(anchor, [{
        "sql": "SELECT * FROM fact_sales f JOIN dim_region r ON f.region_id=r.region_id"}, {
        "sql": "SELECT COUNT(*) FROM fact_sales"}])
    assert explanation["used_tables"] == ["fact_sales", "dim_region"]
    assert explanation["sql_join_count"] == 1
    assert explanation["result_sql_count"] == 2


def test_ui_module_load_order_and_plain_language_information_architecture():
    assert re.search(r'/assets/styles/qa-anchor\.css\?v=\d+"', UI)
    entry = UI[:UI.index("const $=s=>")]
    assert re.search(r'<script src="/assets/modules/qa-anchor\.js\?v=\d+"></script>', entry)
    for text in ("查询使用的数据表", "候选表的选择依据", "按匹配方式分组",
                 "查询未使用 JOIN 子句", "查看关系图（技术证据）"):
        assert text in I18N
    assert "function dqAnchorWithResults" in MODULE
    assert "d.anchor=dqAnchorWithResults(d.anchor,d.results)" in UI
    assert ".qa-proof-flow" in STYLE and ".qa-proof-grid" in STYLE


def test_index_keeps_anchor_module_out_of_monolith():
    assert "function dqAnchorHTML" not in UI
    assert len((ROOT / "ui/index.html").read_text(encoding="utf-8").splitlines()) < INDEX_HTML_MAX_LINES


def test_relation_diagram_stays_readable_and_routes_around_boxes():
    """关系图(技术证据)按原尺寸显示、不随窄面板缩小(缩到三成时字只有 4 px),字号不小于 14 px;
    直线会穿过无关对象框时改走弧线,不让读者误以为连到了中间那个框。"""
    fn = MODULE[MODULE.index("function dqAnchorGraph"):MODULE.index("function dqAnchorHTML")]
    assert "max-width:none" in fn and "style=\"width:100%" not in fn
    sizes = [float(x) for x in re.findall(r'font-size="([\d.]+)"', fn)]
    assert sizes and min(sizes) >= 14
    assert "function dqRoute" in MODULE and "dqRoute(" in fn


def test_sql_usage_ignores_literals_comments_and_cte_aliases():
    sql = """WITH src AS (SELECT 'JOIN dim_region' AS note, * FROM "fact_sales")
      SELECT * FROM src s JOIN src b ON s.id=b.id /* JOIN dim_product */ -- FROM fictitious
    """
    explanation = server._qa_anchor_explanation(_anchor(), [{"sql": sql}])
    assert explanation["used_tables"] == ["fact_sales"]
    assert explanation["sql_join_count"] == 1
    assert explanation["context_only_tables"] == ["dim_region", "dim_product"]


def test_sql_usage_keeps_quoted_spaces_and_counts_only_explicit_join_keywords():
    sql = 'SELECT * FROM "订单 表" x, [订单明细] y WHERE x.id=y.id'
    explanation = server._qa_anchor_explanation(_anchor(), [{"sql": sql}])
    assert explanation["used_tables"] == ["订单 表", "订单明细"]
    assert explanation["sql_join_count"] == 0


def test_missing_or_partial_sql_evidence_does_not_prove_nonuse():
    for results in ([], [{}], [{"sql": "SELECT * FROM ("}],
                    [{"sql": "SELECT * FROM fact_sales"}, {"sql": "SELECT * FROM ("}]):
        explanation = server._qa_anchor_explanation(_anchor(), results)
        assert explanation["sql_join_count"] is None
        assert explanation["context_only_tables"] == []
        assert not explanation["usage_complete"]
    assert explanation["used_tables"] == ["fact_sales"]
    assert explanation["result_sql_count"] == 2


def test_main_and_attached_tables_keep_distinct_bindings():
    anchor = {"objects": [{"table": "orders"}, {"table": "up.orders"}]}
    single = server._qa_anchor_explanation(anchor, [{"sql": 'SELECT * FROM "UP"."Orders"'}])
    assert single["used_tables"] == ["up.orders"]
    assert single["context_only_tables"] == ["orders"]
    both = server._qa_anchor_explanation(anchor, [
        {"sql": "SELECT a.id FROM main.orders a JOIN up.orders u ON u.id=a.id"}])
    assert both["used_tables"] == ["orders", "up.orders"]
    assert both["context_only_tables"] == []
    assert both["sql_join_count"] == 1


def test_unused_cte_does_not_supply_tables_or_join_evidence():
    sql = """WITH ignored AS (SELECT * FROM dim_region r JOIN dim_product p ON r.id=p.id),
                  src AS (SELECT * FROM fact_sales)
             SELECT * FROM src"""
    x = server._qa_anchor_explanation(_anchor(), [{"sql": sql}])
    assert x["usage_complete"] and x["used_tables"] == ["fact_sales"]
    assert x["context_only_tables"] == ["dim_region", "dim_product"]
    assert x["sql_join_count"] == 0


def test_term_expansion_explains_which_input_matched(monkeypatch):
    monkeypatch.setattr(server, "_gloss_pairs", lambda: [
        ("sales", "销售"), ("sale", "销售"), ("order", "订单"), ("sales", "销售额")])
    assert server._term_expansions("按订单月份统计销售毛利率") == {
        "sales": "销售", "sale": "销售", "order": "订单"}
    assert server._term_expansions("ORDER 统计") == {"订单": "ORDER"}


def test_join_count_over_several_result_sqls_is_labelled_as_a_total():
    import shutil
    import subprocess
    import pytest
    node = shutil.which("node")
    if not node:
        pytest.skip("node 不可用")
    result = subprocess.run([node, str(ROOT / "tests/frontend/qa-anchor-joins.cjs")], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
