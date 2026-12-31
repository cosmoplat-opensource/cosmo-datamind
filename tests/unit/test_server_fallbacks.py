"""Fallbacks for unavailable engines, source snapshots and incomplete metadata."""

import logging
from pathlib import Path
import socket
import sys
import urllib.request
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import bp_system
import server
import bp_ontology_edit
import srv_graph_edits
import graph_view
import srv_graph_store
import srv_fetch
import srv_state
from tests.patching import patch_everywhere


def test_engine_selection_without_optional_package(monkeypatch):
    import agent_runtime

    monkeypatch.delenv("CLAW_DRIVER", raising=False)
    monkeypatch.setattr(agent_runtime, "_REGISTRY", {})
    with pytest.raises(RuntimeError):
        agent_runtime.get_runtime()
    with pytest.raises(RuntimeError):
        agent_runtime.get_runtime("missing")
    agent_runtime.register("local", lambda: "test")
    assert agent_runtime.get_runtime() == agent_runtime.get_runtime("local") == "test"
    assert not agent_runtime.AgentRuntime().supports("missing")


def test_invalid_environment_and_sanitization(monkeypatch, tmp_path):
    assert not hasattr(server._QA_HOST, "missing_member")
    record = logging.makeLogRecord({"msg": "%d", "args": ("invalid",)})
    assert server._LogSanitizer().filter(record)
    monkeypatch.setenv("DATAMIND_ENGINE_DIR", " ")
    monkeypatch.setenv("TEST_INT", "not-number")
    assert server.configured_path("DATAMIND_ENGINE_DIR") == str(Path(server.HERE).parent / "ontology-engine")
    assert server._positive_int_env("TEST_INT", 2048) == 2048
    for host in ("0.0.0.0", "invalid host"):
        with pytest.raises(ValueError):
            server._origin_policy("", host, "localhost")
    assert server._origin_tuple(None) is None
    assert srv_state._sqlite_table(None, "") is None
    path = tmp_path / "ir.js"
    path.write_text('const data = {"objects":[]};')
    assert srv_state._load_json(str(path)) == {"objects": []}
    path.write_text("const data = null")
    assert srv_state._load_json(str(path)) is None
    with server.app.test_request_context("/"):
        assert server._unhandled(ValueError("private")) == ("Internal Server Error", 500)


def test_offline_host_and_connection_errors_do_not_contact_upstream(monkeypatch):
    assert srv_fetch._resolved_ips("") is None
    monkeypatch.setattr(socket, "getaddrinfo", Mock(side_effect=OSError()))
    assert srv_fetch._resolved_ips("example.invalid") is None
    assert srv_fetch._fetch_ip_error(None)
    assert srv_fetch._check_fetch_url("https:///")
    with pytest.raises(ValueError):
        srv_fetch._open_api_url("https://example.invalid")
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *a: [(None, None, None, None, (x, 0)) for x in ("invalid", "8.8.8.8")]
    )
    monkeypatch.setattr(socket, "create_connection", Mock(side_effect=OSError("offline")))
    with pytest.raises(OSError, match="offline"):
        srv_fetch._fetch_socket(("example.invalid", 443))
    request = urllib.request.Request("https://example.invalid")
    redirect = srv_fetch._SafeFetchRedirect().redirect_request(request, None, 302, "", {}, "https://example.invalid/new")
    assert redirect.full_url.endswith("/new")
    handler = srv_fetch._FetchHTTPSHandler()
    monkeypatch.setattr(handler, "do_open", lambda cls, *a, **kw: cls)
    assert handler.https_open(request) == srv_fetch._FetchHTTPSConnection


def test_bounded_work_and_caches_respect_request_scope(monkeypatch, runtime_queue):
    import threading

    done = threading.Event()
    try:
        assert server._bounded_ex(lambda: done.wait(1), 0, default="late") == ("late", None, True)
    finally:
        done.set()
    monkeypatch.setattr(server, "_QA_ROUTE_CACHE", dict.fromkeys(range(500)))
    _, calls = runtime_queue("route", (False, "busy"))
    assert server._qa_route_ask("q", ["a"]) == "route"
    assert server._qa_route_ask("q", ["a"]) == "route" and len(calls) == 1
    assert server._qa_route_ask("q", ["b"]) is None and len(calls) == 2


def test_pinned_sources_bypass_cached_associations(monkeypatch):
    monkeypatch.setattr(server, "_SOURCE_KEYS_CACHE", dict.fromkeys(range(33)))
    resolve = Mock(return_value=["live"])
    monkeypatch.setattr(server, "_source_graph_keys_uncached", resolve)
    assert server._source_graph_keys(server.DB) == ["live"] and len(server._SOURCE_KEYS_CACHE) == 1
    patch_everywhere(monkeypatch, "load_ir_edited", lambda key: {"objects": []})
    patch_everywhere(monkeypatch, "_pinned", lambda key: True)
    pin = srv_graph_store._IR_PIN.set({"demo": 1})
    try:
        resolve.return_value = ["old"]
        monkeypatch.setattr(server, "_describes", lambda ir, path: False)
        assert server._active_graph_key(server.DB) == "old"
        monkeypatch.setattr(server, "_describes", lambda ir, path: True)
        assert server._active_graph_key(server.DB) == "demo"
    finally:
        srv_graph_store._IR_PIN.reset(pin)
    assert server._source_graph_keys(server.DB) == ["live"]


def test_unreadable_attribute_metadata_and_missing_evidence(tmp_path, monkeypatch):
    path = str(tmp_path / "db")
    monkeypatch.setattr(server, "_qa_db", lambda: path)
    assert server._rel_keys({"note": "声明FK emp_dept→id"}) == ("emp_dept", "id", "note")
    assert server._sql_literal(False) == "0"
    assert server._live_condition("t", {"column": "removed", "live": [None]}) == "t.removed IS NULL"
    for t in ("", "absent", "?"):
        assert server._col_sample(t, "id") == ""
        assert server._col_values(t, "id") is None
    items = [{}, {"table": "absent", "attrs": [{"col": "bad label"}, {"col": "id"}]}]
    for _ in range(2):
        assert not server._value_owners("编号为「P123」", items)
    monkeypatch.setattr(server, "_active_source", Mock(side_effect=OSError()))
    monkeypatch.setattr("qa_query_status.annotate", Mock(side_effect=ValueError()))
    assert "answer_record" in server._qa_attach_record({}, "q", [])
    monkeypatch.setattr("answer_record.build", Mock(side_effect=ValueError()))
    assert server._qa_attach_record({}, "q", []) == {}
    monkeypatch.setattr("qa_decision.anchored_objects", Mock(side_effect=ValueError("metadata")))
    assert server._qa_decision_prep("q", {}, [], {})["error"]


def test_nonresponsive_catalog_cannot_supply_window_or_baselines(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_qa_db", lambda: str(tmp_path / "missing"))
    monkeypatch.setattr(server, "_qa_table_inventory", lambda: ({"fact_sales_order", "dws_production_daily"}, set()))
    monkeypatch.setattr(server, "q", Mock(side_effect=[OSError(), {"rows": []}, OSError(), {"rows": [{"n": 0}]}]))
    assert not server._data_window()
    assert (
        server._metric_baselines([{"table": "orders", "name": label, "col": "amount"} for label in ("total", "price")])
        == []
    )
    assert server._sole_column_owners(["missing"]) == {}
    assert not server._qa_scope_check("SELECT 1", {}, strict=True)[0]
    assert server._qa_prepare_check("SELECT 1")[0]


def test_unknown_uploads_and_fallback_table_parsing(monkeypatch):
    ir = {"objects": [{"table": "sales"}]}
    monkeypatch.setattr(
        server.sql_structure, "analyze", Mock(side_effect=server.sql_structure.ParseError("unsupported syntax"))
    )
    monkeypatch.setattr(server, "_uploads_schema", lambda: "up.inventory(sku)")
    for suffix in (
        "up.absent",
        "up.inventory",
        "sales a, up.inventory b WHERE a.id=b.id",
        "sales, inventory WHERE id=1",
    ):
        assert not server._validate_sql_ontology("SELECT * FROM " + suffix, ir, strict=True)[0]
    monkeypatch.setattr(server, "table_list", Mock(side_effect=OSError()))
    monkeypatch.setattr(server, "_uploads_schema", Mock(side_effect=OSError()))
    assert not server._validate_sql_ontology("SELECT * FROM unknown", ir)[0]
    monkeypatch.setattr(server, "_validate_sql_ontology", Mock(side_effect=TypeError("internal")))
    with pytest.raises(TypeError):
        server._qa_ontology_check("SELECT 1", ir, True)


def test_invalid_plan_replies_and_readonly_probe(monkeypatch, runtime_queue):
    monkeypatch.setenv("DATAMIND_LLM_TIMEOUT", "wrong")
    patch_everywhere(monkeypatch, "_load_engine_cfg", Mock(side_effect=OSError()))
    assert server._llm_timeout() == 180 and server._task_model("plan") is None
    runtime_queue("invalid", "{oops}", (False, "offline"), TimeoutError())
    steps = []
    for _ in range(4):
        assert server._plan_once("q", steps) is None
    monkeypatch.setitem(sys.modules, "agent_runtime", None)
    assert server._plan_once("q", steps) is None
    assert steps[-1]["step"] == "agent_runtime" and not steps[-1]["ok"]
    assert "0 行" in server._probe_runner()("SELECT 1 WHERE 0")
    titles = {p["title"] for p in server.fallback_plan("利润和产量", srv_graph_store.load_ir("demo"))["analyses"]}
    assert titles == {"月度毛利", "月度产量"}
    assert not server.fallback_plan("利润和产量")["analyses"]            # 没有本体登记的指标就没有模板


def test_optional_files_and_missing_tables_return_structured_responses(monkeypatch, tmp_path):
    client = server.app.test_client()
    for path in (
        "/assets/styles/no-such.css",
        "/vendor/nothing.map",
        "/vendor/missing.js",
        "/api/table/missing/info",
        "/api/table/missing",
    ):
        assert client.get(path).status_code == 404
    patch_everywhere(monkeypatch, "HERE", str(tmp_path))
    assert client.get("/api/uiver").json["v"] == 0
    monkeypatch.setattr(server, "table_list", Mock(side_effect=OSError()))
    assert client.get("/api/overview").json["warning"]


def test_relation_samples_require_accessible_bound_keys(monkeypatch, tmp_path, make_sqlite):
    ir = {"objects": [{"id": "a", "table": "child"}, {"id": "b", "table": "parent"}]}
    keys = {"child_key": "pid", "parent_key": "id"}
    assert "error" in bp_ontology_edit._relation_samples(ir, "a", "b", {})
    for source in (None, str(tmp_path / "gone"), make_sqlite({})):
        monkeypatch.setattr(server, "_source_graph_path", Mock(return_value=source))
        assert "error" in bp_ontology_edit._relation_samples(ir, "a", "b", keys)


def test_unavailable_metadata_does_not_pollute_other_catalogs(monkeypatch, tmp_path):
    bad = tmp_path / "snapshot"
    bad.write_text("not a database")
    monkeypatch.setattr(server, "_qa_db", lambda: str(bad))
    patch_everywhere(monkeypatch, "UPLOAD_DB", str(bad))
    monkeypatch.setattr(server, "_ext_dict_path", lambda path: str(bad))
    monkeypatch.setattr(server, "_INV_CACHE", dict.fromkeys(range(33)))
    monkeypatch.setattr(server, "_EXEMPLAR_CACHE", {})
    monkeypatch.setenv("DATAMIND_EXEMPLARS_DIR", str(tmp_path))
    (tmp_path / "index.json").write_text("{}")
    assert not server._table_cols("reports")
    assert not server._ext_dict("reports")
    assert not server._dict_cn("reports")
    assert not server._qa_exemplars("工单")
    assert server._qa_table_inventory() == (set(), set()) and len(server._INV_CACHE) == 1
    assert not server._uploads_schema()
    monkeypatch.setattr(server, "_qa_graph_profile", Mock(side_effect=ValueError()))
    assert server._describes({}, str(bad))
    patch_everywhere(monkeypatch, "ro_connect", Mock(side_effect=OSError("offline")))
    assert server._sole_column_owners(["a"]) == {}
    assert server._qa_prepare_check("SELECT 1")[0]
    assert server.app.test_client().get("/api/db/check").status_code == 500


def test_query_degrades_if_upload_and_optional_cleaning_unavailable(monkeypatch, tmp_path, make_sqlite):
    db = make_sqlite({"item": ("sku TEXT", [("A",)])})
    patch_everywhere(monkeypatch, "UPLOAD_DB", str(tmp_path))
    monkeypatch.setattr(server, "_qa_db", lambda: db)
    monkeypatch.setattr(server.build_cleaning, "apply_views", Mock(side_effect=ValueError()))
    assert server.q("select sku from item", clean={"item": 1}, attach_uploads=True)["rows"] == [{"sku": "A"}]
    assert server._sole_column_owners(["a.b", "item"]) == {"sku": "item"}
    patch_everywhere(monkeypatch, "UPLOAD_DB", str(tmp_path / "absent"))
    assert server._qa_prepare_check("select 1 +")[0]
    assert server._obj_table({"tables": [None, "item"]}) == "item"


def test_grouped_graph_selection_and_followups(monkeypatch):
    names = ["物料编号", "产品编号", "库存数量", "订单编号"]
    objs = [dict(cn=name, table="t" + str(i), id=str(i)) for i, name in enumerate(names)]
    ir = {"objects": objs, "links": [{"source": "0", "target": "1"}]}
    patch_everywhere(monkeypatch, "load_ir_edited", lambda k: ir)
    merged, keys, _ = server._anchor_ir(["", "a", "a", "..", "b"])
    assert keys == ["a", "b"] and len(merged["links"]) == 1
    assert server._qa_source_for(["..", ""]) is None
    monkeypatch.setattr(server, "_active_source", lambda: {"id": "local"})
    monkeypatch.setattr(server, "_active_graph_key", lambda: "a")
    assert server._anchor_ir([])[1] == ["a"]
    assert server._qa_scope_error([], ["a"], None, {"queryable": False})
    assert server._qa_scope({"tables": ["t0", "t0", "a.b"]})[0] == ["t0"]
    trace = {}
    server._trace_objs(trace, [objs[0], {}, objs[0]], "selected")
    assert [o["table"] for o in trace["objects"]] == ["t0"]
    assert server._carryover("还有呢", [{"q": "其他问题"}], ir) == ("还有呢", "")
    question, note = server._carryover("还有呢", [{"q": " ".join(names)}], ir)
    assert note and names[2] in question and names[3] not in question


def test_metadata_with_incomplete_objects_and_links(monkeypatch):
    import usage_stat

    assert server._qa_lookup_card("q", [], {}, {}, [], "") is None
    monkeypatch.setattr(usage_stat, "record", Mock(side_effect=OSError()))
    assert server._record_metric_usage([{"name": "金额"}], "a") == [{"name": "金额"}]
    assert not server._metric_cards("金额", {"metric_layers": {"atomic": [None]}})
    monkeypatch.setitem(sys.modules, "translate_cn", None)
    assert server._glossary_block([{"table": "orders"}]) == []
    assert not graph_view._bfo_enabled_for_ir({"scenario": {"build_references": {"mode": "unknown", "standards": "bad"}}})
    for field, rels in [
        ("relations", [{}, {"source_concept": "a", "target_concept": "b", "status": "rejected"}]),
        ("links", [{}]),
    ]:
        graph = graph_view.ir_to_graph("a", {"objects": [{"id": "a", "name": "a"}], field: rels})
        assert not graph.get("edges") and not graph.get("links")
    assert srv_graph_edits._find_rel_any({}, "bad") is None
    default = {"source": "a", "target": "b"}
    assert srv_graph_edits._find_rel_any({"links": [default, dict(default, role="owner")]}, "a->b") == default


def test_health_agents_and_diagnosis_are_available_without_saved_files(tmp_path, monkeypatch):
    client = server.app.test_client()
    monkeypatch.setattr(server, "_active_db", Mock(side_effect=OSError()))
    assert client.get("/api/sysinfo").json["db_ok"] is False
    path = tmp_path / "saved.json"
    path.write_text('[{"question":"当日销量","analyses":[]}]')
    monkeypatch.setattr(server, "_QA_SKILLS_F", str(path))
    monkeypatch.setattr(bp_system.skill_registry, "discover", Mock(side_effect=OSError()))
    assert client.get("/api/agents").json["agents"][-1]["name"] == "当日销量"
    path.write_text("invalid")
    assert client.get("/api/agents").json["count"] == 1
    resp = client.post("/api/diagnose/stream", json={"q": " "})
    assert "请描述异常现象" in resp.get_data(as_text=True)


def test_invalid_metadata_and_driver_output_do_not_affect_next_request(monkeypatch, runtime_queue):
    import contextvars

    token = server._QA_DB.set("bound")
    try:
        ctx = contextvars.copy_context()
        ctx.run(server._reset_qa_source, token)
        assert ctx.run(server._QA_DB.get) is None and server._QA_DB.get() == "bound"
    finally:
        server._reset_qa_source(token)
    assert not graph_view._bfo_enabled_for_ir({"build_manifest": {"references": {"industry": "unknown"}}})
    assert server._aggregate_calls("SUM(a") == []
    monkeypatch.setattr(server, "_QA_ROUTE_CACHE", {})
    runtime_queue("select", "HTTP 429")
    assert server._qa_route_ask("q", ["db"]) == "select"
    steps = []
    assert not server.narrative_llm("销量", [{"title": "销量", "data": {"rows": [[1]]}}], steps)
    assert not steps[-1]["ok"]
    assert server.q("SELECT length(zeroblob('n/a')) AS n")["rows"][0]["n"] == 0


def test_request_source_validates_an_explicit_graph_even_if_not_current(monkeypatch):
    import asset_lifecycle

    client = server.app.test_client()
    data = {"graphs": ["absent"], "q": "销售额"}
    headers = {"X-DataMind-Source": "demo"}
    result = client.post("/api/chat", headers=headers, json=data)
    assert result.status_code == 404 and result.json["code"] == "graph_not_found"
    monkeypatch.setattr(asset_lifecycle, "deleted", lambda *args: True)
    with server.app.test_request_context("/api/chat", method="POST", json=data, headers=headers):
        assert server._database_scope_guard() is None


def test_damaged_auxiliary_metadata_does_not_override_selected_tables(monkeypatch):
    ir = {
        "objects": [{"name": "dept", "table": "dept", "cn": "部门"}],
        "metric_layers": {"atomic": [None], "legacy": 42},
    }
    profile = {"unavailable_tables": []}
    monkeypatch.setattr(server, "_qa_anchor_ir", lambda *a: (ir, ["g"], None, profile))
    terms = [
        {"table": table, "column": "id", "name": name} for table, name in [("dept", "部门编号"), ("staff", "员工编号")]
    ]
    monkeypatch.setattr(server, "_governance", lambda: SimpleNamespace(terms=lambda *a: terms))
    monkeypatch.setattr(server, "_GLOSS_CACHE", {"ts": 0, "pairs": []})
    monkeypatch.setitem(sys.modules, "translate_cn", None)
    assert server._gloss_pairs() == []
    content = server.build_context("部门", focus_tables=["dept"])
    assert "部门编号" in content and "员工编号" not in content
    assert "dept" in server.build_context("部门", focus_tables=["missing"])
    assert server._qa_anchor_explanation({}, [{}]) == server._qa_anchor_explanation({}, [])


def test_stream_scope_error_carries_the_selected_ontology(monkeypatch):
    monkeypatch.setattr(server, "_qa_scope_error", lambda *a: "数据表不可用")
    r = server.app.test_client().post("/api/chat/stream", json={"q": "销售额", "nocache": True})
    assert "ontology_not_queryable" in r.text and "数据表不可用" in r.text


def test_negative_metric_observations_are_not_automatically_anomalies(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_qa_db", lambda: str(tmp_path / "orders.db"))
    monkeypatch.setattr(server, "q", Mock(return_value={"rows": [{"mn": -5, "mx": 5, "av": 0, "n": 2, "neg": 1}]}))
    row, = server._metric_baselines([{"table": "orders", "name": "毛利", "col": "margin"}])
    assert "观测区间[-5, 5]" in row and "1 行为负值" in row and "取决于业务规则" in row


def test_ui_version_includes_nested_resources_and_deletions(tmp_path, monkeypatch):
    import os

    patch_everywhere(monkeypatch, "HERE", str(tmp_path))
    root = tmp_path / "ui"
    client = server.app.test_client()

    def version():
        response = client.get("/api/uiver")
        assert response.cache_control.no_store
        return response.json["v"]

    assert version() == 0
    (root / "modules" / "graph").mkdir(parents=True)
    (root / "index.html").touch()
    initial = version()
    assert 0 < initial < 2**53 and version() == initial
    module = root / "modules/graph/view.js"
    module.write_text("v1")
    os.utime(module, (1000, 1000))
    first = version()
    module.write_text("v2 changed")
    os.utime(module, (1000, 1000))
    assert len({initial, first, version()}) == 3
    module.unlink()
    assert version() == initial
    (root / "modules/graph/view.css").touch()
    assert version() != initial
