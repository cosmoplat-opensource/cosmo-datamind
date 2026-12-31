# -*- coding: utf-8 -*-
"""12-22 构建→问数验证中发现的结果展示缺陷:合计列丢计量单位、JOIN 计数口径、意图核对对子查询误报。"""
import json

import server
from tests.patching import patch_everywhere


def _ir():
    return {"objects": [
        {"table": "fact_output", "attrs": [{"col": "quantity", "cn": "产出数量(吨)"}, {"col": "rate", "cn": "优等品率(%)"},
                                           {"col": "line_id", "cn": "产线ID"}]},
        {"table": "dim_line", "attrs": [{"col": "line_id", "cn": "产线ID"}, {"col": "line_name", "cn": "产线名称"}]},
        {"table": "fact_order", "attrs": [{"col": "amount", "cn": "订单金额", "definition": "数量×单价,不含税,元"}]}]}


def test_aggregate_alias_inherits_unit_of_the_summed_column(make_sqlite, monkeypatch):
    patch_everywhere(monkeypatch, "DB", make_sqlite({"x": ("a INTEGER", [(1,)])}))
    sql = ("SELECT l.line_name, SUM(o.quantity) AS total_quantity, ROUND(AVG(o.rate), 2) AS avg_rate, COUNT(*) AS n "
           "FROM fact_output o JOIN dim_line l ON o.line_id = l.line_id GROUP BY l.line_name")
    data = server._label_columns({"columns": ["line_name", "total_quantity", "avg_rate", "n"]}, sql, _ir())
    assert data["units"] == {"total_quantity": "吨", "avg_rate": "%"}
    assert data["labels"]["line_name"] == "产线名称"


def test_unit_is_read_from_definition_and_not_guessed_for_derived_or_ambiguous_columns(make_sqlite, monkeypatch):
    patch_everywhere(monkeypatch, "DB", make_sqlite({"x": ("a INTEGER", [(1,)])}))
    ir = _ir()
    money = server._label_columns({"columns": ["total"]}, "SELECT SUM(amount) AS total FROM fact_order", ir)
    assert money["units"] == {"total": "元"}
    ratio = server._label_columns({"columns": ["r"]}, "SELECT SUM(quantity) / COUNT(*) AS r FROM fact_output", ir)
    assert "units" not in ratio
    ir["objects"][1]["attrs"].append({"col": "quantity", "cn": "设计产能(件)"})
    both = server._label_columns({"columns": ["q"]}, "SELECT SUM(quantity) AS q FROM fact_output o JOIN dim_line l USING(line_id)", ir)
    assert "units" not in both


def test_narrative_brief_carries_units_so_the_model_need_not_guess():
    results = [{"title": "产量最高的产线", "data": {"rows": [{"line_name": "1线", "total_quantity": 15552.83}],
                                              "units": {"total_quantity": "吨"}}}]
    brief = json.loads(server._narrative_brief("产量最高的产线", results, None, None))
    assert brief[0]["计量单位"] == {"total_quantity": "吨"}
