"""英文快速入门(DR-246):英文指标文件与中文版口径一致,教程里的问法能答,正确的数字不误报。"""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import answer_record
import quick_build
import server

ROOT = Path(__file__).resolve().parents[2]


def _metrics(name):
    return json.loads((ROOT / "examples" / name).read_text(encoding="utf-8"))


def test_both_metric_files_register_the_same_calculations():
    zh, en = _metrics("sample_metrics.json"), _metrics("sample_metrics.en.json")
    names = {z["name"]: e["name"] for z, e in zip(zh, en, strict=True)}
    for z, e in zip(zh, en, strict=True):
        for key in ("id", "table", "measure", "time", "inputs", "layer", "decimals"):
            assert z.get(key) == e.get(key), (z["id"], key)
        formula = z.get("formula", "")
        for name in sorted(names, key=len, reverse=True):
            formula = formula.replace(name, names[name])
        assert formula == e.get("formula", "")
    assert not any("\u4e00" <= ch <= "\u9fff" for ch in json.dumps(en, ensure_ascii=False))


@pytest.fixture
def tutorial(tmp_path, monkeypatch):
    db = str(tmp_path / "demo.db")
    with closing(sqlite3.connect(db)) as con:
        con.executescript((ROOT / "examples" / "sample_db.sql").read_text(encoding="utf-8"))
    monkeypatch.setattr(server, "_qa_db", lambda: db)
    return db, quick_build.build(db, str(tmp_path / "built.json"), "My first ontology", metrics=_metrics("sample_metrics.en.json"))


def test_the_tutorial_question_gives_the_figures_in_the_guide(tutorial):
    db, ir = tutorial
    plan = server.fallback_plan("Sales gross margin by order month", ir)
    with closing(sqlite3.connect(db)) as con:
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute(plan["analyses"][0]["sql"])]
    guide = (ROOT / "QUICKSTART.en.md").read_text(encoding="utf-8")
    assert len(rows) == 6
    for r in rows:
        assert f"| {r['Period']} |" in guide and f"{r['Sales_CNY']:,.2f} |" in guide and f"{r['Gross margin_pct']:.2f}% |" in guide
    # 日期列叫 order_date,问「发货月份」「产量按订单月份」都对不上,不能按下单日期作答
    for question in ("Sales by shipping month", "Output by order month"):
        assert not server.fallback_plan(question, ir)["analyses"], question


MONTHS = [{"title": "Gross margin by month", "data": {"rows": [
    {"Period": "2026-03", "Sales_CNY": 2125850.09, "Gross margin_pct": 34.1}, {"Period": "2026-04", "Sales_CNY": 2510916.34, "Gross margin_pct": 14.97}]}}]


def test_a_sentence_starting_with_a_date_is_checked_on_its_own():
    right = "2026-03: Sales 2,125,850.09 CNY, Gross margin 34.10%. 2026-04: Sales 2,510,916.34 CNY, Gross margin 14.97%."
    assert answer_record.check_narrative(right, MONTHS)["unverified"] == []
    swapped = "2026-03: Sales 2,510,916.34 CNY. 2026-04: Sales 2,125,850.09 CNY."
    assert [i["kind"] for i in answer_record.check_narrative(swapped, MONTHS)["issues"]] == ["other_row", "other_row"]
