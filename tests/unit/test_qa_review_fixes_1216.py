"""评审修复的行为回归：问数答案文字、离线模板、评测断点与构建范围核查。"""

import json
import sqlite3
import threading
import time
from unittest.mock import Mock

import pytest

import server
import srv_graph_store
import build_assembly
import bp_eval
from tests.patching import patch_everywhere
from tests.unit.test_qa_measure import TOTAL, ask, plan, plant

__all__ = ["plant"]


def events(**body):
    reply = server.app.test_client().post("/api/chat/stream", json={"q": "销售订单有多少条", "nocache": 1, **body})
    return [json.loads(line[5:]) for line in reply.get_data(as_text=True).splitlines() if line.startswith("data:")]


# ── 答案里不出现写给模型的修正要求 ─────────────────────────────────────────────

@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("sql,instruction", [
    ("SELECT COUNT(*) AS amount FROM fact_sales_order WHERE order_date>='2026-12-01' AND order_date<'2027-01-01'", "字段求和"),
    ("SELECT SUM(amount) AS amount FROM fact_sales_order WHERE order_date>='2026-11-01'", "限定"),
])
def test_rejected_query_is_explained_to_the_user_not_as_a_repair_instruction(plant, monkeypatch, stream, sql, instruction):
    monkeypatch.setattr(server, "agent_sql_plan", plan(("上月销售额", sql)))
    monkeypatch.setattr(server, "_repair_sql", lambda *args: sql)
    result = ask("上月销售额是多少", stream)
    assert not result["results"] and result["answer_status"]["state"] == "unanswered"
    text = result["narrative"]
    assert instruction not in text and "amount" not in text and "order_date" not in text
    assert "暂时没有可靠的答案" in text and "换一种更具体的问法" in text and "选定要统计的表" in text
    assert result["evidence_issues"] == [server._MEASURE_PUBLIC]
    # 修正要求留在步骤日志里，排查时仍然看得到
    logged = " ".join(step["info"] for step in result["steps"] if step["step"] in ("sql_repair", "ontology_gate"))
    assert instruction in logged


@pytest.mark.parametrize("stream", [False, True])
def test_unit_rewrite_instruction_stays_out_of_the_answer(plant, monkeypatch, stream):
    db, _ = plant
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE dim_product (prod_id INTEGER PRIMARY KEY, unit TEXT);
            INSERT INTO dim_product VALUES (1,'吨'), (2,'吨');
            ALTER TABLE fact_production_order ADD COLUMN prod_id INTEGER;
            UPDATE fact_production_order SET prod_id=order_id;
        """)
    monkeypatch.setattr(server, "agent_sql_plan", plan(("产品件数", TOTAL)))
    result = ask("工厂一共生产了多少件产品", stream)
    assert not result["results"]
    assert "去掉未经核实" not in result["narrative"] and server._ANALYSIS_PUBLIC in result["narrative"]
    assert "无法按件统计" in result["narrative"] and "。。" not in result["narrative"]
    assert any("去掉未经核实" in step["info"] for step in result["steps"])


def test_clarification_text_is_plain_and_omits_validator_wording(plant):
    _, ir = plant
    internal = "JOIN 键 fact_sales_order.cust_id=dim_customer.id 不在本体已验证关系上(关联未经数据验证,已拦截)"
    text = server._clarify_text("销售额", ir, (), [internal])
    assert "JOIN" not in text and "cust_id" not in text
    assert "没有通过数据关联和统计口径的核对" in text and "换一种更具体的问法" in text and "点选表" in text
    measured = server._GateReason("证据核验 · 请按销售订单的 amount 字段求和，并核对金额单位。", server._MEASURE_PUBLIC)
    text = server._clarify_text("销售额", ir, (), [measured, "证据核验 · 所选范围未包含销售订单明细表。"])
    assert "amount" not in text and "所选范围未包含销售订单明细表" in text
    assert "对不上" in server._clarify_text("销售额", ir, ({"declared": {"objects": []}},), [])
    assert "已拦下" in server._clarify_text("销售额", ir, (), [])
    assert server._public_reasons([measured, measured, "未带前缀的原因"]) == [server._MEASURE_PUBLIC]


# ── 计量单位 ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("stream", [False, True])
def test_unit_is_verified_even_when_only_the_output_table_is_selected(plant, monkeypatch, stream):
    db, _ = plant
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE dim_product (prod_id INTEGER PRIMARY KEY, unit TEXT);
            INSERT INTO dim_product VALUES (1,'吨'), (2,'吨');
            ALTER TABLE fact_production_order ADD COLUMN prod_id INTEGER;
            UPDATE fact_production_order SET prod_id=order_id;
        """)
    monkeypatch.setattr(server, "agent_sql_plan", plan(("工厂总产量(吨)", TOTAL)))
    path = "/api/chat/stream" if stream else "/api/chat"
    body = {"q": "工厂一共生产了多少吨产品", "graphs": ["demo"], "nocache": 1, "tables": ["fact_production_output"]}
    reply = server.app.test_client().post(path, json=body)
    result = ([json.loads(line[5:]) for line in reply.get_data(as_text=True).splitlines() if line.startswith("data:")][-1]
              if stream else reply.get_json())
    assert "narrative" in result, result
    assert "12 吨" in result["narrative"] and "无法核实" not in result["narrative"]
    assert result["answer_status"]["state"] == "answered"


@pytest.mark.parametrize("stream", [False, True])
def test_unverified_or_mismatched_unit_is_stated_next_to_the_number(plant, monkeypatch, stream):
    monkeypatch.setattr(server, "agent_sql_plan", plan(("全厂产量", TOTAL)))
    # 没有产品单位表：数字照常给出，但紧跟着说明单位未能核实，不让人把它当成「吨」
    result = ask("工厂一共生产了多少吨产品", stream)
    assert result["results"] and "12" in result["narrative"] and "12 吨" not in result["narrative"]
    assert "无法核实产量单位" in result["narrative"] and result["answer_status"]["state"] == "partial"


# ── 离线模板与规则匹配 ────────────────────────────────────────────────────────

@pytest.mark.parametrize("question,title", [
    ("按月份统计销售额", "月度销售额（默认范围：全部订单）"), ("各月份的销售额", "月度销售额（默认范围：全部订单）"), ("月度营业收入", "月度销售额（默认范围：全部订单）"),
    ("每个月的销售额是多少", "月度销售额（默认范围：全部订单）"), ("按月统计销售收入", "月度销售额（默认范围：全部订单）"),
    ("已交付订单的实际毛利率", "已交付订单月度实际毛利率"),
    ("每月销量", "月度销量"), ("每月生产量", "月度产量"),
])
def test_offline_templates_answer_common_monthly_wordings(question, title):
    result = server.fallback_plan(question, srv_graph_store.load_ir("demo"))
    assert [a["title"] for a in result["analyses"]] == [title] and not result["unavailable"]
    assert server.q(result["analyses"][0]["sql"])["rows"]


def test_margin_wordings_ask_which_basis_and_range_first():
    # 示例本体把实际、标准毛利率登记为「毛利率」口径族,订单范围没有默认项(DR-204)
    asked = server.fallback_plan("利润率", srv_graph_store.load_ir("demo"))
    assert not asked["analyses"] and "实际毛利率或标准毛利率" in asked["unavailable"]
    assert "全部订单或已交付订单" in asked["unavailable"]


@pytest.mark.parametrize("question", ["3月销售额", "上月销售额", "近三个月销售额", "华东区每月销售额", "2025年华东区销售额"])
def test_offline_templates_still_refuse_filters_they_cannot_apply(question):
    result = server.fallback_plan(question, srv_graph_store.load_ir("demo"))
    assert not result["analyses"] and "未覆盖" in result["unavailable"]


def test_term_listing_ignores_whitespace_without_quadratic_matching():
    record = {"name": "单 号", "table": "orders", "column": "order_no", "domain": "销售", "aliases": ["订单号"]}
    assert server._term_listing("请 查询 销售域  单号 有哪些？", {"items": [record]})["analyses"][0]["sql"].startswith("SELECT DISTINCT")
    assert server._term_listing("查询 订单号", {"items": [record]})
    assert server._term_listing("上月的单号", {"items": [record]}) is None
    assert server._term_listing("请查询", {"items": [dict(record, name=" ", aliases=[])]}) is None
    assert server._term_listing("查询单号" + " " * 600, {"items": [record]}) is None
    started = time.perf_counter()
    assert server._term_listing("查询" + " " * 480 + "单号x", {"items": [record]}) is None
    assert time.perf_counter() - started < 0.5


def test_data_window_anchors_relative_periods_on_the_latest_data(monkeypatch):
    monkeypatch.setattr(server, "_WINDOW_CACHE", {})
    text = server._data_window()
    latest = server.q("SELECT MAX(order_date) hi FROM fact_sales_order")["rows"][0]["hi"]
    assert f"以数据最新日期 {latest} 为基准倒推" in text and 'date("now")' in text
    assert f"以 {latest[:7]} 为最后一个月的 N 个完整自然月" in text and "起止日期" in text
    assert "不得用最新有数据的月份替代用户要求的自然月" in text and "「本月」「上月」" in text


# ── 规则摘要与摘录 ────────────────────────────────────────────────────────────

def test_rule_summary_reports_the_top_row_of_a_descending_ranking():
    rows = [{"客户": "甲", "金额": 9}, {"客户": "乙", "金额": 5}, {"客户": "丙", "金额": 1}]
    ranked = {"title": "客户金额", "sql": "SELECT c, sum(a) 金额 FROM t GROUP BY 1 ORDER BY 金额 DESC LIMIT 50", "data": {"rows": rows}}
    assert "第一行的取值为 客户 甲，金额 9" in server._rule_summary([ranked])
    assert "第一行" in server._rule_summary([{"title": "客户排名", "data": {"rows": rows}}])
    series = {"title": "月度", "sql": "SELECT m, a FROM t ORDER BY m", "data": {"rows": rows}}
    assert "最后一行的取值为 客户 丙，金额 1" in server._rule_summary([series])
    assert not server._ranked_result({"title": "明细", "sql": "SELECT a FROM (SELECT a FROM t ORDER BY a) LIMIT 3 -- desc"})


def test_rule_summary_lists_every_group_of_a_short_contract_result():
    # 按产品线分组的契约结果：每一行都是答案，只写最后一行会让人以为只有这一条产品线
    rows = [{"产品线": "甲系列", "销售额_元": 100.0, "毛利率_pct": 10.0},
            {"产品线": "乙系列", "销售额_元": 50.5, "毛利率_pct": 27.6}]
    text = server._rule_summary([{"title": "产品线", "sql": "SELECT 1", "data": {"rows": rows}}])
    assert text == "共 2 行：甲系列 的销售额为 100.00 元，毛利率为 10.00%。乙系列 的销售额为 50.50 元，毛利率为 27.60%。"
    many = [{"月": f"2026-{m:02d}", "销售额_元": float(m)} for m in range(1, 9)]
    text = server._rule_summary([{"title": "月度", "sql": "SELECT 1", "data": {"rows": many}}])
    assert text == "共 8 行，最后一行：2026-08 的销售额为 8.00 元。"
    one = server._rule_summary([{"title": "合计", "sql": "SELECT 1", "data": {"rows": rows[:1]}}])
    assert one == "甲系列 的销售额为 100.00 元，毛利率为 10.00%。"


def test_column_statistics_cover_numeric_columns_only():
    rows = [{"月": "01", "金额": 2.5, "备注": None, "有效": True, "数量": None}, {"月": "02", "金额": 4, "备注": None, "有效": False, "数量": 3}]
    assert server._column_stats(rows) == {"金额": {"合计": 6.5, "最大": 4, "最小": 2.5, "首行": 2.5, "末行": 4},
                                          "数量": {"合计": 3, "最大": 3, "最小": 3, "首行": None, "末行": 3}}


def test_excerpt_covers_every_result_not_only_the_first():
    sales = {"title": "销售额", "data": {"rows": [{"月": "2025-03", "销售额": 120}, {"月": "2025-04", "销售额": 80}]}}
    margin = {"title": "毛利", "data": {"rows": [{"月": "2025-03", "毛利": 30}]}}
    empty = {"title": "退货", "data": {"rows": []}}
    text = server._result_excerpt([sales, margin, empty])
    assert "销售额共返回 2 行" in text and "销售额 80" in text and "毛利 30" in text and "退货未返回数据。" in text
    long = {"title": "明细", "data": {"rows": [{"备注": "长" * 200} for _ in range(5)]}}
    assert "毛利 30" in server._result_excerpt([long, long, margin])


# ── 连接键核对只在确有多个来源时触发 ───────────────────────────────────────────

def test_join_evidence_check_runs_only_for_real_multi_source_statements(monkeypatch):
    import sql_structure

    def multi(sql):
        try:
            parsed = sql_structure.analyze(sql)
        except sql_structure.ParseError:
            parsed = None
        return server._multi_source(parsed, sql)

    assert not multi("SELECT region, sum(amount), count(*) FROM orders WHERE status IN ('a', 'b') GROUP BY region, city")
    assert multi("SELECT sum(o.amount) FROM orders o JOIN customers c ON c.id = o.cust_id")
    assert multi("SELECT sum(o.amount) FROM orders o, customers c WHERE c.id = o.cust_id")
    assert server._multi_source(None, "select sum(a) from t, (select 1 x) s") and not server._multi_source(None, "select a, b from t")
    seen = Mock(return_value="")
    monkeypatch.setattr(server.query_evidence, "join_problem", seen)
    ir = srv_graph_store.load_ir("demo")
    assert server._validate_sql_ontology("SELECT substr(order_date,1,7) m, sum(amount) total FROM fact_sales_order GROUP BY 1", ir, strict=True)[0]
    seen.assert_not_called()
    server._validate_sql_ontology(
        "SELECT c.cust_name, sum(s.amount) FROM fact_sales_order s JOIN dim_customer c ON s.cust_id=c.cust_id GROUP BY 1", ir, strict=True)
    seen.assert_called_once()


# ── 流式：未检查的步骤、精确作答的心跳与总时限 ─────────────────────────────────

def test_unchecked_data_quality_step_is_marked_skipped(monkeypatch):
    monkeypatch.setattr(server, "agent_sql_plan", plan(("订单数", "SELECT COUNT(*) AS n FROM fact_sales_order")))
    monkeypatch.setattr(server, "narrative_llm", lambda *a, **k: "ok")
    steps = [e for e in events() if e["type"] == "step"]
    check = next(s for s in steps if s["step"] == "data_check")
    assert check["status"] == "skipped" and check["ok"] is False and "未检查" in check["info"]
    assert all("status" not in s for s in steps if s["step"] != "data_check")


def test_exact_stream_sends_progress_while_candidates_run(monkeypatch):
    release = threading.Event()

    def slow(*args, **kwargs):
        release.wait(5)
        return {"analyses": [{"title": "答", "sql": "SELECT COUNT(*) AS n FROM fact_sales_order"}]}

    monkeypatch.setattr(server, "agent_sql_plan", slow)
    monkeypatch.setattr(server, "_verify_answer", lambda *a, **k: None)
    monkeypatch.setattr(server, "_EXACT_STREAM_TICK", 0.05)
    threading.Timer(0.4, release.set).start()
    stream = events(answer_style="exact")
    waiting = [e for e in stream if e["type"] == "status"]
    assert len(waiting) >= 2 and "正在生成并核对查询" in waiting[0]["text"]
    assert stream.index(waiting[0]) < next(i for i, e in enumerate(stream) if e["type"] == "result")
    assert stream[-1]["type"] == "done" and stream[-1]["results"]


def test_exact_stream_times_out_with_a_plain_message_and_keeps_failures(monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(server, "_requested_chat", lambda body: release.wait(5))
    monkeypatch.setattr(server, "_EXACT_STREAM_SECONDS", 0.2)
    monkeypatch.setattr(server, "_EXACT_STREAM_TICK", 0.05)
    try:
        last = events(answer_style="exact")[-1]
    finally:
        release.set()
    assert last["type"] == "error" and "超时" in last["error"]
    monkeypatch.setattr(server, "_requested_chat", Mock(side_effect=RuntimeError("offline")))
    with pytest.raises(RuntimeError, match="offline"):
        events(answer_style="exact")


def test_exact_stream_timeout_stops_the_background_work_at_the_next_model_call_or_query(monkeypatch):
    calls, outcome, finished = [], [], threading.Event()

    class Runtime:
        def run_turn(self, sid, prompt, timeout=None):
            calls.append(sid)
            time.sleep(0.05)
            return True, "{}"

    def endless(body):
        try:
            for i in range(200):                    # 无取消时要跑 10 秒以上
                server._llm_turn(Runtime(), f"s{i}", "p", 1)
            outcome.append("ran to the end")
        except server.QACancelled:
            outcome.append("cancelled")
            raise
        finally:
            finished.set()
    monkeypatch.setattr(server, "_requested_chat", endless)
    monkeypatch.setattr(server, "_EXACT_STREAM_SECONDS", 0.3)
    monkeypatch.setattr(server, "_EXACT_STREAM_TICK", 0.05)
    last = events(answer_style="exact")[-1]
    assert last["type"] == "error" and "超时" in last["error"]
    assert finished.wait(2) and outcome == ["cancelled"] and len(calls) < 20


def test_a_cancelled_question_does_not_start_or_finish_a_query(monkeypatch):
    import contextvars
    cancel = threading.Event()

    def run():
        server._QA_CANCEL.set(cancel)
        assert server.q("SELECT 1 AS x")["rows"] == [{"x": 1}]
        cancel.set()
        with pytest.raises(server.QACancelled):
            server.q("SELECT 1")
        # 多路候选等子线程从当前上下文继承取消信号
        seen = []
        child = threading.Thread(target=contextvars.copy_context().run, args=(lambda: seen.append(server._qa_cancelled()),))
        child.start(); child.join()
        assert seen == [True]
    contextvars.copy_context().run(run)
    assert not server._qa_cancelled()               # 请求外不受影响


def test_candidates_share_one_deadline(monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(server, "_chat_impl", lambda: release.wait(5) and None)
    monkeypatch.setattr(server, "_CANDIDATE_SECONDS", 0.3)
    started = time.monotonic()
    try:
        reply = server.app.test_client().post("/api/chat", json={"q": "订单数", "answer_style": "exact", "candidates": 3})
    finally:
        release.set()
    assert time.monotonic() - started < 0.8 and reply.status_code == 503


# ── 评测：断点、重试与容许范围 ────────────────────────────────────────────────

@pytest.fixture
def evaluation(tmp_path, monkeypatch):
    items = [{"id": f"q{i}", "q": "总数", "gold_sql": "SELECT 1 AS n", "gold_tables": [], "exact": True, "gold": 1}
             for i in range(4)]
    path = tmp_path / "eval.json"
    patch_everywhere(monkeypatch, "_eval_items", lambda: [dict(item) for item in items])
    patch_everywhere(monkeypatch, "_eval_result_file", lambda: str(path))
    patch_everywhere(monkeypatch, "EVAL_JOB", {"running": False})
    monkeypatch.setattr(server, "_validate_sql_ontology", lambda *a: (True, ""))
    monkeypatch.setattr(server, "_measure_problem", lambda *a: "")
    for name in ("build_context", "_ctx_naive", "_ctx_graph"):
        patch_everywhere(monkeypatch, name, lambda *a: "context")
    return path


def test_run_is_checkpointed_after_every_question_and_one_gap_is_tolerated(evaluation, monkeypatch):
    checkpoints, calls = [], []
    partial = evaluation.with_name(evaluation.name + ".incomplete")

    def generate(question, ctx, model=None):
        calls.append(len(calls))
        if partial.exists():
            checkpoints.append(json.loads(partial.read_text())["checkpoint"]["done"])
        # 第二题 A 组两次都没拿到 SQL；第三题 A 组第一次失败、重试成功
        if len(calls) in (4, 5, 9):
            return None, "引擎未返回有效 SQL"
        return "SELECT 1 AS n", ""

    patch_everywhere(monkeypatch, "_eval_sql_gen", generate)
    patch_everywhere(monkeypatch, "EVAL_NOT_RUN_TOLERANCE", 0.1)
    bp_eval._run_eval(model="m")
    assert max(checkpoints) == 3 and sorted(set(checkpoints)) == [1, 2, 3]
    assert not partial.exists()
    report = json.loads(evaluation.read_text())
    assert report["scoring_version"] == bp_eval.EVAL_SCORING_VERSION and "incomplete" not in report
    assert report["unexecuted"] == 1 and report["not_run_allowed"] == 1
    missed = report["items"][1]["arms"]["A"]
    assert missed["state"] == "not_run" and missed["correct"] is None
    assert report["items"][2]["arms"]["A"]["correct"] is True
    # 未运行的那一次不进分母：A 组按 3 题计分，全对
    arm = report["summary"]["arms"]["A"]
    assert arm["n"] == 3 and arm["accuracy"] == 1.0 and report["arms"]["A"]["not_run"] == 1
    assert report["arms"]["B"]["not_run"] == 0 and report["summary"]["arms"]["B"]["n"] == 4
    # A 组 4 次里缺 1 次，占 25%：数字照常给出，不给出组间比较(DR-232)
    assert report["summary"]["healthy"] is False and "pairs" not in report["summary"]
    assert "未运行" in bp_eval.EVAL_JOB["progress"]


def test_too_many_gaps_keep_the_previous_score_and_interrupted_runs_hide_details(evaluation, monkeypatch):
    evaluation.write_text('{"summary": {"kept": true}}')
    patch_everywhere(monkeypatch, "_eval_sql_gen", lambda *a, **k: (None, "连接中断"))
    bp_eval._run_eval(model="m")
    assert json.loads(evaluation.read_text()) == {"summary": {"kept": True}}
    failed = json.loads(evaluation.with_name(evaluation.name + ".incomplete").read_text())
    assert failed["incomplete"] and failed["unexecuted"] == 12 and "checkpoint" not in failed
    assert "最多允许 0 次" in bp_eval.EVAL_JOB["progress"]
    patch_everywhere(monkeypatch, "_eval_sql_gen", lambda *a, **k: ("SELECT 1 AS n", ""))
    bp_eval._run_eval(model="m")
    assert bp_eval.EVAL_JOB["progress"] == "完成" and json.loads(evaluation.read_text())["unexecuted"] == 0
    patch_everywhere(monkeypatch, "_run_eval", Mock(side_effect=OSError("/srv/private/eval.json busy")))
    bp_eval._run_eval_thread()
    assert "private" not in bp_eval.EVAL_JOB["progress"] and "记录编号" in bp_eval.EVAL_JOB["progress"]
    assert bp_eval.EVAL_JOB["running"] is False


# ── 构建范围核查 ──────────────────────────────────────────────────────────────

def test_scope_mismatch_names_the_tables_and_keeps_a_rejected_draft(tmp_path, monkeypatch):
    import build_inputs

    patch_everywhere(monkeypatch, "WORK", str(tmp_path))
    proposal = {"objects": [{"name": "订单", "table": "orders"}, {"name": "工资", "table": "payroll"}, "noise"]}
    base = {"objects": [{"name": "客户", "table": "customers"}]}
    assert build_assembly._scope_table_gaps(proposal["objects"], ["orders", "items", "_dm_notes"], base) == (["payroll"], ["items"])
    assert build_assembly._scope_table_gaps(proposal["objects"][:1] + base["objects"], ["orders", "customers"], base) == ([], [])
    text = server._scope_rejection(build_inputs.ScopeVerifyError("图谱中的表与指定清单不一致，未保存结果。"),
                                   proposal, ["orders", "items"], base)
    assert "未保存结果" not in text and "清单外多出的表：payroll" in text and "没有建出对象的表：items" in text
    (draft,) = tmp_path.glob("rejected_build_*.json")
    assert draft.name in text and "不会出现在图谱列表中" in text
    saved = json.loads(draft.read_text())
    assert saved["rejected"]["extra_tables"] == ["payroll"] and saved["objects"][0]["table"] == "orders"
    assert not list(tmp_path.glob("built_*.json"))
    for _ in range(7):
        server._scope_rejection(build_inputs.ScopeError("图谱中的表与指定清单不一致。"), proposal, ["orders"], None)
    assert len(list(tmp_path.glob("rejected_build_*.json"))) == 5
    monkeypatch.setattr(server, "_atomic_json", Mock(side_effect=OSError("disk full")))
    text = server._scope_rejection(build_inputs.ScopeError("存在未绑定到本轮表清单的对象，未保存结果。"), {"objects": []}, [], None)
    assert text == "存在未绑定到本轮表清单的对象。"


# ── 协同项：引擎回显、日期带时间的探查、结果列中文名 ────────────────────────────

def test_runtime_listing_reports_the_engine_actually_used(monkeypatch):
    import sys
    from types import SimpleNamespace

    monkeypatch.delenv("CLAW_DRIVER", raising=False)
    monkeypatch.setitem(sys.modules, "agent_runtime", SimpleNamespace(available=lambda: ["openai"]))
    reply = server.app.test_client().get("/api/ont/runtimes").json
    assert reply["current"] == "openai" and reply["current_ready"] and not reply["hint"]
    monkeypatch.setitem(sys.modules, "agent_runtime", SimpleNamespace(available=lambda: []))
    reply = server.app.test_client().get("/api/ont/runtimes").json
    assert not reply["current_ready"] and "未注册" in reply["hint"]


def test_month_check_is_stricter_when_dates_carry_a_time_part(make_sqlite, monkeypatch):
    import qa_measure

    db = make_sqlite({"fact_sales_order": ("order_date TEXT, amount REAL", [("2026-03-31", 1.0)])})
    patch_everywhere(monkeypatch, "DB", db)
    monkeypatch.setattr(server, "_DATE_TIME_CACHE", {})
    seen = []
    sales = qa_measure.Source("fact_sales_order", "order_date", "amount", "销售额")
    monkeypatch.setattr(qa_measure, "source", lambda *a: sales)
    monkeypatch.setattr(qa_measure, "problem", lambda q, sql, src, first, *, date_only=True, siblings=(): seen.append(date_only) or "")
    monkeypatch.setattr(server, "_requested_month", lambda *a: None)
    server._measure_problem("3月销售额", "SELECT 1", {})
    with sqlite3.connect(db) as con:
        con.execute("INSERT INTO fact_sales_order VALUES ('2026-03-31 10:20:00', 2.0)")
    server._measure_problem("3月销售额", "SELECT 1", {})
    assert seen == [True, False] and len(server._DATE_TIME_CACHE) == 2
    patch_everywhere(monkeypatch, "DB", db + ".absent")
    assert server._date_has_time(sales) is False and len(server._DATE_TIME_CACHE) == 2
    monkeypatch.setattr(qa_measure, "source", lambda *a: None)
    assert server._measure_problem("客户数", "SELECT 1", {}) == ""


def test_result_columns_get_chinese_labels_only_when_unambiguous(make_sqlite, monkeypatch):
    db = make_sqlite({"orders": ("order_no TEXT, amount REAL, note TEXT", [("A", 1.0, "")]),
                      "items": ("order_no TEXT, qty REAL", [("A", 2.0)]),
                      "_dm_columns": ("table_name TEXT, column_name TEXT, comment TEXT",
                                      [("orders", "note", "备注;内部用"), ("orders", "amount", "别名金额"), ("other", "qty", "无关")])})
    patch_everywhere(monkeypatch, "DB", db)
    ir = {"objects": [{"table": "orders", "attrs": [{"col": "order_no", "cn": "订单号"}, {"col": "amount", "cn": "金额"}, {"col": "x"}]},
                      {"table": "items", "attrs": [{"name": "order_no", "cn": "单据号"}, {"col": "qty", "cn": "数量"}]},
                      {"table": "unused", "attrs": [{"col": "total", "cn": "合计"}]}]}
    one = server._label_columns({"columns": ["order_no", "AMOUNT", "note", "total", "金额"]}, "SELECT * FROM orders", ir)
    assert one["labels"] == {"order_no": "订单号", "AMOUNT": "金额", "note": "备注"}
    both = server._label_columns({"columns": ["order_no", "qty"]}, "SELECT o.order_no, i.qty FROM orders o JOIN items i USING(order_no)", ir)
    assert both["labels"] == {"qty": "数量"}
    assert "labels" not in server._label_columns({"columns": ["n"]}, "SELECT count(*) n FROM orders", ir)
    assert "labels" not in server._label_columns({"columns": ["order_no"]}, "not sql at all", ir)


def test_count_result_backs_a_stated_number_of_records():
    import answer_record
    counted = [{"title": "销售订单数", "sql": "SELECT COUNT(*) AS n FROM t", "data": {"columns": ["n"], "rows": [{"n": 1200}]}}]
    for text in ("销售订单共 1200 条。", "共有 1200 条记录。"):
        assert answer_record.check_narrative(text, counted, "销售订单有多少条")["unverified"] == []
    assert answer_record.check_narrative("共 999 条。", counted, "销售订单有多少条")["unverified"] == ["999"]
    # 多行结果里某列恰好等于这个数，不能核实“共 N 条”
    monthly = [{"title": "月度", "data": {"columns": ["m", "v"], "rows": [{"m": f"2025-0{i}", "v": 216} for i in (1, 2, 3)]}}]
    assert answer_record.check_narrative("月度共 216 条。", monthly, "按月")["unverified"] == ["216"]


def test_contract_repair_instructions_get_a_public_explanation_but_trace_reasons_show_as_is(monkeypatch):
    import query_evidence
    monkeypatch.setattr(server, "_qa_validate_sql", lambda *a, **k: (True, ""))
    monkeypatch.setattr(server, "_domain_terms", lambda *a, **k: {"issue": "", "required": []})
    monkeypatch.setattr(query_evidence, "contracts", lambda *a: [])
    monkeypatch.setattr(query_evidence, "contract_problem", lambda *a: "请先按登记的来源表计算。")
    ok, why = server._checked_plan_sql("销售额", "SELECT 1", {})
    assert not ok and server._public_reasons([why]) == [server._CONTRACT_PUBLIC]
    monkeypatch.setattr(query_evidence, "contract_problem", lambda *a: "")
    monkeypatch.setattr(server, "_standard_problem", lambda *a: "")
    monkeypatch.setattr(server, "_measure_problem", lambda *a: "")
    monkeypatch.setattr(query_evidence, "trace_problem", lambda *a: "结果列 x 无法追溯到登记字段")
    ok, why = server._checked_plan_sql("销售额", "SELECT 1", {})
    # 本来就是描述性的原因照常展示
    assert server._public_reasons([why]) == ["结果列 x 无法追溯到登记字段"]
    # 溯源原因里的「请」是要提问者确认业务关联键，不是给模型的指令
    monkeypatch.setattr(query_evidence, "trace_problem", lambda *a: "缺少已核实的跨表追溯关系，请先确认业务关联键。")
    ok, why = server._checked_plan_sql("销售额", "SELECT 1", {})
    assert server._public_reasons([why]) == ["缺少已核实的跨表追溯关系，请先确认业务关联键。"]


def test_sync_candidates_that_outlive_the_deadline_are_told_to_stop(monkeypatch):
    seen = []

    def slow():
        event = server._QA_CANCEL.get()
        seen.append(event)
        event.wait(5)
        return None
    monkeypatch.setattr(server, "_chat_impl", slow)
    monkeypatch.setattr(server, "_CANDIDATE_SECONDS", 0.2)
    reply = server.app.test_client().post("/api/chat", json={"q": "订单数", "answer_style": "exact", "candidates": 2})
    assert reply.status_code == 503
    assert len(seen) == 2 and all(event is not None and event.is_set() for event in seen)
    assert server._QA_CANCEL.get() is None


def test_a_cancelled_bounded_call_stops_the_caller_instead_of_reporting_a_timeout():
    def cancelled():
        raise server.QACancelled()
    started = time.monotonic()
    with pytest.raises(server.QACancelled):
        server._bounded_ex(cancelled, 3, default="D")
    assert time.monotonic() - started < 1


# ── 追问口径不是失败 ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("stream", [False, True])
def test_metric_choice_question_is_awaiting_not_failed(plant, monkeypatch, stream):
    prompt = "请确认2025年统计口径，选择实际毛利率或标准毛利率。可直接回复“实际毛利率”。"
    monkeypatch.setattr(server, "_direct_plan", lambda *a, **k: {
        "analyses": [], "unavailable": prompt, "choices": ["实际毛利率", "标准毛利率"]})
    engine = plan(("不该执行", "SELECT 1"))
    monkeypatch.setattr(server, "agent_sql_plan", engine)
    result = ask("2025年各产品线的毛利率", stream)
    assert not result["results"] and result["choices"] == ["实际毛利率", "标准毛利率"]
    assert result["answer_status"]["state"] == "awaiting_choice"
    assert result["narrative"].strip() == prompt
    asking = [s for s in result["steps"] if s.get("status") == "awaiting"]
    assert [s["step"] for s in asking] == ["clarify"] and asking[0]["info"] == prompt
    assert not any(s["step"] == "review" and not s["ok"] for s in result["steps"])
    engine.assert_not_called()
