# -*- coding: utf-8 -*-
"""「构建 → 问数 → 评测」验证脚本的判分与汇总规则。不连服务、不调模型。"""
import json
import sqlite3
from pathlib import Path

import pytest

from scripts import verify_build_qa as V

ROOT = Path(__file__).resolve().parents[2]
SET = json.loads((ROOT / "benchmark/build_qa_set.json").read_text(encoding="utf-8"))
DB = ROOT / "examples/demo_metrics.db"


def test_question_set_shape():
    ids = [it["id"] for it in SET["items"]]
    assert len(ids) == len(set(ids)) == 20
    refuse = [it for it in SET["items"] if it.get("refuse")]
    assert len(refuse) == 4 and all(it["level"] == "L0" and it["why"] and "gold_sql" not in it for it in refuse)
    for it in (i for i in SET["items"] if not i.get("refuse")):
        assert it["level"] in V.LEVELS and it["kind"] in ("number", "text")
        assert it["gold_sql"].lstrip().upper().startswith("SELECT") and it["gold_tables"]


@pytest.mark.skipif(not DB.exists(), reason="演示库不在")
def test_text_answers_are_unique_on_demo_db():
    """文本题取「最高的那一个」:第二名不得与第一名并列,否则参考答案不唯一。"""
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        gold = V.reference_answers(DB, SET["items"])
        assert all(v is not None for v in gold.values())
        for it in SET["items"]:
            if it["kind"] != "text":
                continue
            sql = it["gold_sql"].replace("LIMIT 1", "LIMIT 2")
            agg = sql[sql.index("ORDER BY") + len("ORDER BY"):sql.index("DESC")].strip()
            ranked = con.execute(sql.replace("SELECT ", f"SELECT {agg}, ", 1)).fetchall()
            assert len(ranked) == 2 and ranked[0][0] != ranked[1][0], it["id"]
    finally:
        con.close()


def test_judge_numbers_text_and_units():
    num = {"kind": "number", "tol": 0.01}
    assert V.judge(num, 39.0, [39.03, 2930])
    assert not V.judge(num, 39.0, [41.0])
    assert V.judge({"kind": "number", "tol": 0}, 282, ["x", 282])
    assert not V.judge({"kind": "number", "tol": 0}, 282, [284])
    wan = {"kind": "number", "tol": 0.01, "unit": "万元"}
    assert V.judge(wan, 794.7, [7947000.0])           # 以元为单位的值同样接受
    assert not V.judge(wan, 794.7, [True])             # 布尔不是数值
    text = {"kind": "text"}
    assert V.judge(text, "广东", ["广东", 1.0]) and V.judge(text, "广东", ["广东省"])
    assert not V.judge(text, "广东", ["湖北"]) and not V.judge(text, "广东", [])
    assert not V.judge(num, None, [1]) and not V.judge(num, "x", [1])


def test_primary_result_and_first_row():
    res = [{"data": {"rows": []}}, {"data": {"rows": [{"a": 1, "b": "x"}]}, "sql": "s"}]
    assert V.primary_result(res)["sql"] == "s" and V.primary_result([]) is None
    assert V.first_row_values(res[1]["data"]) == [1, "x"] and V.first_row_values({}) == []
    assert V.first_row_values({"rows": [[3, 4]]}) == [3, 4]


def test_parse_sse_skips_garbage():
    text = 'data: {"type": "step"}\n\ndata: not json\n\n: comment\ndata: {"type": "done"}\n\n'
    assert [e["type"] for e in V.parse_sse(text)] == ["step", "done"]


def _rec(arm, qid, **kw):
    base = {"arm": arm, "id": qid, "error": "", "anchored": True, "correct": False, "sql": "s", "has_rows": True,
            "status": "answered", "joins": [], "seconds": 5.0}
    base.update(kw)
    base["outcome"] = V.classify(base)
    return base


def test_classify_outcomes():
    assert _rec("a", "Q1", error="Timeout")["outcome"] == "error"
    assert _rec("a", "Q1", has_rows=False, sql="", status="unanswered")["outcome"] == "refused"
    assert _rec("a", "Q1", anchored=False, correct=True)["outcome"] == "off_graph"
    assert _rec("a", "Q1", correct=True)["outcome"] == "correct"
    assert _rec("a", "Q1", sql="", has_rows=False)["outcome"] == "no_sql"
    assert _rec("a", "Q1", has_rows=False)["outcome"] == "empty"
    assert _rec("a", "Q1")["outcome"] == "wrong_value"


def test_summary_averages_repeats_within_question_and_pairs_arms():
    items = [{"id": "Q1", "level": "L1"}, {"id": "Q2", "level": "L3"}]
    recs = [_rec("new", "Q1", correct=True), _rec("new", "Q1", correct=False),
            _rec("new", "Q2", correct=True, joins=[{"relation": "verified"}]),
            _rec("ref", "Q1", correct=True), _rec("ref", "Q2", has_rows=False, sql="", status="unanswered")]
    s = V.summarize(recs, items, ["new", "ref"])
    assert s["new"]["n"] == 2 and s["new"]["runs"] == 3 and s["new"]["correct"] == 1.5
    assert s["new"]["stable"] == 1 and s["new"]["levels"]["L1"]["correct"] == 0.5
    assert s["new"]["joins_on_relations"] == s["new"]["with_joins"] == 1
    assert s["ref"]["outcomes"] == {"correct": 1, "refused": 1}
    assert s["paired"]["only_first"] == ["Q2"] and s["paired"]["only_second"] == ["Q1"]


def test_findings_and_report_render():
    items = [{"id": "Q1", "level": "L1", "q": "退货记录有多少?"}, {"id": "Q2", "level": "L2", "q": "订单数?"}]
    recs = [_rec("new", "Q1", correct=True, value=83, narrative=""), _rec("new", "Q2", correct=True, value=1, narrative=""),
            _rec("ref", "Q1", has_rows=False, sql="", status="unanswered", value=None, narrative="核对未通过"),
            _rec("ref", "Q2", value=2, narrative="")]
    graph = {"objects": 2, "relations": 1, "relation_status": {"verified": 1}, "bound_tables": 2,
             "question_tables_bound": {"Q1": True, "Q2": True},
             "acceptance": {"blocking_pass": True, "result": "review", "review_queue": 0,
                            "cq_counts": {"unanswerable": 1, "partial": 1}},
             "review_counts": {}, "human_edits": [{"op": "reject_relation", "target": "rel:a->b", "reviewer": "r", "reason": "x"}],
             "cq_verdicts": {"Q1": "unanswerable", "Q2": "partial"}}
    report = {"arms": ["new", "ref"], "arm_names": {"new": "新", "ref": "参考"}, "records": recs, "items": items,
              "graph": graph, "gold": {"Q1": 83, "Q2": 1}, "ts": "t", "url": "u", "set_version": "v", "repeats": 1,
              "summary": V.summarize(recs, items, ["new", "ref"])}
    report["findings"] = V.findings_of(report)
    joined = "\n".join(report["findings"])
    assert "部分支持" in joined and "不可回答" in joined and "拒答" in joined and "不一致的数值" in joined
    page = V.render_html(report)
    assert "否决 a-&gt;b" in page and "0/1 答对" in page and "<script" not in page


def test_questions_without_data_are_right_only_when_refused():
    class Service:
        def __init__(self, done):
            self.done = done

        def ask(self, *_args):
            return [{"type": "done", "anchor": {"ontology": {"keys": ["new"]}}, **self.done}], 1.0

        def post(self, *_args):
            return 200, {"ok": True}

    item = {"id": "N1", "q": "员工的平均年龄?", "level": "L0", "refuse": True}
    refused = V.run_question(Service({"answer_status": {"state": "unanswered"}}), item, "应拒答", "new", "new", 1)
    invented = V.run_question(Service({"results": [{"sql": "SELECT avg(level) FROM t", "data": {"columns": ["n"], "rows": [{"n": 3}]}}]}),
                              item, "应拒答", "new", "new", 1)
    assert (refused["outcome"], refused["correct"]) == ("right_refusal", True)
    assert (invented["outcome"], invented["correct"]) == ("answered_without_data", False)
    assert V.classify({**refused, "has_rows": False, "status": None, "sql": ""}) == "no_sql"
    assert V.summarize([refused, invented], [item], ["new"])["new"]["levels"]["L0"] == {"n": 1, "correct": 0.5}
    assert V.reference_answers(DB, [item]) == {"N1": "应拒答"}
