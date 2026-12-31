# -*- coding: utf-8 -*-
"""评测实际问数、自己的题集、多行答案和历次成绩(DR-254)。"""
import json

import pytest

import qa_eval_stats as E
import query_evidence
import server
import bp_eval
from tests.patching import patch_everywhere

COUNT = "SELECT count(*) FROM fact_sales_order"
MONTHS = "SELECT substr(order_date,1,7) AS m, sum(amount) AS v FROM fact_sales_order WHERE order_date>='2026-01-01' GROUP BY 1"


@pytest.fixture
def workdir(monkeypatch, tmp_path):
    patch_everywhere(monkeypatch, "WORK", str(tmp_path))
    patch_everywhere(monkeypatch, "_EVAL_RES_F", str(tmp_path / "eval_results.json"))
    patch_everywhere(monkeypatch, "EVAL_JOB", {"running": False})
    return tmp_path


@pytest.fixture
def client():
    return server.app.test_client()


# ── 多行答案 ──

GOLD = (["month", "amount"], [("2026-01", 100.0), ("2026-02", 200.0)])


@pytest.mark.parametrize("pred,expected", [
    ((["m", "n", "v"], [("2026-02", 3, 200.4), ("2026-01", 1, 100)]), True),            # 次序、多带的列、1% 以内的误差
    ((["v", "m"], [(100, "2026-01"), (200, "2026-02")]), True),
    ((["m", "v"], [("2026-01", 200), ("2026-02", 100)]), False),                        # 各列取值相同但没有对上行
    ((["m", "v"], [("2026-01", 100)]), False),
    ((["m", "v"], [("2026-01", 100), ("2026-02", 210)]), False),
    ((["v", "w"], [(100, 1), (200, 2)]), False),
    (([], []), False)])
def test_multi_row_answers_are_matched_row_by_row(pred, expected):
    assert E.rows_match(GOLD, pred, 0.01) is expected


def test_a_column_cannot_stand_in_for_two_reference_columns():
    assert not E.rows_match((["a", "b"], [(1, 1), (2, 2)]), (["a", "c"], [(1, 5), (2, 6)]))
    assert not E.rows_match((["a"], []), (["a"], []))


# ── 自己的题集 ──

def test_own_questions_are_checked_saved_and_removed(client, workdir):
    shipped = client.get("/api/eval/set").get_json()
    assert shipped["origin"] == "sample" and shipped["own"] == 0
    sha = bp_eval._eval_set_sha256()
    r = client.post("/api/eval/set", json={"q": "2026 年各月的销售额", "gold_sql": MONTHS})
    item = r.get_json()["item"]
    assert r.status_code == 201 and item["rows"] and item["gold_tables"] == ["fact_sales_order"]
    assert client.post("/api/eval/set", json={"q": "员工的血型分布", "refuse": True, "why": "没有血型"}).status_code == 201
    listed = client.get("/api/eval/set").get_json()
    assert listed["n"] == shipped["n"] + 2 and listed["own"] == 2
    assert bp_eval._eval_set_sha256() != sha                                            # 题目变了,成绩不能直接比较
    assert client.post("/api/eval/set", json={"q": "2026 年各月的销售额", "gold_sql": COUNT}).status_code == 409
    assert client.post("/api/eval/set/delete", json={"id": item["id"]}).status_code == 200
    assert client.post("/api/eval/set/delete", json={"id": "Q1"}).status_code == 404         # 随仓的题不能从页面删除
    assert client.get("/api/eval/set").get_json()["own"] == 1


@pytest.mark.parametrize("body,field", [
    ({"q": ""}, "q"), ({"q": 1}, "q"), ({"q": "长" * 501, "gold_sql": COUNT}, "q"), ({"q": "没有写参考 SQL"}, "gold_sql"),
    ({"q": "a", "gold_sql": "DELETE FROM fact_sales_order"}, "gold_sql"), ({"q": "a", "gold_sql": "SELECT x FROM nowhere"}, "gold_sql"),
    ({"q": "a", "gold_sql": "SELECT order_id FROM fact_sales_order WHERE 1=0"}, "gold_sql")])
def test_questions_without_a_usable_reference_are_rejected(client, workdir, body, field):
    r = client.post("/api/eval/set", json=body)
    assert 400 <= r.status_code < 500 and r.get_json()["field"] == field
    assert client.get("/api/eval/set").get_json()["own"] == 0


def test_the_number_of_own_questions_is_limited(client, workdir, monkeypatch):
    monkeypatch.setattr(server._eval_set, "MAX_OWN", 1)
    assert client.post("/api/eval/set", json={"q": "a", "gold_sql": COUNT}).status_code == 201
    assert client.post("/api/eval/set", json={"q": "b", "gold_sql": COUNT}).status_code == 409


def test_own_questions_replace_the_generated_count_questions(workdir, monkeypatch):
    patch_everywhere(monkeypatch, "_eval_generated", lambda: True)
    assert bp_eval._eval_items()[0]["dataset_type"] == "source_count_smoke" and bp_eval._eval_set_sha256() is None
    bp_eval._eval_store("set").update(lambda rows: [{"id": "U1", "q": "订单数", "gold_sql": COUNT, "own": True}])
    assert [it["id"] for it in bp_eval._eval_items()] == ["U1"] and bp_eval._eval_set_sha256()


# ── 评测实际问数 ──

def answer(monkeypatch, data, status=200):
    seen = []

    def chat(body):
        seen.append(body)
        return server.app.make_response((server.jsonify(data), status))
    monkeypatch.setattr(server, "_requested_chat", chat)
    patch_everywhere(monkeypatch, "_eval_runtime", lambda: [])
    return seen


@pytest.mark.parametrize("data,status,expected", [
    ({"results": [{"sql": COUNT}]}, 200, (COUNT, "")),
    ({"results": [], "narrative": "没有年龄字段", "answer_status": {"state": "unanswered"}}, 200, ("", "没有年龄字段")),
    ({"results": [], "narrative": "请选择", "answer_status": {"state": "awaiting_choice"}}, 200, ("", "需要先确认口径：请选择")),
    ({"error": "本体不可用"}, 422, ("", "本体不可用")),
    ({"results": [{"sql": COUNT}], "steps": [{"step": "plan_timeout"}]}, 200, (None, "问数没有取得模型的回复")),
    ({"error": "x"}, 503, (None, "问数没有取得模型的回复"))])
def test_the_answer_of_the_product_is_read_as_one_attempt(monkeypatch, data, status, expected):
    seen = answer(monkeypatch, data, status)
    assert bp_eval._eval_ask("订单数") == expected
    assert seen == [{"q": "订单数", "cache_policy": "bypass"}]


def test_a_crash_while_answering_is_not_counted_as_a_wrong_answer(monkeypatch):
    monkeypatch.setattr(server, "_requested_chat", lambda body: 1 / 0)
    assert bp_eval._eval_ask("订单数") == (None, "问数未完成（ZeroDivisionError）")


def test_the_product_is_asked_on_the_selected_database(monkeypatch):
    seen = []
    monkeypatch.setattr(server, "_requested_chat", lambda body: seen.append(server._active_source()) or server.app.make_response(server.jsonify({})))
    patch_everywhere(monkeypatch, "_eval_runtime", lambda: [])
    scope = {"id": "x", "path": server.DB}
    with server.app.test_request_context("/api/eval/run"):
        server._request_g.data_scope = scope
        bp_eval._eval_ask("订单数")
    assert seen == [scope]


def test_a_product_run_scores_rows_and_is_added_to_the_history(monkeypatch, workdir, client):
    items = [{"id": "Q", "q": "订单数", "gold_sql": COUNT, "gold_tables": ["fact_sales_order"], "tol": 0},
             {"id": "M", "q": "各月", "gold_sql": MONTHS, "rows": True, "tol": 0.01, "gold_tables": ["fact_sales_order"]},
             {"id": "N", "q": "平均年龄", "refuse": True, "why": "没有年龄"}]
    patch_everywhere(monkeypatch, "_eval_items", lambda: items)
    patch_everywhere(monkeypatch, "_eval_ask", lambda q: {"订单数": (COUNT, ""), "各月": (MONTHS + " ORDER BY 1 DESC", ""), "平均年龄": ("", "没有")}[q])
    bp_eval._run_eval(groups=["D"])
    out = client.get("/api/eval/results").get_json()
    assert list(out["arms"]) == ["D"] and out["summary"]["arms"]["D"]["accuracy"] == 1 and out["summary"]["pairs"] == {}
    month = out["items"][1]
    assert month["gold_rows"]["total"] == 6 and month["arms"]["D"]["rows"]["total"] == 6 and month["arms"]["D"]["correct"] is True
    patch_everywhere(monkeypatch, "_eval_ask", lambda q: ("SELECT 1", ""))
    bp_eval._run_eval(groups=["D"])
    runs = client.get("/api/eval/history").get_json()["runs"]
    assert [r["arms"]["D"]["accuracy"] for r in runs] == [0, 1]                       # 新的在前
    assert "SELECT" not in json.dumps(runs) and runs[0]["n"] == 3


def test_the_groups_to_run_are_checked(monkeypatch, client):
    started = {}
    patch_everywhere(monkeypatch, "_eval_drivers", lambda model=None: ("test",))
    patch_everywhere(monkeypatch, "EVAL_JOB", {"running": False})
    patch_everywhere(monkeypatch, "_run_eval_thread", lambda **kw: started.update(kw))
    for bad in ([], "D", ["Z"]):
        assert client.post("/api/eval/run", json={"groups": bad}).status_code == 400
    r = client.post("/api/eval/run", json={"groups": ["D"], "repeats": 2})
    assert r.status_code == 202 and r.get_json()["total"] == 2 * len(bp_eval._eval_items())
    assert [g[0] for g in bp_eval._eval_arms()] == ["A", "B", "C"]


# ── 判分 ──

@pytest.mark.parametrize("sql,reference,returned,same", [
    ("SELECT substr(d,1,7) AS m, sum(v) FROM t GROUP BY m", "SELECT substr(d,1,7) AS x, sum(v) FROM t GROUP BY 1", None, True),
    ("SELECT c, sum(v) AS a FROM t GROUP BY c ORDER BY a DESC LIMIT 5", "SELECT c, sum(v) AS b FROM t GROUP BY 1 ORDER BY 2 DESC LIMIT 5", 5, True),
    ("SELECT c, sum(v) FROM t GROUP BY c LIMIT 500", "SELECT c, sum(v) FROM t GROUP BY c", 4, True),            # 没有截断
    ("SELECT c, sum(v) FROM t GROUP BY c LIMIT 500", "SELECT c, sum(v) FROM t GROUP BY c", 500, False),
    ("SELECT substr(d,1,4) AS d, sum(v) FROM t GROUP BY d", "SELECT substr(d,1,4), sum(v) FROM t GROUP BY 1", None, False),   # 分组用的是源列
    ("SELECT c, sum(v) FROM t WHERE s=1 GROUP BY c", "SELECT c, sum(v) FROM t GROUP BY c", 4, False)])
def test_spelling_does_not_change_the_scope(sql, reference, returned, same):
    assert query_evidence.score_scope(sql, reference, returned) is same


def test_a_name_is_compared_even_when_a_number_comes_with_it():
    data = {"rows": [{"总产量": 15552.83, "产线": "合金挤出1线"}]}
    assert bp_eval._eval_value(data) == 15552.83
    assert bp_eval._eval_value(data, "合金挤出1线") == "合金挤出1线"
    assert bp_eval._eval_value(data, "其他产线") == "合金挤出1线"
    assert bp_eval._eval_value({"rows": [{"产量": 3}]}, "其他产线") == 3
