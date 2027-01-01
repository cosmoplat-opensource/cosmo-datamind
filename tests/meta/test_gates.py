# -*- coding: utf-8 -*-
"""门槛本身的约束(DR-106):覆盖率统计不得再把路由层排除在外;函数体类型检查的名单不得缩水到空。"""
import re
try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
ROUTE_LAYER = {"server", "bp_actions", "bp_governance", "bp_engine", "bp_metrics", "bp_semantic", "bp_qa_health", "bp_eval_set", "bp_skills", "bp_eval", "bp_connections", "srv_connections", "srv_fetch", "srv_state", "srv_static", "srv_messages", "bp_watch", "srv_build", "bp_build", "bp_build_inputs", "bp_catalog", "bp_metric_view", "bp_ontology_annotate", "bp_ontology_chat", "bp_ontology_check", "bp_ontology_edit", "bp_ontology_forge", "bp_ontology_view", "bp_pages", "bp_release", "bp_sparql", "bp_system", "bp_viz", "srv_build_jobs", "srv_build_proposals", "srv_graph_edits", "srv_graph_store", "bp_decision", "srv_actions", "srv_engine"}


def test_coverage_counts_the_route_layer_and_has_layered_floors():
    from fnmatch import fnmatch

    from coverage import Coverage

    config = Coverage(config_file=str(ROOT / "pyproject.toml"))
    sources = {Path(path).resolve() for path in config.get_option("run:source")}
    exclusions = [str(Path(pattern).absolute()) for pattern in config.get_option("run:omit")]
    assert ROOT in sources
    production = set(ROOT.glob("*.py")) - {ROOT / name for name in ("test_all.py", "test_ui.py", "test_ui_ops.py")}
    for package in ("application_contracts", "domain_runs", "domains", "ontology_assets"):
        production.update((ROOT / package).rglob("*.py"))
    production.update((ROOT / "ath_adapter").glob("*.py"))
    production.add(ROOT / "scripts/service.py")
    for path in (ROOT / "skills_seed").glob("*/scripts/*.py"):
        assert path.parent in sources
        production.add(path)
    omitted = {str(p.relative_to(ROOT)) for p in production
               if any(fnmatch(str(p), pattern) for pattern in exclusions)}
    assert not omitted, f"未计入覆盖率的生产模块 {sorted(omitted)}"
    assert CONFIG["tool"]["coverage"]["report"]["fail_under"] >= 99.0
    assert CONFIG["tool"]["coverage"]["run"]["branch"] is True
    assert CONFIG["tool"]["coverage"]["report"]["precision"] >= 3
    check = (ROOT / "scripts/check.py").read_text(encoding="utf-8")
    floors = {name: float(v) for name, v in re.findall(
        r'\("(coverage-(?:core|routes|governance))".*?--fail-under=(\d+(?:\.\d+)?)', check, re.S)}
    # 分层下限须接近实测值(DR-200)。远低于全局 99% 的分层下限不会先于全局下限触发,等于没有。
    assert floors.get("coverage-core", 0) >= 99, floors
    assert floors.get("coverage-routes", 0) >= 98.5, floors
    assert floors.get("coverage-governance", 0) >= 99, floors
    assert all(m + ".py" in check for m in ROUTE_LAYER)


def test_function_bodies_are_type_checked_for_listed_modules():
    strict = [o for o in CONFIG["tool"]["mypy"]["overrides"] if o.get("check_untyped_defs") is True]
    modules = {m for o in strict for m in o["module"]}
    assert len(modules) >= 41
    assert {"dao_core", "srv_context", "sqlite_evidence", "key_links", "relation_triage", "bp_engine"} <= modules
    missing = [m for m in modules if not (ROOT / (m.replace(".", "/") + ".py")).exists()]
    assert not missing, "名单里的模块不存在:%s" % missing
