"""拆出的路由文件不反向依赖 server,主应用仍提供原来的接口(DR-259)。"""
import ast
import re
from pathlib import Path

import pytest

import server

ROOT = Path(__file__).resolve().parents[2]
ROUTES = {
    "bp_skills": {
        ("/api/build/skills", "GET"), ("/api/build/skill/<name>", "GET"), ("/api/build/skill/save", "POST"),
        ("/api/build/skill/delete", "POST"), ("/api/build/skill/restore", "POST"), ("/api/build/skill/from_graph", "POST"),
        ("/api/build/skill/upload", "POST"), ("/api/build/skill_compare", "POST"),
        ("/api/build/skill_compare/status", "GET"), ("/api/build/skill_compare/results", "GET"),
    },
    "bp_eval": {
        ("/api/eval/set", "GET"), ("/api/eval/coverage", "GET"), ("/api/eval/run", "POST"),
        ("/api/eval/status", "GET"), ("/api/eval/results", "GET"),
    },
    "bp_build": {
        ("/api/build/built", "GET"), ("/api/build/delete", "POST"), ("/api/build/scope", "POST"),
        ("/api/build/inquire", "POST"), ("/api/build/jobs", "POST"), ("/api/build/jobs/<job_id>", "GET"),
        ("/api/build/jobs/<job_id>/cancel", "POST"), ("/api/build/quality", "POST"),
    },
    "bp_build_inputs": {
        ("/api/build/upload", "POST"), ("/api/build/asset/delete", "POST"), ("/api/build/prep", "POST"),
        ("/api/build/defaults", "GET"), ("/api/build/references", "GET"),
    },
    "bp_catalog": {
        ("/api/overview", "GET"), ("/api/tables", "GET"), ("/api/table/<name>", "GET"),
        ("/api/graphs", "GET"), ("/api/graph/<key>", "GET"), ("/api/table/<name>/info", "GET"),
    },
    "bp_metric_view": {
        ("/api/metrics", "GET"), ("/api/metric/lineage", "GET"), ("/api/metric/quick", "GET"),
    },
    "bp_ontology_annotate": {
        ("/api/ont/enrich", "POST"), ("/api/ont/reground", "POST"), ("/api/ont/maturity", "POST"),
        ("/api/ont/metadata", "GET"), ("/api/ont/rebuild", "POST"),
    },
    "bp_ontology_chat": {
        ("/api/ont/runtimes", "GET"), ("/api/ont/chats", "GET"), ("/api/ont/chats/new", "POST"),
        ("/api/ont/chat", "POST"), ("/api/ont/chat/stream", "POST"), ("/api/ont/runtime", "POST"),
        ("/api/ont/chats/<cid>", "GET"), ("/api/ont/chats/delete", "POST"),
    },
    "bp_ontology_check": {
        ("/api/ont/chain", "POST"), ("/api/ont/drift/<key>", "GET"), ("/api/ont/drift/<key>/downgrade", "POST"),
        ("/api/ont/rulebook/<key>", "GET"), ("/api/ont/rulebook/<key>", "POST"), ("/api/ont/rulebook/<key>/delete", "POST"),
        ("/api/ont/decide/<key>", "POST"), ("/api/ont/health/<key>", "GET"), ("/api/ont/compat/<key>", "GET"),
        ("/api/ont/modules/<key>", "GET"), ("/api/ont/check", "POST"), ("/api/ont/cq", "POST"),
        ("/api/ont/usage/<key>", "GET"), ("/api/ont/audit/<key>", "GET"), ("/api/ont/completeness/<key>", "GET"),
    },
    "bp_ontology_edit": {
        ("/api/ont/accuracy", "GET"), ("/api/ont/rejected-patterns", "GET"), ("/api/ont/review", "GET"),
        ("/api/ont/apply", "POST"), ("/api/ont/undo", "POST"), ("/api/ont/edits", "GET"),
    },
    "bp_ontology_forge": {
        ("/api/graph/<key>/export.<fmt>", "GET"), ("/api/ont/forged", "GET"), ("/api/ont/forged/<fid>", "GET"),
        ("/api/ont/save", "POST"), ("/api/ont/forged/delete", "POST"), ("/api/ont/forge", "POST"),
    },
    "bp_ontology_view": {
        ("/api/ont/object/<key>/<oid>", "GET"), ("/api/ont/relation/<key>", "GET"),
    },
    "bp_pages": {
        ("/", "GET"), ("/simple", "GET"), ("/api/uiver", "GET"),
        ("/vendor/<path:f>", "GET"), ("/assets/<path:f>", "GET"),
    },
    "bp_release": {
        ("/api/ont/release", "GET"), ("/api/ont/release", "POST"), ("/api/build/history/<key>", "GET"),
    },
    "bp_sparql": {
        ("/api/sparql", "POST"),
    },
    "bp_system": {
        ("/api/glossary", "GET"), ("/api/routes", "GET"), ("/api/quality", "GET"),
        ("/api/sysinfo", "GET"), ("/api/agents", "GET"),
    },
    "bp_viz": {
        ("/api/viz/run", "POST"), ("/api/viz/boards", "GET"), ("/api/viz/delete", "POST"),
        ("/api/viz/save", "POST"),
    },
    "bp_watch": {
        ("/api/watch", "GET"), ("/api/watch", "POST"), ("/api/watch/delete", "POST"), ("/api/watch/breakdown", "GET"),
    },
    "bp_connections": {
        ("/api/build/sources", "GET"), ("/api/build/connect", "POST"), ("/api/build/connect/sample", "POST"),
        ("/api/build/connect/full_table", "POST"), ("/api/build/connect/delete", "POST"),
        ("/api/conn/api_fetch", "POST"), ("/api/conn/tables", "GET"), ("/api/conn/preview", "GET"),
    },
}


@pytest.mark.parametrize("module", [*ROUTES, "srv_connections", "srv_fetch", "srv_state", "build_evidence", "ontology_shacl", "graph_view", "ontology_turtle", "srv_build_jobs", "srv_build_proposals", "srv_graph_edits", "srv_graph_store"])
def test_module_does_not_import_server(module):
    tree = ast.parse((ROOT / f"{module}.py").read_text(encoding="utf-8"))
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert "server" not in imported


@pytest.mark.parametrize("module", ROUTES)
def test_routes_are_served_by_the_module(module):
    served = {(str(rule), method) for rule in server.app.url_map.iter_rules()
              if server.app.view_functions[rule.endpoint].__module__ == module
              for method in rule.methods - {"HEAD", "OPTIONS"}}
    assert served == ROUTES[module]


def test_functions_passed_to_modules_exist():
    """configure_* 按名字登记的函数,调用时才取;名字不存在要在测试里发现,不能等到接口报错。"""
    source = (ROOT / "server.py").read_text(encoding="utf-8")
    names = [n for block in re.findall(r"\*\*_late\(([^)]*)\)", source) for n in re.findall(r'"(\w+)"', block)]
    assert names and not [n for n in names if not callable(getattr(server, n, None))]


def test_endpoint_names_used_by_request_guards_exist():
    """接口搬到 blueprint 后端点名带前缀;按端点名判断的代码写错名字时会悄悄失效。"""
    import ast
    source = (ROOT / "server.py").read_text(encoding="utf-8")
    groups = re.findall(r"(?:_ENDPOINTS = |request\.endpoint in )(\{[^}]*\})", source)
    used = {name for group in groups for name in ast.literal_eval(group)}
    assert used and used <= set(server.app.view_functions)
