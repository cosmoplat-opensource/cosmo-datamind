# -*- coding: utf-8 -*-
"""DR-219:构建时给没有中文名的列补候选业务含义。"""
import json
import sqlite3

import data_grounding as G
import llm_json
import server
import srv_build_proposals


def _db(path=":memory:"):
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE fund(code TEXT, RRInTwoYear REAL, st TEXT, note TEXT, d TEXT, 名称 TEXT, documented TEXT, void TEXT);
    """)
    con.executemany("INSERT INTO fund VALUES (?,?,?,?,?,?,?,NULL)",
                    [(f"{i:06d}", i / 7, "开" if i % 2 else "停", f"客户张三{i}的备注", f"2024-01-{i % 28 + 1:02d}", "x", "y") for i in range(60)])
    con.commit()
    return con


def _ir(**extra):
    cols = ["code", "RRInTwoYear", "st", "note", "d", "名称", "documented", "void"]
    attrs = [{"col": c, "cn": "", "type": "TEXT", **({"doc": "已有说明"} if c == "documented" else {})} for c in cols]
    return {"objects": [{"name": "Fund", "cn": "基金", "table": "fund", "definition": "基金净值", "attrs": attrs, **extra},
                        {"name": "无表", "attrs": [{"col": "a"}]}], "relations": []}


def _cn(ir):
    return {a["col"]: a["cn"] for a in ir["objects"][0]["attrs"]}


def test_columns_without_names_get_candidate_meanings():
    ir, prompts = _ir(), []

    def ask(p):
        prompts.append(p)
        return json.dumps({"rrintwoyear": "近两年  收益率", "code": "CODE", "st": 5, "missing": "多余", "documented": "改写"})
    out = G.name_columns(ir, G.profile_db(_db()), ask, llm_json.extract)
    a = ir["objects"][0]["attrs"][1]
    assert a["cn"] == "近两年 收益率" and a["cn_status"] == "candidate" and a["cn_source"] == "model"
    # 与列名相同、不是文本、没有回答的都不写;有文档或本来就是中文的列不参与
    assert [c for c, v in _cn(ir).items() if v] == ["RRInTwoYear"]
    assert out == {"columns_named": 1, "columns_considered": 6, "ambiguous": 0} and len(prompts) == 1


def test_only_low_cardinality_values_are_sent():
    seen = []
    G.name_columns(_ir(), G.profile_db(_db()), lambda p: seen.append(p) or "{}", llm_json.extract)
    text = seen[0]
    assert "开" in text and "停" in text                      # 类别取值要给,否则看不出含义
    assert "张三" not in text and "000001" not in text and "2024-01-01" not in text
    assert "数字,长度约 6" in text and "日期或时间" in text and "范围 0.0~" in text


def test_two_columns_with_the_same_meaning_are_both_left_out():
    ir = _ir()
    out = G.name_columns(ir, G.profile_db(_db()), lambda _p: '{"code": "编号", "st": "编号", "note": "备注"}', llm_json.extract)
    assert _cn(ir)["note"] == "备注" and not _cn(ir)["code"] and not _cn(ir)["st"] and out["ambiguous"] == 2


def test_duplicates_are_found_across_batches_and_a_name_is_never_overwritten():
    ir = _ir()
    ir["objects"][0]["attrs"][2]["cn"] = "人工名称"
    out = G.name_columns(ir, G.profile_db(_db()), lambda p: json.dumps({c: "同名" for c in ("code", "note") if f"\n{c}[" in p}),
                         llm_json.extract, batch=1)
    assert _cn(ir)["st"] == "人工名称" and out == {"columns_named": 0, "columns_considered": 5, "ambiguous": 2}


def test_unusable_replies_and_cancellation_change_nothing():
    prof, calls = G.profile_db(_db()), []
    for reply in ("", "不是 JSON", "[1]"):
        ir = _ir()
        assert G.name_columns(ir, prof, lambda _p, r=reply: r, llm_json.extract)["columns_named"] == 0
    ir = _ir()

    def broken(_p):
        raise TimeoutError("模型超时")
    assert G.name_columns(ir, prof, broken, llm_json.extract)["columns_named"] == 0 and not any(_cn(ir).values())
    G.name_columns(_ir(), prof, lambda p: calls.append(p) or "{}", llm_json.extract, should_stop=lambda: True)
    assert calls == []


def test_tables_with_rows_are_named_first():
    con = sqlite3.connect(":memory:")
    con.executescript("CREATE TABLE empty(a TEXT); CREATE TABLE full(a TEXT); INSERT INTO full VALUES ('x');")
    ir = {"objects": [{"table": t, "attrs": [{"col": "a", "cn": ""}]} for t in ("empty", "full")]}
    order = []
    G.name_columns(ir, G.profile_db(con), lambda p: order.append("表:full" in p) or "{}", llm_json.extract, workers=1)
    assert order == [True, False]


def test_the_build_step_can_be_switched_off(monkeypatch, tmp_path):
    path = str(tmp_path / "x.db")
    _db(path).close()
    ask = lambda _p: '{"note": "备注"}'                       # noqa: E731
    ir = _ir()
    assert srv_build_proposals._data_grounding(path, ir, [], ask=ask)["naming"]["meanings"]["columns_named"] == 1 and _cn(ir)["note"] == "备注"
    monkeypatch.setenv("DATAMIND_COLUMN_MEANING", "0")
    ir = _ir()
    assert "meanings" not in srv_build_proposals._data_grounding(path, ir, [], ask=ask)["naming"] and not any(_cn(ir).values())


def test_dictionary_names_take_precedence_over_a_candidate(monkeypatch):
    monkeypatch.setattr(server, "_dict_cn", lambda _t: {"a": "库内名称"})
    monkeypatch.setattr(server, "_ext_dict", lambda _t: {"b": {"desc": "外部说明"}})
    attrs = [{"col": c, "cn": f"候选{c}", "cn_source": "model"} for c in "abc"] + [{"col": "d", "cn": "人工名称"}]
    text = server._obj_cols_text({"table": "no_such_table", "attrs": attrs})
    assert "a(库内名称" in text and "b(外部说明" in text and "c(候选c" in text and "d(人工名称" in text
    assert "候选a" not in text and "候选b" not in text
