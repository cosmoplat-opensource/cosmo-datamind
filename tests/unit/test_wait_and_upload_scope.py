"""DR-251:等待构建不空转;别人上传表格不让无关的提问作废。"""
import json
import sqlite3
import threading
import time

import mcp_build_server as mcp
import pytest
import server
from tests.patching import patch_everywhere

from tests.unit.test_deepqa_application_http import ROUTES, ask, qa_http  # noqa: F401


@pytest.fixture
def running_job(monkeypatch):
    """服务端的真实作业接口,构建已有若干事件、仍在进行;MCP 的 HTTP 调用改走测试客户端。"""
    job = {"id": "bj_0123456789", "state": "running", "cancel": False, "meta": {}, "work": server.WORK,
           "created": time.time(), "finished": None, "cond": threading.Condition(),
           "events": [{"type": "step", "step": "intake", "ok": True, "info": "接收诉求"},
                      {"type": "status", "text": "取证"}]}
    patch_everywhere(monkeypatch, "_build_job_lookup", lambda job_id: job if job_id == job["id"] else None)
    calls = []

    def http(method, path, payload=None, timeout=20):
        calls.append(path)
        reply = server.app.test_client().get(path)
        return (reply.get_json(), None) if reply.status_code == 200 else (None, reply.get_json()["error"])

    monkeypatch.setattr(mcp, "_http", http)
    return job, calls


def test_waiting_does_not_poll_in_a_loop(running_job):
    job, calls = running_job
    text, err = mcp.call_tool("wait_build", {"job_id": job["id"], "timeout": 2})
    assert not err and "构建进行中" in text and "过程事件 2 条" in text
    assert len(calls) <= 5, calls[:8]


def test_events_that_arrive_while_waiting_are_kept_with_the_earlier_ones(running_job):
    job, calls = running_job

    def finish():
        with job["cond"]:
            job["events"] += [{"type": "step", "step": "verify", "ok": True, "info": "核验"},
                              {"type": "done", "graph_key": "built_x", "name": "销售", "stats": {"objects": 3}, "quality": {}}]
            job["state"] = "done"
            job["cond"].notify_all()

    timer = threading.Timer(0.4, finish)
    timer.start()
    started = time.time()
    text, err = mcp.call_tool("wait_build", {"job_id": job["id"], "timeout": 20})
    timer.join()
    assert not err and "built_x" in text and "对象 3" in text and time.time() - started < 10
    assert len(calls) <= 4 and "after=2" in calls[-1]


def test_a_lost_connection_is_not_reported_as_a_missing_job(monkeypatch):
    replies = [({"state": "running", "events": [{"type": "status", "text": "取证"}], "elapsed": 1}, None),
               (None, "DataMind 服务不可达(URLError)")]
    monkeypatch.setattr(mcp, "_http", lambda *a, **k: replies.pop(0))
    text, err = mcp.call_tool("wait_build", {"job_id": "bj_1", "timeout": 5})
    assert err and "服务不可达" in text and "继续进行" in text and "未找到" not in text


def _plan_that_uploads(monkeypatch, uploads, sql, change="CREATE TABLE another(id INTEGER)"):
    def plan(*args, **kwargs):
        with sqlite3.connect(uploads) as conn:
            conn.execute(change)
        return {"analyses": [{"title": "客户记录数", "sql": sql}]}
    monkeypatch.setattr(server, "agent_sql_plan", plan)


@pytest.mark.parametrize("route", ROUTES)
def test_someone_elses_upload_does_not_discard_an_unrelated_question(qa_http, route, monkeypatch):  # noqa: F811
    _plan_that_uploads(monkeypatch, server.UPLOAD_DB, "SELECT COUNT(*) AS n FROM customers")
    answer, _, _ = ask(qa_http, route)
    assert answer.get("code") != "stale_result", answer
    assert answer["results"][0]["data"]["rows"] == [{"n": 3}]


@pytest.mark.parametrize("route", ROUTES)
def test_a_change_in_the_questions_own_database_still_discards_it(qa_http, route, monkeypatch):  # noqa: F811
    _plan_that_uploads(monkeypatch, server.DB, "SELECT COUNT(*) AS n FROM customers")
    answer, _, _ = ask(qa_http, route)
    assert answer["code"] == "stale_result" and qa_http[4]["sql"] == []


@pytest.mark.parametrize("bound", [False, True])
def test_a_question_that_reads_an_uploaded_table_is_still_discarded(qa_http, bound):  # noqa: F811
    from application_contracts.deepqa_host import RequestGate

    _, work, _, ir, _ = qa_http
    if bound:
        ir["objects"].append({"id": "u", "name": "uploaded", "cn": "上传", "table": "up.uploaded"})
        (work / "built_scope.json").write_text(json.dumps(ir))
    gate = RequestGate(server, ["built_scope"], [], "客户有多少条记录？")
    with sqlite3.connect(server.UPLOAD_DB) as conn:
        conn.execute("CREATE TABLE another(id INTEGER)")
    with pytest.raises(server.QAContractError) as caught:
        gate.validate_sql("SELECT COUNT(*) FROM " + ("customers" if bound else 'up."uploaded"'))
    assert caught.value.code == "stale_result"
