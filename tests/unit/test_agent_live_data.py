"""本体对话和根因诊断取数:查询由服务端核对后执行,结果交给模型;不把智能体指向别的服务。"""
import json
from types import SimpleNamespace

import pytest

import agent_data
import server
import bp_ontology_chat
from tests.patching import patch_everywhere

IR = {"objects": [
    {"id": "job", "cn": "加工单", "table": "jobs", "attrs": [{"col": "id"}, {"col": "line_id", "cn": "产线编号"}, {"col": "bad", "cn": "不良数"}]},
    {"id": "line", "cn": "产线", "table": "lines", "attrs": [{"col": "id"}, {"col": "title", "cn": "名称"}]}],
    "links": [{"source": "job", "target": "line", "status": "verified", "verb": "属于",
               "evidence": {"child_key": "line_id", "parent_key": "id", "source": "declared_fk"}}]}
GOOD = {"why": "各产线不良", "sql": "SELECT l.title, SUM(j.bad) AS bad FROM jobs j JOIN lines l ON j.line_id = l.id GROUP BY l.title"}
OUTSIDE = {"why": "越界", "sql": "SELECT * FROM salaries"}
WRITE = {"why": "写入", "sql": "DELETE FROM jobs"}


@pytest.fixture
def plant(tmp_path, monkeypatch, make_sqlite):
    db = make_sqlite({"jobs": ("id INTEGER PRIMARY KEY, line_id INTEGER, bad INTEGER", [(1, 1, 7), (2, 1, 9), (3, 2, 1)]),
                      "lines": ("id INTEGER PRIMARY KEY, title TEXT", [(1, "甲线"), (2, "乙线")]),
                      "salaries": ("id INTEGER", [(424242,)])})
    patch_everywhere(monkeypatch, "DB", str(db))
    patch_everywhere(monkeypatch, "CHATS_F", str(tmp_path / "chats.json"))
    patch_everywhere(monkeypatch, "load_ir_edited", lambda key: IR)
    monkeypatch.setattr(server, "_active_ir", lambda: IR)
    return db


def _chat(monkeypatch, rt, message="加工单的不良数按产线怎么分布？"):
    patch_everywhere(monkeypatch, "runtime_cached", lambda name: rt)
    return server.app.test_client().post("/api/ont/chat", json={"id": "a", "graph": "demo", "message": message}).get_json()


def _diagnose():
    reply = server.app.test_client().post("/api/diagnose/stream", json={"q": "加工单不良偏高"})
    return [json.loads(x[6:]) for x in reply.text.splitlines() if x.startswith("data: ")]


def test_chat_answers_from_query_results(plant, monkeypatch, runtime_queue):
    rt, calls = runtime_queue({"queries": [GOOD, OUTSIDE, WRITE]}, "甲线 16，乙线 1。")
    got = _chat(monkeypatch, rt)
    assert got["reply"] == "甲线 16，乙线 1。" and [x["ok"] for x in got["queries"]] == [True, False, False]
    first, second = calls[0][0], calls[1][0]
    assert "line_id(产线编号)" in first and "⋈ jobs.line_id = lines.id" in first
    assert "甲线 | 16" in second and "424242" not in second and "拒绝:" in second
    assert server.q("SELECT COUNT(*) AS n FROM jobs")["rows"] == [{"n": 3}]
    assert bp_ontology_chat._chats()["a"]["messages"][-1]["text"] == "甲线 16，乙线 1。"


def test_chat_without_data_needs_one_call(plant, monkeypatch, runtime_queue):
    rt, calls = runtime_queue('好的。\nEDIT_OP:{"op":"set_alias","target":"obj:job","params":{"aliases":"工单"},"reason":"x"}')
    got = _chat(monkeypatch, rt, "给加工单加别称工单")
    assert got["suggested_op"]["op"] == "set_alias" and got["queries"] == [] and len(calls) == 1


def test_chat_never_shows_an_unanswered_query_request(plant, monkeypatch, runtime_queue):
    ask = {"queries": [GOOD]}
    rt, calls = runtime_queue(ask, ask, ask)
    got = _chat(monkeypatch, rt)
    assert "没有得到结论" in got["reply"] and len(got["queries"]) == 1 and len(calls) == 3
    assert "不能再提出查询" in calls[2][0]


def test_chat_on_another_source_offers_no_queries(plant, monkeypatch, runtime_queue):
    monkeypatch.setattr(server, "_source_graph_path", lambda ir: None)
    rt, calls = runtime_queue({"queries": [GOOD]})
    got = _chat(monkeypatch, rt)
    assert "可查询的表" not in calls[0][0] and got["queries"] == [] and len(calls) == 1


def test_diagnosis_cites_only_queries_that_ran(plant, runtime_queue):
    cause = {"cause": "甲线不良集中", "path": "产线→加工单", "evidence": "甲线 16", "queries": [1, 2, 9, True], "confidence": "verified"}
    _, calls = runtime_queue({"queries": [GOOD, OUTSIDE]}, {"causes": [cause, {"cause": "人员", "path": "产线"}], "checklist": ["看甲线"]})
    events = _diagnose()
    done = events[-1]
    assert [c["queries"] for c in done["causes"]] == [[1], []] and len(done["queries"]) == 2
    assert "⋈ jobs.line_id = lines.id" in calls[0][0] and "甲线 | 16" in calls[1][0]
    assert any(e.get("step") == "query_data" and e["ok"] for e in events)


def test_diagnosis_can_rewrite_a_rejected_query_once(plant, runtime_queue):
    _, calls = runtime_queue({"queries": [OUTSIDE]}, {"queries": [GOOD]}, {"causes": [{"cause": "x", "path": "加工单", "queries": [2]}]})
    events = _diagnose()
    assert [e["ok"] for e in events if e.get("step") == "query_data"] == [False, True]
    assert events[-1]["causes"][0]["queries"] == [2] and "不能再提出查询" in calls[2][0]


def test_quality_blocks_apply_to_agent_queries(plant, monkeypatch):
    run = bp_ontology_chat._agent_runner(IR)
    assert "甲线 | 16" in run(GOOD["sql"])
    monkeypatch.setattr(server, "_governance", lambda: SimpleNamespace(blocking=lambda **kw: "不良数未通过质量检查"))
    assert run(GOOD["sql"]) == "拒绝:不良数未通过质量检查"


@pytest.mark.parametrize("data", [None, [], {"queries": "x"}, {"queries": [1, {"sql": 2}, {"sql": " "}]}])
def test_malformed_requests_are_ignored(data):
    assert agent_data.requested(data) == []


def _upstream():
    class Runtime:
        _REMINDER = "curl http://127.0.0.1:8091"
    return SimpleNamespace(_skill_system_prompt=lambda: "8091", Runtime=Runtime)


def test_upstream_instructions_are_replaced(monkeypatch):
    monkeypatch.delenv("ONTOLOGY_API", raising=False)
    monkeypatch.delenv("CLAUDE_SKILL_FILE", raising=False)
    up = _upstream()
    assert agent_data.attach(up) and not agent_data.attach(SimpleNamespace())
    assert "127.0.0.1" not in up._skill_system_prompt() + up.Runtime._REMINDER
    monkeypatch.setenv("ONTOLOGY_API", "http://ontology.example")
    kept = _upstream()
    assert not agent_data.attach(kept) and kept._skill_system_prompt() == "8091"
