"""Synchronous and streaming answers share context, evidence and validation decisions."""

import json
from unittest.mock import Mock

import pytest
import server
import intent_check


def chat(stream=False, **kwargs):
    return server.app.test_client().post(
        "/api/chat" + ("/stream" if stream else ""), json={"q": "销售订单有多少条", "cache_policy": "bypass", **kwargs}
    )


def events(**kwargs):
    response = chat(True, **kwargs)
    return [json.loads(s[6:]) for s in response.get_data(as_text=True).splitlines() if s.startswith("data: ")]


def test_candidates_keep_repeated_rows_boolean_type_and_integer_precision(monkeypatch):
    for a, b in [([[1]], [[1], [1]]), ([[True]], [[1]]), ([[2**60]], [[2**60 + 1]]), ([[None]], [["None"]])]:
        assert server._row_key(a) != server._row_key(b)
    groups = [[{"rows": [["A"]]}], [{"rows": [{"x": True}]}]]
    for result, choice in [({"choice": 1}, 1), ({"choice": 4}, 0), ({}, 0)]:
        monkeypatch.setattr(server, "_plan_once", Mock(return_value=result))
        assert server._choose_group("q", groups) == choice


def test_failed_candidates_preserve_input_errors(monkeypatch):
    assert chat(q="", answer_style="exact", candidates=2).status_code == 400
    assert chat(answer_style="exact", candidates="invalid").status_code == 400
    assert events(q="")[-1]["error"] == "empty"
    monkeypatch.setattr(server, "_chat_impl", Mock(side_effect=RuntimeError("no plan")))
    assert "error" in chat(answer_style="exact", candidates=2).json


def test_scope_and_contract_failures_are_observable(monkeypatch):
    refusal = server.QAContractError("invalid_request", "private connection details")
    with monkeypatch.context() as patch:
        patch.setattr(server, "_qa_scope_error", lambda *a: "invalid")
        assert events()[-1]["code"] == "ontology_not_queryable"
    for name in ("_qa_decision_answer", "_qa_decision_prep"):
        monkeypatch.setattr(server, name, Mock(side_effect=refusal))
        reply = chat()
        event = events()[-1]
        assert reply.status_code == 409 and event["type"] == "error"
        for failure in (reply.json, event):
            assert failure["code"] == "invalid_request"
            assert failure["error"] == "问数请求不符合应用契约，请核对输入。"
    monkeypatch.setattr(server, "_qa_decision_prep", Mock(side_effect=RuntimeError("offline")))
    assert chat().status_code == 500
    with pytest.raises(RuntimeError, match="offline"):
        events()


def test_decision_route_avoids_planning_with_extra_candidates(monkeypatch):
    import qa_decision

    monkeypatch.setattr(qa_decision, "classify", lambda *a: {"type": "explain"})
    answer = Mock(return_value={"narrative": "订单依据", "results": []})
    monkeypatch.setattr(server, "_qa_decision_answer", answer)
    assert chat(answer_style="exact", candidates=3).json["narrative"] == "订单依据"
    answer.assert_called_once()
    assert events()[-1]["narrative"] == "订单依据"


@pytest.fixture
def planned(monkeypatch):
    monkeypatch.setattr(server, "build_context", lambda *a, **kw: "fact_sales_order")

    def route(question, ir, decision, *args, **kw):
        decision["error"] = "planner unavailable"

    monkeypatch.setattr(server, "_qa_decision_answer", route)
    monkeypatch.setattr(server, "_exemplar_text", lambda q: ("examples", 1))
    monkeypatch.setattr(server, "_carryover", lambda q, *a: (q, "销售订单"))
    monkeypatch.setattr(server, "_direct_plan", lambda *a: None)
    monkeypatch.setattr(server, "_match_qa_skill", lambda q: None)
    monkeypatch.setattr(server.build_cleaning, "context_text", lambda *a: "订单处理规则")

    def install(*statements):
        def plan(question, ctx, steps, **kwargs):
            assert "examples" in ctx
            steps.append({"step": "plan", "ok": True})
            return {"analyses": [{"sql": sql, "title": "统计"} for sql in statements]}

        monkeypatch.setattr(server, "agent_sql_plan", plan)

    return install


def test_stream_dimensions_prior_turn_and_incremental_output(planned, monkeypatch):
    import time

    planned("invalid", "SELECT COUNT(*) AS n FROM fact_sales_order")

    def narrative(question, results, steps, emit):
        time.sleep(0.03)
        emit("订单")
        emit("数量")
        return "订单数量"

    monkeypatch.setattr(server, "narrative_llm", narrative)
    monkeypatch.setattr(
        intent_check,
        "dimension_check",
        lambda *a: [dict(reason="未标注", term="金额", column="amount", table="orders")],
    )
    stream = events(history=[{"q": "订单", "summary": "上轮"}])
    steps = {event["step"] for event in stream if event["type"] == "step"}
    assert {
        "coreference",
        "exemplars",
        "load_history",
        "decision_error",
        "dimension_check",
        "plan",
        "data_clean",
    } <= steps
    assert stream[-1]["type"] == "done" and "orders.amount" in stream[-1]["narrative"]
    assert "".join(event["text"] for event in stream if event["type"] == "narrative_delta") == stream[-1]["narrative"]


@pytest.mark.parametrize(
    "repair", ["SELECT bad FROM invalid_table", "SELECT abs(-9223372036854775808)", "invalid", "SELECT 1",
               "SELECT COUNT(*) AS m FROM fact_sales_order"]
)
def test_answer_revision_must_pass_validation(planned, monkeypatch, repair):
    """改写须过校验才采用。SELECT 1 不读任何表,是写死的常量,同样不采用(DR-214)。"""
    good = "SELECT COUNT(*) AS m FROM fact_sales_order"
    planned("SELECT COUNT(*) AS n FROM fact_sales_order")
    monkeypatch.setattr(server, "_verify_answer", lambda *a: repair)
    monkeypatch.setattr(server, "_checked_plan_sql", lambda q, sql, *a, **kw: (sql != "invalid", "rejected"))
    monkeypatch.setattr(server.qa_submit_checks, "aggregate_found_nothing", lambda *a: True)   # 查不到数据时才核对(DR-220)
    reply = chat(answer_style="exact")
    if "invalid_table" in repair:
        assert reply.status_code == 409 and "error" in reply.json
        return
    result = reply.json
    checked = [s for s in result["steps"] if s["step"] == "self_check"]
    assert checked and checked[-1]["ok"] is (repair == good)
    assert result["results"][0]["sql"] == (
        repair if repair == good else "SELECT COUNT(*) AS n FROM fact_sales_order"
    )


def test_cache_overwrites_without_unrelated_eviction(monkeypatch):
    monkeypatch.setattr(server, "_QA_CACHE", dict.fromkeys(range(200)))
    server._qa_cache_store(1, "again")
    assert len(server._QA_CACHE) == 200 and 0 in server._QA_CACHE
    server._qa_cache_store(201, "new")
    assert len(server._QA_CACHE) == 200 and 0 not in server._QA_CACHE


def test_invalid_saved_queries_are_not_silently_overwritten(monkeypatch, tmp_path):
    path = tmp_path / "queries.json"
    monkeypatch.setattr(server, "_QA_SKILLS_F", str(path))
    client = server.app.test_client()
    body = {"question": "今年销售订单", "results": [{"sql": "SELECT 1"}]}
    for raw in ("{", "{}", "[null]"):
        path.write_text(raw)
        assert server._match_qa_skill(body["question"]) is None
        assert client.get("/api/chat/skills").status_code == 422
        assert client.post("/api/chat/save_skill", json=body).status_code == 422
        assert path.read_text() == raw
    path.unlink()
    assert server._match_qa_skill("订单") is None
    assert client.post("/api/chat/save_skill", json=dict(body, results=[None])).status_code == 400


def test_stream_rejects_unavailable_ontology_and_keeps_execution_errors(planned, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(server, "_qa_scope_error", lambda *args: "不可查")
        assert events()[-1]["code"] == "ontology_not_queryable"
    planned("SELECT abs(-9223372036854775808) FROM fact_sales_order", "SELECT COUNT(*) AS n FROM fact_sales_order")
    monkeypatch.setattr(server, "narrative_llm", Mock(side_effect=TimeoutError()))
    verify = Mock(return_value=None)
    monkeypatch.setattr(server, "_verify_answer", verify)
    stream = events()
    assert any(step.get("step") == "exec_sql" and not step["ok"] for step in stream)
    assert stream[-1]["type"] == "done" and stream[-1]["narrative"]
    for result in (stream, chat().json):
        assert "integer overflow" not in str(result)
        assert "查询执行失败" in str(result)
    verify.assert_called_once()
    detail = verify.call_args.args[-1]["error"]
    assert "integer overflow" in detail          # 原因只交给模型改写(DR-080、DR-220),上面已核对使用者看不到


def test_plan_parser_recovers_wrapped_reply_and_failed_stream_uses_template(runtime_queue, planned, monkeypatch):
    runtime_queue('说明 {draft} {"analyses":[{"sql":"SELECT 1"}]} {end}')
    assert server._plan_once("q", []) == {"analyses": [{"sql": "SELECT 1"}]}
    monkeypatch.setattr(server, "agent_sql_plan", Mock(side_effect=TimeoutError()))
    monkeypatch.setattr(server, "fallback_plan", lambda *a, **kw: {"analyses": []})
    stream = events()
    assert any(step.get("step") == "plan_timeout" for step in stream)


def test_unknown_diagnosis_entity_has_no_invented_cause(monkeypatch):
    monkeypatch.setattr(server, "_active_ir", lambda: {"objects": [{"id": "work_order", "cn": ""}], "links": []})
    stream = server.app.test_client().post("/api/diagnose/stream", json={"q": "原因是什么"})
    items = [json.loads(x[6:]) for x in stream.text.splitlines() if x.startswith("data: ")]
    assert items[-1]["type"] == "error" and not items[-2]["ok"]


@pytest.mark.parametrize("streaming", [False, True])
def test_mismatch_cannot_reach_execution_when_repair_fails(planned, monkeypatch, streaming):
    planned("SELECT COUNT(*) FROM fact_sales_order")
    monkeypatch.setattr(
        intent_check,
        "cross_check",
        lambda *a: {"verdict": "mismatch", "reason": "对象不一致", "actual": {"objects": []}},
    )
    monkeypatch.setattr(server, "_intent_repair", Mock(side_effect=TimeoutError("unavailable")))
    query = Mock(return_value={"rows": [{"n": 1}], "columns": ["n"]})
    monkeypatch.setattr(server, "q", query)
    done = events()[-1] if streaming else chat().json
    assert not done["results"] and any(s["step"] == "intent_repair" and not s["ok"] for s in done["steps"])
    query.assert_not_called()


@pytest.mark.parametrize("stage", ["fresh", "execution"])
def test_stale_version_interrupts_both_response_modes(planned, monkeypatch, stage):
    planned("SELECT COUNT(*) FROM fact_sales_order")
    monkeypatch.setattr(
        server.QARequestGate, stage, Mock(side_effect=server.QAContractError("stale_result", "版本已更新"))
    )
    assert chat().status_code == 409
    result = events()[-1]
    assert result["type"] == "error" and result["code"] == "stale_result"


def test_stream_preparation_errors_and_cache_revalidation(planned, monkeypatch):
    stale = server.QAContractError("stale_result", "版本已更新")
    with monkeypatch.context() as patch:
        patch.setattr(server, "_qa_request_gate", Mock(side_effect=stale))
        assert events()[-1]["code"] == "stale_result"
    cached = {"results": [{"sql": "SELECT COUNT(*) FROM fact_sales_order"}], "narrative": "已核对"}
    monkeypatch.setattr(server, "_qa_cache_begin", lambda *a, **kw: ("previous", cached))
    (event,) = events()
    assert event["cached"] and event["narrative"] == "已核对"
    with monkeypatch.context() as patch:
        patch.setattr(server.QARequestGate, "cached", lambda *a: False)
        patch.setattr(server, "_qa_scope_error", lambda *a: "缺少数据表")
        result = events()[-1]
        assert result["code"] == "ontology_not_queryable" and not result.get("cached")


def test_readonly_and_usage_errors_do_not_hide_valid_results(planned, monkeypatch):
    planned("UPDATE unavailable SET n=1", "SELECT COUNT(*) FROM fact_sales_order")
    monkeypatch.setattr("usage_stat.record", Mock(side_effect=OSError("read only")))
    monkeypatch.setattr(server, "narrative_llm", lambda *a, **kw: "订单数")
    for done in (chat().json, events()[-1]):
        assert len(done["results"]) == 1
        assert any(s["step"] == "exec_sql" and not s["ok"] for s in done["steps"])


@pytest.mark.parametrize("repair", [None, "SELECT 2 FROM orders", "SELECT 3 FROM orders"])
def test_plan_review_rechecks_the_revised_query_before_use(monkeypatch, repair):
    gate = Mock()
    review = server._PlanReview(gate, "demo", {}, "订单", "订单", True, [], {}, {"used": ["orders"]}, engine_plan=True)
    monkeypatch.setattr(server, "_repair_sql", lambda *a: repair)
    monkeypatch.setattr(server, "_intent_repair", lambda *a: repair)
    monkeypatch.setattr(review, "validate", lambda sql: (sql != "SELECT 0 FROM orders", "字段不存在"))

    def verdict(q, sql, ir):
        return {
            "verdict": "aligned" if sql == "SELECT 2 FROM orders" else "mismatch",
            "reason": "校验对象",
            "actual": {"objects": [{"table": "orders", "key": "order"}]},
        }

    monkeypatch.setattr(intent_check, "cross_check", verdict)
    steps = []
    result = review.prepare("SELECT 0 FROM orders", [{"sql": "SELECT 1 FROM orders"}], steps, "")
    assert result == ("SELECT 2 FROM orders" if repair == "SELECT 2 FROM orders" else None)
    assert review.anchor["used"] == ["orders"]
    gate.validate_sql.assert_not_called()
    assert review.prepare("SELECT 1 FROM orders", [], steps, "") == result
    assert any(s["step"] == "intent_repair" and s["ok"] is (repair == "SELECT 2 FROM orders") for s in steps)


def test_bad_repair_shape_and_direct_plan(monkeypatch):
    for plan in ({"analyses": [None]}, {"analyses": [{"sql": True}]}):
        monkeypatch.setattr(server, "agent_sql_plan", Mock(return_value=plan))
        assert server._repair_sql("订单", "", "SELECT 0", "缺失") is None
    direct = {"analyses": [{"sql": "SELECT 1"}]}
    monkeypatch.setattr(server, "_direct_plan", lambda *a: direct)
    assert server._known_plan("订单", "订单", {}, []) == (direct, None)


def test_plan_progress_precedes_the_result(planned, monkeypatch):
    planned("SELECT COUNT(*) FROM fact_sales_order")
    worker = server._worker_events

    def tick(fn, *args):
        yield ("tick", 5)
        yield from worker(fn, *args)

    monkeypatch.setattr(server, "_worker_events", tick)
    stream = events()
    assert any(x["type"] == "status" and "5 秒" in x["text"] for x in stream)
    assert stream[-1]["results"]


@pytest.mark.parametrize("count", [1, "2", 3])
def test_exact_stream_emits_only_selected_results(planned, monkeypatch, count):
    planned("SELECT COUNT(*) AS n FROM fact_sales_order")
    monkeypatch.setattr(server, "_verify_answer", lambda *args: "")
    monkeypatch.setattr(server, "narrative_llm", lambda *args, **kwargs: pytest.fail("unexpected narrative"))
    request = dict(answer_style="exact", candidates=count, cache_policy="default")
    reply = chat(**request)
    assert reply.status_code == 200 and reply.json["results"]
    stream = events(**request)
    done = stream[-1]
    assert done["type"] == "done" and not done.get("cached")
    assert not server._ANSWER_STYLE.get()
    assert [event["result"] for event in stream if event["type"] == "result"] == done["results"]
    assert [step["step"] for step in stream if step["type"] == "step"] == [s["step"] for s in done["steps"]]
    assert done["results"][0]["data"] == reply.json["results"][0]["data"]
    for key in ("narrative", "summary", "candidates"):
        assert done.get(key) == reply.json.get(key)
    if int(count) > 1:
        assert len(done["candidates"]) == int(count)


@pytest.mark.parametrize("value", [None, 0, 4, 1.5, True, "invalid"])
def test_exact_candidate_errors_match_across_transports(value):
    request = dict(answer_style="exact", candidates=value)
    reply = chat(**request)
    assert reply.status_code == 400
    assert events(**request) == [dict(type="error", **reply.json)]
    assert not server._ANSWER_STYLE.get()


@pytest.mark.parametrize("body", [{"q": None}, {"q": []}, {"history": "wrong"}, {"history": [None]},
                                  {"history": [{"summary": 123}]}, {"history": [{"q": []}]}])
def test_malformed_qa_input_is_rejected_before_starting_stream(body):
    for stream in (False, True):
        reply = chat(stream, **body)
        assert reply.status_code == 400 and reply.json["field"] in body
