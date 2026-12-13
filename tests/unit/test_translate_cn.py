# -*- coding: utf-8 -*-
"""中文元数据维护脚本的路径与持久化回归。"""
import json
import pytest
import translate_cn


def test_checked_ir_rejects_parent_reference_even_when_target_exists(tmp_path):
    target = tmp_path / "ir.json"
    target.write_text('{"objects": []}', encoding="utf-8")
    child = tmp_path / "child"
    child.mkdir()

    with pytest.raises(ValueError, match="上级目录"):
        translate_cn._checked_ir(str(child / ".." / "ir.json"))


def test_main_translates_and_publishes_complete_json(tmp_path, monkeypatch):
    target = tmp_path / "ir.json"
    target.write_text(json.dumps({
        "objects": [{"name": "fact_sales_order", "cn": "", "attrs": [
            {"col": "order_date", "cn": ""},
        ]}],
    }), encoding="utf-8")
    monkeypatch.setattr(translate_cn, "IR", str(target))

    translate_cn.main()

    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved["objects"][0]["cn"]
    assert saved["objects"][0]["attrs"][0]["cn"]
    assert [path.name for path in tmp_path.iterdir()] == ["ir.json"]


def test_phrases_periods_and_authoritative_labels(tmp_path, monkeypatch):
    assert translate_cn.tr_col("NET_BOOK_VALUE") == "账面净值"
    assert translate_cn.tr_col("___") is None
    assert translate_cn.tr_table("DWS_IN_SALES_DAILY") == "内销日汇总"
    for unit, label in [("daily", "日"), ("monthly", "月"), ("weekly", "周")]:
        assert label in translate_cn.tr_table("fact_price_" + unit)
    target = tmp_path / "ir.json"
    target.write_text(
        json.dumps(
            {
                "objects": [
                    {"name": "dim_business_unit", "cn": "组织", "attrs": [{"col": "CODE", "cn": "组织编码"}]},
                    {"name": "other", "attrs": [{"col": "code"}]},
                ]
            }
        )
    )
    monkeypatch.setattr(translate_cn, "IR", str(target))
    translate_cn.main()
    first, second = json.loads(target.read_text())["objects"]
    assert first["cn"] == "组织" and second["attrs"][0]["cn"] == "组织编码"


def test_cli_rejects_missing_file(monkeypatch, tmp_path, capsys):
    import runpy
    import sys

    monkeypatch.setattr(sys, "argv", ["translate_cn", str(tmp_path / "unknown.json")])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(translate_cn.__file__, run_name="__main__")
    assert exc.value.code == 2 and "IR" in capsys.readouterr().err
