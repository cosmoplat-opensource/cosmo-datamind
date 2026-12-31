"""构建页(DR-257):英文界面、切换语言保留输入、可选输入收在一处、技能摘要按语言显示。"""
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
INDEX = (ROOT / "ui/index.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("case", ["build_page_follows_the_language_and_keeps_typed_text", "skill_summary_follows_the_language",
                                  "comparison_accepts_both_comma_styles", "round_plan_uses_english_punctuation",
                                  "steps_are_folded_when_the_build_finishes"])
def test_build_page_behaviour(case):
    node = shutil.which("node")
    if not node:
        pytest.skip("未安装 node")
    result = subprocess.run([node, str(ROOT / "tests/frontend/build-ui.cjs"), case], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr or result.stdout


def test_optional_inputs_are_kept_under_more_settings():
    """新手只需填一处诉求;名称、业务问题、验收问题和表清单默认收起。"""
    more = re.search(r'<details id="bc_scope">(.*?)</details>', INDEX, re.S).group(1)
    for field in ("bc_name", "bc_workload", "bc_cq", "bc_tables", "bc_actions"):
        assert f'id="{field}"' in more, field
    assert 'id="bc_q"' not in more


def test_build_scripts_load_after_the_dictionary():
    order = [INDEX.index(f"/assets/modules/{name}.js") for name in ("i18n", "build-page", "build-skills")]
    assert order == sorted(order)
    assert "bcRefreshLang()" in INDEX[INDEX.index("addEventListener('datamind:langchange'"):][:1500]
