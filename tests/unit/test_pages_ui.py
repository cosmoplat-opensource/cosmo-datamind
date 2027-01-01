"""评审、引擎设置、可视化、元数据覆盖、术语页面(DR-256)。"""
import pathlib
import re
import shutil
import subprocess

import pytest

import server
from tests.patching import patch_everywhere

ROOT = pathlib.Path(__file__).resolve().parents[2]
CJK = re.compile(r"[　-〿一-鿿＀-￯]")
PAGES = ("review", "enginecfg", "viz", "ontquality", "library", "glossary", "quality", "build", "conn", "sqldev", "sparql", "jobs", "claw", "metrics", "graph", "watch")


@pytest.mark.parametrize("case", [
    "review_page_is_english", "engine_settings_are_english_and_keep_typed_values", "coverage_lists_relations_without_a_mapping",
    "first_chart_is_drawn_without_interrupting_the_user", "glossary_types_follow_the_language", "quality_page_is_english",
    "pages_explain_missing_ontology_and_failed_reads", "example_questions_come_from_the_metrics_of_the_ontology",
    "csv_export_quotes_values_and_neutralises_formulas", "metrics_can_be_searched_and_filtered_by_status", "query_pages_are_english",
    "empty_alert_page_offers_examples_that_only_fill_the_form", "object_record_opens_in_the_page_and_escapes_data", "answer_tools_offer_only_charts_that_fit_and_questions_not_asked_yet", "metric_alerts_show_the_threshold_and_the_current_value_separately",
    "sparql_page_never_fills_over_what_the_user_is_typing"])
def test_page_behaviour(case):
    node = shutil.which("node")
    if not node:
        pytest.skip("未安装 node")
    result = subprocess.run([node, str(ROOT / "tests/frontend/pages-ui.cjs"), case], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr or result.stdout


@pytest.mark.parametrize("page", PAGES)
def test_static_text_of_the_page_has_an_entry_in_the_dictionary(page):
    index = (ROOT / "ui/index.html").read_text(encoding="utf-8")
    start = index.index(f'<div class="page" id="p_{page}">')
    markup = index[start:index.index('<div class="page"', start + 10)]
    for tag, text in re.findall(r"<([^<>]+)>([^<>]*)", markup):
        assert not CJK.search(text) or "data-i18n=" in tag, text
        for attr in ("title", "aria-label", "placeholder"):
            if re.search(rf'(?<![-\w]){attr}="[^"]*[一-鿿]', tag):
                assert f"data-i18n-{attr}=" in tag, tag


def test_coverage_names_the_relations_without_a_standard_mapping(monkeypatch):
    graph = {"nodes": [{"id": "a", "name": "订单", "definition": "d"}, {"id": "b", "name": "客户"}],
             "edges": [{"s": "a", "t": "b", "verb": "属于", "grounding_status": "unmapped"},
                       {"s": "b", "t": "a", "verb": "下单", "grounding_status": "mapped"},
                       {"s": "a", "t": "missing", "grounding_status": "unmapped"}]}
    patch_everywhere(monkeypatch, "load_ir_edited", lambda key: {"k": 1})
    patch_everywhere(monkeypatch, "ir_to_graph", lambda key, ir: graph)
    data = server.app.test_client().get("/api/ont/completeness/x").get_json()
    assert data["relation_gaps"] == [{"source": "订单", "target": "客户", "verb": "属于"}, {"source": "订单", "target": "missing", "verb": ""}]
    assert data["relations"]["grounded"] == 1 and data["gaps"] == ["客户"]


@pytest.mark.parametrize("name", ["robotics-task-app", "robotics-build"])
def test_robotics_entry_pages_take_their_text_from_the_dictionary(name):
    """一进页面就看得到的机器人入口:文字都走词典,键在中英文里都有(DR-261)。"""
    source = (ROOT / "ui/modules" / f"{name}.js").read_text(encoding="utf-8")
    code = re.sub(r"(?m)^\s*//.*$", "", re.sub(r"/\*[\s\S]*?\*/", "", source))
    assert not CJK.search(code), re.findall(r".{0,20}[一-鿿]+", code)[:3]
    words = (ROOT / "ui/modules/i18n.js").read_text(encoding="utf-8")
    keys = set(re.findall(r"tx\('([\w.]+)'", code)) | set(re.findall(r'data-i18n(?:-[\w-]+)?="([\w.]+)"', code))
    assert keys and not [key for key in keys if words.count(f"'{key}':") != 2]


def test_ontology_detail_and_graph_views_are_english():
    result = subprocess.run([shutil.which("node") or "node", str(ROOT / "tests/frontend/robotics-english.cjs")], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
