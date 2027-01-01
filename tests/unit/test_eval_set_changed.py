"""成绩页说明题集是否已变(DR-267)。"""
import json

import bp_eval
import server
from tests.patching import patch_everywhere


def results(tmp_path, monkeypatch, doc):
    path = tmp_path / "eval_results.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    patch_everywhere(monkeypatch, "_eval_result_file", lambda: str(path))
    return server.app.test_client().get("/api/eval/results").json


def test_results_of_an_earlier_question_set_are_marked(tmp_path, monkeypatch):
    items = bp_eval._eval_items()
    now = bp_eval._eval_set_sha256()
    same = results(tmp_path, monkeypatch, {"items": [], "ledger": {"question_set_sha256": now}})
    assert same["set_now"] == {"n": len(items), "changed": False}
    old = results(tmp_path, monkeypatch, {"items": [], "ledger": {"question_set_sha256": "0" * 64}})
    assert old["set_now"]["changed"] is True


def test_results_without_a_recorded_digest_compare_question_numbers(tmp_path, monkeypatch):
    ids = [{"id": i["id"]} for i in bp_eval._eval_items()]
    assert results(tmp_path, monkeypatch, {"items": ids})["set_now"]["changed"] is False
    assert results(tmp_path, monkeypatch, {"items": ids[:3]})["set_now"]["changed"] is True


def test_an_unreadable_question_set_does_not_hide_the_results(tmp_path, monkeypatch):
    def broken():
        raise bp_eval._ReadProblem("评测题集格式错误", 422)
    monkeypatch.setattr(bp_eval, "_eval_items", broken)
    found = results(tmp_path, monkeypatch, {"items": [], "summary": {"A": 1}})
    assert found["set_now"] is None and found["summary"] == {"A": 1}
