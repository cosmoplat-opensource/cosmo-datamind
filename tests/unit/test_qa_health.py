# -*- coding: utf-8 -*-
"""问数质量汇总、没听懂的说法和追加别名(DR-242)。"""
import datetime as dt
import json

import pytest

import bp_qa_health
import observability
import qa_health as Q
import server
import srv_graph_edits
import store
from tests.unit.test_monthly_metrics import body, tutorial  # noqa: F401

IR = {"objects": [{"name": "Machine", "table": "dim_machine", "cn": "设备", "aliases": ["机器"], "attrs": [{"col": "down_hours", "cn": "停机时长"}]},
                  {"name": "Shop", "table": "dim_shop", "cn": "车间"}],
      "metric_layers": {"atomic": [{"name": "销售额", "synonyms": ["营业额"]}]},
      "concepts": [{"name": "干燥工序", "aliases": ["烘干"]}, "bad"]}


def test_only_words_missing_from_the_ontology_are_picked():
    vocab = Q.vocabulary(IR)
    assert Q.unknown_terms("请问2025年3月各机台的停机时长是多少?", vocab) == ["机台"]
    assert Q.unknown_terms("上个月每个车间的营业额和烘干数量", vocab) == []
    assert Q.unknown_terms("How many lathes and machines had down hours last month?", vocab) == ["lathe"]
    assert Q.unknown_terms(None, vocab) == [] and Q.unknown_terms("机器坏", vocab) == []   # 已知名称旁边的单字不算
    assert Q.vocabulary(None) == (set(), set())


def test_terms_are_counted_per_graph_and_source_and_trimmed(monkeypatch):
    rows = Q.note_terms([], ["机台"], graph="g", source="a")
    rows = Q.note_terms(rows, ["机台"], graph="g", source="b")
    rows = Q.note_terms(rows, ["机台", "班组"], graph="g", source="a")
    assert [(r["term"], r["source"], r["n"]) for r in rows][0] == ("机台", "a", 2) and len(rows) == 3
    vocab = Q.vocabulary(IR)
    assert [r["term"] for r in Q.pending_terms(rows, "a", lambda g: vocab)] == ["机台"]
    assert Q.pending_terms(rows, "a", lambda g: None) == []
    learned = {**IR, "objects": [{**IR["objects"][0], "aliases": ["机台"]}]}
    assert Q.pending_terms(rows, "a", lambda g: Q.vocabulary(learned)) == []
    rows[-1]["ignored"] = True
    monkeypatch.setattr(Q, "MAX_TERMS", 2)
    assert [bool(r.get("ignored")) for r in Q.note_terms(rows, [], graph="g", source="a")] == [True, False]


@pytest.fixture
def events(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAMIND_OBS_DIR", str(tmp_path))
    folder = tmp_path / "obs"
    folder.mkdir()

    def write(day, *rows):
        lines = [json.dumps({"kind": "qa", "event": "finish", **r}) if isinstance(r, dict) else r for r in rows]
        (folder / day.strftime("events-%Y%m%d.jsonl")).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder, write


def test_summary_reads_several_days_and_survives_damaged_lines(events):
    folder, write = events
    today = dt.date(2026, 3, 2)
    write(today, {"source": "a", "state": "answered", "ms": 1000}, {"source": "a", "state": "unanswered", "ms": 3000, "reasons": ["fanout"]},
          {"source": "a", "state": "answered", "cached": True, "ms": 1}, {"source": "b", "state": "answered"},
          '{"kind":"qa","event":"finish"', {"event": "step", "step": '"finish"'}, '["qa","finish"]')
    write(today - dt.timedelta(days=2), {"source": "a", "status": "error", "ms": 9000}, {"source": "a", "status": "ok"},
          {"source": "a", "status": "aborted", "ms": 5}, {"source": "a", "state": "partial", "partial_data": True, "reasons": ["fanout", "other"]})
    out = Q.summarize(str(folder), 3, "a", today)
    assert out["total"] == 7 and [d["total"] for d in out["days"]] == [4, 0, 3]
    assert out["states"] == {"answered": 2, "partial": 1, "unanswered": 1, "awaiting_choice": 0, "unconfirmed": 0, "error": 1, "aborted": 1, "unrecorded": 1}
    assert out["reasons"] == [{"reason": "fanout", "n": 2}, {"reason": "other", "n": 1}]
    assert (out["cached"], out["partial_data"], out["seconds"]) == (1, 1, {"p50": 3.0, "p95": 9.0})
    assert Q.summarize(str(folder), 1, None, today)["total"] == 4


@pytest.mark.parametrize("route", ["/api/chat", "/api/chat/stream"])
def test_an_unanswered_question_is_counted_without_storing_it(tutorial, events, monkeypatch, tmp_path, route):  # noqa: F811
    client = tutorial[0]
    terms = store.JsonStore(str(tmp_path / "terms.json"), default=[])
    monkeypatch.setattr(server, "_TERMS_STORE", terms)
    monkeypatch.setitem(bp_qa_health._deps, "terms", terms)
    question = "各炉膛的平均温度是多少"
    for _ in range(2):
        client.post(route, json=body(question)).get_data()
    out = client.get("/api/qa/health?days=1").get_json()
    assert out["states"]["unanswered"] == 2 and out["reasons"] and out["feedback"]["open"] >= 0
    raw = "".join(p.read_text(encoding="utf-8") for p in events[0].iterdir())
    assert question not in raw and "炉膛" not in raw
    assert question not in (tmp_path / "terms.json").read_text(encoding="utf-8")
    listed = client.get("/api/qa/terms").get_json()
    assert "炉膛" in [t["term"] for t in listed["terms"]] and listed["graphs"]["built_tutorial"]["objects"]
    assert client.post("/api/qa/terms/ignore", json={"term": "炉膛", "graph": "built_tutorial"}).get_json() == {"ok": True}
    assert "炉膛" not in [t["term"] for t in client.get("/api/qa/terms").get_json()["terms"]]
    assert client.post("/api/qa/terms/ignore", json={"term": "x"}).status_code == 404


def test_answered_questions_and_the_off_switch_leave_no_terms(monkeypatch):
    class Refuse:
        def update(self, fn):
            raise AssertionError("不应写入")
    monkeypatch.setattr(server, "_TERMS_STORE", Refuse())
    missing = {"answer_status": {"state": "unanswered"}, "anchor": {"ontology": {"keys": ["demo"]}}}
    server._qa_note_terms("炉膛温度", {"answer_status": {"state": "answered"}}, "s")
    server._qa_note_terms("炉膛温度", {**missing, "anchor": None}, "s")
    server._qa_note_terms("炉膛温度", None, "s")
    monkeypatch.setenv("DATAMIND_QA_TERMS", "0")
    server._qa_note_terms("炉膛温度", missing, "s")


def test_a_failing_term_store_does_not_break_the_answer(monkeypatch, caplog):
    class Broken:
        def update(self, fn):
            raise store.StoreCorruptError("x")
    monkeypatch.setattr(server, "_TERMS_STORE", Broken())
    server._qa_note_terms("炉膛温度", {"answer_status": {"state": "unanswered"}, "anchor": {"ontology": {"keys": ["demo"]}}}, "s")
    assert "StoreCorruptError" in caplog.text


@pytest.mark.parametrize("data,gates,expected", [
    (None, [], {"state": "unrecorded", "partial_data": False, "cached": False, "reasons": None}),
    ({"answer_status": {"state": "unanswered"}}, [], {"state": "unanswered", "partial_data": False, "cached": False, "reasons": ["no_result"]}),
    ({"answer_status": {"state": "partial"}, "data_coverage": {"basis": "sample"}, "cached": True}, ["fanout", "fanout"],
     {"state": "partial", "partial_data": True, "cached": True, "reasons": ["fanout"]}),
    ({"answer_status": {"state": "answered"}}, ["fanout"], {"state": "answered", "partial_data": False, "cached": False, "reasons": None})])
def test_outcome_written_to_the_run_record(data, gates, expected):
    assert server._qa_outcome(data, gates) == expected


@pytest.mark.parametrize("days", ["0", "91", "x"])
def test_period_is_checked(days):
    r = server.app.test_client().get("/api/qa/health?days=" + days)
    assert r.status_code == 400 and r.get_json()["code"] == "invalid_param"


def test_an_alias_is_added_next_to_the_existing_ones():
    ir = json.loads(json.dumps(IR))

    def add(target, alias):
        srv_graph_edits.apply_any(ir, {"op": "add_alias", "target": "obj:" + target, "params": {"alias": alias}, "reviewer": "李工"})
    add("Machine", " 机台 ")
    add("Machine", "机台")
    assert ir["objects"][0]["aliases"] == ["机器", "机台"]
    for target, alias, why in (("Machine", "车间", "已经是"), ("Machine", " ", "不能为空"), ("没有", "x", "不存在")):
        with pytest.raises(ValueError, match=why):
            add(target, alias)
    ir["objects"][0]["aliases"] = [str(i) for i in range(20)]
    with pytest.raises(ValueError, match="上限"):
        add("Machine", "新词")
    ir["objects"][0]["aliases"] = "机器"
    add("Machine", "新词")
    assert ir["objects"][0]["aliases"] == ["机器", "新词"]


def test_events_go_where_the_summary_reads(events):
    observability.Run("qa").finish("ok", state="answered", source="a")
    assert Q.summarize(observability.obs_dir(), 1, "a")["states"]["answered"] == 1
