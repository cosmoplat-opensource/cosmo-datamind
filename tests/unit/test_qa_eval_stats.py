# -*- coding: utf-8 -*-
"""问数评测的统一比对规则、重复与配对区间、候选上限(DR-134),逐题变化、健康检查与输入台账(DR-232)。

对比实验里,两边用了不同的结果比对规则(集合 / 多重集),多带一列也判错,
「领先 5–8 点」大半来自评分规则而不是方法本身。评测改为:各组用同一套比对规则,
同时报告严格一致与列容忍两种口径;可重复多次,组间差给出按题配对的区间;
另外统计参考答案所需的表和列是否进入了给模型的上下文(候选上限)。"""
import json
import sys
from types import SimpleNamespace

import pytest

import qa_eval_stats as E
from tests.patching import patch_everywhere
import bp_eval


def test_result_sets_compare_as_sets_with_numeric_rounding():
    gold = (["n"], [(70477.8,)])
    assert E.compare(gold, (["s"], [(70477.80000001,)]))["strict"] is True
    assert E.compare(gold, (["s"], [(70477.8,), (70477.8,)]))["strict"] is True        # 集合比较:重复行不计
    assert E.compare(gold, (["s"], [(704778000.0,)]))["strict"] is False
    assert E.compare((["a", "b"], [(1, "x"), (2, "y")]), (["b", "a"], [("y", 2), ("x", 1)]))["strict"] is False   # 列序不同即不同
    assert E.compare((["a"], []), (["a"], []))["strict"] is True


def test_the_column_tolerant_reading_allows_extra_and_reordered_columns():
    gold = (["月份", "毛利率"], [("2026-04", 14.97), ("2026-05", 14.71)])
    pred = (["month", "amount", "rate"], [("2026-04", 100.0, 14.97), ("2026-05", 90.0, 14.71)])
    out = E.compare(gold, pred)
    assert out == {"strict": False, "columns": True}
    pred_wrong = (["month", "rate"], [("2026-04", 14.97), ("2026-05", 99.0)])
    assert E.compare(gold, pred_wrong)["columns"] is False
    assert E.compare(gold, (["month"], [("2026-04",), ("2026-05",)]))["columns"] is False   # 少了列不算


def test_paired_interval_is_over_questions_and_reproducible():
    a = [1, 1, 1, 0, 1, 1, 0, 1, 1, 1]
    b = [0, 1, 0, 0, 1, 0, 0, 1, 0, 1]
    out = E.paired_ci(a, b)
    assert out["n"] == 10 and out["diff"] == pytest.approx(0.4)
    assert out["lo"] < 0.4 < out["hi"] and out == E.paired_ci(a, b)        # 固定种子,结果可复现
    same = E.paired_ci([1, 0, 1], [1, 0, 1])
    assert (same["diff"], same["lo"], same["hi"]) == (0.0, 0.0, 0.0)
    assert E.paired_ci([], [])["n"] == 0


def test_repeats_are_averaged_per_question_before_pairing():
    per_question = E.question_means({"q1": [True, False, True], "q2": [False, False, False]})
    assert per_question == {"q1": pytest.approx(2 / 3), "q2": 0.0}


def test_the_ceiling_checks_the_tables_and_columns_the_reference_needs():
    ctx = "表 fact_sales_order(订单): order_date(下单日期), amount(金额)\n库中其他表(未展开列):dim_customer"
    assert E.in_context(ctx, ["fact_sales_order"], ["amount", "order_date"]) is True
    assert E.in_context(ctx, ["fact_sales_order"], ["cost"]) is False
    assert E.in_context(ctx, ["dim_customer"], ["cust_name"]) is False          # 只列出表名、没给列,不算
    assert E.in_context(ctx, ["fact_sales_order_v2"], []) is False              # 按整词,不按子串


def test_reference_columns_are_read_from_the_reference_sql():
    cols = {"fact_sales_order": ["order_id", "order_date", "amount", "cost"]}
    assert E.reference_columns("SELECT round(sum(amount)/10000,1) FROM fact_sales_order WHERE substr(order_date,1,7)='2025-03'",
                               cols) == ["amount", "order_date"]


def test_summary_reports_rates_ceiling_and_selection_given_ceiling():
    rows = [{"arms": {"C": {"runs": [{"correct": True}], "ceiling": True}}},
            {"arms": {"C": {"runs": [{"correct": False}], "ceiling": True}}},
            {"arms": {"C": {"runs": [{"correct": False}], "ceiling": False}}}]
    s = E.arm_summary(rows, "C")
    assert s["accuracy"] == pytest.approx(1 / 3) and s["ceiling"] == pytest.approx(2 / 3)
    assert s["accuracy_given_ceiling"] == pytest.approx(1 / 2)


# ── 接入评测任务 ─────────────────────────────────────────────────────────────

def test_an_evaluation_run_repeats_compares_by_one_rule_and_reports_intervals_and_ceiling(monkeypatch, tmp_path):
    import server
    items = [{"id": "Q1", "q": "订单总金额", "gold": 216604.0, "tol": 0.01, "unit": "万元", "gold_tables": ["fact_sales_order"],
              "gold_sql": "SELECT round(sum(amount)/10000,1) FROM fact_sales_order"},
             {"id": "Q2", "q": "订单数", "gold": 4731, "tol": 0, "gold_tables": ["fact_sales_order"],
              "gold_sql": "SELECT count(*) FROM fact_sales_order"}]
    patch_everywhere(monkeypatch, "_eval_items", lambda: items)
    patch_everywhere(monkeypatch, "_eval_result_file", lambda: str(tmp_path / "eval.json"))
    patch_everywhere(monkeypatch, "_ctx_naive", lambda: "fact_sales_order(order_id, cust_id)")
    patch_everywhere(monkeypatch, "_ctx_graph", lambda q: "表 fact_sales_order: amount(金额), order_id")
    monkeypatch.setattr(server, "build_context", lambda q: "表 fact_sales_order: amount(金额), order_id")
    calls = {"n": 0}
    good = {"订单总金额": "SELECT round(sum(amount)/10000,1) AS wan, 1 AS extra FROM fact_sales_order",
            "订单数": "SELECT count(*) FROM fact_sales_order"}

    def gen(q, ctx, model=None):
        calls["n"] += 1
        if "amount" not in ctx:                                    # A 组上下文里没有 amount 列,写不出来
            return "SELECT count(*) FROM fact_sales_order", ""
        return good[q], ""
    patch_everywhere(monkeypatch, "_eval_sql_gen", gen)
    bp_eval._run_eval(repeats=2)
    out = server.json.load(open(tmp_path / "eval.json"))
    assert calls["n"] == 2 * 3 * 2 and out["repeats"] == 2 and out["n"] == 2
    q1 = out["items"][0]["arms"]
    assert [r["correct"] for r in q1["C"]["runs"]] == [True, True]
    assert q1["C"]["runs"][0]["strict"] is False and q1["C"]["runs"][0]["columns"] is True   # 多带一列:严格口径不算,列容忍算
    assert q1["A"]["ceiling"] is False and q1["C"]["ceiling"] is True
    s = out["summary"]
    assert s["arms"]["C"]["accuracy"] == 1.0 and s["arms"]["A"]["accuracy"] == 0.5
    assert s["arms"]["A"]["ceiling"] == 0.5 and s["arms"]["C"]["accuracy_given_ceiling"] == 1.0
    assert s["arms"]["C"]["strict"] == 0.5 and s["arms"]["C"]["columns"] == 1.0
    pair = s["pairs"]["C-A"]
    assert pair["n"] == 2 and pair["diff"] == 0.5 and pair["lo"] <= 0.5 <= pair["hi"]
    assert out["arms"]["C"]["correct"] == 2                         # 旧字段保留:按每题平均后取整计数,界面照旧可读


def test_the_run_endpoint_accepts_a_bounded_number_of_repeats(monkeypatch):
    import server
    started = {}
    patch_everywhere(monkeypatch, "_eval_items", lambda: [{"id": "q", "q": "x", "gold": 1}])
    patch_everywhere(monkeypatch, "_run_eval_thread", lambda **kw: started.update(kw))
    patch_everywhere(monkeypatch, "_eval_drivers", lambda model=None: ("test",))
    patch_everywhere(monkeypatch, "EVAL_JOB", {"running": False})
    r = server.app.test_client().post("/api/eval/run", json={"repeats": 9})
    assert r.status_code == 400
    r = server.app.test_client().post("/api/eval/run", json={"repeats": 3})
    assert r.status_code == 202 and r.get_json()["total"] == 1 * 3 * 3


def test_the_reference_values_in_the_question_set_match_the_bundled_database():
    """DR-134:演示库重建(DR-076)后题集里的参考数值没有重算,8 题里 7 题的答案是旧库的,评测一直在按错误答案判分。"""
    import json
    import sqlite3
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    items = json.load(open(root / "benchmark/qa_set.json"))["items"]
    assert {i["type"] for i in items} == {"total", "filter", "time", "rank", "group", "ratio", "none"}
    assert all((i["type"] == "none") == bool(i.get("refuse")) for i in items) and len({i["id"] for i in items}) == len(items)
    con = sqlite3.connect(f"file:{root / 'examples/demo_metrics.db'}?mode=ro", uri=True)
    for it in (i for i in items if not i.get("refuse")):
        rows = con.execute(it["gold_sql"]).fetchall()
        if it.get("rows"):                       # 多行答案不写死参考值,只核对参考 SQL 有结果
            assert len(rows) > 1 and not {"gold", "gold_str"} & set(it), it["id"]
            continue
        got = rows[0][0]
        assert got == it.get("gold", it.get("gold_str")), (it["id"], got)


def test_the_english_sample_uses_english_questions_and_matching_queries(monkeypatch, tmp_path):
    """英文示例库的取值也是英文:中文取值的参考 SQL 在那里查不到数据(DR-263)。"""
    import json
    import re
    import sqlite3
    import bp_eval
    import sample_locale
    chinese = [it["q"] for it in bp_eval._eval_base_items()]
    path, _ = sample_locale.prepare(str(sample_locale.SAMPLE_DB), str(tmp_path))
    monkeypatch.setenv("DATAMIND_SAMPLE_LANG", "en")
    monkeypatch.setattr(bp_eval, "DB", path)
    items = bp_eval._eval_base_items()
    assert len(items) == len(chinese) and not set(chinese) & {it["q"] for it in items}
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    for it in items:
        assert "en" not in it and not re.search("[\u3400-\u9fff]", json.dumps([it["q"], it.get("why"), it.get("gold_sql"), it.get("gold_str")], ensure_ascii=False)), it["id"]
        if it.get("refuse"):
            continue
        rows = con.execute(it["gold_sql"]).fetchall()
        assert len(rows) > 1 if it.get("rows") else rows[0][0] == it.get("gold", it.get("gold_str")), it["id"]


def test_the_run_judges_against_the_value_the_reference_sql_returns(monkeypatch, tmp_path):
    import server
    items = [{"id": "Q", "q": "订单数", "gold": 1, "tol": 0, "gold_tables": ["fact_sales_order"],
              "gold_sql": "SELECT count(*) FROM fact_sales_order"}]            # 题集里写错的参考值:以参考 SQL 的结果为准
    patch_everywhere(monkeypatch, "_eval_items", lambda: items)
    patch_everywhere(monkeypatch, "_eval_result_file", lambda: str(tmp_path / "e.json"))
    patch_everywhere(monkeypatch, "_eval_sql_gen", lambda q, ctx, model=None: ("SELECT count(*) FROM fact_sales_order", ""))
    bp_eval._run_eval()
    out = server.json.load(open(tmp_path / "e.json"))
    assert out["items"][0]["gold"] == 4731 and out["items"][0]["arms"]["C"]["correct"] is True


def test_column_matching_preserves_joint_values_and_multiplicity_of_columns():
    rows = (["active", "label", "date"], [(True, "abc", None)])
    assert E.compare(rows, (rows[0], [(1, "abc", None)]))["strict"]
    gold = (["x", "y"], [(1, 1), (2, 2)])
    wrong = (["a", "b"], [(1, 2), (2, 1)])
    assert not E.compare(gold, wrong)["columns"]
    assert not E.compare(gold, (wrong[0], [(1, 3), (2, 3)]))["columns"]
    assert E.arm_summary([{}, {"arms": {"a": {"runs": [{"correct": True}]}}}], "a") == {
        "n": 1,
        "accuracy": 1.0,
        "ceiling": None,
        "accuracy_given_ceiling": None,
    }


# ── 逐题变化、健康检查与输入台账(DR-232)─────────────────────────────────────

def _summarized(**arms):
    """arms: {组: {题号: [每次运行是否正确,None 为未运行]}} → 经评测汇总函数处理后的记录。"""
    ids = list(next(iter(arms.values())))

    def runs(marks):
        return [{"state": "not_run", "correct": None} if ok is None else {"correct": ok} for ok in marks]
    out = {"items": [{"id": i, "arms": {k: {"runs": runs(v[i])} for k, v in arms.items()}} for i in ids],
           "arms": {k: {} for k in arms}}
    bp_eval._eval_summarize(out, list(arms))
    return out


def test_changed_questions_are_listed_even_when_the_average_difference_is_zero():
    right, wrong = [True] * 5, [False] * 5
    a = {"Q1": wrong, "Q2": wrong, "Q3": right, "Q4": right, "Q5": right, "Q6": right, "Q7": wrong, "Q8": right}
    c = {**a, "Q1": right, "Q2": right, "Q3": wrong, "Q4": wrong}
    pair = _summarized(A=a, B=a, C=c)["summary"]["pairs"]
    assert pair["C-A"]["diff"] == 0.0 and pair["C-A"]["n"] == 8
    assert pair["C-A"]["fixed"] == ["Q1", "Q2"] and pair["C-A"]["broke"] == ["Q3", "Q4"]
    assert pair["B-A"]["fixed"] == pair["B-A"]["broke"] == []                 # 同样的结果比两次:没有变化


def test_a_question_counts_as_right_only_when_more_than_half_of_its_runs_are():
    a = {"half": 0.5, "most": 0.6, "all": 1.0, 4: 0.0, "missing": 0.0}
    b = {"half": 0.0, "most": 0.5, "all": 0.6, 4: 2 / 3, "missing": 1.0}
    ids = ["most", "all", 4, "half"]
    assert E.question_changes(a, b, ids) == {"fixed": ["most"], "broke": [4]}
    assert E.question_changes(b, a, ids) == {"fixed": [4], "broke": ["most"]}


def test_runs_missing_from_one_arm_make_the_summary_unfit_to_quote():
    """8 题 × 3 组 × 5 次 = 120 次,未运行 6 次:占总数 5%,但都在 C 组,占该组 15%。"""
    full = {f"Q{i}": [True] * 5 for i in range(1, 9)}
    c = {**full, "Q7": [None] * 3 + [True] * 2, "Q8": [None] * 3 + [True] * 2}
    out = _summarized(A=full, B=full, C=c)
    s = out["summary"]
    assert s["healthy"] is False and "pairs" not in s
    assert s["not_run_share"] == {"A": 0.0, "B": 0.0, "C": 0.15}
    assert "本次结果不可引用" in s["note"] and "C 组有 15.0%" in s["note"] and "A 组" not in s["note"]
    assert s["arms"]["C"]["accuracy"] == 1.0 and out["arms"]["C"]["not_run"] == 6      # 其余数字照常给出


@pytest.mark.parametrize("missing,healthy", [(0, True), (2, True), (3, False), (40, False)])
def test_the_limit_is_five_percent_of_an_arm(missing, healthy):
    marks = [None] * missing + [True] * (40 - missing)
    arm = {f"Q{i}": marks[i * 5:i * 5 + 5] for i in range(8)}
    s = _summarized(A={q: [True] * 5 for q in arm}, C=arm)["summary"]
    assert s["not_run_share"]["C"] == missing / 40                            # 40 次里 2 次正好 5%,仍可引用
    assert (s["healthy"], "pairs" in s, "note" in s) == (healthy, healthy, not healthy)


def test_an_arm_without_any_run_is_not_healthy():
    rows = [{"arms": {"A": {"runs": [{"correct": True}]}, "B": {}}}, {}]
    assert E.run_health(rows, ["A"]) == {"healthy": True, "not_run_share": {"A": 0.0}}
    health = E.run_health(rows, ["A", "B"])
    assert health["healthy"] is False and health["not_run_share"]["B"] == 1.0


def test_an_arm_that_looks_better_because_hard_questions_did_not_run_is_not_compared():
    easy = {f"easy{i}": [True] * 5 for i in range(5)}
    a = {**easy, **{f"hard{i}": [False] * 5 for i in range(3)}}
    c = {**a, "hard0": [None] * 5, "hard1": [None] * 5}
    s = _summarized(A=a, C=c)["summary"]
    assert s["arms"]["A"]["accuracy"] == 5 / 8 and s["arms"]["C"]["accuracy"] == pytest.approx(5 / 6)
    assert s["healthy"] is False and "pairs" not in s


def test_a_question_one_arm_did_not_run_is_neither_fixed_nor_broke():
    full = {f"Q{i}": [True] for i in range(20)}
    pairs = _summarized(A={**full, "Q3": [None]}, B=full, C={**full, "Q5": [False]})["summary"]["pairs"]
    assert pairs["C-A"]["n"] == 19 and pairs["C-B"]["n"] == 20
    assert pairs["C-A"]["fixed"] == [] and pairs["C-A"]["broke"] == ["Q5"]
    assert pairs["B-A"]["fixed"] == pairs["B-A"]["broke"] == []


QUESTION_SET = ('{"items": [{"id": "Q1", "q": "订单总数是多少", "gold_sql": "SELECT 1 AS n", "gold": 1}, '
                '{"id": "Q2", "q": "客户总数是多少", "gold_sql": "SELECT 1 AS n", "gold": 1}]}')
QUESTION_SET_SHA256 = "449813b53f0d8136b553ec79aab1dfbf1bc975a33522d477cbb9ee56224495fd"      # 由 shasum -a 256 算出


@pytest.fixture
def evaluated(monkeypatch, tmp_path):
    """用临时题集跑一轮评测。engines: {引擎名: (模型标识, 应答函数)},不调用真实模型。"""
    import server
    (tmp_path / "set.json").write_text(QUESTION_SET, encoding="utf-8")
    patch_everywhere(monkeypatch, "_EVAL_SET_F", str(tmp_path / "set.json"))
    patch_everywhere(monkeypatch, "_eval_result_file", lambda: str(tmp_path / "eval.json"))
    patch_everywhere(monkeypatch, "EVAL_JOB", {"running": False})
    monkeypatch.setattr(server, "_validate_sql_ontology", lambda *a: (True, ""))
    monkeypatch.setattr(server, "_measure_problem", lambda *a: "")
    monkeypatch.setattr(server, "_task_model", lambda task: None)
    for name, text in (("_ctx_naive", "上下文甲"), ("_ctx_graph", "上下文乙"), ("build_context", "上下文丙")):
        patch_everywhere(monkeypatch, name, lambda *a, text=text: text)
    monkeypatch.setenv("DATAMIND_LLM_KEY", "not-a-real-key")

    def run(engines, **kw):
        rts = {name: SimpleNamespace(name=name, model=model, run_turn=turn) for name, (model, turn) in engines.items()}
        monkeypatch.setitem(sys.modules, "agent_runtime", SimpleNamespace(available=lambda: list(rts), get_runtime=rts.get))
        patch_everywhere(monkeypatch, "_drv_order", lambda: list(rts))
        bp_eval._run_eval(**kw)
        return tmp_path / "eval.json", tmp_path / "eval.json.incomplete"
    return run


def _answer(sid, prompt, **kw):
    return True, '{"sql": "SELECT 1 AS n"}'


def test_every_run_keeps_a_ledger_of_its_inputs_without_secrets_questions_or_sql(evaluated):
    import server
    saved, partial = evaluated({"openai": ("model-default", _answer)}, repeats=2)
    ledger = json.loads(saved.read_text(encoding="utf-8"))["ledger"]
    assert set(ledger) == {"started_at", "finished_at", "models", "graph", "question_set_sha256", "repeats"}
    assert ledger["models"] == dict.fromkeys("ABC", "model-default") and ledger["repeats"] == 2
    assert ledger["question_set_sha256"] == QUESTION_SET_SHA256
    assert ledger["graph"] == {"key": server._active_graph_key(),
                               "model_version": server.metric_contract.model_version(server._active_ir())}
    assert ledger["started_at"] <= ledger["finished_at"] and not partial.exists()
    text = json.dumps(ledger, ensure_ascii=False)
    assert not [x for x in ("not-a-real-key", "总数", "SELECT", "上下文") if x in text]
    saved, _ = evaluated({"openai": ("model-default", _answer)}, model="model-asked")
    assert json.loads(saved.read_text(encoding="utf-8"))["ledger"]["models"] == dict.fromkeys("ABC", "model-asked")


def test_the_ledger_names_every_model_that_answered_an_arm(evaluated):
    """首选引擎在 C 组的一道题上失败、改由另一个引擎作答:只有这一组混用了两个模型。"""
    def first(sid, prompt, **kw):
        if "上下文丙" in prompt and "订单" in prompt:
            raise TimeoutError
        return _answer(sid, prompt)
    saved, _ = evaluated({"openai": ("model-one", first), "other": ("model-two", _answer)})
    assert json.loads(saved.read_text(encoding="utf-8"))["ledger"]["models"] == {
        "A": "model-one", "B": "model-one", "C": "model-one、model-two"}


def test_an_unfinished_run_also_keeps_its_ledger_and_the_share_of_each_arm(evaluated):
    import server
    checkpoints = []

    def turn(sid, prompt, **kw):
        partial = server.Path(bp_eval._eval_result_file() + ".incomplete")
        if partial.exists():
            checkpoints.append(json.loads(partial.read_text(encoding="utf-8"))["ledger"]["finished_at"])
        return (False, "") if "上下文丙" in prompt else _answer(sid, prompt)
    saved, partial = evaluated({"openai": ("model-default", turn)})
    report = json.loads(partial.read_text(encoding="utf-8"))
    assert not saved.exists() and "summary" not in report
    assert report["health"]["healthy"] is False and report["health"]["not_run_share"] == {"A": 0.0, "B": 0.0, "C": 1.0}
    assert checkpoints and set(checkpoints) == {None} and report["ledger"]["finished_at"]
    assert report["ledger"]["models"]["C"] == "(引擎缺省)"                      # 没有一次作答:记所选的设置


def test_the_job_message_says_when_a_finished_run_must_not_be_quoted(evaluated, monkeypatch):
    patch_everywhere(monkeypatch, "EVAL_NOT_RUN_TOLERANCE", 0.5)                  # 总数闸放行,只看按组的检查
    saved, _ = evaluated({"openai": ("m", lambda sid, prompt, **kw:
                                     (False, "") if "上下文丙" in prompt else _answer(sid, prompt))})
    assert json.loads(saved.read_text(encoding="utf-8"))["summary"]["healthy"] is False
    assert "本次结果不可引用" in bp_eval.EVAL_JOB["progress"]


def test_ledger_values_are_empty_when_there_is_no_question_file_or_graph(evaluated, monkeypatch, tmp_path):
    import server
    monkeypatch.setattr(server, "_active_graph_key", lambda path=None: "")
    saved, _ = evaluated({"openai": ("m", _answer)})
    assert json.loads(saved.read_text(encoding="utf-8"))["ledger"]["graph"] == {"key": None, "model_version": None}
    patch_everywhere(monkeypatch, "_EVAL_SET_F", str(tmp_path / "missing.json"))
    assert bp_eval._eval_set_sha256() is None
    patch_everywhere(monkeypatch, "_EVAL_SET_F", str(tmp_path / "set.json"))
    assert bp_eval._eval_set_sha256() == QUESTION_SET_SHA256
    monkeypatch.setattr(server, "_active_source", lambda: {"id": "other"})       # 外部数据源的题目按表生成,没有题集文件
    monkeypatch.setattr(server.database_scope, "same_path", lambda a, b: False)
    assert bp_eval._eval_set_sha256() is None


@pytest.mark.parametrize("name,own,asked,expected", [
    ("openai", "own", "asked", "asked"),
    ("openai", "own", None, "own"),
    ("openai", "own", "claude-x", "own"),                 # 指定的模型不适用于该引擎:实际用的是引擎自己的
    ("hermes", None, None, "from-env"),
    ("openclaw", None, None, "(引擎缺省)"),
])
def test_the_recorded_model_is_the_one_the_engine_used(monkeypatch, name, own, asked, expected):
    monkeypatch.setenv("HERMES_MODEL", "from-env")
    monkeypatch.delenv("OPENCLAW_MODEL", raising=False)
    assert bp_eval._eval_model_id(SimpleNamespace(name=name, model=own), asked) == expected
