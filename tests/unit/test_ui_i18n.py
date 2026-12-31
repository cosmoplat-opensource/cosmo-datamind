# -*- coding: utf-8 -*-
"""界面中英文切换(DR-207):词典完整、选择会保留、?lang= 可直接打开英文界面。"""
import json
import pathlib
import re
import shutil
import subprocess

import pytest

from tests.unit.ui_source_limits import INDEX_HTML_MAX_LINES

ROOT = pathlib.Path(__file__).resolve().parents[2]
UI = ROOT / "ui"
HARNESS = ROOT / "tests/frontend/i18n-ui.cjs"
CASES = ["main_database_is_named_after_its_file_in_both_languages",
         "action_center_filters_and_prompts_in_both_languages",
         "defaults_follow_the_browser_language", "automated_browsers_keep_the_chinese_default",
         "the_choice_persists_across_page_loads", "url_parameter_overrides_saved_and_browser_language",
         "apply_translates_marked_text_and_attributes", "placeholders_are_filled_and_missing_keys_are_visible",
         "without_a_browser_the_module_loads_in_chinese",
         "evidence_card_uses_the_current_language_and_preserves_data",
         "agent_studio_uses_the_current_language_and_preserves_data",
         "catalog_uses_the_current_language_and_preserves_selection",
         "metric_center_uses_the_current_language_and_preserves_data",
         "result_csv_holds_the_rows_on_the_page_in_both_languages"]
# 首页与问数页的脚本:其中 tx('...') 用到的 key 必须两种语言都有
SCRIPTS = [UI / "index.html", *(UI / "modules").glob("qa-*.js"), UI / "modules/database-scope.js",
           UI / "modules/evidence-card.js", UI / "modules/agent-studio.js", UI / "modules/action-log.js",
           UI / "modules/catalog.js", UI / "modules/metrics.js", UI / "modules/review.js",
           UI / "modules/governance-views.js", UI / "modules/simple.js", UI / "modules/home.js",
           *(UI / f"modules/{n}.js" for n in ("review-page", "engine-settings", "charts", "ontology-coverage", "glossary",
                                            "robotics-assets", "ontology-lifecycle", "governance", "governance-register",
                                            "build-page", "build-skills", "build-prep", "build-references", "build-stream"))]
# 词典 key 形如 'qa.card.view_sql';只认这些命名空间,免得把 CSS 选择器之类当成 key
KEY_LITERAL = re.compile(r"'((?:app|lang|top|rt|side|nav|home|common|qa|studio|action|catalog|metric|graph|simple|claw|review|engine|viz|cover|gloss|lib|gov|quality|build)(?:\.[a-z0-9_]+)+)'")
CJK = re.compile(r"[　-〿一-鿿＀-￯]")


def node():
    path = shutil.which("node")
    if not path:
        pytest.skip("未安装 node")
    return path


@pytest.mark.parametrize("case", CASES)
def test_language_switch_behaviour(case):
    result = subprocess.run([node(), str(HARNESS), case], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr or result.stdout


@pytest.fixture(scope="module")
def dictionaries():
    result = subprocess.run([node(), str(HARNESS), "keys_for_tests"], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_both_languages_have_the_same_keys(dictionaries):
    assert set(dictionaries["zh"]) == set(dictionaries["en"])


def test_every_key_used_in_markup_and_scripts_exists_in_both_languages(dictionaries):
    used = set()
    index = (UI / "index.html").read_text(encoding="utf-8")
    used |= set(re.findall(r'data-i18n(?:-placeholder|-title|-aria-label)?="([^"$]+)"', index))
    simple = (UI / "simple.html").read_text(encoding="utf-8")                  # 简易版页面(DR-249)
    used |= set(re.findall(r'data-i18n(?:-placeholder|-title|-aria-label)?="([^"$]+)"', simple))
    used |= {f"simple.agg_{a}" for a in ("sum", "avg", "max", "min")} | {f"simple.ask_{w}" for w in ("metric", "scope", "period", "by", "words")}
    for path in SCRIPTS:
        used |= {k for k in KEY_LITERAL.findall(path.read_text(encoding="utf-8")) if not k.endswith("_")}
    # 拼接出来的 key(如 'home.kpi.'+l)单独列出
    used |= {f"home.kpi.{k}" for k in ("tables", "rows", "metrics", "objects", "links")}
    used |= {f"qa.state.{k}" for k in ("answered", "partial", "unanswered", "unconfirmed", "awaiting_choice")}
    used |= {f"metric.status.{k}" for k in ("certified", "verified", "candidate", "deprecated", "heuristic")}
    used |= {f"metric.g.check.{k}" for k in ("passed", "failed", "error")}
    used |= {f"metric.layer.{k}" for k in ("atomic", "derived", "composite")}
    used |= {f"metric.col.{k}" for k in ("name", "status", "rule", "table", "value", "unit", "desc")}
    assert len(used) > 80
    for lang in ("zh", "en"):
        assert not used - set(dictionaries[lang]), lang


def test_english_copy_is_plain(dictionaries):
    for key, text in dictionaries["en"].items():
        assert not CJK.search(text), key
        assert "—" not in text and "–" not in text, key


def test_chinese_copy_matches_the_original_markup(dictionaries):
    # 中文界面保持原样:静态标记里的中文就是词典里的中文
    index = (UI / "index.html").read_text(encoding="utf-8") + (UI / "simple.html").read_text(encoding="utf-8")
    for key, text in re.findall(r'data-i18n="([^"$]+)"[^>]*>([^<$]+)<', index):
        assert dictionaries["zh"][key] == text, key


def test_page_loads_the_dictionary_before_other_modules_and_shows_the_toggle():
    index = (UI / "index.html").read_text(encoding="utf-8")
    assert len(index.splitlines()) <= INDEX_HTML_MAX_LINES
    first_module = index.index('<script src="/assets/modules/')
    assert index.index('/assets/modules/i18n.js') == first_module + len('<script src="')
    assert "<script>I18N.apply()</script>" in index
    toggle = re.search(r'<button[^>]*id="lang_toggle"[^>]*>(.*?)</button>', index)
    assert toggle and 'onclick="I18N.toggle()"' in toggle.group(0)
    assert 'data-lang-option="zh"' in toggle.group(1) and 'data-lang-option="en"' in toggle.group(1)
    assert "addEventListener('datamind:langchange'" in index


def test_backend_data_is_not_passed_through_the_dictionary():
    # 表名、本体名、指标名和答案来自后端,只能作为变量填进文字,不能当 key 查词典
    for path in SCRIPTS:
        for arg in re.findall(r"\btx\(\s*([^'\s][^,)]*)", path.read_text(encoding="utf-8")):
            assert arg.startswith(("inp.getAttribute(", "'home.kpi.'", "c.builtin?", "i ?",
                                   "origin===", "bad?", "d.cached?", "coverage.basis===")), (path.name, arg)


def test_translated_scripts_still_parse(tmp_path):
    # 引号写错(单引号字符串里放 ${tx(...)})只会在浏览器里整段脚本失效,这里先用 node 检查语法
    index = (UI / "index.html").read_text(encoding="utf-8")
    start = index.index("<script>const $=")
    inline = tmp_path / "inline.js"
    inline.write_text(index[start + len("<script>"):index.index("</script>", start)], encoding="utf-8")
    for path in (inline, UI / "modules/i18n.js", *SCRIPTS[1:]):
        result = subprocess.run([node(), "--check", str(path)], capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, (path.name, result.stderr)


def test_the_graph_page_follows_the_language():
    # 图谱页(DR-246):静态文字都有词条,脚本里只剩注释是中文,切换语言时按新语言重画当前图谱
    index = (UI / "index.html").read_text(encoding="utf-8")
    page = re.sub(r"<!--.*?-->", "", index[index.index('id="p_graph"'):index.index('id="p_review"')], flags=re.S)
    for tag, text in re.findall(r"<([^<>]+)>([^<>]*)", page):
        assert not re.search(r"[一-鿿]", text) or "data-i18n=" in tag, text
        for attr in ("title", "aria-label"):
            assert not re.search(rf'(?<![-\w]){attr}="[^"]*[一-鿿]', tag) or f"data-i18n-{attr}=" in tag, tag
    for start, end in (("async function graphs(pref)", "// 业务分类"), ("function showNodeDetail(n)", "let CHAT_HIST"),
                       ("async function showEdgeDetail(e)", "function gEdgeOp")):
        code = re.sub(r"(?m)(?:^|\s)//.*$", "", index[index.index(start):index.index(end, index.index(start))])
        assert not re.search(r"[一-鿿]", code), re.findall(r".{0,20}[一-鿿]+", code)[:3]
    assert "if(loaded.graph&&$('#g_sel').value)graphs($('#g_sel').value)" in index


def test_both_pages_load_the_same_version_of_shared_scripts():
    """两个页面共用的脚本版本号要一致,否则其中一页会用浏览器缓存里的旧文件。"""
    versions = {page: dict(re.findall(r'/assets/modules/([\w-]+\.js)\?v=(\d+)', (UI / page).read_text(encoding="utf-8")))
                for page in ("index.html", "simple.html")}
    shared = versions["index.html"].keys() & versions["simple.html"].keys()
    assert "i18n.js" in shared
    assert {n: versions["index.html"][n] for n in shared} == {n: versions["simple.html"][n] for n in shared}
