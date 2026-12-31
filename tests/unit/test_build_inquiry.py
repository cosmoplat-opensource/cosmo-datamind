"""End-to-end build requests with deterministic database and engine inputs."""

import io
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

import server
import bp_build
import srv_build_proposals
import build_evidence
import ontology_turtle
import build_assembly
from tests.patching import patch_everywhere
import srv_build

PROPOSAL = {
    "objects": [{"name": "dept", "table": "dept", "kind": "entity"}, {"name": "emp", "table": "emp", "kind": "entity"}],
    "relations": [{"source": "emp", "target": "dept", "child_key": "dept_id", "parent_key": "dept_id", "verb": "归属"}],
}


@pytest.fixture
def catalog(tmp_path, make_sqlite, monkeypatch):
    db = make_sqlite(
        {
            "dept": ("dept_id INTEGER PRIMARY KEY", [(1,), (2,)]),
            "emp": ("eid INTEGER PRIMARY KEY, dept_id INTEGER", [(1, 1), (2, 2), (3, 2)]),
            "post": ("code TEXT", [("staff",)]),
        }
    )
    patch_everywhere(monkeypatch, "WORK", str(tmp_path))
    patch_everywhere(monkeypatch, "DB", db)
    patch_everywhere(monkeypatch, "_load_conns", lambda: [{"id": "remote", "kind": "mysql", "name": "archive"}])
    return db


def inquiry(**payload):
    return server.app.test_client().post("/api/build/inquire", json={"source": "demo", "q": "员工信息", **payload})


def events(**payload):
    response = inquiry(**payload)
    assert response.status_code == 200
    return [json.loads(s[6:]) for s in response.get_data(as_text=True).splitlines() if s.startswith("data: ")]


def test_scope_errors_and_interrupted_reads(catalog, monkeypatch, make_sqlite, runtime_queue):
    runtime_queue({})
    for args in ({"q": ""}, {"source": "remote"}, {"source": "missing"}, {"base_graph": "built_missing"}):
        assert events(**args)[-1]["type"] == "error"
    patch_everywhere(monkeypatch, "DB", make_sqlite({}, "empty.db"))
    assert events()[-2]["step"] == "scope_source"
    patch_everywhere(monkeypatch, "_sqlite_tables", lambda db: 1 / 0)
    failure = events()[-1]
    assert failure["type"] == "error" and "ZeroDivisionError" in failure["error"]


def test_extraction_unusable_replies_and_partial_semantic_review(runtime_queue, monkeypatch):
    runtime_queue(
        {"objects": [1]},
        "unparseable",
        (False, "busy"),
        {"0": True, "1": False, "2": "false", "bad": True},
        TimeoutError(),
    )
    for _ in range(3):
        assert srv_build_proposals._llm_extract_ontology("员工", {"docs": "说明", "refs": ["资产"], "schema": "emp"}, []) is None
    links = [{"source_concept": str(i), "target_concept": "dept"} for i in range(61)]
    assert srv_build_proposals._llm_semantic_review(links, {}) == {("0", "dept"): True, ("1", "dept"): False}
    runtime_queue("bad", (False, "offline"))
    for _ in range(2):
        assert srv_build_proposals._llm_semantic_review(links, {}) is None
    for unavailable in (None, SimpleNamespace(available=lambda: [])):
        monkeypatch.setitem(sys.modules, "agent_runtime", unavailable)
        assert srv_build_proposals._llm_semantic_review(links, {}) is None


def test_stream_only_emits_proposal_output(runtime_queue):
    rt, _ = runtime_queue()
    log = []

    def stream(sid, prompt, timeout, on_delta, on_reasoning=None):
        if on_reasoning:
            on_reasoning("internal trace")
        for fragment in ("emp", "loyee\n", "dept"):
            on_delta(fragment)
        return True, json.dumps(PROPOSAL)

    rt.run_turn_stream = stream
    result = srv_build_proposals._llm_extract_ontology("员工", {"docs": "", "refs": [], "schema": "emp"}, [], log=log.append)
    assert result["objects"] == PROPOSAL["objects"]
    assert "employee" in str(log) and "internal trace" not in str(log)


@pytest.mark.parametrize("repeat", [True, False])
def test_incremental_build_preserves_graph_and_reports_stability(catalog, monkeypatch, tmp_path, runtime_queue, repeat):
    graph = tmp_path / "built_base.json"
    graph.write_text(
        json.dumps(
            {
                "scenario": {"name": "人员"},
                "objects": [{"name": "pre", "table": "post"}],
                "relations": [],
                "build_manifest": {"references": {"mode": "invalid"}},
            }
        )
    )
    runtime_queue({"name": "人事"}, PROPOSAL, PROPOSAL if repeat else "bad", {"0": True}, "员工归属部门。")
    if not repeat:
        monkeypatch.setattr(srv_build.key_links, "propose", broken)
    output = events(base_graph="built_base", stability=True, tables=["emp", "dept", "post"])
    steps = {e["step"]: e["ok"] for e in output if e["type"] == "step"}
    assert output[-1]["type"] == "done" and output[-1]["graph_key"] == "built_base"
    assert steps["stability"] is repeat
    assert "pre" in {o["name"] for o in json.loads(graph.read_text())["objects"]}
    assert any(e["type"] == "log" for e in output)


def broken(*args, **kwargs):
    raise RuntimeError("optional step offline")


@pytest.mark.parametrize("deadline", [True, False])
def test_optional_stage_failure_is_reported_without_losing_graph(catalog, runtime_queue, monkeypatch, deadline):
    runtime_queue("invalid", PROPOSAL, (False, "busy"), (False, "busy"))

    def stage(fn, secs):
        yield "tick", 1
        yield "done", None, None if deadline else ValueError(), deadline

    monkeypatch.setattr(server, "_cancellable_stream", stage)
    for name in ("_attach_arithmetic", "_attach_data_catalog"):
        patch_everywhere(monkeypatch, name, broken)
    monkeypatch.setattr(srv_build.metric_pipeline, "run", broken)
    clean = server.build_cleaning
    monkeypatch.setattr(clean, "available", lambda directory: deadline)
    monkeypatch.setattr(clean, "run_after_build", broken)
    result = events(workload=["员工所属的部门"], skills=[clean.SKILL])
    failed = {e["step"] for e in result if e["type"] == "step" and not e["ok"]}
    assert {
        "data_catalog",
        "data_grounding",
        "workload_concepts",
        "arithmetic_witness",
        "metric_mining",
        "cross_check",
    } <= failed
    assert result[-1]["type"] == "done" and sum(e["type"] == "tick" for e in result) >= 2


def test_quick_build_timeout_does_not_replace_graph(catalog, monkeypatch, tmp_path, runtime_queue):
    graph = tmp_path / "built_old.json"
    original = '{"objects":[{"name":"employee"}]}'
    graph.write_text(original)
    runtime_queue({})

    def timeout(*args):
        yield "tick", 2
        yield "done", None, ValueError("invalid"), False
        yield "done", None, None, True

    monkeypatch.setattr(server, "_bounded_stream", timeout)
    killed = []

    def wait(timeout):
        raise subprocess.TimeoutExpired("build", timeout)

    proc = SimpleNamespace(poll=lambda: None, stdout=io.StringIO(""), wait=wait, kill=lambda: killed.append(True))
    monkeypatch.setattr(srv_build.subprocess, "Popen", lambda *a, **kw: proc)
    assert events(base_graph="built_old")[-1]["type"] == "error"
    assert killed and graph.read_text() == original


def test_evidence_accepts_only_readable_assets_and_caps_workbook(catalog, tmp_path, monkeypatch):
    import openpyxl

    wb = openpyxl.Workbook()
    wb.create_sheet().append(["说明"])
    for n in range(2):
        ws = wb.create_sheet("人数" + str(n))
        ws.append(["指标名称", "指标说明", "口径", None])
        ws.append([None] * 4)
        ws.append([None, "无名称"])
        for i in range(10):
            ws.append([f"人数{n}_{i}", "员工人数", "count(eid)"])
    path = tmp_path / "uploads_staff.xlsx"
    wb.save(path)
    for name in ("bad.xlsx", "photo.png", "query.sql"):
        (tmp_path / ("uploads_" + name)).write_text("SELECT * FROM emp")
    for name in ("file.zip", "broken.sql"):
        (tmp_path / ("uploads_" + name)).mkdir()
    monkeypatch.setattr(server, "_QA_SKILLS_F", str(path))
    monkeypatch.setattr(build_evidence.build_prep, "_comments", lambda c: ({}, {("emp", "eid"): "员工编号"}, {}))
    assert "人数0_0" in build_evidence._read_asset_text("staff.xlsx")
    assert "人数0_9" not in build_evidence._read_asset_text("staff.xlsx")
    assert not any(build_evidence._read_asset_text(name) for name in ("missing.csv", "bad.xlsx", "file.zip", "broken.sql"))
    sqls, rows, skills, _ = server._metric_inputs()
    assert sqls == {"query.sql": "SELECT * FROM emp"} and not skills
    assert len(rows) == 20 and rows[0]["formula"] == "count(eid)"
    ev = build_evidence._gather_evidence(catalog, query="emp 员工编号")
    assert "photo.png" in str(ev["refs"]) and "员工编号" in ev["docs"]
    assert build_evidence._glossary_rows(path, cap=1) == rows[:1]
    assert not build_evidence._glossary_rows(path, cap=0)


def test_source_database_mapping(catalog, monkeypatch):
    patch_everywhere(monkeypatch, "_load_conns", lambda: [{"id": "other"}, {"id": "local", "path": catalog}])
    assert server._db_for_source("demo") == server._db_for_source("local") == catalog
    assert server._db_for_source("uploads") == server.UPLOAD_DB
    assert server._db_for_source("missing") is None


def test_sampled_metadata_is_available_to_build_but_internal_tables_are_hidden(catalog, monkeypatch, tmp_path):
    import sqlite3

    with sqlite3.connect(catalog) as db:
        db.executescript("""
            create table _dm_tables(table_name,comment);
            insert into _dm_tables values ('emp','职工档案');
            create table _dm_columns(table_name,column_name,type,comment);
            insert into _dm_columns values ('emp','eid','INTEGER','职工号');
        """)
    ev = build_evidence._gather_evidence(catalog)
    assert "职工号" in ev["docs"] and "职工档案" in ev["docs"]
    assert set(ev["tab_cols"]) == {"emp", "dept", "post"}
    assert not build_evidence._gather_evidence(tmp_path / "missing.db")["tab_cols"]
    patch_everywhere(monkeypatch, "_quote_ident", broken)
    assert build_evidence._gather_evidence(catalog)["tab_cols"]["emp"] == []


def test_upload_query_enriches_scope_and_filters_weak_inferred_keys(catalog, monkeypatch, runtime_queue, tmp_path):
    patch_everywhere(monkeypatch, "UPLOAD_DB", catalog)
    runtime_queue((False, "unavailable"), PROPOSAL, {}, "摘要")
    keys = [
        dict(PROPOSAL["relations"][0], child_table="emp", alternative=True),
        dict(
            source="post", target="dept", child_table="post", child_key="code", parent_key="dept_id", origin="key_match"
        ),
    ]
    monkeypatch.setattr(srv_build.key_links, "propose", lambda *a, **kw: keys)
    clean = server.build_cleaning
    monkeypatch.setattr(clean, "available", lambda _: True)
    monkeypatch.setattr(clean, "run_after_build", lambda *a: {})
    monkeypatch.setattr(clean, "build_step_text", lambda _: "核验完毕")
    monkeypatch.setattr(clean, "clean_step_text", lambda _: "无调整")
    patch_everywhere(monkeypatch, "_codebook_relations", broken)
    stream = events(source="uploads", tables=["emp", "dept", "post"], skills=[clean.SKILL])
    assert stream[-1]["type"] == "done", stream[-3:]
    steps = {item["step"]: item["ok"] for item in stream if item["type"] == "step"}
    assert steps["coverage_fill"] and steps["key_links"] and not steps["codebook_links"]
    ir = json.loads((tmp_path / (stream[-1]["graph_key"] + ".json")).read_text())
    assert not any(r.get("source_concept") == "post" and r.get("status") == "verified" for r in ir["relations"])


def test_review_history_reuses_cache_and_deduplicates_rejected_patterns(catalog, tmp_path, monkeypatch):
    rejected = dict(source="a", target="b", verb="归属", human_review="rejected")
    data = {
        "objects": [{"id": "a", "table": "emp"}, {"id": "b", "table": "dept"}],
        "links": [rejected, rejected, dict(rejected, target=""), dict(rejected, verb="主管")],
    }
    (tmp_path / "built_review.json").write_text(json.dumps(data))
    patch_everywhere(monkeypatch, "_ACC_CACHE", dict(ts=0, val=None))
    patch_everywhere(monkeypatch, "load_ir_edited", broken)
    assert len(srv_build_proposals._rejected_patterns(limit=2)) == 2
    history = srv_build_proposals._review_history(force=True)
    patch_everywhere(monkeypatch, "_iter_all_irs", broken)
    assert srv_build_proposals._review_history() == history


def test_cancelled_build_stops_at_last_progress_event(catalog, monkeypatch):
    from unittest.mock import Mock

    run = Mock()
    monkeypatch.setattr(server.observability, "Run", Mock(return_value=run))

    def cancel(generate, meta):
        gen = generate()
        assert next(gen).startswith("data: ")
        gen.close()
        raise RuntimeError("cancelled")

    patch_everywhere(monkeypatch, "_build_job_start", cancel)
    with (
        server.app.test_request_context("/api/build/inquire", json={"source": "demo", "q": "工单"}),
        pytest.raises(RuntimeError, match="cancelled"),
    ):
        bp_build.build_inquire()
    run.finish.assert_called_once_with("aborted")


def test_partial_evidence_budget_preserves_existing_attributes(catalog, monkeypatch):
    from unittest.mock import Mock

    ir = {"objects": [{"table": "emp", "name": "员工"}], "derived": [None]}
    clock = Mock(side_effect=[0, 35])
    monkeypatch.setattr(server, "time", SimpleNamespace(monotonic=clock))
    build_assembly._attach_arithmetic(catalog, ir)
    assert ir["arithmetic"] == []
    merged, _ = build_assembly._merge_ir(ir, {"objects": [dict(ir["objects"][0], attrs=[{"col": "eid"}])]})
    assert merged["objects"][0]["field_count"] == 1


def test_legacy_scenario_is_preserved_across_reports_and_iteration():
    import osi_export
    from build_quality import evaluate

    legacy = {"scenario": "采购", "objects": [{"name": "供应商", "table": "vendors"}], "relations": []}
    assert "采购" in osi_export.to_yaml(legacy)
    assert evaluate(legacy)["result"]
    merged, _ = build_assembly._merge_ir(legacy, {"objects": []})
    assert merged["scenario"]["name"] == "采购" and legacy["scenario"] == "采购"
    assert "采购" in ontology_turtle._ir_to_turtle("test", legacy)


@pytest.mark.parametrize("explicit", [False, True])
def test_incremental_build_forks_if_base_changes_during_grounding(
    catalog, tmp_path, monkeypatch, runtime_queue, explicit
):
    graph = tmp_path / "built_base.json"
    graph.write_text(
        json.dumps(
            {
                "scenario": "人事",
                "objects": [{"name": "pre", "table": "post"}],
                "relations": [],
                "build_manifest": {"references": {"industry": "retired"}},
            }
        )
    )
    runtime_queue({"name": "人事"}, PROPOSAL, {"0": True}, "汇总员工与部门的关系。")
    grounding = srv_build_proposals._data_grounding
    updated = {"scenario": {"name": "并发编辑"}, "objects": []}
    concept = {"name": "员工编码", "table": "emp", "column": "eid", "status": "candidate"}

    def concurrent_edit(*args, **kw):
        result = grounding(*args, **kw)
        graph.write_text(json.dumps(updated))
        return {**result, "concepts": [concept]}

    patch_everywhere(monkeypatch, "_data_grounding", concurrent_edit)
    args = {"references": {"industry": "none"}} if explicit else {}
    stream = events(base_graph="built_base", tables=["emp", "dept", "post"], **args)
    assert stream[-1]["type"] == "done" and stream[-1]["graph_key"] != "built_base"
    assert json.loads(graph.read_text()) == updated
    result = json.loads((tmp_path / (stream[-1]["graph_key"] + ".json")).read_text())
    assert result["scenario"]["forked_from"] == "built_base"
    assert concept in result["concepts"]
    assert any(item.get("step") == "merge_conflict" for item in stream)


def test_build_summary_strips_surrounding_space(runtime_queue):
    runtime_queue("  员工归属部门。  ")
    assert srv_build_proposals._build_summary("人事", "人事", PROPOSAL) == "员工归属部门。"


def test_build_summary_preserves_role_and_distinguishes_semantic_review(runtime_queue):
    ir = {"objects": [{"name": "工单"}, {"name": "工序", "kind": "event"}],
          "links": [{"source": "工单", "target": "工序", "role": "末道工序",
                     "status": "verified", "semantic": "pass", "semantic_status": "disputed"}]}
    _, calls = runtime_queue("<think>草稿</think>未核实的结论")
    assert srv_build_proposals._build_summary("工序", "工艺", ir) is None
    data = json.loads(calls[0][0].split("\n", 1)[1])
    row, = data["关系样例"]
    assert row["role"] == "末道工序" and row["semantic"] == "disputed" and not row["usable_for_cq"]
    assert data["统计"] == ("本体“工艺”包含 2 个对象类型，其中 1 个为事件类型。对象类型包括工单、工序。"
                          "共记录 1 条关系，标为已通过数据验证的有 1 条。语义审核存疑或否决的关系有 1 条。")
    assert "对象类型包括" not in build_assembly._build_rule_summary("空模型", {})
    assert srv_build_proposals._build_summary("工序", "工艺", {"objects": [{"name": "工" * 8001}]}) is None
    assert len(calls) == 1


@pytest.mark.parametrize("reply", ["", "  ", "</analysis>草稿", "甲" * 1401])
def test_build_summary_rejects_empty_internal_or_truncated_text(runtime_queue, reply):
    runtime_queue(reply)
    assert srv_build_proposals._build_summary("人事", "人事", PROPOSAL) is None


@pytest.mark.parametrize("use_actions", [False, True])
def test_scope_preview_and_final_artifact(catalog, tmp_path, runtime_queue, monkeypatch, use_actions):
    q = "请仅使用 EMP、dept 这两张表，识别部门与员工关系。"
    client = server.app.test_client()
    args = {"q": q, "source": "demo"}
    endpoint = "/api/build/scope"
    assert client.post(endpoint, json=args).get_json() == {"tables": ["emp", "dept"], "available": 3}
    for bad in ({"tables": ["post"]}, {"tables": "post"}, {"q": "仅使用emp和unknown"}, {"q": []}):
        assert client.post(endpoint, json={**args, **bad}).status_code == 400
    assert inquiry(include_actions="false").status_code == 400
    assert inquiry(q=1).status_code == 400
    assert events(q=q, tables=["post"])[-1]["type"] == "error"
    assert not list(tmp_path.glob("built_*.json"))
    actions = [
        {"id": "notify", "object_table": "dept"},
        {"id": "out", "object_table": "post", "object": "dept"},
        {"id": "unbound"},
    ]
    patch_everywhere(monkeypatch, "_load_ats", lambda: actions)
    runtime_queue({"name": "人事"}, {"objects": [*PROPOSAL["objects"], {"table": "post", "name": "post"}],
                                  "relations": PROPOSAL["relations"]}, {"0": True}, "核对部门。")
    last = events(q=q, include_actions=use_actions)[-1]
    assert last["type"] == "done", last
    ir = json.loads((tmp_path / (last["graph_key"] + ".json")).read_text())
    assert {x["table"] for x in ir["objects"] if x.get("table")} == {"emp", "dept"}
    assert [x["action_id"] for x in ir["objects"] if x.get("kind") == "action"] == (["notify"] if use_actions else [])
    bindings = [r for r in ir["relations"] if r.get("evidence", {}).get("source") == "action_registry"]
    assert len(bindings) == int(use_actions)
    if use_actions:
        assert bindings[0]["status"] == "candidate" and "review" in bindings[0]
    assert ir["build_manifest"]["scope"] == {"tables": ["emp", "dept"], "include_actions": use_actions}
    assert ir["scenario"]["relation_count"] == len(ir["relations"])
    assert not list(tmp_path.glob("pending_*.json"))
