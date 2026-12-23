# -*- coding: utf-8 -*-
"""DR-214:问数提交前后的确定性核对。"""
import sqlite3

import pytest

import qa_submit_checks as C


# ── 问题写明的要求 ──
@pytest.mark.parametrize("question,kinds", [
    ("2026年3月各车间的产量", [("month", (2026, 3))]),
    ("2025 年的退货率", [("year", 2025)]),
    ("销售额前10名的客户", [("top_n", 10)]),
    ("产量最高的三个车间", [("top_n", 3)]),
    ("Top 5 products by revenue", [("top_n", 5)]),
    ("近期一共有多少种不良类型", [("distinct", None)]),
    ("各产品线销售额占比", [("share", None)]),
])
def test_requirements_are_read_from_fixed_phrasings(question, kinds):
    assert [(r["kind"], r["value"]) for r in C.requirements(question)] == kinds


@pytest.mark.parametrize("question", [
    "前3个月的产量趋势",            # 时间范围,不是前 N 名
    "前 6 周的良率",
    "上个月各车间的产量",            # 相对时间不在这里核对
    "各车间的产量",
])
def test_no_requirement_is_invented(question):
    assert C.requirements(question) == []


def test_every_requirement_phrase_appears_in_the_question():
    q = "2026年3月销售额前10名的客户各自的占比"
    assert all(r["phrase"] in q for r in C.requirements(q))


@pytest.mark.parametrize("question,sql,gaps", [
    ("2026年3月各车间的产量", "SELECT w, SUM(q) FROM t WHERE d BETWEEN '2026-03-01' AND '2026-03-31' GROUP BY w", 0),
    ("2026年3月各车间的产量", "SELECT w, SUM(q) FROM t WHERE strftime('%Y', d) = '2026' AND strftime('%m', d) = '03' GROUP BY w", 0),
    ("2026年3月各车间的产量", "SELECT w, SUM(q) FROM t GROUP BY w", 1),
    ("销售额前10名的客户", "SELECT c, SUM(a) s FROM t GROUP BY c ORDER BY s DESC LIMIT 10", 0),
    ("销售额前10名的客户", "SELECT c FROM (SELECT c, RANK() OVER (ORDER BY a DESC) r FROM t) WHERE r <= 10", 0),
    ("销售额前10名的客户", "SELECT c, SUM(a) s FROM t GROUP BY c ORDER BY s DESC", 1),
    ("一共有多少种不良类型", "SELECT COUNT(DISTINCT kind) FROM d", 0),
    ("一共有多少种不良类型", "SELECT COUNT(kind) FROM d", 1),
    ("各产品线销售额占比", "SELECT p, SUM(a) * 1.0 / (SELECT SUM(a) FROM t) FROM t GROUP BY p", 0),
    ("各产品线销售额占比", "SELECT p, SUM(a) FROM t GROUP BY p", 1),
])
def test_unmet_requirements_are_named(question, sql, gaps):
    found = C.unmet(C.requirements(question), sql)
    assert len(found) == gaps
    assert all(f.startswith("问题要求「") for f in found)


# ── 不读任何表的答案 ──
@pytest.mark.parametrize("sql,expected", [
    ("SELECT NULL AS total", True),
    ("SELECT 0 AS returns", True),
    ("WITH x AS (SELECT 1 AS v) SELECT v FROM x", True),
    ("SELECT SUM(a) FROM orders", False),
    ("WITH x AS (SELECT a FROM orders) SELECT SUM(a) FROM x", False),
    ("not sql at all (((", False),
])
def test_queries_that_read_no_table_are_recognised(sql, expected):
    assert C.reads_no_table(sql) is expected


def test_an_aggregate_over_nothing_is_recognised():
    assert C.aggregate_found_nothing([{"total": None, "n": 0}], "SELECT SUM(a) total, COUNT(*) n FROM t WHERE x = 1")
    assert not C.aggregate_found_nothing([{"total": 5}], "SELECT SUM(a) total FROM t")
    assert not C.aggregate_found_nothing([{"w": "A", "n": 0}], "SELECT w, COUNT(*) n FROM t GROUP BY w")


# ── 空结果逐个核对过滤条件 ──
@pytest.fixture
def run():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""
        CREATE TABLE orders (id INTEGER, site_id INTEGER, status TEXT, amount REAL);
        INSERT INTO orders VALUES (1, 1, 'Closed', 10), (2, 1, 'Open', 20), (3, 2, 'Closed', 30);
        CREATE TABLE sites (id INTEGER, name TEXT);
        INSERT INTO sites VALUES (1, '青岛'), (2, '合肥');
    """)
    calls = []

    def execute(sql):
        calls.append(sql)
        try:
            return [dict(r) for r in con.execute(sql).fetchall()]
        except sqlite3.Error:
            return None
    execute.calls = calls
    return execute


def test_a_literal_stored_differently_is_reported_with_the_stored_value(run):
    found = C.probe_empty_filters("SELECT SUM(amount) FROM orders WHERE site_id = '1' AND status = 'closed'", run)
    assert len(found) == 1                                  # site_id = '1' 在 SQLite 里能匹配整数 1,不报
    assert "status = 'closed'" in found[0] and "'Closed'" in found[0]


def test_an_absent_value_is_reported_with_common_values(run):
    found = C.probe_empty_filters("SELECT o.amount FROM orders o JOIN sites s ON o.site_id = s.id WHERE s.name = '济南'", run)
    assert len(found) == 1 and "sites" in found[0] and "'青岛'" in found[0] and "'合肥'" in found[0]


def test_filters_that_match_rows_are_not_reported(run):
    assert C.probe_empty_filters("SELECT * FROM orders WHERE status = 'Open' AND amount > 100", run) == []


def test_in_and_like_filters_are_probed(run):
    found = C.probe_empty_filters("SELECT * FROM orders WHERE status IN ('done', 'shipped') OR status LIKE 'x%'", run)
    assert len(found) == 2


def test_unresolvable_columns_and_failed_probes_are_skipped(run):
    # 两张表都没写别名的列认不出属于哪张表;探查出错(表不存在)时不下结论
    assert C.probe_empty_filters("SELECT * FROM orders, sites WHERE name = 'x'", run) == []
    assert C.probe_empty_filters("SELECT * FROM missing_table WHERE a = 1", run) == []


def test_probing_stops_after_the_limit(run):
    sql = "SELECT * FROM orders WHERE status = 'a' AND status = 'b' AND status = 'c' AND status = 'd' AND status = 'e'"
    assert len(C.probe_empty_filters(sql, run, limit=2)) == 2


def test_probes_only_read(run):
    C.probe_empty_filters("SELECT * FROM orders WHERE status = 'nope'", run)
    assert run.calls and all(c.lstrip().upper().startswith("SELECT") for c in run.calls)


# ── 最接近的真实名称 ──
def test_closest_names_ignore_case():
    found = C.closest("order_amout", ["ORDER_AMOUNT", "order_id", "status"])
    assert found[0] == "ORDER_AMOUNT" and "status" not in found
    assert C.closest("zzz", ["order_id"]) == []


# ── 接入问数链路(示例库,不连模型) ──
def _ask(monkeypatch, question, sql, style="exact"):
    import server
    monkeypatch.setattr(server, "agent_sql_plan", lambda *a, **k: {"analyses": [{"title": "答", "sql": sql}]})
    monkeypatch.setattr(server, "narrative_llm", lambda *a, **k: "结果")
    seen = []

    def verify(question, ctx, sql, data):
        seen.append(data)
        return None
    monkeypatch.setattr(server, "_verify_answer", verify)
    reply = server.app.test_client().post("/api/chat", json={"q": question, "nocache": 1, "answer_style": style}).get_json()
    return reply, seen


def test_a_constant_answer_is_not_executed_as_a_result(monkeypatch):
    reply, _ = _ask(monkeypatch, "已完成的工单有多少", "SELECT 2930 AS n")
    assert not reply.get("results")
    assert any(s["step"] == "ontology_gate" and not s["ok"] and "没有读取任何数据表" in s["info"] for s in reply["steps"])


def test_an_empty_result_reports_the_stored_values_and_hands_them_to_the_review(monkeypatch):
    reply, seen = _ask(monkeypatch, "已完成的工单有多少",
                       "SELECT COUNT(*) AS n FROM fact_production_order WHERE status = 'done'")
    probe = [s for s in reply["steps"] if s["step"] == "filter_probe"]
    assert probe and "'已完成'" in probe[0]["info"]
    assert seen and any("'已完成'" in h for h in seen[0]["hints"])


def test_a_requirement_the_query_ignores_is_flagged_and_noted_in_the_answer(monkeypatch):
    reply, seen = _ask(monkeypatch, "2026年3月已完成的工单有多少",
                       "SELECT COUNT(*) AS n FROM fact_production_order WHERE status = '已完成'", style="report")
    assert any(s["step"] == "requirement_check" and not s["ok"] and "2026年3月" in s["info"] for s in reply["steps"])
    assert seen and any("2026年3月" in h for h in seen[0]["hints"])
    assert "「2026年3月」" in reply["narrative"]


def test_a_met_requirement_passes_quietly(monkeypatch):
    reply, _ = _ask(monkeypatch, "工单最多的前3名产线",
                    "SELECT line_id, COUNT(*) AS n FROM fact_production_order GROUP BY line_id ORDER BY n DESC LIMIT 3",
                    style="report")
    assert any(s["step"] == "requirement_check" and s["ok"] for s in reply["steps"])
    assert "「前3名」" not in reply.get("narrative", "")


def test_a_missing_name_comes_with_the_closest_real_names():
    import server
    assert server._qa_missing_reference("SELECT stauts FROM fact_production_order", "no such column: stauts") \
        == "查询引用的字段“stauts”不存在。最接近的有:status。"
    assert "fact_production_order" in server._qa_missing_reference("SELECT 1 FROM fact_production_ordr",
                                                                    "no such table: fact_production_ordr")


def test_the_stream_reports_the_same_checks(monkeypatch):
    import json
    import server
    monkeypatch.setattr(server, "agent_sql_plan", lambda *a, **k: {"analyses": [
        {"title": "答", "sql": "SELECT COUNT(*) AS n FROM fact_production_order WHERE status = 'done'"}]})
    monkeypatch.setattr(server, "narrative_llm", lambda *a, **k: "结果")
    body = server.app.test_client().post("/api/chat/stream", json={"q": "2026年已完成的工单有多少", "nocache": 1})
    stream = [json.loads(s[6:]) for s in body.get_data(as_text=True).splitlines() if s.startswith("data: ")]
    steps = {e.get("step"): e for e in stream if e.get("step")}
    assert "'已完成'" in steps["filter_probe"]["info"]
    assert not steps["requirement_check"]["ok"] and "2026年" in steps["requirement_check"]["info"]


# ── 边界情形 ──
@pytest.mark.parametrize("question,value", [("销量前十二名的产品", 12), ("销量前二十名的产品", 20), ("Top 十 产品", 10)])
def test_chinese_numerals_are_read(question, value):
    assert [r["value"] for r in C.requirements(question) if r["kind"] == "top_n"] == [value]


def test_an_impossible_month_is_not_a_requirement():
    assert [r["kind"] for r in C.requirements("2026-13 的产量")] == []


def test_conditions_that_are_not_column_against_literal_are_not_probed(run):
    sql = "SELECT * FROM orders WHERE lower(status) = 'nope' AND status = id"
    assert C.probe_empty_filters(sql, run) == []
    assert C.probe_empty_filters("not sql (((", run) == []


def test_a_column_with_no_stored_value_says_so(run):
    run("UPDATE orders SET status = NULL")
    found = C.probe_empty_filters("SELECT * FROM orders WHERE status = 'Open'", run)
    assert len(found) == 1 and "orders.status 没有非空值" in found[0]


def test_the_review_prompt_carries_the_findings(monkeypatch):
    import server
    prompts = []
    monkeypatch.setattr(server, "_plan_once", lambda prompt, _t: prompts.append(prompt) or {"ok": True})
    server._verify_answer("问", "ctx", "SELECT 1 FROM t", {"columns": [], "rows": [], "hints": ["条件 x 没有命中"]})
    assert "核对发现" in prompts[0] and "条件 x 没有命中" in prompts[0] and "不要改成写死的常量" in prompts[0]


def test_probes_that_are_refused_or_fail_reach_no_conclusion(monkeypatch):
    import server
    sql = "SELECT * FROM fact_production_order WHERE status = 'done'"
    assert server._filter_probe(sql, scope=lambda _s: (False, "范围外")) == []

    def broken(*_a, **_k):
        raise RuntimeError("执行失败")
    monkeypatch.setattr(server, "q", broken)
    assert server._filter_probe(sql) == []
    monkeypatch.setattr(C, "probe_empty_filters", broken)
    assert server._filter_probe(sql) == []


def test_the_name_hint_is_left_out_when_the_database_cannot_be_read(monkeypatch, tmp_path):
    import server
    monkeypatch.setattr(server, "_qa_db", lambda: str(tmp_path / "missing" / "x.db"))
    assert server._qa_missing_reference("SELECT stauts FROM t", "no such column: stauts") == "查询引用的字段“stauts”不存在。"


def test_an_unreadable_numeral_is_not_a_requirement():
    assert C.requirements("前三四名") == []


def test_a_failed_lookup_still_reports_the_empty_condition():
    answers = iter([[{"n": 0}], None, None])
    found = C.probe_empty_filters("SELECT * FROM orders WHERE status = 'x'", lambda _sql: next(answers))
    assert found == ["条件 status = 'x' 在表 orders 上单独执行也没有命中任何行。"]
