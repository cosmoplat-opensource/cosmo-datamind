"""Measurement failures and feedback replay must remain distinct from wrong answers."""

import json
import sys
from unittest.mock import Mock

import pytest
import server
import bp_eval
from tests.patching import patch_everywhere


def test_eval_sql_engine_responses(runtime_queue, monkeypatch):
    monkeypatch.setattr(server, "_model_fits", lambda *a: True)
    _, calls = runtime_queue(
        {"sql": " SELECT 1 "}, TypeError(), {"sql": "SELECT 2"}, TimeoutError(), "{}", "bad", "{bad}", (False, "failed")
    )
    assert bp_eval._eval_sql_gen("q", "ctx", "m") == ("SELECT 1", "")
    assert calls[-1][1]["model"] == "m"
    # 旧运行时不接受 model 参数:退回不带模型的调用,不把这道题记成引擎失败
    assert bp_eval._eval_sql_gen("q", "ctx", "m") == ("SELECT 2", "")
    assert calls[-2][1]["model"] == "m" and "model" not in calls[-1][1]
    for _ in range(5):
        sql, error = bp_eval._eval_sql_gen("q", "ctx")
        assert not sql and error
    monkeypatch.setitem(sys.modules, "agent_runtime", None)
    assert bp_eval._eval_sql_gen("q", "ctx")[0] is None


def test_evaluation_outputs_distinguish_null_error_and_rejection(tmp_path, monkeypatch, runtime_queue):
    assert bp_eval._eval_value({}) is None and bp_eval._eval_value({"rows": [{"value": None}]}) is None
    assert bp_eval._eval_value({"rows": [{"value": "pending"}]}) == "pending"
    item = {
        "id": "q",
        "q": "总数",
        "gold_sql": "SELECT 1 AS n",
        "gold_tables": ["missing table"],
        "exact": True,
        "gold": 1,
    }
    assert bp_eval._eval_judge(item, 1) and not bp_eval._eval_judge(item, 1.01)
    assert not bp_eval._eval_judge(item, None) and not bp_eval._eval_judge(item, "abc")
    cache = {}
    ref = bp_eval._eval_reference(item, cache)
    assert bp_eval._eval_reference(item, cache) is ref and ref["rows"]
    assert bp_eval._eval_reference(dict(item, id="missing", gold_sql="SELECT x FROM absent"), cache) is None
    path = tmp_path / "eval.json"
    patch_everywhere(monkeypatch, "_eval_items", lambda: [item, dict(item, id="null", gold_sql="SELECT NULL"), dict(item, id="empty", gold_sql="")],
    )
    patch_everywhere(monkeypatch, "_eval_result_file", lambda: str(path))
    patch_everywhere(monkeypatch, "EVAL_JOB", {"running": False})
    monkeypatch.setattr(server, "_validate_sql_ontology", lambda *a: (False, "out of scope"))
    for name in ("build_context", "_ctx_naive", "_ctx_graph"):
        patch_everywhere(monkeypatch, name, lambda *a: "context")
    # 没拿到 SQL 的那一组会重试一次,两次都失败才记为未运行
    runtime_queue(*([{"sql": "SELECT n FROM missing"}, (False, "invalid"), (False, "invalid"), {"sql": "SELECT 1"}] * 3))
    bp_eval._run_eval(model="m")
    assert not path.exists()
    report = json.loads(path.with_name(path.name + ".incomplete").read_text())
    assert report["incomplete"] and report["unexecuted"] == 3 and "summary" not in report
    assert report["scoring_version"] == bp_eval.EVAL_SCORING_VERSION and report["not_run_allowed"] == 0
    row = report["items"][0]["arms"]
    assert not row["A"]["exec"] and row["A"]["err"] and row["A"]["strict"] is False
    assert not row["B"]["exec"] and row["B"]["columns"] is None and row["B"]["correct"] is None
    assert row["C"]["gate_block"] and not row["C"]["exec"]
    assert bp_eval.EVAL_JOB["done"] == 9


def test_job_errors_and_invalid_run_counts(monkeypatch):
    client = server.app.test_client()
    job = {"running": True}
    patch_everywhere(monkeypatch, "EVAL_JOB", job)
    run = "/api/eval/run"
    assert client.post(run).status_code == 409
    job.update(running=False)
    patch_everywhere(monkeypatch, "_eval_items", lambda: [])
    assert client.post(run).status_code == 500
    patch_everywhere(monkeypatch, "_eval_items", lambda: [{}])
    assert client.post(run, json={"limit": False}).status_code == 400
    url = "/api/chat/feedback/regression"
    monkeypatch.setattr(server, "_fb_job", lambda: job)
    assert client.post(url, json={"runs": 4}).status_code == 400
    job.update(running=True)
    assert client.post(url).status_code == 409
    job.update(running=False)
    monkeypatch.setattr(server, "_feedback_regression", Mock(side_effect=ValueError("offline")))
    monkeypatch.setattr(server.threading.Thread, "start", lambda self: self.run())
    assert client.post(url).status_code == 202
    # 异常原文只进日志;任务结果里是固定说明加可对照日志的编号
    assert not job["running"] and "offline" not in job["result"]["error"]
    assert "反馈回放中断" in job["result"]["error"] and "记录编号" in job["result"]["error"]
    monkeypatch.setattr(server, "_active_source", lambda: {"id": "other"})
    monkeypatch.setattr(server, "_source_record_matches", lambda event: False)
    job["source_path_fp"] = "old"
    assert "notice" in client.get("/api/eval/status").json


@pytest.mark.parametrize("before,after,word", [(1, 0, "下降"), (0, 1, "上升"), (1, 1, "包含 0")])
def test_paired_regression_counts_comparable_answers_only(monkeypatch, before, after, word):
    def paired(item, runs):
        if item["id"] == "unavailable":
            return {"paired": False, "reason": "missing"}
        return {
            "paired": True,
            "before_rate": before,
            "after_rate": after,
            "before": {"same": before},
            "after": {"same": after, "runs": runs},
        }

    monkeypatch.setattr(server, "_feedback_paired_item", paired)
    items = [{}, {"id": "unavailable", "snapshot": {"v": 0}}]
    assert not server._feedback_paired_regression(items)["n"]
    result = server._feedback_paired_regression(
        items + [dict(id=i, question=str(i), snapshot={"v": 1}) for i in range(8)]
    )
    assert word in result["verdict"] and result["n"] == 8 and sum(result["skipped"].values()) == 2
    assert len(result["worse"]) == (8 if before > after else 0)


def test_replay_forwards_source_without_reusing_cached_answers(monkeypatch):
    assert server._feedback_post({"q": ""}, {})["error"]
    monkeypatch.setattr(server, "_active_source", lambda: {"id": "sales"})
    post = Mock()
    monkeypatch.setattr(server, "_feedback_post", post)
    server._feedback_ask("q", [])
    post.assert_called_once_with({"q": "q", "cache_policy": "bypass"}, {"X-DataMind-Source": "sales"})


def test_replay_handles_deleted_records_or_changed_source(monkeypatch, tmp_path):
    client = server.app.test_client()
    url = "/api/chat/feedback/"
    monkeypatch.setattr(server, "_load_fb", lambda: [])
    assert client.post(url + "resolve", json={"id": "gone"}).status_code == 404
    item = {"id": "saved", "verdict": "useful", "snapshot": {"n": 1}}
    monkeypatch.setattr(server, "_load_fb", lambda: [item])
    monkeypatch.setattr(server, "_active_source", lambda: {"id": "other"})
    monkeypatch.setattr(server, "_source_record_matches", lambda record: False)
    assert client.post(url + "replay", json={"id": "saved"}).status_code == 409
    monkeypatch.setattr(server, "_active_source", lambda: None)
    monkeypatch.setattr(
        server, "_feedback_replay_item", Mock(side_effect=[{"outcome": "changed"}, {"outcome": "same"}])
    )
    result = server._feedback_regression()
    assert not result["changed"] and result["unstable"] == 1
    for paired in (False, True):
        monkeypatch.setattr(server, "_load_fb", Mock(side_effect=[[item], []]))
        method = "_feedback_paired_item" if paired else "_feedback_replay_item"
        patch_everywhere(monkeypatch, method, Mock(return_value={"paired": paired, "outcome": "same"}))
        assert client.post(url + "replay", json={"id": "saved", "paired": paired}).json["outcome"] == "same"


def test_replay_requires_readable_edit_history(monkeypatch):
    patch_everywhere(monkeypatch, "_load_edits", Mock(side_effect=OSError("unavailable")))
    version = server._graph_version("forged_missing")
    assert not version["ops"]
    for versions in [[{"key": ".."}], [version]]:
        pin, error = server._pin_for(versions)
        assert pin is None and error
    patch_everywhere(monkeypatch, "ro_connect", Mock(side_effect=OSError()))
    assert not bp_eval._ctx_naive()
    monkeypatch.setitem(sys.modules, "translate_cn", None)
    assert "error" in server.app.test_client().get("/api/glossary").json


def test_sql_baseline_quotes_odd_table_names_and_releases_invalid_databases(make_sqlite, monkeypatch, tmp_path):
    import sqlite3
    from contextlib import closing

    db = make_sqlite({"items": ("code TEXT", [])})
    with closing(sqlite3.connect(db)) as con:
        con.execute('CREATE TABLE "part""list" (part_id INTEGER)')
    monkeypatch.setattr(server, "_active_db", lambda: db)
    patch_everywhere(monkeypatch, "UPLOAD_DB", db)
    assert 'part"list(part_id)' in bp_eval._ctx_naive()
    assert 'up.part"list(part_id)' in server._uploads_schema()
    monkeypatch.setattr(server, "_active_db", lambda: str(tmp_path / "missing"))
    assert bp_eval._ctx_naive() == ""


def test_unavailable_engine_preserves_last_completed_evaluation(tmp_path, monkeypatch):
    client = server.app.test_client()
    path = tmp_path / "last.json"
    original = b'{"summary":{"A":42}}'
    path.write_bytes(original)
    patch_everywhere(monkeypatch, "_eval_result_file", lambda: str(path))
    patch_everywhere(monkeypatch, "EVAL_JOB", {"running": False})
    patch_everywhere(monkeypatch, "_eval_items", lambda: [{"id": "q", "q": "总数", "gold": 1}])
    patch_everywhere(monkeypatch, "_eval_drivers", lambda model=None: ())
    assert not client.get("/api/eval/status").get_json()["ready"]
    blocked = client.post("/api/eval/run", json={})
    assert blocked.status_code == 503 and blocked.get_json()["code"] == "evaluation_unavailable"
    assert not bp_eval.EVAL_JOB["running"] and not path.with_suffix(".json.incomplete").exists()
    for name in ("build_context", "_ctx_naive", "_ctx_graph"):
        patch_everywhere(monkeypatch, name, lambda *a: "context")
    patch_everywhere(monkeypatch, "_eval_sql_gen", lambda *a, **kw: (None, "连接中断"))
    bp_eval._run_eval_thread(model="m", repeats=2)
    assert path.read_bytes() == original
    assert client.get("/api/eval/results").get_json()["summary"] == {"A": 42}
    failed = client.get("/api/eval/results?attempt=incomplete").get_json()
    assert failed["unexecuted"] == 6 and "summary" not in failed
    assert bp_eval.EVAL_JOB["incomplete"] and not bp_eval.EVAL_JOB["running"]


def test_retrieval_coverage_is_independent_of_model_and_scoring(tmp_path, monkeypatch):
    client = server.app.test_client()
    file = tmp_path / "items.json"
    patch_everywhere(monkeypatch, "_EVAL_SET_F", str(file))
    file.write_text('{"items":[null]}')
    assert client.get("/api/eval/coverage").status_code == 422
    file.write_text(json.dumps({"items": [
        {"id": "q1", "q": "金额", "gold_sql": "SELECT a.amount FROM orders a", "gold_tables": ["orders"]},
        {"id": "q2", "q": "行数", "gold_tables": ["orders"]},
    ]}), encoding="utf-8-sig")
    patch_everywhere(monkeypatch, "_ctx_naive", lambda: "orders(id)")
    patch_everywhere(monkeypatch, "_ctx_graph", lambda q: "orders(id,amount)")
    monkeypatch.setattr(server, "build_context", lambda q: "products(amount)")
    for method in ("_eval_sql_gen", "_eval_reference"):
        patch_everywhere(monkeypatch, method, Mock(side_effect=AssertionError("unexpected execution")))
    data = client.get("/api/eval/coverage").get_json()
    assert data["counts"] == {"A": 1, "B": 2, "C": 0}
    assert data["items"][0]["covered"] == {"A": False, "B": True, "C": False}
