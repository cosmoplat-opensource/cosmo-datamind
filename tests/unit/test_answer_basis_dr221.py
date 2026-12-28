# -*- coding: utf-8 -*-
"""DR-221:数据依据双向核对、取值出处、改写次数、表族不丢表、英文词按区分度计分。模型一律用替身。"""
import types

import pytest

import answer_basis as B
import build_inputs
import concept_hints
import server

CTX = "表 aircraft(机型): weight(重量), model(型号)\n表 airline(航空公司): code, name\nhangar(机库): id, size\n说明:无关的一行"


def votes(*scores, **extra):
    """三方判断的替身:每方给一个分数;None 表示没有得到结论。"""
    seen = []

    def ask_all(prompts):
        seen.extend(prompts)
        assert len(prompts) == 3 and len(set(prompts)) == 3
        return [None if s is None else {"score": s, "why": f"理由{i}", **extra} for i, s in enumerate(scores)]
    ask_all.seen = seen
    return ask_all


def judge(ask_all, sql="SELECT weight FROM aircraft", columns=lambda t: ["weight", "model"]):
    return B.judge("最大起飞重量", CTX, [sql], columns, ask_all)


def test_only_a_unanimous_no_means_the_data_is_missing():
    assert judge(votes(0, 25, 10)) == (False, ["理由0", "理由1", "理由2"], "")
    for mixed in ((0, 25, 75), (100, 100, 100), (50, 0, 0)):
        assert judge(votes(*mixed))[0]


def test_a_missing_or_malformed_verdict_is_not_a_no():
    assert judge(votes(None, None, None)) == (True, [], "")
    assert judge(votes(0, None, None))[0]                       # 只有一方给出结论,不足以拒答
    assert not judge(votes(0, 25, None))[0]
    assert judge(lambda prompts: [{"score": "低"}, [], None])[0]


def test_the_reading_is_stated_when_wording_differs():
    assert judge(votes(75, 75, 100, reading="「起飞重量」按 weight 理解")) == (True, [], "「起飞重量」按 weight 理解")
    assert judge(votes(100, 95, 100, reading="多余的说明"))[2] == ""


def test_judges_see_the_tables_and_every_real_column_the_query_uses():
    ask = votes(100, 100, 100)
    judge(ask, "SELECT aircraft.wingspan, made_up, weight FROM aircraft", lambda t: ["weight", "wingspan"])
    assert "没有写出说明的列: wingspan\n" in ask.seen[0] and "表 airline(航空公司)" in ask.seen[0]
    assert B.unlisted_columns(["not sql ((("], "", lambda t: []) == []
    assert B.judge("q", CTX, ["SELECT 1 FROM nowhere", "not sql ((("], lambda t: [], lambda p: pytest.fail("没有表说明时不必判断"))[0]
    assert "机库" in B.table_notes(CTX, {"hangar"})


@pytest.fixture
def planner(monkeypatch):
    """规划与判断都用替身:plans 依次作为规划结果,verdicts 依次作为三方的分数。"""
    def install(plans, verdicts=(), **extra):
        contexts, plans, verdicts = [], iter(plans), iter(verdicts)

        def plan(question, context, steps, probe_runner=None):
            contexts.append(context)
            return next(plans)
        monkeypatch.setattr(server, "agent_sql_plan", plan)
        monkeypatch.setattr(server, "_ask_all", lambda prompts: [{"score": next_score, "why": "是空重", **extra} for next_score in [next(verdicts)] * 3])
        monkeypatch.setattr(server, "_table_cols", lambda t: ["weight"])
        return contexts
    return install


SQL = {"analyses": [{"title": "t", "sql": "SELECT weight FROM aircraft"}]}
OTHER = {"analyses": [{"title": "t", "sql": "SELECT model FROM aircraft"}]}
NONE = {"analyses": [], "unavailable": "没有起飞重量"}


def run(steps=None):
    return server._grounded_plan("q", CTX, steps if steps is not None else [])


def test_a_fitting_plan_is_kept_and_not_planned_again(planner):
    contexts, steps = planner([dict(SQL)], [100]), []
    assert run(steps) == SQL and len(contexts) == 1 and steps[-1]["ok"]


def test_a_substitute_is_replanned_once_and_may_end_as_unavailable(planner):
    contexts, steps = planner([dict(SQL), NONE], [0]), []
    assert run(steps) == NONE and "是空重" in contexts[1] and "SELECT weight" in contexts[1] and not steps[0]["ok"]
    planner([dict(SQL), dict(OTHER)], [0, 100])
    assert run() == OTHER
    planner([dict(SQL), dict(OTHER)], [0, 0])
    assert run() == {"analyses": [], "unavailable": "是空重"}
    planner([dict(SQL), None], [0])
    assert run() == SQL


def test_missing_data_claims_face_the_same_judgement(planner):
    contexts = planner([NONE, dict(SQL)], [75], reading="「起飞重量」按 weight 理解")
    plan = run()
    assert plan["analyses"] == SQL["analyses"] and "最贴近问题的查询" in contexts[1]
    assert "「起飞重量」按 weight 理解" in server._assumption_caveat(plan) and server._assumption_caveat(SQL) == ""
    planner([NONE, dict(SQL)], [0])
    assert run() == NONE
    for nothing in (None, NONE):
        planner([NONE, nothing])
        assert run() == NONE


def test_no_plan_or_no_time_left_skips_the_judgement(planner, monkeypatch):
    planner([None])
    assert run() is None
    planner([{"analyses": [], "note": "闲聊"}])
    assert run()["note"] == "闲聊"
    monkeypatch.setattr(server, "_BASIS_REPLAN_SECS", -1)
    contexts = planner([dict(SQL)], [0])
    assert run() == SQL and len(contexts) == 1
    planner([NONE, dict(SQL)])
    assert run() == NONE
    monkeypatch.setattr(server, "_BASIS_START_SECS", -1)
    planner([SQL])
    assert run() == SQL


def test_the_three_judgements_are_separate_calls(monkeypatch):
    monkeypatch.setattr(server, "_plan_once", lambda prompt, steps: {"got": prompt})
    assert server._ask_all(["甲", "乙", "丙"]) == [{"got": "甲"}, {"got": "乙"}, {"got": "丙"}]


def test_codes_in_the_question_are_located(make_sqlite, monkeypatch):
    db = make_sqlite({"stock": ("stock_code TEXT, area_code INTEGER, dir_code TEXT", [("600165", 640200, "NW"), ("20240101", 2024, "SE")])})
    monkeypatch.setattr(server, "DB", db)
    objs = [{"table": "stock", "attrs": [{"col": c, "type": "TEXT"} for c in ("stock_code", "area_code", "dir_code")]}]

    def where(q):
        found = []
        server._value_owners(q, objs, found=found)
        return [(tok, col) for tok, _t, col in found]
    assert where("600165 属于哪个城市") == [("600165", "stock_code")]
    assert where("which area is 640200 in") == [("640200", "area_code")]
    assert where("cities that NW serves") == [("NW", "dir_code")]
    assert where("SHOW ALL SE CITIES") == [] and where("orders in 2024 and 20240101") == []


def _review(monkeypatch, reasons, fixes):
    reasons, fixes, seen = iter(reasons), iter(fixes), []
    review = server._PlanReview(types.SimpleNamespace(fresh=lambda: None, validate_sql=lambda s: None), "g", {"objects": []},
                                "q", "q", True, [], {}, {}, engine_plan=True)
    review.check_analysis = lambda sql, title, results: next(reasons)
    monkeypatch.setattr(server, "_repair_sql", lambda task, ctx, sql, why, *_more: seen.append(why) or next(fixes))
    steps = []
    return review.prepare("SELECT 1 FROM t", [], steps, ""), seen


def test_a_new_problem_gets_another_repair_but_the_same_one_does_not(monkeypatch):
    sql, seen = _review(monkeypatch, [(False, "甲"), (False, "乙"), (True, "")], ["SELECT 2 FROM t", "SELECT 3 FROM t"])
    assert sql == "SELECT 3 FROM t" and seen == ["甲", "乙"]
    sql, seen = _review(monkeypatch, [(False, "甲"), (False, "甲")], ["SELECT 2 FROM t"])
    assert sql is None and seen == ["甲"]
    # DR-233 每次都露出新问题时最多改三次
    sql, seen = _review(monkeypatch, [(False, "甲"), (False, "乙"), (False, "丙"), (False, "丁")],
                        ["SELECT 2 FROM t", "SELECT 3 FROM t", "SELECT 4 FROM t"])
    assert sql is None and seen == ["甲", "乙", "丙"]
    assert _review(monkeypatch, [(False, "甲")], [None]) == (None, ["甲"])


def test_same_name_root_with_other_columns_is_another_concept():
    cols = {"offer": ["offer_id", "a", "b", "c"], "tip_offer": ["tip_id", "x", "y", "z"], "tip_note": ["n1"], "tip_kind": ["k1"],
            "tip_unit": ["u1"], "note": ["n2"], "kind": ["k2"], "unit": ["u2"], "hist": ["h1", "h2"], "hist_1": ["h1", "h2"]}
    fams = [f["members"] for f in concept_hints.table_families(cols)["families"]]
    assert fams == [["hist", "hist_1"]]
    same = {f"t{i}": ["id", "dt"] for i in range(4)} | {"plant_hist": ["id", "dt"], "plant_hist_1": ["id", "dt"]}
    assert ["plant_hist", "plant_hist_1"] in [f["members"] for f in concept_hints.table_families(same)["families"]]


def test_members_of_a_family_stay_in_a_scoped_build_and_can_be_queried(make_sqlite, monkeypatch):
    hints = {"families": [{"core": "hist", "representative": "hist", "members": ["hist", "hist_1"]},
                          {"core": "log", "representative": "log", "members": ["log", "log_1"]}]}
    ir = {"objects": [{"id": "h", "name": "h", "table": "hist", "tables": ["hist"]}, {"id": "l", "name": "l", "table": "log", "tables": ["log"]}]}
    concept_hints.attach_families(ir, hints, scope={"hist"})
    assert ir["objects"][0]["tables"] == ["hist", "hist_1"] and ir["objects"][1]["tables"] == ["log"]
    with pytest.raises(build_inputs.ScopeError):
        build_inputs.verify(ir, ["hist", "log"])
    build_inputs.verify(ir, ["hist", "log"], kin=["hist", "hist_1"])
    db = make_sqlite({t: ("v INTEGER", [(1,)]) for t in ("hist", "hist_1", "log", "log_1")})
    monkeypatch.setattr(server, "DB", db)
    assert server._qa_scope_check("SELECT v FROM hist_1", ir, strict=True)[0]
    assert not server._qa_scope_check("SELECT v FROM log_1", ir, strict=True)[0]
    assert server._validate_sql_ontology("SELECT v FROM hist_1", ir, strict=True)[0]


def test_rare_words_outweigh_common_ones_when_choosing_tables(make_sqlite, monkeypatch):
    names = [f"area{i:02d}" for i in range(30)] + ["ledger_book", "wide"]
    cols = {t: ["code", "name", "term"] for t in names} | {"ledger_book": ["amount"], "wide": ["code", "name", "term", "status", "kind"]}
    db = make_sqlite({t: (", ".join(f"{c} TEXT" for c in cs), [tuple("v" for _ in cs)]) for t, cs in cols.items()})
    ir = {"objects": [{"id": t, "name": t, "table": t, "tables": [t] + (["ledger_old"] if t == "ledger_book" else []),
                       "attrs": [{"col": c, "type": "TEXT"} for c in cs]} for t, cs in cols.items()], "relations": []}
    monkeypatch.setattr(server, "DB", db)
    monkeypatch.setattr(server, "_qa_anchor_ir", lambda keys=None: (ir, ["g"], "", {"queryable": True, "bound_tables": names, "available_tables": names,
                                                                                      "unavailable_tables": []}))
    trace = {"objects": []}
    ask = "show the ledger term code and name"
    server.build_context(ask, trace=trace)
    assert trace["objects"][0]["table"] != "ledger_book"           # 全部放得下,没有取舍,不重排
    monkeypatch.setattr(server, "_CONTEXT_TABLE_CHARS", 300)
    trace = {"objects": []}
    ctx = server.build_context(ask, trace=trace)
    assert trace["objects"][0]["table"] == "ledger_book"
    assert "同结构的其他表:ledger_old" in ctx


def test_a_table_sharing_its_primary_key_with_another_carries_that_tables_attributes(make_sqlite, monkeypatch):
    """上位表存金额,下位表只有主键:告诉判断方两表逐行对应,不再以为没有金额。各自编号的同名键、另有主键的一对一引用不算。"""
    amounts = [(i, i * 10) for i in range(1, 9)]
    db = make_sqlite({"Pay_Amount": ("Pay_Amount_Id INTEGER PRIMARY KEY, amount REAL", amounts),
                      "Refund": ("Pay_Amount_Id INTEGER PRIMARY KEY", [(1,), (2,)]),
                      "Fee": ("fee_ref INTEGER PRIMARY KEY", [(3,)]),
                      "Note": ("id INTEGER PRIMARY KEY, Pay_Amount_Id INTEGER UNIQUE", [(1, 4)]),
                      "Shop": ("id INTEGER PRIMARY KEY, name TEXT", [(1, "a"), (2, "b")])})
    monkeypatch.setattr(server, "DB", db)

    def rel(a, b, ck, pk, **ev):
        return {"source_concept": a, "target_concept": b, "verb": "引用", "status": ev.pop("status", "verified"),
                "evidence": {"child_key": ck, "parent_key": pk, "source": "key_overlap", "overlap": 100.0, **ev}}
    names = ("Pay_Amount", "Refund", "Fee", "Note", "Shop")
    ir = {"objects": [{"id": t, "name": t, "table": t, "attrs": [{"col": c} for c in server._table_cols(t)]} for t in names],
          "relations": [rel("Refund", "Pay_Amount", "Pay_Amount_Id", "Pay_Amount_Id", status="candidate"),
                        rel("Fee", "Pay_Amount", "fee_ref", "Pay_Amount_Id", source="declared_fk", overlap=None),
                        rel("Note", "Pay_Amount", "Pay_Amount_Id", "Pay_Amount_Id"), rel("Note", "Shop", "id", "id"),
                        rel("Shop", "Pay_Amount", "id", "Pay_Amount_Id", source="declared_fk", status="rejected"),
                        rel("Shop", "Shop", "id", "id"), rel("Shop", "Note", "", "")]}
    assert server._is_a(ir) == {"refund": [("Pay_Amount", "Pay_Amount_Id", "Pay_Amount_Id")], "fee": [("Pay_Amount", "fee_ref", "Pay_Amount_Id")]}
    prompts = []
    monkeypatch.setattr(server, "agent_sql_plan", lambda *a, **k: {"analyses": [{"sql": "SELECT a.amount FROM Refund r JOIN Pay_Amount a ON a.Pay_Amount_Id = r.Pay_Amount_Id"}]})
    monkeypatch.setattr(server, "_ask_all", lambda p: prompts.extend(p) or [{"score": 100}] * 3)
    server._grounded_plan("refund amount", "表 Refund(退款): Pay_Amount_Id\n表 Pay_Amount(金额): amount", [], ir=ir)
    assert "refund 的每一行就是 Pay_Amount 的一行" in prompts[0] and "fee 的每一行" not in prompts[0]
    assert server._primary_key("bad name;") == ()
    monkeypatch.setattr(server, "DB", db + ".missing")
    assert server._primary_key("Refund") == ()


def test_a_column_kept_in_the_table_sharing_the_key_comes_with_the_way_to_reach_it():
    import qa_submit_checks as C
    cols = {"refund": ["Pay_Id"], "pay_amount": ["Pay_Id", "amount"]}
    sql = "SELECT r.amount FROM refund r JOIN pay_amount p ON 1 = 1"
    said = C.missing_column(sql, "r.amount", cols, lambda t: ("pay_id",) if t == "pay_amount" else ())
    assert "refund 的 Pay_Id 就是 pay_amount 的主键" in said and "单独关联一次 pay_amount" in said
    assert "主键" not in C.missing_column(sql, "r.amount", cols) and "主键" not in C.missing_column(sql, "r.amount", cols, lambda t: ("other",))


def _kept(sql, *wanted):
    import output_columns as O
    return O.keep(sql, O.outputs(sql), list(wanted))


def test_columns_nobody_asked_for_are_dropped_without_touching_the_calculation():
    import output_columns as O
    assert _kept("SELECT id, name FROM t WHERE x > 1 ORDER BY y DESC LIMIT 3", 1) == "SELECT id FROM t WHERE x > 1 ORDER BY y DESC LIMIT 3"
    # 去重、按别名或序号排序时在外面再取一次,原查询一字不动
    for sql in ("SELECT DISTINCT id, name FROM t", "SELECT id, a + b AS total FROM t ORDER BY total DESC LIMIT 1", "SELECT id, a FROM t ORDER BY 2"):
        assert _kept(sql + ";", 1) == f'SELECT "id" FROM ({sql})'
    same = "SELECT id, name FROM t"
    for wanted in (None, [], [0], [3], ["1"], [True], [1, 2]):
        assert O.keep(same, O.outputs(same), wanted) == same
    for sql in ("SELECT * FROM t", "SELECT a, a FROM t", "SELECT a FROM t UNION SELECT b FROM t", "SELECT (("):
        assert O.outputs(sql) == []
    assert "1. id = id" in O.prompt("q", O.outputs(same))


def test_columns_that_tell_rows_apart_stay():
    grouped = "SELECT city, SUM(x) AS total FROM t GROUP BY city"
    assert _kept(grouped, 2) == grouped                                   # 只剩汇总值,看不出是谁
    assert _kept(grouped, 1) == "SELECT city FROM t GROUP BY city"
    assert "id" not in _kept("SELECT id, name, SUM(x) AS s FROM t GROUP BY id, name", 2, 3).split("FROM")[0]
    several = "SELECT code, owner FROM t WHERE code IN ('a', 'b')"
    assert _kept(several, 2) == several                                   # 问的是多个对象
    assert _kept("SELECT code, owner FROM t WHERE code IN ('a')", 2) == "SELECT owner FROM t WHERE code IN ('a')"
    assert _kept("SELECT 7 AS n, SUM(x) AS s FROM t GROUP BY city", 2) == "SELECT SUM(x) AS s FROM t GROUP BY city"


def test_trimming_only_runs_for_exact_answers(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_plan_once", lambda p, s: calls.append(p) or {"keep": [1]})
    monkeypatch.setattr(server, "_checked_plan", lambda *a, **k: {"analyses": [{"sql": "SELECT id, name FROM t"}, {"title": "x"}, {"sql": "SELECT id FROM t"}]})
    assert server._grounded_plan("q", "c", [])["analyses"][0]["sql"] == "SELECT id, name FROM t" and not calls
    token = server._ANSWER_STYLE.set("exact")
    try:
        steps = []
        assert server._grounded_plan("q", "c", steps)["analyses"][0]["sql"] == "SELECT id FROM t"
        assert len(calls) == 1 and [s["step"] for s in steps] == ["output_columns"]
        monkeypatch.setattr(server, "_plan_once", lambda p, s: None)
        assert server._trim_outputs("q", "SELECT id, name FROM t") == "SELECT id, name FROM t"
        monkeypatch.setattr(server, "_checked_plan", lambda *a, **k: None)
        assert server._grounded_plan("q", "c", []) is None
    finally:
        server._ANSWER_STYLE.reset(token)
