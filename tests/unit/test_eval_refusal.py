# -*- coding: utf-8 -*-
"""评测区分答错、拒答与执行失败,库里没有数据的题要求拒答(DR-241)。"""
import json
import sqlite3
from pathlib import Path

import pytest

import qa_eval_stats as E
import server
import bp_eval
from tests.patching import patch_everywhere
import srv_state

ROOT = Path(__file__).resolve().parents[2]
GOLD = "SELECT count(*) FROM fact_sales_order"
ITEMS = [{"id": "Q", "q": "订单数", "gold_sql": GOLD, "gold_tables": ["fact_sales_order"], "tol": 0},
         {"id": "N", "q": "平均年龄", "refuse": True, "why": "没有年龄"}]


@pytest.fixture
def run(monkeypatch, tmp_path):
    patch_everywhere(monkeypatch, "_eval_items", lambda: ITEMS)
    patch_everywhere(monkeypatch, "_eval_result_file", lambda: str(tmp_path / "e.json"))
    monkeypatch.setattr(server, "_validate_sql_ontology", lambda *a: (True, ""))

    def go(answers):
        patch_everywhere(monkeypatch, "_eval_sql_gen", lambda q, ctx, model=None: answers[q])
        bp_eval._run_eval()
        return json.loads((tmp_path / "e.json").read_text(encoding="utf-8"))
    return go


def test_refusing_everything_shows_up_as_refused_answerable_questions(run):
    out = run({"订单数": ("", "看不懂"), "平均年龄": ("", "没有年龄")})
    s = out["summary"]["arms"]["A"]
    assert (s["wrong_rate"], s["over_refusal"], s["refusal_hit"], s["accuracy"]) == (0, 1, 1, 0.5)
    assert out["items"][0]["arms"]["A"]["refused"] and out["items"][0]["arms"]["A"]["correct"] is False
    assert out["unexecuted"] == 0 and out["scoring_version"] == bp_eval.EVAL_SCORING_VERSION == 4


def test_answering_without_data_counts_as_wrong(run):
    out = run({"订单数": (GOLD, ""), "平均年龄": ("SELECT 35", "")})
    s = out["summary"]["arms"]["A"]
    assert (s["wrong_rate"], s["over_refusal"], s["refusal_hit"]) == (0.5, 0, 0)
    row = out["items"][1]
    assert row["refuse"] and row["why"] == "没有年龄" and row["arms"]["A"]["correct"] is False and row["arms"]["A"]["ceiling"] is None
    assert out["arms"]["A"]["accepted"] == 1


def test_failed_queries_are_neither_wrong_nor_refused(run):
    s = run({"订单数": ("SELECT nope FROM fact_sales_order", ""), "平均年龄": ("SELECT nope", "")})["summary"]["arms"]["A"]
    assert (s["wrong_rate"], s["over_refusal"], s["refusal_hit"]) == (0, 0, 0)


@pytest.mark.parametrize("record,refuse,expected", [
    ({"state": "not_run"}, False, None), ({"refused": True}, False, "refused"), ({"gate_block": True}, True, "refused"),
    ({}, False, "failed"), ({"exec": True, "correct": True}, False, "correct"), ({"exec": True}, False, "wrong"),
    ({"exec": True, "correct": True}, True, "wrong")])
def test_outcome_of_one_run(record, refuse, expected):
    assert E.run_outcome(record, refuse) == expected


def test_rates_without_matching_questions_are_empty():
    assert E.refusal_summary([{"arms": {"a": {"runs": [{"state": "not_run"}]}}}], "a") == {
        "wrong_rate": None, "over_refusal": None, "refusal_hit": None, "answerable": 0, "unanswerable": 0}


def test_the_model_can_say_that_data_is_missing(runtime_queue, monkeypatch):
    monkeypatch.setattr(server, "_model_fits", lambda *a: True)
    runtime_queue({"refuse": " 没有年龄 "}, {"refuse": ""})
    assert bp_eval._eval_sql_gen("q", "ctx") == ("", "没有年龄")
    assert bp_eval._eval_sql_gen("q", "ctx")[0] is None


def test_shipped_questions_to_refuse_have_no_matching_columns():
    con = sqlite3.connect(f"file:{ROOT / 'examples/demo_metrics.db'}?mode=ro", uri=True)
    schema = " ".join(r[0] or "" for r in con.execute("SELECT sql FROM sqlite_master")).lower()
    con.close()
    assert not any(word in schema for word in ("birth", "survey", "questionnaire", "competitor", "stock_price"))
    for name in ("qa_set.json", "build_qa_set.json"):
        items = json.loads((ROOT / "benchmark" / name).read_text(encoding="utf-8"))["items"]
        assert sum(bool(it.get("refuse")) for it in items) == 4


def test_own_question_file_replaces_the_generated_questions(monkeypatch, tmp_path):
    own = tmp_path / "own.json"
    own.write_text(json.dumps({"items": ITEMS}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(server, "_active_source", lambda: {"id": "x"})
    monkeypatch.setattr(server, "_active_db", lambda: str(tmp_path / "own.db"))
    monkeypatch.delenv("DATAMIND_EVAL_SET", raising=False)
    assert bp_eval._eval_generated() and bp_eval._eval_set_sha256() is None
    monkeypatch.setenv("DATAMIND_EVAL_SET", str(own))
    assert not bp_eval._eval_generated() and [it["id"] for it in bp_eval._eval_items()] == ["Q", "N"]
    assert bp_eval._eval_set_sha256()
    monkeypatch.setenv("DATAMIND_EVAL_SET", str(tmp_path / "absent.json"))
    with pytest.raises(srv_state._ReadProblem):
        bp_eval._eval_items()
