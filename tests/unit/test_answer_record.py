# -*- coding: utf-8 -*-
"""答案的结果记录与同源数字核对(DR-122):表格、文字说明和依据卡引用同一个结果;文字里找不到出处的数字要标出来。"""
import pytest

import answer_record as ar
import server

SALES = {"title": "月度收入", "sql": "SELECT month, revenue FROM t", "data": {"columns": ["月", "收入_万"], "rows": [
    {"月": "2026-04", "收入_万": 12000.0}, {"月": "2026-05", "收入_万": 12800.5}, {"月": "2026-06", "收入_万": 13521.8}]}}


# ── 结果编号 ────────────────────────────────────────────────────────

def test_the_same_query_on_the_same_data_gets_the_same_id():
    again = {"title": "换个标题", "sql": SALES["sql"], "data": {"columns": ["月", "收入_万"], "rows": [dict(r) for r in SALES["data"]["rows"]]}}
    assert ar.result_id(SALES) == ar.result_id(again) and ar.result_id(SALES).startswith("r_")
    changed = {**SALES, "data": {**SALES["data"], "rows": SALES["data"]["rows"][:2]}}
    assert ar.result_id(changed) != ar.result_id(SALES)
    assert ar.result_id({**SALES, "sql": "SELECT 1"}) != ar.result_id(SALES)


def test_the_record_lists_graphs_release_state_and_results():
    res = [dict(SALES)]
    rec = ar.build(res, graphs=["built_x"], release="published", source="demo")
    assert res[0]["result_id"] == rec["results"][0]["result_id"]
    assert rec["graphs"] == ["built_x"] and rec["release"] == "published" and rec["results"][0]["row_count"] == 3
    assert rec["answer_id"] == ar.build([dict(SALES)], graphs=["built_x"])["answer_id"]
    assert rec["answer_id"] != ar.build([dict(SALES)], graphs=["built_y"])["answer_id"]


# ── 数字核对 ────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "6 月收入 13521.8 万元,是三个月里最高的。",
    "6 月收入约 1.35 亿元。",                                   # 万 → 亿
    "三个月合计 38322.3 万元,月均 12774.1 万元。",              # 合计、平均
    "6 月比 5 月增加 721.3 万元,环比增长 5.6%。",               # 相邻值的差与增长率
    "6 月收入 13,521.8 万元。",                                  # 千分位
    "6 月收入约 13522 万元。",                                   # 四舍五入
    "6 月占三个月合计的 35.3%。",                                # 占比
    "共 3 个月的数据,2026-06 最高。",                           # 小整数与日期不检查
])
def test_numbers_that_come_from_the_result_pass(text):
    assert ar.check_narrative(text, [SALES])["unverified"] == []


@pytest.mark.parametrize("text,bad", [
    ("6 月收入 15321.8 万元。", ["15321.8"]),                    # 数字抄错
    ("环比增长 12.4%。", ["12.4%"]),                             # 算错的增长率
    ("全年预计达到 160000 万元。", ["160000"]),                  # 结果里没有的推算
])
def test_numbers_without_a_source_are_listed(text, bad):
    assert ar.check_narrative(text, [SALES])["unverified"] == bad


def test_numbers_from_the_question_and_from_declared_values_are_not_flagged():
    assert ar.check_narrative("订单 1001 的金额是 13521.8", [SALES], question="订单 1001 的金额")["unverified"] == []
    text = "4 行中 1 行命中,阈值 72.5 小时。"
    assert ar.check_narrative(text, [], extra=[72.5])["unverified"] == []
    assert ar.check_narrative(text, [])["unverified"] == ["72.5"]


def test_text_without_checkable_numbers_is_not_checked():
    assert ar.check_narrative("各月收入稳步上升。", [SALES]) == {"checked": 0, "unverified": []}
    flag = ar.flag_text({"unverified": ["12.4%"]})
    assert ar.flag_text({"unverified": []}) == "" and "以表格为准" in flag and flag.startswith("数值匹配")


# ── 数值匹配看符号、单位和所属行(DR-128) ─────────────────────────────

PROFIT = {"title": "客户利润", "sql": "SELECT 1", "data": {"columns": ["客户", "利润", "同比"], "rows": [
    {"客户": "华东电力", "利润": 3521.8, "同比": 12.5}, {"客户": "北方重工", "利润": -350.5, "同比": -8.2},
    {"客户": "C10", "利润": 4200.0, "同比": 3.1}]}}


@pytest.mark.parametrize("text,kind", [
    ("北方重工利润 350.5。", "sign"),                            # 结果是 -350.5,文字写成了正的
    ("华东电力利润 -3521.8。", "no_source"),                     # 结果是正的,文字写成了负的
    ("华东电力同比 8.2%。", "other_row"),                        # 8.2 是北方重工那一行的(且是负的)
    ("华东电力利润 4200.0。", "other_row"),                      # 把 C10 的数安到了华东电力头上
])
def test_a_wrong_sign_or_a_number_from_another_row_is_reported(text, kind):
    check = ar.check_narrative(text, [PROFIT])
    assert [i["kind"] for i in check["issues"]] == [kind] and check["unverified"]
    assert "数值匹配" in ar.flag_text(check)


@pytest.mark.parametrize("text", [
    "北方重工利润 -350.5。",
    "北方重工亏损 350.5,同比下降 8.2%。",                        # 用词表达了负号
    "华东电力利润 3521.8,北方重工为 -350.5。",                   # 各说各的行
    "华东电力和 C10 分别为 3521.8 和 4200.0。",                  # 一句里点了两行
    "华东电力利润 3521.8,高于三家平均的 2457.1。",               # 行内的值 + 整张表的汇总
    "华东电力利润 3521.8,三家合计 7371.3。",
    "C10 的利润是 4200.0。",
])
def test_signed_and_row_attributed_numbers_pass(text):
    assert ar.check_narrative(text, [PROFIT])["unverified"] == []


def test_an_explicit_unit_is_converted_against_the_column_unit():
    yuan = {"title": "金额", "sql": "s", "data": {"rows": [{"客户": "甲公司", "金额": 35000000.0}, {"客户": "乙公司", "金额": 1200.0}]}}
    assert ar.check_narrative("甲公司金额 3500 万元。", [yuan])["unverified"] == []          # 列没写单位:换算成万
    assert ar.check_narrative("甲公司金额 0.35 亿元。", [yuan])["unverified"] == []
    assert ar.check_narrative("乙公司金额 3500。", [yuan])["unverified"] == ["3500"]          # 没写单位就不换算:3500 不等于 3500 万
    assert ar.check_narrative("6 月收入 13521.8 亿元。", [SALES])["unverified"] == ["13521.8"]   # 列是万,文字写成了亿
    assert ar.check_narrative("6 月收入 13521.8 万元,约 1.35 亿元。", [SALES])["unverified"] == []


def test_each_matched_number_says_where_it_came_from():
    check = ar.check_narrative("北方重工利润 -350.5,三家合计 7371.3。", [PROFIT])
    assert check["matched"] == [{"token": "-350.5", "source": "客户利润 第 2 行「利润」"}, {"token": "7371.3", "source": "「利润」合计"}]


def test_identifiers_dates_and_versions_are_not_treated_as_numbers():
    nums = [t for t, *_ in ar.numbers_in("订单 P1001 于 2026-11-20 10:30 完工,版本 v2.3,编号 A-205,合计 13521.8。")]
    assert nums == ["13521.8"]


# ── 接入问数 ────────────────────────────────────────────────────────

def _chat(monkeypatch, narrative):
    monkeypatch.setattr(server, "agent_sql_plan", lambda *a, **k: None)
    monkeypatch.setattr(server, "_match_qa_skill", lambda _q: None)
    monkeypatch.setattr(server, "_rule_summary", lambda results, question="": narrative(results))
    server._QA_CACHE.clear()
    return server.app.test_client().post("/api/chat", json={"q": "各月收入趋势", "nocache": True}).get_json()


def test_answers_carry_a_record_and_the_card_refers_to_the_same_result(monkeypatch):
    d = _chat(monkeypatch, lambda results: "各月收入见下表。")
    rec = d["answer_record"]
    assert rec["results"][0]["result_id"] == d["results"][0]["result_id"] and rec["graphs"]
    assert d["evidence_card"]["basis"][0]["result_id"] == d["results"][0]["result_id"]
    assert rec["narrative_check"]["unverified"] == [] and not any("以表格为准" in f for f in d["evidence_card"]["flags"])


def test_a_narrative_number_that_is_not_in_the_result_is_flagged_on_the_card(monkeypatch):
    d = _chat(monkeypatch, lambda results: "最近一个月收入 987654.3 万元。")
    assert d["answer_record"]["narrative_check"]["unverified"] == ["987654.3"]
    assert any("987654.3" in f and "以表格为准" in f for f in d["evidence_card"]["flags"])


def test_a_narrative_that_quotes_the_result_is_clean(monkeypatch):
    d = _chat(monkeypatch, lambda results: f"最近一个月收入 {list(results[0]['data']['rows'][-1].values())[-1]} 万元。")
    assert d["answer_record"]["narrative_check"]["unverified"] == []


# ── 列名(DR-129) ───────────────────────────────────────────────────

PLANT = {"title": "工厂实绩", "sql": "SELECT 1", "data": {"columns": ["工厂", "覆盖天数", "库存"], "rows": [
    {"工厂": "A厂", "覆盖天数": 39.7, "库存": 9.0}, {"工厂": "B厂", "覆盖天数": 12.5, "库存": 30.2}]}}


@pytest.mark.parametrize("text", [
    "A厂覆盖 9.0 天。",                                          # 9.0 是同一行「库存」列的值
    "A厂库存 39.7。",
    "A厂库存 39.7,覆盖 9.0 天。",                               # 两个数对调
])
def test_a_number_from_another_column_of_the_same_row_is_reported(text):
    check = ar.check_narrative(text, [PLANT])
    assert check["issues"] and all(i["kind"] == "other_column" for i in check["issues"]), check
    assert "列" in ar.flag_text(check)


@pytest.mark.parametrize("text", [
    "A厂覆盖 39.7 天,库存 9.0。",
    "A厂库存 9.0,可覆盖 39.7 天。",
    "A厂覆盖天数为 39.7 天。",
    "B厂 12.5 天。",                                             # 没点列名:不检查列
    "两个工厂的覆盖天数合计 52.2 天。",                          # 汇总值
    "A厂库存 9.0、39.7 天覆盖天数。",                           # 列名写在数字后面(DR-131)
])
def test_numbers_under_the_right_column_still_pass(text):
    assert ar.check_narrative(text, [PLANT])["unverified"] == [], ar.check_narrative(text, [PLANT])


def test_the_column_check_names_both_columns():
    issue = ar.check_narrative("A厂覆盖 9.0 天。", [PLANT])["issues"][0]
    assert "库存" in issue["detail"] and "覆盖天数" in issue["detail"]


def test_the_bounds_of_a_range_may_come_from_any_row():
    """区间的两端(DR-131):「各客户利润在 3521.8–4200.0 之间,其中华东电力最低」里的 4200.0 是别的行的值,不算张冠李戴。"""
    for text in ("各客户利润在 3521.8–4200.0 之间,其中华东电力处在低位。", "华东电力所在的这组客户利润为 3521.8 至 4200.0。",
                 "华东电力等客户同比 3.1%~12.5%。"):
        assert ar.check_narrative(text, [PROFIT])["unverified"] == [], text
    assert ar.check_narrative("华东电力利润 4200.0。", [PROFIT])["issues"][0]["kind"] == "other_row"       # 不是区间:照旧报
    assert ar.check_narrative("华东电力利润在 3521.8–9999.9 之间。", [PROFIT])["unverified"] == ["9999.9"]    # 区间端点也要有出处


def test_a_column_name_far_after_the_number_does_not_excuse_it():
    """DR-132:列名紧跟在数字后面(中间只隔一个单位)才算;「覆盖天数 9.0 天而库存充足」仍然是张冠李戴。"""
    check = ar.check_narrative("A厂覆盖天数 9.0 天而库存充足。", [PLANT])
    assert [i["kind"] for i in check["issues"]] == ["other_column"], check
    assert ar.check_narrative("A厂库存 9.0、39.7 天覆盖天数。", [PLANT])["unverified"] == []


def test_a_change_from_one_value_to_another_is_not_a_range():
    check = ar.check_narrative("华东电力利润从 3521.8 到 4200.0。", [PROFIT])
    assert [i["kind"] for i in check["issues"]] == ["other_row"], check


def test_numeric_strings_and_zero_totals_do_not_duplicate_comparisons(monkeypatch):
    rows = [
        {"收入": "1,200", "利润": 0, "标志": True, "区域": "华北"},
        {"收入": -1200, "利润": "50%", "区域": "西南"},
        None,
    ]
    results = [{"data": {"rows": rows}}]
    assert len(ar.build([None, *results])["results"]) == 1
    cells, derived = ar._known(results)
    assert {1200, -1200, 0, 50} <= {value for value, _unit, _label in cells + derived}
    assert sum(1 for value, unit, label in derived if value == 2400 and "第" in label) == 1
    monkeypatch.setattr(ar, "MAX_LABELS", 1)
    assert list(ar._labels(results)) == ["华北"]
    assert ar._near_col({"clause": "1200 元收入，50 元利润"}, {"收入": "revenue", "利润": "profit"}) == "revenue"


def test_named_result_row_count_takes_precedence_over_a_matching_cell():
    results = [{"title": "产量趋势", "data": {"rows": [{"产量": 216, "占比": 0.5}] * 216}},
               {"title": "产量占比", "data": {"rows": [{"占比": 216}] * 12}}]
    valid = ar.check_narrative("“产量趋势”216行，另有产量占比。", results)
    assert valid["matched"] == [{"token": "216", "source": "产量趋势的行数"}]
    assert not valid["unverified"]
    wrong = ar.check_narrative("“产量占比”共返回 216 行数据。", results)
    assert wrong["unverified"] == ["216"] and "12" in wrong["issues"][0]["detail"]
    assert not ar.check_narrative("本页列出前 216 行。", results)["issues"]


def test_production_share_must_belong_to_the_named_line_id():
    data = [{"title": "产线产量占比", "data": {"rows": [
        {"产线ID": 1, "实际产量": 15740.55, "产量占比": 13.53},
        {"产线ID": 7, "实际产量": 15552.83, "产量占比": 13.37},
    ]}}]
    assert not ar.check_narrative("产线ID 1 为 13.53%、产线ID 7 为 13.37%。", data)["issues"]
    wrong = ar.check_narrative("产线ID 1 为 13.37%、产线ID 7 为 13.53%。", data)
    assert wrong["unverified"] == ["13.37%", "13.53%"]
    assert all(i["kind"] == "other_row" for i in wrong["issues"])
    assert ar.check_narrative("产线ID 13.53%。", data)["issues"]
    assert ar.check_narrative("产线ID 9 为 13.53%。", data)["issues"]


def test_number_spans_keep_the_longest_prefix_not_followed_by_letters_or_digits():
    import answer_record as ar
    assert [t for *_s, t in ar._num_spans("12,34abc 1.5abc 100%x 5%3 2026-x 7")] == ["12", "1", "100", "5", "3", "7"]
    assert ar._num_spans("123abc -x") == []
    # 长串数字或空白不会让扫描变慢(此前的写法在失败时反复回溯)
    assert ar._num_spans("0" * 20000 + "x") == []
    assert ar._numbers("从1" + "\t" * 20000) == []
