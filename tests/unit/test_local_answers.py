"""没有接入模型时的本地回答(DR-268):能对上的直接算,数值与直接写的 SQL 一致;有一个词对不上就不答。"""
import os
import sqlite3
import subprocess
import sys

import pytest

import metric_contract
import metric_options
import server
import srv_graph_store

DB = "examples/demo_metrics.db"
ORDERS = "FROM fact_sales_order o JOIN dim_customer c USING(cust_id)"


def direct(sql):
    with sqlite3.connect(f"file:{DB}?mode=ro", uri=True) as con:
        return [tuple(r) for r in con.execute(sql)]


def ask(question):
    reply = server.app.test_client().post("/api/chat", json={"q": question, "nocache": True}).json
    rows = [tuple(r.values()) for r in reply["results"][0]["data"]["rows"]] if reply.get("results") else []
    return reply["answer_status"]["state"], rows


def same(got, want):
    assert len(got) == len(want)
    for a, b in zip(got, want):
        for x, y in zip(a, b):
            assert x == pytest.approx(y) if isinstance(y, (int, float)) else x == y, (a, b)


@pytest.mark.parametrize("question,sql", [
    ("系统里一共有多少台设备?", "SELECT count(*) FROM dim_equipment"),
    ("一共有多少条退货记录?", "SELECT count(*) FROM fact_return"),
    ("全部生产产出的总产量是多少?", "SELECT sum(quantity) FROM fact_production_output"),
    ("全部销售订单的总金额是多少元?", "SELECT sum(amount) FROM fact_sales_order"),
    ("2026年上半年每个月的销售订单总金额分别是多少元?", "SELECT substr(order_date,1,7), sum(amount) FROM fact_sales_order WHERE order_date >= '2026-01' AND order_date < '2026-07' GROUP BY 1 ORDER BY 1"),
    ("全部销售订单的总金额是多少万元?", "SELECT round(sum(amount) / 10000.0, 4) FROM fact_sales_order"),
    ("2026年6月广东客户的销售额是多少亿元", f"SELECT round(sum(amount) / 100000000.0, 4) {ORDERS} WHERE province='广东' AND order_date LIKE '2026-06%'"),
    ("2025年哪个月的销售额最高?", "SELECT substr(order_date,1,7), sum(amount) FROM fact_sales_order WHERE order_date LIKE '2025%' GROUP BY 1 ORDER BY 2 DESC LIMIT 1"),
    ("2025年销售额最高的客户是谁", f"SELECT cust_name, sum(amount) {ORDERS} WHERE order_date LIKE '2025%' GROUP BY cust_id ORDER BY 2 DESC LIMIT 1"),
    ("2025年第三季度的销售额", "SELECT sum(amount) FROM fact_sales_order WHERE order_date >= '2025-07' AND order_date < '2025-10'"),
    ("销售订单总金额最高的前5个客户叫什么名字，各是多少元?", f"SELECT cust_name, sum(amount) {ORDERS} GROUP BY cust_id ORDER BY 2 DESC LIMIT 5"),
    ("2026年6月广东省客户的销售订单总金额是多少元?", f"SELECT sum(amount) {ORDERS} WHERE province='广东' AND order_date LIKE '2026-06%'"),
    ("2026年上半年广东客户按月销售额", f"SELECT substr(order_date,1,7), sum(amount) {ORDERS} WHERE province='广东' AND order_date >= '2026-01' AND order_date < '2026-07' GROUP BY 1 ORDER BY 1"),
    ("上海客户2025年销售额", f"SELECT sum(amount) {ORDERS} WHERE city='上海' AND order_date LIKE '2025%'"),      # 省份和城市同名,记录相同
    ("按客户的所属行业统计销售额", f"SELECT industry, sum(amount) {ORDERS} GROUP BY 1 ORDER BY 2 DESC"),
    ("2025年销售额最高的前3个客户的所在省份", f"SELECT province, sum(amount) {ORDERS} WHERE order_date LIKE '2025%' GROUP BY 1 ORDER BY 2 DESC LIMIT 3"),
    ("广东省各客户的销售额", f"SELECT cust_name, sum(amount) {ORDERS} WHERE province='广东' GROUP BY cust_id ORDER BY 2 DESC"),
])
def test_answers_match_the_detail_rows(question, sql):
    state, rows = ask(question)
    assert state == "answered", question
    same(rows, direct(sql))


@pytest.mark.parametrize("question", [
    "全部销售订单的总金额是多少美元?", "2026年6月的产量是多少万元?",      # 币种不同或不是金额,不能换算
    "平均每笔销售订单的实际毛利是多少?",
    "采购订单总金额最高的前3家供应商叫什么名字，各是多少元?",    # 采购不是销售
    "销售订单数超过300笔的客户有哪些，各有多少笔?",
    "2026年上半年的销售订单总金额比2025年全年增长了百分之几?",      # 长短不同的期间不能比
    "状态为尚未交付的销售订单合计多少元?",
    "火星客户的销售额", "广东以外客户的销售额", "非广东客户的销售额", "除广东外的销售额",
    "员工的平均年龄是多少岁?", "客户满意度问卷一共回收了多少份?",
    "公司2025年最后一个交易日的股票收盘价是多少元?", "竞争对手2025年的平均售价是多少元?",
])
def test_a_question_with_an_unmatched_part_is_not_answered(question):
    state, rows = ask(question)
    assert state != "answered" and not rows, (question, rows)


@pytest.fixture
def demo():
    return DB, srv_graph_store.load_ir("demo")


def test_half_years_and_quarters(demo):
    from datetime import date
    for text, span in (("2026年上半年", ["2026-01", "2026-06"]), ("去年下半年", ["2025-07", "2025-12"]), ("今年二季度", ["2026-04", "2026-06"]),
                       ("first half of 2026", ["2026-01", "2026-06"]), ("Q4 2025", ["2025-10", "2025-12"])):
        assert metric_options._period(text, date(2026, 5, 1)) == (span, "\0"), text


def test_a_linked_value_must_exist_and_be_reachable(demo):
    metric = next(m["id"] for m in metric_options.catalog(*demo) if m["id"].endswith("detail.sales"))
    dim = next(d["id"] for m in metric_options.catalog(*demo) if m["id"] == metric for d in m["dims"] if d["id"].startswith("obj:") and d["id"].endswith(":province"))
    made = metric_options.query(*demo, {"metric": metric, "where": [{"dim": dim, "value": "广东"}]})
    assert made["pick"]["where"] == [{"dim": dim, "value": "广东"}]
    for bad in ({"dim": dim, "value": "火星"}, {"dim": "obj:none:x", "value": "广东"}, {"dim": dim, "value": None}, {"dim": dim, "value": "' OR 1=1 --"}, {"dim": None, "value": "广东"}):
        with pytest.raises(metric_options.Refused):
            metric_options.query(*demo, {"metric": metric, "where": [bad]})


def test_sql_is_unchanged_without_a_linked_filter(demo):
    for _raw, contract in metric_contract.registered(demo[1]):
        try:
            plain = metric_contract.compile_sql(contract)
        except ValueError:
            continue
        assert plain == metric_contract.compile_sql(contract, only=()) and " IN (SELECT" not in plain


def test_the_same_question_is_read_the_same_way_in_every_process():
    """词的先后不能随进程的哈希种子变化,否则同一问题时答时不答。"""
    code = ("import json, metric_options as m; ir = json.load(open('workdir/demo_ir.json', encoding='utf-8'))\n"
            "for q in ('按生产产出明细记录累计,产量最高的产线叫什么名字?', '广东客户各产品的毛利前3名'):\n"
            "    u = m.understand('examples/demo_metrics.db', ir, q); print(u['metric'], u['by'], u['where'], u['unknown'])")
    seen = {subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env={**os.environ, "PYTHONHASHSEED": seed}).stdout for seed in ("0", "3", "5")}
    assert len(seen) == 1 and "'广东'" in seen.pop()


def test_a_value_in_two_columns_is_used_only_when_both_mean_the_same_rows(tmp_path):
    import contextlib
    with contextlib.closing(sqlite3.connect(tmp_path / "x.db")) as con:
        con.executescript("CREATE TABLE c(id TEXT, a TEXT, b TEXT); INSERT INTO c VALUES('1','甲地','甲地'),('2','乙地','甲地');")
        path = [{"table": "c"}]
        dims = [{"id": f"obj:c:{x}", "col": x, "words": [], "entry": {"table": "c", "path": path}} for x in "ab"]
        assert metric_options._linked(con, dims, "乙地的收入", "乙地的\0", lambda t: ["客户"])[0] == [{"dim": "obj:c:a", "value": "乙地"}]
        assert metric_options._linked(con, dims, "甲地的收入", "甲地的\0", lambda t: ["客户"])[0] == []       # 两列筛出的记录不同
        con.execute("UPDATE c SET b = '乙地' WHERE id = '2'")
        assert metric_options._linked(con, dims, "甲地客户的收入", "甲地客户的\0", lambda t: ["客户"])[0] == [{"dim": "obj:c:a", "value": "甲地"}]


def test_every_label_shown_for_a_metric_can_be_asked(demo):
    """选项、预警拆解和推荐问题里显示的分组名,照原样问必须对应到同一个指标和分组。"""
    checked = 0
    for metric in metric_options.catalog(*demo):
        if metric["count"]:
            continue
        for dim in metric["dims"]:
            if dim["id"].startswith("time:") or "_" in dim["label"]:
                continue
            found = metric_options.understand(*demo, f"按{dim['label']}统计{metric['name']}")
            assert (found["metric"], found["by"], found["unknown"]) == (metric["id"], dim["id"], []), (metric["name"], dim["label"])
            checked += 1
    assert checked > 20


def test_a_column_name_shared_by_two_objects_is_not_guessed(demo):
    """两个关联对象有同名的列:没有点名时不挑,点了名就用那一个。"""
    cases = 0
    for metric in metric_options.catalog(*demo):
        owners: dict = {}
        for dim in metric["dims"]:
            if dim["id"].startswith("obj:") and "的" in dim["label"] and "_" not in dim["label"]:
                owners.setdefault(dim["label"].split("的", 1)[1], []).append(dim)
        own = "".join(d["label"] for d in metric["dims"] if not d["id"].startswith("obj:"))
        for column, dims in owners.items():
            if len({d["id"].split(":")[1] for d in dims}) < 2 or column in own:
                continue
            cases += 1
            assert metric_options.understand(*demo, f"按{column}统计{metric['name']}")["by"] is None, (metric["name"], column)
            for dim in dims:
                assert metric_options.understand(*demo, f"按{dim['label']}统计{metric['name']}")["by"] == dim["id"]
    assert cases


def test_the_local_plan_uses_functions_replaced_after_startup(monkeypatch, demo):
    seen = []
    monkeypatch.setattr(server, "_qa_db", lambda: seen.append(1) or DB)
    assert server.fallback_plan("按客户的所属行业统计销售额", demo[1])["analyses"] and seen
