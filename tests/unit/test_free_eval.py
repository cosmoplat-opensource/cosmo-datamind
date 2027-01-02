"""不用模型的评测,以及用数据判断取数范围(DR-270)。"""
import hashlib
import pathlib
import time

import pytest

import bp_eval
import scope_data_check
import server
from tests.patching import patch_everywhere

DB = "examples/demo_metrics.db"
JUNE = "SELECT sum(amount) FROM fact_sales_order WHERE order_date LIKE '2026-06%'"


@pytest.mark.parametrize("sql,same", [
    ("SELECT sum(amount) AS x FROM fact_sales_order WHERE substr(order_date,1,7) BETWEEN '2026-06' AND '2026-06'", True),
    ("SELECT sum(amount) FROM fact_sales_order JOIN dim_customer USING(cust_id) WHERE order_date >= '2026-06-01'", True),
    ("SELECT sum(amount) FROM fact_sales_order WHERE order_date >= '2026-05'", False),
    ("SELECT sum(amount) FROM fact_sales_order WHERE order_date LIKE '2026-06%' AND amount > 1000000", False),
    ("SELECT sum(amount) FROM fact_sales_order WHERE order_date LIKE '2026-06%' AND status <> 'returned'", False),      # 多一个条件,即使数据上差别很小
    ("SELECT sum(amount) FROM fact_sales_order WHERE order_date LIKE '2026-06%' AND amount > -1", False),               # 现有数据上没有差别也不行
    ("SELECT sum(amount) FROM fact_sales_order WHERE order_date LIKE '2026-06%' AND cust_id IN (SELECT cust_id FROM dim_customer)", True),
    ("SELECT sum(CASE WHEN order_date LIKE '2026-06%' THEN amount END) FROM fact_sales_order", True),                   # 条件写在 CASE 里
    ("SELECT 135217535.17", None),                                        # 写死的数字没有读同一张表
    ("SELECT 135217535.17 FROM fact_sales_order LIMIT 1", False),         # 读了表但数字是写死的
    ("SELECT sum(amount) FROM no_such_table", None), ("DROP TABLE fact_sales_order", None), ("not sql", None),
])
def test_scope_is_judged_on_the_rows(sql, same):
    assert scope_data_check.same_rows(DB, sql, JUNE) is same


def test_an_uninformative_reference_proves_nothing():
    """隐去明细后参考结果不变时,一致也说明不了范围相同。"""
    assert scope_data_check.same_rows(DB, "SELECT 1 FROM fact_sales_order LIMIT 1", "SELECT count(*) > 0 FROM fact_sales_order") is None


def test_the_database_is_not_modified():
    digest = lambda: hashlib.sha256(pathlib.Path(DB).read_bytes()).hexdigest()      # noqa: E731
    before = digest()
    scope_data_check.same_rows(DB, JUNE, JUNE)
    assert digest() == before


def _wait(client):
    for _ in range(300):
        if not client.get("/api/eval/status").json["running"]:
            return
        time.sleep(0.1)
    raise AssertionError("评测没有结束")


def test_local_rules_run_without_a_model(tmp_path, monkeypatch):
    patch_everywhere(monkeypatch, "_EVAL_RES_F", str(tmp_path / "eval_results.json"))
    monkeypatch.setattr(bp_eval, "_eval_drivers", lambda *_a: [])

    def called(*_a, **_k):
        raise AssertionError("不应调用模型")
    monkeypatch.setattr(bp_eval, "_eval_sql_gen", called)
    monkeypatch.setattr(bp_eval, "_eval_ask", called)
    client = server.app.test_client()
    assert client.post("/api/eval/run", json={"groups": ["D"]}).status_code == 503
    assert client.post("/api/eval/run", json={"groups": ["L", "D"]}).status_code == 503
    assert client.post("/api/eval/run", json={"groups": ["L"]}).status_code == 202
    _wait(client)
    out = client.get("/api/eval/results").json
    summary = out["summary"]["arms"]["L"]
    assert out["ledger"]["models"] == {"L": bp_eval.LOCAL_MODEL} and out["summary"]["healthy"]
    assert summary["wrong_rate"] == 0 and summary["refusal_hit"] == 1 and summary["ceiling"] is None      # 规则没有覆盖的不答,答了的不能错
    answered = [i["arms"]["L"] for i in out["items"] if not i["arms"]["L"]["refused"]]
    assert len(answered) >= 12 and any(a.get("scope_by") == "data" for a in answered)
