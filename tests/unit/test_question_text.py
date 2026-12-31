"""没有模型时的英文提问(DR-226):分组、排名、期间、口径确认和摘要都用英文,数字与中文提问一致。"""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import answer_record
import metric_choice
import metric_contract
import qa_decision
import question_text as qt
import sample_locale
import server
import srv_graph_store


@pytest.fixture(scope="module")
def english(tmp_path_factory):
    db, home = sample_locale.prepare(str(sample_locale.SAMPLE_DB), str(tmp_path_factory.mktemp("en")))
    return db, json.loads(Path(home, "demo_ir.json").read_text(encoding="utf-8"))


@pytest.fixture
def ask(english, monkeypatch):
    monkeypatch.setattr(server, "_qa_db", lambda: english[0])

    def run(question):
        plan = server.fallback_plan(question, english[1])
        with closing(sqlite3.connect(english[0])) as con:
            con.row_factory = sqlite3.Row
            return plan, [[dict(r) for r in con.execute(a["sql"])] for a in plan.get("analyses") or []]
    return run


@pytest.mark.parametrize("question,title,rows", [
    ("What were sales by product line in 2025?", "Sales amount by Product line · 2025 (default scope: All orders)", 4),
    ("Show me sales and gross profit by product line", "Sales amount and Gross profit by Product line (default scope: All orders)", 4),
    ("Top 5 customers by sales in 2025", "Sales amount by Customer · 2025 · ranked (default scope: All orders)", 5),
    ("Which product line has the highest gross profit?", "Gross profit by Product line · ranked", 4),
    ("highest sales by customer in 2026", "Sales amount by Customer · 2026 · ranked (default scope: All orders)", None),
    ("Rank customers by sales volume", "Sales volume by Customer · ranked", 25),
    ("Top 3 salespeople by gross profit", "Gross profit by Employee · ranked", 3),
    ("sales by customer and product line", "Sales amount by Customer and Product line (default scope: All orders)", None),
    ("Gross profit by month from January 2026 to March 2026", "Gross profit by month", 3),
    ("Monthly sales in 2025", "Sales amount by month (default scope: All orders)", 12),
    ("sales trend between 2025 and 2026", "Sales amount by month (default scope: All orders)", 18),
    ("Actual gross margin by order month, all orders", "Actual gross margin by month (All orders)", 18),
    ("Actual gross margin by order month in 2025, delivered orders", "Actual gross margin by month (Delivered orders)", 12),
    ("What were sales in 2025?", "Sales amount · 2025 (default scope: All orders)", 1),
    ("Sales by month, delivered orders", "Sales amount by month (Delivered orders)", 18),
    ("Actual gross margin by product line in 2025, delivered orders", "Actual gross margin by Product line · 2025 · Delivered orders", 4),
    ("How many records are in the customer table?", "Records in Customer", 1),
])
def test_english_questions_use_the_registered_metrics(ask, question, title, rows):
    plan, results = ask(question)
    assert [a["title"] for a in plan["analyses"]] == [title], plan
    assert results[0] and (rows is None or len(results[0]) == rows)
    assert not sample_locale.has_chinese(plan["analyses"][0]["sql"])


def test_the_figures_match_the_chinese_question(ask):
    _plan, results = ask("What were sales in 2025?")
    zh = server.fallback_plan("2025年销售额", srv_graph_store.load_ir("demo"))["analyses"][0]
    with closing(sqlite3.connect(sample_locale.SAMPLE_DB)) as con:
        assert zh["title"] == "2025年销售额（默认范围：全部订单）" and con.execute(zh["sql"]).fetchone()[0] == results[0][0]["Sales amount_CNY"]


@pytest.mark.parametrize("question", [
    "Sales by product line excluding returns", "Sales not from Automotive by product line", "sales over 1000 by customer",
    "Actual gross margin by shipping month, all orders", "sales in 2025 except East China", "sales by weekday", "How many records are in the customer table since 2025?"])
def test_conditions_the_templates_cannot_apply_are_refused_in_english(ask, question):
    plan, _results = ask(question)
    assert not plan["analyses"] and plan["unavailable"].startswith("The built-in queries do not cover")


def test_a_period_outside_the_data_says_what_the_data_covers(ask):
    plan, _results = ask("last month sales")
    assert not plan["analyses"] and plan["unavailable"].startswith("The data does not cover") and "2026-06-30" in plan["unavailable"]


def test_reversed_periods_are_refused(ask):
    for question in ("sales by month from 2026-03 to 2026-01", "sales by customer from 2026 to 2025"):
        assert ask(question)[0]["unavailable"].startswith("The period starts after it ends")


def test_metric_names_that_contain_grammar_words_stay_whole():
    ir = {"objects": [], "metric_layers": {"atomic": [
        {"name": "Highest cost per ton", "table": "t", "measure": {"col": "c", "agg": "max"}},
        {"name": "Sales", "table": "t", "measure": {"col": "a", "agg": "sum"}}]}}
    named = lambda q: [c["name"] for c in server._named_contracts(q, ir)]
    assert named("highest cost per ton by month") == ["Highest cost per ton"]
    assert named("orders by salesperson") == [] and named("SALES by month") == ["Sales"]


def test_canonical_leaves_chinese_alone_and_reads_dates():
    assert qt.canonical("各产品线 2025年 销售额") == "各产品线 2025年 销售额"
    assert qt.canonical("Sales in Sept 2025?") == "Sales 2025-09" and qt.canonical("Sales during May, 2026") == "Sales 2026-05"
    assert qt.joined(["a", "b", "c"], True) == "a, b and c" and qt.joined(["a", "b"], False) == "a、b"


def test_clarification_is_asked_and_answered_in_english(english):
    ir, question = english[1], "gross margin by product line in 2025"
    prompt = metric_choice.prompt(metric_choice.needs(question, ir), question)
    assert prompt == ("Please confirm what to calculate for 2025. Choose Actual gross margin or Standard gross margin; "
                      "All orders or Delivered orders. You can reply “Actual gross margin, Delivered orders”.")
    for reply in ("Actual gross margin, Delivered orders", "actual, delivered"):
        assert metric_choice.followup(question, reply, ir) == "Actual gross margin by product line in 2025, Delivered orders"
    assert metric_choice.followup(question, "never mind", ir) == ""


def _result(title, rows, sql="SELECT 1", **data):
    return {"title": title, "sql": sql, "data": {"rows": rows, "columns": list(rows[0]) if rows else [], **data}}


def test_the_summary_follows_the_language_of_the_question():
    q = "sales by month"
    two = [{"Period": "2026-01", "Sales_CNY": 1200.5, "Margin_pct": 12.0}, {"Period": "2026-02", "Sales_CNY": 10.0, "Margin_pct": 9.5}]
    assert server._rule_summary([_result("Sales by month", two)], q) == (
        "2 rows. 2026-01: Sales 1,200.50 CNY, Margin 12.00%. 2026-02: Sales 10.00 CNY, Margin 9.50%.")
    assert server._rule_summary([_result("Sales by month", two * 5)], q).startswith("10 rows. Last row: 2026-02")
    assert server._rule_summary([_result("Sales", two[:1])], q) == "2026-01: Sales 1,200.50 CNY, Margin 12.00%."
    counts = [{"Period": "2026-09", "Orders": 49}, {"Period": "2026-10", "Orders": None}]
    assert server._rule_summary([_result("Orders by month", counts)], q) == (
        "Orders by month: 2 rows. Last row: Period 2026-10, Orders no result.")
    assert server._rule_summary([_result("Orders by month", counts)], "每月订单数") == (
        "Orders by month，共 2 行。最后一行的取值为 Period 2026-10，Orders 无结果。")
    cut = _result("Orders", counts, truncated=True, truncated_cells=2)
    assert server._rule_summary([cut], q) == (
        "Orders: only the first 2 rows are returned, so the list is incomplete; the content of 2 cells is shortened.")
    assert server._rule_summary([_result("Orders", [])], q) == "The query returned no data."


def test_numbers_are_matched_within_one_english_sentence():
    rows = [{"Line": "A", "Sales_CNY": 1200.5, "Margin_pct": 10.22}, {"Line": "B", "Sales_CNY": 300.25, "Margin_pct": 30.62}]
    text = "A: Sales 1,200.50 CNY, Margin 10.22%. B: Sales 300.25 CNY, Margin 30.62%."
    results = [_result("Sales by Line", rows)]
    assert not answer_record.check_narrative(text, results, "sales by line")["issues"]
    wrong = answer_record.check_narrative("A: Margin 99.99%.", results, "sales by line")
    assert answer_record.flag_text(wrong, True).startswith("Number check: 99.99%")
    assert "88" in answer_record.flag_text({"unverified": ["88"]}, True)


def test_evidence_card_and_rule_text_in_english():
    contract = lambda **m: {"name": "x", "measure": m, "time": {"col": "d"}, "unit": "%"}
    assert metric_contract.describe_en(contract(agg="ratio", col="p", denominator="a")) == (
        "100 × SUM(p) / SUM(a) by d; add up numerator and denominator, then divide")
    assert metric_contract.describe_en({"measure": {"agg": "sum", "col": "a"}, "filters": [{"col": "s", "op": "=", "value": "ok"}]}) == (
        "SUM(a) WHERE \"s\" = 'ok'; can be added up")
    assert metric_contract.describe_en(contract(agg="count_distinct", col="c")).startswith("COUNT(DISTINCT c)")
    formula = {"measure": {"agg": "formula", "parts": {"s": {"agg": "sum", "col": "a"}}}, "formula": "s / 2"}
    assert metric_contract.describe_en(formula).startswith('s / 2 (s = SUM("a"))')
    card = qa_decision.lookup_card("sales by month", [_result("Sales", [{"a": 1}])], {}, {}, [{"name": "Sales", "status": "candidate"}],
                                   set(), [], [], [])
    assert card["type_cn"] == "Lookup" and card["conclusion"] == "Rows: 1" and card["flags"] == [
        "The definition of Sales is not verified yet. Use the figures for reference only."]
