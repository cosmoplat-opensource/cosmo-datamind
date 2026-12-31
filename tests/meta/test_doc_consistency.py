# -*- coding: utf-8 -*-
"""按源码核对架构说明、项目首页与设计索引的路由和检查点数量（DR-045）。"""
import ast
import re
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]

# 规范值(集中定义)。改动路由/断言数时,必须同步改这里 + ARCHITECTURE.md/specs/map.md。
EXPECT_ROUTES = 231
EXPECT_ASSERTIONS = 547


def _server_route_count():
    """Count nested blueprint factories too; compare the actual merged route surface."""
    total = 0
    for path in [ROOT / "server.py", ROOT / "asset_lifecycle.py", *ROOT.glob("bp_*.py")]:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)):
                    continue
                owner = decorator.func.value
                if (decorator.func.attr in {"route", "get", "post", "put", "patch", "delete"}
                        and isinstance(owner, ast.Name) and (owner.id == "app" or owner.id.startswith("bp"))):
                    total += 1
    return total


def _assertion_count(source):
    """统计实际检查调用。可选引擎的检查只在调用处计一次。"""
    checks = {"chk", "chk_engine"}
    return sum(
        1
        for statement in ast.parse(source).body
        if not (isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and statement.name in checks)
        for node in ast.walk(statement)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in checks
    )


def test_assertion_count_ignores_helpers_comments_and_literals():
    source = """
def chk(name, cond):
    return bool(cond)

def chk_engine(name, cond):
    return chk(name, cond)

# chk("skipped", True)
chk ("text mentioning chk(", True)
if enabled:
    chk_engine("optional", False)
"""
    assert _assertion_count(source) == 2


def test_route_count_matches_canonical():
    actual = _server_route_count()
    assert actual == EXPECT_ROUTES, (
        f"server.py 路由数 {actual} ≠ 规范 {EXPECT_ROUTES}。"
        f"新增/删除路由时同步更新 EXPECT_ROUTES 与 ARCHITECTURE.md/specs/map.md")


def test_assertion_count_matches_canonical():
    actual = _assertion_count((ROOT / "test_all.py").read_text(encoding="utf-8"))
    assert actual == EXPECT_ASSERTIONS, (
        f"test_all.py 断言数 {actual} ≠ 规范 {EXPECT_ASSERTIONS}。"
        f"增删断言时同步更新 EXPECT_ASSERTIONS 与文档计数")


def _stale_counts(doc, *, skip_route_re=None):
    """在文档里找与规范值不符的路由数/集成断言数。
    只校验「集成断言」计数:UI 套件断言数(test_ui/test_ui_ops)与单测数各有其值,
    通过排除模式跳过,避免误报。"""
    stale = []
    for m in re.finditer(r"(\d{2,4})\s*(?:条)?\s*(?:后端)?路由", doc):
        seg = doc[max(0, m.start() - 40):m.start()]
        if skip_route_re and re.search(skip_route_re, seg):
            continue                      # 分项计数(如 server 116 + bp 5)不参与总数校验
        if int(m.group(1)) != EXPECT_ROUTES:
            stale.append(f"路由数 {m.group(1)}(应 {EXPECT_ROUTES})")
    for m in re.finditer(r"(\d{2,4})\s*(?:条|个)?\s*(?:集成)?(?:断言|检查点)", doc):
        seg = doc[max(0, m.start() - 30):m.start()]
        if re.search(r"test_ui|走查|实操|单测|playwright", seg):
            continue                      # UI/单测层断言数不与集成断言数比对
        if int(m.group(1)) != EXPECT_ASSERTIONS:
            stale.append(f"断言数 {m.group(1)}(应 {EXPECT_ASSERTIONS})")
    return stale


def test_architecture_doc_counts_not_stale():
    """核对架构说明中的总数，分项统计除外。"""
    doc = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    # 架构图里按文件分项列出(server 116 + bp_engine 5),这些不是总数
    stale = _stale_counts(doc, skip_route_re=r"server\.py|bp_\w+\.py|\+")
    assert not stale, "ARCHITECTURE.md 计数已漂移: " + "; ".join(stale)


def test_install_count_matches_source():
    doc = (ROOT / "INSTALL.md").read_text(encoding="utf-8")
    assert f"{EXPECT_ASSERTIONS} 个集成检查点" in doc


def test_readme_counts_not_stale():
    """核对首页中的总数。"""
    doc = (ROOT / "README.md").read_text(encoding="utf-8")
    stale = _stale_counts(doc, skip_route_re=r"server\.py|bp_\w+\.py|\+")
    assert not stale, "README.md 计数已漂移: " + "; ".join(stale)


def test_design_index_matches_documents_and_source_counts():
    directory = ROOT / "specs"
    index = (directory / "map.md").read_text(encoding="utf-8")
    for group in ("decisions", "iterations"):
        for page in (directory / group).glob("*.md"):
            assert f"]({group}/{page.name})" in index, f"索引缺少 {page.name}"
    assert f"{EXPECT_ROUTES} 个路由声明" in index
    assert f"{EXPECT_ASSERTIONS} 个集成检查点" in index


def test_release_pages_list_the_current_version_first():
    """发版时要在两份版本页里补上新版本;版本页与包的版本号不一致就失败。"""
    version = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    assert version
    for name in ("docs/releases/README.md", "docs/releases/README.en.md"):
        doc = (ROOT / name).read_text(encoding="utf-8")
        rows = re.findall(r"^\| \[([\d.]+)\]\(\S+/releases/tag/v([\d.]+)\) \|", doc, re.M)
        assert rows and rows[0][0] == version[1], f"{name} 没有列出当前版本 {version[1]}"
        assert all(shown == linked for shown, linked in rows)
        assert f"**{version[1]}**" in doc and f"cosmo-datamind-mcp=={version[1]}" in doc


def test_readmes_link_to_the_release_pages():
    for name, target in (("README.md", "docs/releases/README.md"), ("README.en.md", "docs/releases/README.en.md")):
        assert f"]({target})" in (ROOT / name).read_text(encoding="utf-8")
