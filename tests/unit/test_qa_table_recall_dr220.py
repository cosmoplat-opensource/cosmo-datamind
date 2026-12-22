# -*- coding: utf-8 -*-
"""DR-220:选表按整词匹配英文,名额之外按长度与时间预算补齐表说明;按列缓存不因大库反复清空。"""
import pytest

import server


@pytest.fixture
def library(make_sqlite, monkeypatch):
    """12 张表,只有 Claims 与问题相关;另一张表的列名含 other、weather 一类会被子串误中的词。"""
    tables = {f"T{i}": ("id INTEGER, other_weather TEXT", [(1, "x")]) for i in range(11)}
    tables["Claims"] = ("id INTEGER, state TEXT", [(1, "OPEN"), (2, "SHUT")])
    path = make_sqlite(tables, fname="recall.db")
    objects = [{"name": t, "table": t, "attrs": [{"col": c.split()[0]} for c in ddl.split(", ")]} for t, (ddl, _r) in tables.items()]
    ir = {"objects": objects, "relations": []}
    profile = {"queryable": True, "bound_tables": list(tables), "available_tables": list(tables), "unavailable_tables": []}
    monkeypatch.setattr(server, "_qa_anchor_ir", lambda *a, **k: (ir, ["g"], "", profile))
    token = server._QA_DB.set(path)
    yield tables
    server._QA_DB.reset(token)


def _shown(ctx):
    return [line.split("(")[0][2:] for line in ctx.splitlines() if line.startswith("表 ")]


def test_english_words_match_whole_words_regardless_of_case_and_plural(library, monkeypatch):
    monkeypatch.setattr(server, "_CONTEXT_TABLE_CHARS", 0)
    trace = {}
    ctx = server.build_context("What is the state of each claim?", trace=trace)
    assert _shown(ctx) == ["Claims"]
    assert set(trace["objects"][0]["hits"]) == {"claim", "state"}


def test_tables_beyond_the_ranked_ones_are_described_while_the_budget_lasts(library, monkeypatch):
    ctx = server.build_context("What is the state of each claim?")
    assert _shown(ctx)[0] == "Claims" and set(_shown(ctx)) == set(library)
    assert "库中其他表的列名" not in ctx
    monkeypatch.setattr(server, "_CONTEXT_TABLE_CHARS", 400)
    partly = _shown(server.build_context("What is the state of each claim?"))
    assert partly[0] == "Claims" and 1 < len(partly) < len(library)
    monkeypatch.setattr(server, "_CONTEXT_TABLE_CHARS", 16000)
    monkeypatch.setattr(server, "_CONTEXT_FILL_SECS", -1)
    assert _shown(server.build_context("What is the state of each claim?")) == ["Claims"]


def test_column_caches_hold_every_column_of_a_large_database(make_sqlite):
    cols = [f"c{i}" for i in range(1100)]
    path = make_sqlite({"wide": (", ".join(f"{c} TEXT" for c in cols), [("a",) * len(cols)])}, fname="wide.db")
    token = server._QA_DB.set(path)
    try:
        for c in cols:
            assert server._col_values("wide", c) == ["a"]
        kept = {k[2] for k in server._VALUES_CACHE if k[0] == path}
    finally:
        server._QA_DB.reset(token)
    assert kept == set(cols)


def test_columns_beyond_the_limit_are_still_named(monkeypatch):
    attrs = [{"col": f"c{i}"} for i in range(40)] + [{"col": "HeavyDamage"}]
    text = server._obj_cols_text({"table": "no_such_table", "attrs": attrs}, question="How heavy was the damage?")
    assert text.startswith("HeavyDamage")
    assert "其余列(11 列,仅列名): c29, " in text and text.endswith("c39")
    monkeypatch.setattr(server, "_WIDE_TABLE_CHARS", 12)
    assert server._obj_cols_text({"table": "no_such_table", "attrs": attrs}).endswith("c30, c31…")
    assert "其余列" not in server._obj_cols_text({"table": "no_such_table", "attrs": attrs[:30]})


def test_planner_may_report_missing_data_instead_of_substituting(monkeypatch):
    prompts = []

    def once(prompt, steps):
        prompts.append(prompt)
        return {"analyses": [], "unavailable": "库中没有机龄字段"}
    monkeypatch.setattr(server, "_plan_once", once)
    for runner in (None, lambda sql: ""):
        assert server.agent_sql_plan("平均机龄是多少", "表 plane(weight)", [], probe_runner=runner)["unavailable"]
        assert '"unavailable"' in prompts[-1]
    monkeypatch.setattr(server, "agent_sql_plan", lambda *a, **k: {"analyses": [], "unavailable": "库中没有机龄字段"})
    r = server.app.test_client().post("/api/chat", json={"q": "平均机龄是多少", "nocache": 1, "answer_style": "exact"}).get_json()
    assert r["results"] == [] and "库中没有机龄字段" in r["narrative"]
    assert r["answer_status"]["state"] == "unanswered"


def test_the_failure_reason_reaches_the_model_but_not_the_user(monkeypatch):
    monkeypatch.setattr(server, "agent_sql_plan", lambda *a, **k: {"analyses": [
        {"title": "答", "sql": "SELECT no_such_function(order_id) AS n FROM fact_production_order"}]})
    seen = {}
    monkeypatch.setattr(server, "_verify_answer", lambda q, ctx, sql, data: seen.update(data))
    r = server.app.test_client().post("/api/chat", json={"q": "工单有多少", "nocache": 1, "answer_style": "exact"}).get_json()
    assert "no_such_function" in seen["error"]
    assert "no such function" not in str(r["steps"]) + r["narrative"]


def test_a_timeout_is_explained_as_such():
    assert "执行超时" in server._execution_reason(RuntimeError("interrupted"))
    assert server._execution_reason(ValueError()) == "ValueError"


def test_filled_tables_come_with_their_join_hints(library, monkeypatch):
    server._qa_anchor_ir()[0]["relations"] = [
        {"source_concept": f"T{i}", "target_concept": "Claims" if i == 9 else f"T{i + 1}", "verb": "属于", "status": "verified",
         "evidence": {"child_key": "id", "parent_key": "id", "source": "declared_fk"}} for i in range(10)]
    trace = {}
    ctx = server.build_context("What is the state of each claim?", trace=trace)
    hints = [line for line in ctx.splitlines() if line.startswith("⋈")]
    assert hints[0].startswith("⋈ T9.id = Claims.id")            # 与问题相关的表之间的关系在前
    assert len([h for h in hints if h.startswith("⋈ ")]) == 10
    assert len(trace["relations"]) == len(hints)                  # 展示给使用者的与给模型的一致
    assert [o["table"] for o in trace["objects"]][0] == "Claims"
    monkeypatch.setattr(server, "_CONTEXT_JOIN_HINTS", 2)
    ctx = server.build_context("What is the state of each claim?")
    assert [h[:18] for h in ctx.splitlines() if h.startswith("⋈")][0] == "⋈ T9.id = Claims.i"
