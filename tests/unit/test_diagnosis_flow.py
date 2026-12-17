"""Check the complete event stream, including engine and checklist failures."""

import json

import pytest
import server


def diagnose(monkeypatch, pipeline=True):
    graph = {
        "objects": [
            {"id": "o", "cn": "生产工单", "table": "orders", "attrs": [{"col": "id"}]},
            {"id": "l", "cn": "产线", "table": "lines"},
            {"id": "q", "cn": "质检"},
            {"id": "x", "cn": "承运商"},
        ],
        "links": [
            {"source": "l", "target": "o", "status": "verified"},
            {"source": "q", "target": "l", "status": "candidate"},
            {"source": "x", "target": "l", "status": "rejected"},
        ],
        "metric_layers": {"kpi": [{"name": "完成率"}, {}]},
    }
    monkeypatch.setattr(server, "_active_ir", lambda: graph)
    response = server.app.test_client().post(
        "/api/diagnose/stream", json={"q": "生产工单完成率偏低", "pipeline": pipeline}
    )
    return [json.loads(s[6:]) for s in response.text.splitlines() if s.startswith("data: ")]


ISSUES = [
    dict(cause="计划", path="承运商→生产工单", confidence="verified"),
    dict(cause="换线", path="产线→生产工单", confidence="verified", evidence="orders.line_id"),
    dict(cause="检查", path="产线→质检", confidence="verified"),
]
DIAGNOSIS = dict(causes=ISSUES, checklist=["检查 orders", "核实 foreign_source"])


def test_diagnosis_requires_verified_path_and_filters_checklists(monkeypatch, runtime_queue):
    _, calls = runtime_queue(DIAGNOSIS, {"checklist": ["核对 LINES", "查询 outside_db"]})
    events = diagnose(monkeypatch)
    done = events[-1]
    assert done["entity"] == "生产工单" and done["metrics"] == ["完成率"]
    assert done["relations_used"] == 2
    assert done["checklist"] == ["核对 LINES"]
    assert done["checklist_flagged"][0]["unknown_refs"] == ["outside_db"]
    assert [c["confidence"] for c in done["causes"]] == ["verified", "candidate", "candidate"]
    assert done["causes"][0]["rank_score"] == 10
    assert "承运商" not in calls[0][0] and "orders" in calls[0][0]
    assert "换线" in calls[1][0]


@pytest.mark.parametrize("bad", ["{bad}", "无", (False, ""), TimeoutError(), {"checklist": 1}])
def test_fallback_list_obeys_same_rules(monkeypatch, runtime_queue, bad):
    runtime_queue(DIAGNOSIS, bad)
    done = diagnose(monkeypatch)[-1]
    assert done["checklist"] == ["检查 orders"]
    assert done["checklist_flagged"][0]["unknown_refs"] == ["foreign_source"]


@pytest.mark.parametrize("bad", ["{bad}", (False, ""), "无内容", {"causes": [0]}, {"causes": "无"}, TimeoutError()])
def test_malformed_cause_produces_error_event(monkeypatch, runtime_queue, bad):
    runtime_queue(bad)
    events = diagnose(monkeypatch, False)
    assert events[-1]["type"] == "error"
    assert not any(e["type"] == "done" for e in events)


def test_unranked_results_have_no_unverified_shortcuts(monkeypatch, runtime_queue):
    runtime_queue(
        {
            "causes": [
                {"cause": "单点", "path": "产线", "confidence": "verified"},
                {"cause": "两跳", "path": "质检→生产工单", "confidence": "verified"},
                {"cause": "未指定", "confidence": "high"},
            ]
        }
    )
    done = diagnose(monkeypatch, False)[-1]
    assert all(c["confidence"] == "candidate" and "rank" not in c for c in done["causes"])
    assert not done["causes"][-1]["in_bounds"]


def test_narrative_keeps_first_and_last_and_handles_empty_results(runtime_queue, monkeypatch):
    rows = [dict(week=i) for i in range(15)]
    results = [dict(title="进度", data=dict(rows=rows)), dict(title="空集", data=dict(rows=[]))]
    assert server._rule_summary(results).count("进度") == 1
    assert server._rule_summary(results[1:]) == "查询未返回数据。"
    rt, calls = runtime_queue(" 截至第十四周。 ")
    steps, sent = [], []
    monkeypatch.setattr(server, "_task_model", lambda task: "test-model")
    assert server.narrative_llm("趋势", results, steps, sent.append) == "截至第十四周。"
    assert sent == ["截至第十四周。"] and steps[0]["ok"]
    # 放得下就给全部行，并明说结果完整：否则模型会把完整结果说成「只有部分样本」
    assert '"查询返回行数": 15, "摘要取样行数": 15, "取样范围": "全部"' in calls[0][0]
    assert '"week": 14' in calls[0][0] and '"week": 4' in calls[0][0]
    assert "每项查询结果都是完整的" in calls[0][0] and "不要说数据不完整" in calls[0][0]


def test_long_results_are_excerpted_with_totals_over_all_rows(runtime_queue):
    _, calls = runtime_queue("全年合计 7140。", "前十名。", "共 40 行。")
    rows = [dict(week=i, amount=i, note="备注" * 20) for i in range(120)]
    assert server.narrative_llm("趋势", [dict(title="进度", data=dict(rows=rows))], []) == "全年合计 7140。"
    prompt = calls[0][0]
    assert '"查询返回行数": 120, "摘要取样行数": 10, "取样范围": "前3行和后7行"' in prompt
    assert '"week": 119' in prompt and '"week": 2,' in prompt and '"week": 50' not in prompt
    # 合计、最大、最小、首末行按全部 120 行在服务端算好，不靠模型从十行样本推
    assert '"amount": {"合计": 7140, "最大": 119, "最小": 0, "首行": 0, "末行": 119}' in prompt
    assert '"note"' in prompt.split("全部行的统计")[0] and '"note": {' not in prompt
    # 排名只取连续的前几行，不把末尾接在后面
    ranked = [dict(rank=n, name="产线" * 30) for n in range(1, 301)]
    server.narrative_llm("产量排名", [dict(title="排名", data=dict(rows=ranked))], [])
    prompt = calls[1][0]
    assert '"取样范围": "前10行"' in prompt and '"rank": 10,' in prompt and '"rank": 11,' not in prompt
    # 头尾十行仍放不下：减到头尾各三行、每行前六列再试一次，而不是直接放弃
    wide = [{f"c{j}": "值" * 40 for j in range(12)} | {"c0": i} for i in range(40)]
    assert server.narrative_llm("明细", [dict(title="明细", data=dict(rows=wide))], []) == "共 40 行。"
    prompt = calls[2][0]
    assert '"摘要取样行数": 6, "取样范围": "前3行和后3行"' in prompt and '"c5"' in prompt and '"c6"' not in prompt


def test_ranked_summary_never_renumbers_the_tail(runtime_queue):
    _, calls = runtime_queue("共 12 条产线。")
    results = [dict(title="按产量降序", data=dict(rows=[dict(rank=n) for n in range(1, 13)])),
               dict(title="产品排名", data=dict(rows=[dict(rank=n) for n in range(1, 24)]))]
    server.narrative_llm("产量", results, [])
    prompt = calls[0][0]
    assert '"查询返回行数": 12, "摘要取样行数": 12, "取样范围": "全部"' in prompt
    assert '"查询返回行数": 23, "摘要取样行数": 23, "取样范围": "全部"' in prompt
    assert prompt.count('"rank": 4}') == 2 and '"rank": 23' in prompt


def test_stream_old_adapter_and_failure(monkeypatch, runtime_queue):
    rt, _ = runtime_queue(driver="claude-code")
    sent = []

    def stream(emit, sid, prompt, timeout):
        emit({"type": "meta"})
        emit({"type": "text", "text": "结果"})
        return True, "结果"

    rt.stream_turn = stream
    assert server.narrative_llm("趋势", [], [], sent.append) == "结果"
    assert sent == ["结果"]
    rt.stream_turn = lambda *a, **kw: (_ for _ in ()).throw(TimeoutError())
    assert server.narrative_llm("趋势", [], [], sent.append) is None
    monkeypatch.setattr(server, "_task_model", lambda task: "haiku")
    rt.run_turn = lambda sid, text, timeout: (True, "兼容")
    assert server._llm_turn(rt, "sid", "q", 20, task="narrative") == (True, "兼容")
    rt, calls = runtime_queue("x")
    assert server._llm_turn(rt, "sid", "q", 20, task="narrative") == (True, "x")
    assert "model" not in calls[0][1]


def test_partial_query_is_not_treated_as_a_complete_series(make_sqlite, runtime_queue):
    db = make_sqlite({"t": ("id INTEGER, note TEXT", [(1, "短"), (2, "长" * 50000)])})
    results = [{"title": "按编号倒序", "sql": "SELECT * FROM t ORDER BY id DESC"}]
    item = results[0]
    item["data"] = server.q(item["sql"], db=db, limit=1)
    _, calls = runtime_queue("不应调用")
    for summary in (server._rule_summary(results), server._qa_history_summary(results)):
        assert "仅返回前 1 行" in summary and "1 个单元格" in summary and "最新" not in summary
    assert server.narrative_llm("结果", results, []) is None
    item["data"] = {"rows": [{"note": "长" * 4000}]}
    assert server.narrative_llm("结果", results, []) is None
    assert not calls
    item["data"] = {"rows": []}
    assert "返回 0 行" in server._qa_history_summary(results)
    assert "最后一行" not in server._qa_history_summary(results)


@pytest.mark.parametrize("streaming", [False, True])
def test_unverified_totals_do_not_reach_the_client(runtime_queue, streaming):
    wrong = "实际产量合计约 116,351.60。"
    rt, _ = runtime_queue(wrong, driver="claude-code" if streaming else "openai")
    if streaming:
        def stream(emit, *args, **kw):
            emit({"type": "text", "text": wrong})
            return True, wrong

        rt.stream_turn = stream
    results = [{"title": "产线产量", "data": {"rows": [{"产线": "甲线", "产量": 15740.55},
                                                      {"产线": "乙线", "产量": 100610.65}]}}]
    sent, steps = [], []
    text = server.narrative_llm("按产量降序", results, steps, sent.append)
    assert text and sent == [text] and "116,351.60" not in text
    assert "15740.55" in text and "100610.65" in text
    assert steps[-1]["step"] == "narrative_check"


def test_excerpt_preserves_values_without_cutting_a_row_in_half():
    data = {"title": "产量", "data": {"rows": [{"数量": 42}]}}
    assert "42" in server._result_excerpt([data])
    data["data"]["rows"].append({"数量": "1" * 1600})
    result = server._result_excerpt([data])
    assert "42" in result and "1111" not in result


@pytest.mark.parametrize("draft", [
    "产量为 42 吨（查询返回 1 行，取样范围：全部）。",
    "摘要取样范围为前 3 行和后 7 行。",
    "<think>草稿</think>产量为 42 吨。",
    "分析过程：先核对单位。产量为 42 吨。",
])
def test_summary_shows_query_values_instead_of_a_draft(runtime_queue, draft):
    runtime_queue(draft)
    data = [{"title": "产量", "data": {"rows": [{"数量_吨": 42}]}}]
    steps, sent = [], []
    text = server.narrative_llm("总产量是多少", data, steps, sent.append)
    assert text == server._result_excerpt(data)
    assert sent == [text] and steps[-1]["step"] == "narrative_check"


def test_business_sampling_scope_is_a_valid_answer(runtime_queue):
    line = "来料检验的取样范围为全部进厂钢板。"
    runtime_queue(line)
    data = [{"title": "质量检验", "data": {"rows": [{"取样范围": "全部进厂钢板"}]}}]
    assert server.narrative_llm("来料检验的取样范围", data, []) == line
