"""英文提问时运行日志用英文,中文提问的日志不变(DR-236)。不调用模型。"""
import json
import re
from pathlib import Path

import pytest

import intent_check
import quick_build
import server
import step_text
from tests.patching import patch_everywhere

CJK = re.compile(r"[　-〿一-鿿＀-￯]")


@pytest.fixture
def shop(tmp_path, monkeypatch, make_sqlite):
    db = str(make_sqlite({"orders": ("order_id INTEGER PRIMARY KEY, order_date TEXT, amount REAL",
                                     [(1, "2026-01-05", 40.0), (2, "2026-02-06", 60.0)])}))
    metrics = [{"name": "Revenue", "table": "orders", "measure": {"col": "amount", "agg": "sum"}, "unit": "USD",
                "time": {"col": "order_date", "grain": ["month"]}, "aliases": ["收入"]}]
    quick_build.build(db, str(Path(server.WORK) / "built_steptext.json"), "Shop", metrics=metrics)
    patch_everywhere(monkeypatch, "DB", db)
    monkeypatch.setattr(server, "agent_sql_plan", lambda *args, **kw: None)
    monkeypatch.setattr(server, "_match_qa_skill", lambda q: None)
    monkeypatch.setattr(server, "narrative_llm", lambda *args, **kw: None)
    yield server.app.test_client()
    for leftover in Path(server.WORK).glob("built_steptext*"):
        leftover.unlink()


def ask(client, route, question):
    reply = client.post(route, json={"q": question, "cache_policy": "bypass", "graphs": ["built_steptext"]})
    if route.endswith("stream"):
        events = [json.loads(line[6:]) for line in reply.get_data(as_text=True).split("\n\n") if line]
        assert [s["info"] for s in events[-1]["steps"]] == [e["info"] for e in events if e["type"] == "step"]
        return events[-1], [e["text"] for e in events if e["type"] == "status"]
    return reply.get_json(), []


@pytest.mark.parametrize("route", ["/api/chat", "/api/chat/stream"])
def test_only_the_wording_follows_the_language_of_the_question(shop, route):
    en, en_status = ask(shop, route, "Revenue by month")
    zh, zh_status = ask(shop, route, "按月统计收入")
    values = [[sorted(map(str, row.values())) for r in reply["results"] for row in r["data"]["rows"]] for reply in (en, zh)]
    assert values[0] == values[1] and len(values[0]) == 2
    texts = [s["info"] for s in en["steps"]] + en_status
    # 术语词典里命中的中文词是数据,原样显示
    assert not [t for t in texts if CJK.search(t) and not t.startswith("Related terms")]
    assert any(t.endswith("The query passed the ontology checks") for t in texts)
    zh_steps = {s["step"]: s for s in zh["steps"]}
    assert "加载本体上下文 · Shop" in zh_steps["load_ontology"]["info"] and zh_steps["ontology_gate"]["info"].endswith("查询通过本体校验")
    assert all(CJK.search(t) for t in zh_status) and len(en_status) == len(zh_status)
    for step in en["steps"]:                                       # 步骤名、成功与否和跳过标记不变
        if step["step"] in zh_steps and step["step"] != "intent_crosscheck":
            same = zh_steps[step["step"]]
            assert (step["ok"], step.get("status")) == (same["ok"], same.get("status"))


@pytest.mark.parametrize("zh, en", [
    ("[2] 执行查询 → 12 行 × 2 列", "[2] Ran the query → rows: 12, columns: 2"),
    ("[1/2] 按月 · 2026", "[1/2] 按月 · 2026"),
    ("锚定本体 · A、B(3 对象 / 2 关系)", "Matched ontology · A, B (3 objects / 2 relations)"),
    ("问题类型 · 判定(规则求值)(模型辅助判断) · 规则 Credit hold", "Question type: check a rule (chosen with the model's help) · rule Credit hold"),
    ("查询未通过本体校验，JOIN a.id = b.id 不在本体已验证关系中", "The query did not pass the ontology checks: JOIN a.id = b.id 不在本体已验证关系中"),
    ("2 条候选 · 1 组结果 · 所选结果获 2 票", "candidates: 2 · different results: 1 · votes for the chosen result: 2"),
    ("没有译文的说明", "没有译文的说明"), ("", ""), (None, ""),
])
def test_data_and_unknown_text_are_kept(zh, en):
    assert step_text.english(zh) == en


def test_every_verdict_of_the_question_check_has_an_english_line():
    ir = {"objects": [{"id": "orders", "name": "orders", "cn": "Order", "table": "orders"},
                      {"id": "customers", "name": "customers", "cn": "Customer", "table": "customers"}], "relations": []}
    seen = set()
    for question, sql in (("orders", "SELECT * FROM orders"), ("orders and customers", "SELECT * FROM orders"),
                          ("customers", "SELECT * FROM orders"), ("weather", "SELECT * FROM orders")):
        check = intent_check.cross_check(question, sql, ir)
        seen.add(check["verdict"])
        assert not CJK.search(step_text.english(intent_check.step_of(check)["info"])), check
    assert seen == {"aligned", "partial", "mismatch", "unknown"}


def test_the_original_steps_are_not_changed():
    """缓存、失败统计和拦截归类仍按中文说明判断。"""
    event = {"type": "done", "steps": [{"step": "exec_sql", "ok": True, "info": "执行查询 → 1 行 × 1 列"}, "x"]}
    assert step_text.localized(event)["steps"] == [{"step": "exec_sql", "ok": True, "info": "Ran the query → rows: 1, columns: 1"}, "x"]
    assert event["steps"][0]["info"].startswith("执行查询")
