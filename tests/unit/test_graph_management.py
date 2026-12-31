"""Graph copies, external validation and operator audit routes."""

import json
import sys
from unittest.mock import Mock

import pytest
import bp_ontology_forge
import server
import bp_ontology_annotate
import ontology_shacl
import bp_ontology_check
import ontology_turtle
import graph_view
import srv_graph_store
import srv_state
from tests.patching import patch_everywhere


@pytest.fixture
def graph(tmp_path, ir_healthy, monkeypatch):
    patch_everywhere(monkeypatch, "WORK", str(tmp_path))
    patch_everywhere(monkeypatch, "FORGED_DIR", str(tmp_path / "forged"))
    patch_everywhere(monkeypatch, "_FORGED_ENGINE", str(tmp_path / "legacy"))
    patch_everywhere(monkeypatch, "_RULES_F", str(tmp_path / "rules.json"))
    patch_everywhere(monkeypatch, "load_ir_edited", lambda key: ir_healthy if key == "draft" else None)
    monkeypatch.setattr(server, "_active_graph_key", lambda: "draft")
    return ir_healthy


def post(route, **args):
    return server.app.test_client().post("/api/ont/" + route, json=args)


def get(route):
    return server.app.test_client().get("/api/ont/" + route)


def test_copy_and_delete_never_change_original(graph, tmp_path, monkeypatch):
    original = json.dumps(graph)
    saved = post("save", graph="draft", name="员工资料").json
    assert saved["ok"]
    fid = saved["id"]
    assert get("forged/" + fid).json["scenario"]["name"] == "员工资料"
    assert json.dumps(graph) == original
    assert bp_ontology_annotate._ir_write_path("forged_" + fid)
    for directory in ("legacy", "forged"):
        (tmp_path / directory).mkdir(exist_ok=True)
        (tmp_path / directory / "bad.json").write_text("{")
    assert get("forged").status_code == 200
    monkeypatch.setattr("asset_lifecycle.legacy_delete", lambda *a: None)
    with monkeypatch.context() as patch:
        patch.setattr(bp_ontology_forge, "qa_record_delete", Mock(side_effect=OSError()))
        assert post("forged/delete", id=fid).status_code == 503
        assert get("forged/" + fid).status_code == 200
    assert post("forged/delete", id=fid).json["ok"]
    assert post("forged/delete", id=fid).status_code == 404
    assert get("forged/" + fid).status_code == 404 and not bp_ontology_annotate._ir_write_path("forged_" + fid)
    monkeypatch.setattr("asset_lifecycle.legacy_delete", lambda *a: {"deleted": True})
    assert post("forged/delete", id=fid).json["deleted"]


@pytest.mark.parametrize("failure", [None, ValueError("broken")])
def test_unavailable_rdf_dependency_or_invalid_serialization(graph, monkeypatch, failure):
    if failure:
        monkeypatch.setattr("rdflib.Graph.parse", Mock(side_effect=failure))
    else:
        monkeypatch.setitem(sys.modules, "rdflib", None)
    status = 400 if failure else 503
    assert server.app.test_client().get("/api/graph/draft/export.owl").status_code == status
    assert post("forge", name="test").status_code == status
    assert ontology_shacl._shacl_report("draft", graph)["status"] == ("error" if failure else "unavailable")


def test_shacl_failure_can_be_distinguished_from_success(graph, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "pyshacl", None)
        assert ontology_shacl._shacl_report("draft", graph)["status"] == "unavailable"
        assert "跳过" in post("forge", name="test").json["shacl"]
    monkeypatch.setattr("pyshacl.validate", Mock(side_effect=ValueError("failed")))
    assert ontology_shacl._shacl_report("draft", graph)["status"] == "error"
    assert "error" in post("forge", name="test").json["shacl"]


@pytest.mark.parametrize("operation", ["_atomic_text", "_atomic_json"])
def test_partial_save_leaves_no_visible_snapshot(graph, monkeypatch, tmp_path, operation):
    patch_everywhere(monkeypatch, operation, Mock(side_effect=OSError()))
    monkeypatch.setitem(sys.modules, "pyshacl", None)
    assert post("forge", name="test").status_code >= 500
    assert not list((tmp_path / "forged").glob("*"))


def test_missing_graph_and_invalid_request_diagnostics(graph, monkeypatch):
    for route, args in [
        ("chain", {}),
        ("chain", {"graph": "bad name"}),
        ("check", {"sql": "SELECT 1", "graphs": ["bad name"]}),
        ("forge", {}),
        ("rulebook/draft", {}),
        ("rulebook/bad name", {}),
        ("rulebook/bad name/delete", {}),
        ("decide/draft", {}),
        ("decide/bad name", {}),
    ]:
        assert post(route, **args).status_code == 400
    for route, args in [
        ("chain", {"chain": ["a", "b"]}),
        ("cq", {"cqs": ["a"]}),
        ("forge", {"name": "t"}),
        ("save", {"name": "t"}),
    ]:
        assert post(route, graph="unknown", **args).status_code == 404
    assert get("compat/draft?against=missing").status_code == 404
    assert get("completeness/unknown").status_code == 404
    assert server.app.test_client().get("/api/graph/unknown/export.ttl").status_code == 404
    assert get("forged/bad name").status_code == 400
    monkeypatch.setattr(server, "_active_graph_key", lambda: "")
    assert post("check", sql="SELECT 1").json["code"] == "ontology_unavailable"
    monkeypatch.setattr(server, "_qa_scope_error", lambda *args: "offline")
    assert post("check", graphs=["draft"], sql="SELECT 1").status_code == 422


def test_audit_and_rule_deletion(graph, monkeypatch, tmp_path):
    rule = {
        "id": "late",
        "cn": "超期",
        "on": "emp",
        "when": [{"field": "days", "op": ">", "value": 0}],
        "then": {"decision": "延迟", "severity": "high"},
    }
    assert post("rulebook/missing", rule=rule).status_code == 404
    # 规则文件损坏时拒绝保存并保持原样:把读失败当成空再写回,会清掉其余图谱的规则
    (tmp_path / "rules.json").write_text("{")
    blocked = post("rulebook/draft", rule=rule, author="评审人")
    assert blocked.status_code == 503 and "未做任何修改" in blocked.json["error"]
    assert (tmp_path / "rules.json").read_text() == "{"
    # 带 BOM 的文件照常读写,其余图谱的规则保留
    (tmp_path / "rules.json").write_text('\ufeff{"other": [{"id": "kept"}]}', encoding="utf-8")
    assert post("rulebook/draft", rule=rule, author="评审人").json["total"] == 1
    assert json.loads((tmp_path / "rules.json").read_text(encoding="utf-8"))["other"] == [{"id": "kept"}]
    assert post("rulebook/draft/delete", id="late").json["total"] == 0
    patch_everywhere(monkeypatch, "_load_rules", lambda key: [{"id": str(i)} for i in range(500)])
    assert post("rulebook/draft", rule=rule).status_code == 400
    patch_everywhere(monkeypatch, "_load_edits", lambda key: {"ops": [{"op": "remove_object", "target": "emp"}]})
    report = get("audit/draft").json
    assert report["no_reason"] == 1 and report["risky"][0]["level"] == "destructive"


def test_check_failures_do_not_appear_as_validations(graph, monkeypatch, tmp_path):
    for name in ("cq_check.check_all", "cq_check.check_chain", "drift_check.check", "compat_check.check"):
        monkeypatch.setattr(name, Mock(side_effect=ValueError("incomplete")))
    assert post("cq", graph="draft", cqs=["a"]).status_code == 500
    assert post("chain", graph="draft", chain=["a", "b"]).status_code == 500
    assert get("compat/draft?against=draft").status_code == 500
    monkeypatch.setattr(server, "_source_graph_path", lambda ir: server.DB)
    assert get("drift/draft").status_code == 500
    monkeypatch.setattr(server, "_source_graph_path", lambda ir: str(tmp_path / "unknown"))
    assert get("drift/draft").status_code == 503


def test_graph_detail_health_usage_and_split(graph):
    graph["metric_layers"] = {
        "atomic": [{"id": "count", "name": "员工数", "table": "EMPLOYEES"}, {"table": "districts"}]
    }
    assert [r["code"] for r in get("object/draft/emp").json["metrics"]] == ["count"]
    assert get("health/draft").json["graph"] == "draft"
    assert get("modules/draft?strategy=by_layer").json["graph"] == "draft"
    assert get("usage/draft").status_code == 200


def test_graph_identifiers_and_relationships_are_consistent(graph):
    assert graph_view.ir_to_graph("draft", None) == {"nodes": [], "edges": []}
    rel = graph["relations"][0]
    graph["relations"].extend([{}, dict(rel, status="rejected")])
    data = graph_view.ir_to_graph("draft", graph)
    ids = {node["id"] for node in data["nodes"]}
    (edge,) = data["edges"]
    assert {edge["s"], edge["t"]} == ids
    graph["objects"][0].update(
        attrs=[{}, {"col": "code"}], maturity="Retired", provenance={"directSource": "HR", "adaptedFrom": ["", "ERP"]}
    )
    ttl = ontology_turtle._ir_to_turtle("draft", graph)
    assert '"Retired"' in ttl and 'directSource "HR"' in ttl and 'adaptedFrom "ERP"' in ttl
    assert "DatatypeProperty" in ttl
    graph["build_manifest"] = {"references": {"unsupported": True}}
    assert not graph_view._bfo_enabled_for_ir(graph)


def test_relation_status_uses_valid_pairs_and_strongest_evidence(graph):
    rel = graph["relations"][0]
    rel["evidence"] = {"child_key": "dept_id, org", "parent_key": "id, org"}
    graph["relations"].extend(
        [dict(rel, status="candidate"), dict(rel, evidence={"child_key": "x,y", "parent_key": "z"}), {}]
    )
    index = bp_ontology_check._relation_status_index(graph)
    assert len(index) == 4 and set(index.values()) == {"verified"}
    assert ("departments", "org", "employees", "org") in index


def test_sparql_limits_result_rows_and_handles_optional_bindings(graph, monkeypatch):
    client = server.app.test_client()
    patch_everywhere(monkeypatch, "SPARQL_ROW_LIMIT", 1)

    def query(sql):
        return client.post("/api/sparql", json={"query": sql, "graph": "draft"}).json

    result = query("SELECT ?s ?note WHERE { ?s ?p ?o OPTIONAL { ?s <urn:missing> ?note } }")
    assert result["truncated"] and len(result["rows"]) == 1 and result["rows"][0]["note"] == ""
    assert query("ASK { ?s ?p ?o }")["boolean"]
    assert query("CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }")["truncated"]
    # 时限为零:子进程来不及返回即被终止,接口如实报超时
    patch_everywhere(monkeypatch, "SPARQL_SECONDS", 0)
    assert "超时" in query("ASK { ?s ?p ?o }")["error"]


def test_workspace_copy_is_visible_to_catalog_and_query_cache(tmp_path, monkeypatch, ir_healthy):
    import asset_lifecycle

    work, legacy = tmp_path / "forged", tmp_path / "legacy"
    work.mkdir()
    legacy.mkdir()
    patch_everywhere(monkeypatch, "WORK", str(tmp_path))
    patch_everywhere(monkeypatch, "FORGED_DIR", str(work))
    patch_everywhere(monkeypatch, "_FORGED_ENGINE", str(legacy))
    patch_everywhere(monkeypatch, "IR_SOURCES", {})
    patch_everywhere(monkeypatch, "_GRAPH_ROW_CACHE", {})
    patch_everywhere(monkeypatch, "qa_contract_cache_key", lambda *a: "")
    for root, name in ((work, "员工"), (legacy, "归档")):
        (root / "org.json").write_text(json.dumps({**ir_healthy, "scenario": name}))
    key = "forged_org"

    def signature():
        return server._qa_key("人数", [], graphs=[key])

    before = signature()
    assert srv_graph_store._load_ir_original(key)["scenario"] == "员工"
    (listed,) = get("forged").json["ontologies"]
    assert listed["name"] == "员工" and listed["links"] == 1
    client = server.app.test_client()
    for _ in range(2):
        (row,) = client.get("/api/graphs").json
        assert row["name"] == "员工" and row["id"] == key
    (work / "org.json").unlink()
    assert signature() != before and srv_graph_store._load_ir_original(key)["scenario"] == "归档"
    monkeypatch.setattr(asset_lifecycle, "deleted", lambda *a: True)
    assert not get("forged").json["ontologies"]
    assert not client.get("/api/graphs").json


def test_graph_and_sparql_errors_are_explicit(graph, monkeypatch):
    for route, fn in [
        ("usage", "usage_stat.report"),
        ("health", "health_check.check"),
        ("modules", "module_split.suggest"),
    ]:
        monkeypatch.setattr(fn, Mock(side_effect=ValueError("bad graph")))
        assert get(route + "/draft").status_code == 500
    assert post("forged/delete", id="bad/id").status_code == 400
    patch_everywhere(monkeypatch, "_validate_shacl", lambda graph: {"status": "violations", "violations": 2})
    assert post("forge", name="员工").json["shacl"] == "2 violations"
    client = server.app.test_client()
    assert (
        client.post("/api/sparql", json={"query": "SELECT * WHERE { SERVICE <urn:forbidden> {} }"}).status_code == 400
    )
    patch_everywhere(monkeypatch, "_ir_to_turtle", Mock(side_effect=ValueError("malformed")))
    assert client.post("/api/sparql", json={"query": "ASK {}"}).status_code >= 400
    assert post("undo", graph="draft").status_code == 400


def test_legacy_relationship_checks_ignore_duplicate_equalities(graph, monkeypatch):
    graph["relations"][0]["evidence"] = {"child_key": "dept_id", "parent_key": "id"}
    monkeypatch.setattr(server, "_qa_anchor_ir", lambda *a: (graph, ["demo"], False, {}))
    monkeypatch.setattr(server, "_qa_scope_error", lambda *a: None)
    sql = "SELECT a.id FROM employees a JOIN departments b ON a.dept_id=b.id AND a.dept_id=b.id AND a.id=a.id"
    response = post("check", sql=sql)
    assert response.json["joins"] == [{"left": "employees.dept_id", "right": "departments.id", "relation": "verified"}]


@pytest.mark.parametrize("route", ["chain", "cq"])
def test_graph_checks_cannot_operate_on_an_implicit_graph(route):
    client = server.app.test_client()
    for value in (None, " ", "../missing", {"key": "demo"}):
        result = client.post("/api/ont/" + route, json={"graph": value})
        assert result.status_code == 400 and result.json["error"]


def test_forge_uses_the_same_named_snapshot_for_rdf_and_json(graph, tmp_path):
    import rdflib
    result = post("forge", name="人员关系归档").json
    base = tmp_path / "forged" / result["id"]
    doc = json.loads(base.with_suffix(".json").read_text())
    rdf = rdflib.Graph().parse(base.with_suffix(".ttl"), format="turtle")
    subject = rdf.value(predicate=rdflib.RDF.type, object=rdflib.OWL.Ontology)
    assert str(rdf.value(subject, rdflib.RDFS.label)) == doc["scenario"]["name"] == "人员关系归档"
    assert result["validation"]["status"] == "violations"
    assert result["validation"]["violations"] == 2
    assert ontology_turtle._ir_to_turtle("forged_" + result["id"], doc) == base.with_suffix(".ttl").read_text()


def test_graph_list_does_not_expose_read_errors(graph, tmp_path, monkeypatch):
    patch_everywhere(monkeypatch, "IR_SOURCES", {})
    monkeypatch.setattr(server, "_qa_table_inventory", lambda: (set(), {}))
    monkeypatch.setattr(server, "_active_source", lambda: None)
    patch_everywhere(monkeypatch, "_graph_row", Mock(side_effect=srv_state._ReadProblem("internal-file-name", 503)))
    (tmp_path / "built_test.json").write_text("{}")
    response = server.app.test_client().get("/api/graphs")
    assert response.status_code == 200
    row, = response.json
    assert row["id"] == "built_test" and not row["available"]
    assert "无法读取" in row["error"] and "internal-file-name" not in response.get_data(as_text=True)
