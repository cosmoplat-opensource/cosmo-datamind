"""智能体拿到的本体上下文:问到的对象不能因为图谱大而缺席,诊断路径按段核对,点选不调用模型。"""
import json

import pytest

import answer_basis
import server
import bp_ontology_chat
from tests.patching import patch_everywhere


def _big_ir():
    objects = [{"id": f"t{i}", "cn": f"资料{i}表", "table": f"t{i}"} for i in range(100)]
    objects += [{"id": "ship", "cn": "发货单表", "table": "ship"}, {"id": "buyer", "cn": "买家表", "table": "buyer", "aliases": ["收货方"]}]
    return {"objects": objects, "links": [{"source": "ship", "target": "buyer", "verb": "发往", "status": "verified"},
                                          {"source": "t1", "target": "t2", "verb": "引用"}]}


def test_objects_in_the_question_and_their_relations_come_first():
    text, rels = bp_ontology_chat._chat_scope(_big_ir(), "买家和发货单是什么关系？")
    assert text.startswith("发货单表(ship); 买家表(buyer|别称:收货方)") and "共 102 个对象,另有 42 个没有列出" in text
    assert rels == ["发货单表 --发往(verified)--> 买家表"]
    assert bp_ontology_chat._chat_scope(_big_ir(), "收货方")[0].startswith("买家表")


def test_small_graphs_are_listed_in_full():
    ir = {"objects": [{"name": "Order", "tables": ["a", "b"]}, {"name": "Buyer"}], "relations": [{"source_concept": "Order", "target_concept": "Buyer"}]}
    text, rels = bp_ontology_chat._chat_scope(ir, "How are orders linked?")
    assert text == "Order(None); Buyer(None)" and rels == ["Order --关联(candidate)--> Buyer"]
    assert bp_ontology_chat._chat_scope(ir, "无关")[1] == []


def test_the_prompt_carries_the_objects_asked_about(tmp_path, monkeypatch, runtime_queue):
    patch_everywhere(monkeypatch, "CHATS_F", str(tmp_path / "chats.json"))
    patch_everywhere(monkeypatch, "load_ir_edited", lambda key: _big_ir())
    rt, calls = runtime_queue("好", "好")
    patch_everywhere(monkeypatch, "runtime_cached", lambda name: rt)
    client = server.app.test_client()
    client.post("/api/ont/chat", json={"id": "a", "graph": "demo", "message": "发货单有哪些关系"})
    client.post("/api/ont/chat", json={"id": "a", "graph": "demo", "message": "它的状态呢"})
    assert all("发货单表 --发往(verified)--> 买家表" in c[0] for c in calls) and len(calls) == 2


@pytest.mark.parametrize("path, inside, confidence", [
    ("A 单→B-1；A 单→C", True, "verified"), ("A 单->C", True, "verified"), ("B-1→A 单→C", True, "verified"),
    ("A 单→C、B-1→C", True, "candidate"), ("A 单→C；B-1", True, "candidate"), ("A 单→D", False, "candidate"), ("；", False, "candidate")])
def test_diagnosis_paths_are_checked_segment_by_segment(path, inside, confidence):
    known = {frozenset(("A 单", "B-1")), frozenset(("A 单", "C"))}
    got = server._dg_bounds([{"cause": "x", "path": path, "confidence": "verified"}], {"A 单", "B-1", "C"}, known)[0]
    assert (got["in_bounds"], got["confidence"]) == (inside, confidence)


@pytest.mark.parametrize("route", ["/api/chat", "/api/chat/stream"])
def test_a_choice_is_answered_without_the_model(route, monkeypatch):
    def refuse(*_args, **_kw):
        raise AssertionError("不应调用模型")
    monkeypatch.setattr(server, "narrative_llm", refuse)
    monkeypatch.setattr(server, "agent_sql_plan", refuse)
    client, head = server.app.test_client(), {"X-DataMind-Source": "demo"}
    metric = client.get("/api/metric/options?graph=demo", headers=head).get_json()["metrics"][0]
    reply = client.post(route, json={"q": metric["name"], "graphs": ["demo"], "pick": {"metric": metric["id"], "by": "time:month"}}, headers=head)
    done = reply.get_json() if route == "/api/chat" else [json.loads(x[6:]) for x in reply.get_data(as_text=True).splitlines() if x.startswith("data: ")][-1]
    assert done["results"][0]["data"]["rows"] and done["narrative"]


def test_units_come_from_the_registered_metric_when_the_column_has_none():
    sql = "SELECT ROUND(SUM(f.amount), 2) AS total, AVG(f.price) AS price FROM orders f"
    ir = {"objects": [{"id": "o", "table": "orders", "attrs": [{"col": "amount", "cn": "金额"}, {"col": "price", "cn": "单价（元）"}]}],
          "metric_layers": {"atomic": [{"id": "m", "name": "销售额", "table": "orders", "unit": "万元", "measure": {"col": "amount", "agg": "sum"}},
                                       {"id": "n", "name": "单数", "table": "orders", "unit": "单", "measure": {"col": "", "agg": "count"}}]}}
    assert server._aggregate_units(sql, ["total", "price"], ir, {"orders"}) == {"total": "万元", "price": "元"}
    ir["metric_layers"]["atomic"].append({"id": "k", "name": "销售额2", "table": "orders", "unit": "元", "measure": {"col": "amount", "agg": "sum"}})
    assert "total" not in server._aggregate_units(sql, ["total", "price"], ir, {"orders"})


@pytest.mark.parametrize("question, language", [("Total sales in 2025?", "英文"), ("2025年销售额", "中文")])
def test_the_summary_uses_the_language_of_the_question(monkeypatch, runtime_queue, question, language):
    rt, calls = runtime_queue("Sales were 999.")
    monkeypatch.setattr("agent_runtime.get_runtime", lambda name: rt)
    results = [{"title": "Sales", "sql": "", "data": {"columns": ["total"], "rows": [{"total": 5}, {"total": 6}]}}]
    text = server.narrative_llm(question, results, [])
    assert f"用简洁的{language}" in calls[0][0]
    assert server.question_text.is_english(text) == (language == "英文")          # 数值没有通过核对时,替代说明也用同一种语言


def test_a_dropped_analysis_does_not_contradict_the_answer_given():
    blocked = ["证据核验 · " + server._MEASURE_PUBLIC]
    result = {"title": "销售额", "sql": "SELECT 1", "data": {"columns": ["n"], "rows": [{"n": 1}]}}
    resp = {"results": [result], "narrative": "销售额为 1。"}
    server._record_answer_status(resp, "销售额", {}, blocked)
    assert resp["answer_status"]["state"] == "partial" and "暂时没有可靠" not in resp["narrative"]
    assert resp["narrative"].startswith("销售额为 1。\n\n另有一项分析没有列出：") and resp["narrative"].endswith("未通过核对。")
    empty = {"results": [], "narrative": ""}
    server._record_answer_status(empty, "销售额", {}, blocked)
    assert empty["narrative"] == server._MEASURE_PUBLIC


def test_a_long_reading_is_cut_between_clauses():
    assert answer_basis._whole("甲列；乙列", 10) == "甲列；乙列"
    assert answer_basis._whole("按 a.b 汇总；行业指 dim_customer.industry", 20) == "按 a.b 汇总"
    assert answer_basis._whole("abcdef", 3) == "abc"
