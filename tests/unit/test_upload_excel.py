"""上传 Excel 建表(DR-247):每个工作表一张表,取值和日期不走样,说明资料不建表,删除和重传不留旧表。"""
import datetime
import io
import sqlite3
import zipfile
from contextlib import closing

import openpyxl
import openpyxl.chart
import pytest

import quick_build
import server
import bp_build_inputs
import build_evidence
import upload_excel
from tests.patching import patch_everywhere


def book(**sheets):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    return wb


def raw(wb):
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


@pytest.fixture
def up(tmp_path, monkeypatch):
    patch_everywhere(monkeypatch, "WORK", str(tmp_path))
    patch_everywhere(monkeypatch, "UPLOAD_DB", str(tmp_path / "uploads.db"))
    client = server.app.test_client()

    class Up:
        def send(self, data, name="shop.xlsx"):
            data = data if isinstance(data, bytes) else raw(data)
            return client.post("/api/build/upload", data={"files": (io.BytesIO(data), name)}, content_type="multipart/form-data").get_json()

        def delete(self, name):
            return client.post("/api/build/asset/delete", json={"name": name}).get_json()

        def rows(self, sql):
            with closing(sqlite3.connect(tmp_path / "uploads.db")) as con:
                return con.execute(sql).fetchall()

        def tables(self):
            return sorted(r[0] for r in self.rows("SELECT name FROM sqlite_master WHERE type='table'"))
    return Up()


D = datetime.datetime
ORDERS = [["order_id", "order_date", "code", "amount"], ["O1", D(2026, 1, 5), "007", 10], ["O2", D(2026, 2, 6), "010", 2.5]]
CUSTOMERS = [["customer_id", "name"], ["C1", "甲"], ["C2", "乙"]]


def test_each_sheet_becomes_a_table_with_the_right_types(up):
    got = up.send(book(orders=ORDERS, 客户=CUSTOMERS))
    assert [(t["table"], t["rows"], t["sheet"]) for t in got["tables"]] == [("shop_orders", 2, "orders"), ("shop_客户", 2, "客户")]
    assert up.rows("SELECT order_date, code, amount, typeof(amount) FROM shop_orders ORDER BY 1") == [
        ("2026-01-05", "007", 10.0, "real"), ("2026-02-06", "010", 2.5, "real")]


def test_a_single_sheet_uses_the_file_name_and_hidden_sheets_are_left_out(up):
    wb = book(Sheet1=ORDERS, lookup=CUSTOMERS)
    wb["lookup"].sheet_state = "hidden"
    assert [t["table"] for t in up.send(wb, "订单 1月.xlsx")["tables"]] == ["订单_1月"]


def test_titles_blank_cells_and_errors_do_not_disturb_the_table(up):
    rows = [["一季度销售"], [], [None, None, None], ["region", None, "amount", "at"],
            ["north", None, 0.1 + 0.2, D(2026, 1, 1, 8, 30)], [None] * 4, ["south", None, "#N/A", D(2026, 1, 2)]]
    got = up.send(book(s=rows))["tables"][0]
    assert got["title_rows"] == 1 and got["error_cells"] == 1 and got["rows"] == 2
    assert up.rows("SELECT * FROM shop") == [("north", 0.3, "2026-01-01 08:30:00"), ("south", None, "2026-01-02 00:00:00")]


def test_merged_headers_use_the_same_rule_as_csv(up):
    rows = [["地区", "2025年", None, "2026年", None], [None, "收入", "成本", "收入", "成本"], ["华东", 10, 6, 12, 7], ["华北", 8, 5, 9, 5.5]]
    got = up.send(book(s=rows))["tables"][0]
    assert got["header_rows"] == 2 and got["long_table"] == "shop_long"
    assert up.rows("SELECT SUM(值) FROM shop_long WHERE 期间='2026年' AND 项目='收入'") == [(21,)]


def test_metric_definitions_and_dictionaries_stay_documents(up):
    got = up.send(book(指标=[["指标名称", "指标说明", "计算逻辑"], ["毛利率", "毛利占比", "毛利/收入"]],
                       字典=[["表名", "字段名", "字段说明"], ["orders", "amount", "金额"]], 空=[["a", "b"]], orders=ORDERS), "kb.xlsx")
    assert [t["table"] for t in got["tables"]] == ["kb_orders"]
    assert [n["sheet"] for n in got["notes"]] == ["指标", "字典", "空"]
    assert "毛利率" in build_evidence._read_asset_text("kb.xlsx")


def test_uploading_again_replaces_the_tables_and_deleting_removes_them(up):
    up.send(book(orders=ORDERS, customers=CUSTOMERS))
    up.send(book(orders=ORDERS[:2], products=[["id", "p"], ["1", 2]]))
    assert up.tables() == ["shop_orders", "shop_products"] and up.rows("SELECT COUNT(*) FROM shop_orders") == [(1,)]
    assert up.delete("shop.xlsx")["dropped_table"] == "shop_orders、shop_products"
    assert up.tables() == [] and bp_build_inputs._excel_tables() == {}


def test_names_taken_by_another_file_are_refused(up):
    up.send(b"id,v\n1,2\n", "shop.csv")
    got = up.send(book(s=ORDERS))
    assert "冲突" in got["tables"][0]["error"] and got["saved"] == [] and up.rows("SELECT v FROM shop") == [(2,)]


def test_an_excel_file_kept_from_an_earlier_version_does_not_block_a_csv(up, tmp_path):
    (tmp_path / "uploads_shop.xlsx").write_bytes(raw(book(s=ORDERS)))
    assert up.send(b"id,v\n1,2\n", "shop.csv")["tables"] == [{"table": "shop", "rows": 1}]
    assert up.delete("shop.xlsx")["dropped_table"] == "" and up.tables() == ["shop"]


def test_a_failed_write_restores_the_previous_version(up, monkeypatch):
    up.send(book(orders=ORDERS, customers=CUSTOMERS))
    before = bp_build_inputs._excel_tables()

    class Broken(sqlite3.Connection):
        def commit(self):
            raise sqlite3.OperationalError("disk I/O error")
    real = sqlite3.connect
    monkeypatch.setattr(server.sqlite3, "connect", lambda *a, **k: real(*a, **{**k, "factory": Broken}))
    got = up.send(book(orders=ORDERS[:2]))
    monkeypatch.setattr(server.sqlite3, "connect", real)
    assert got["saved"] == [] and got["tables"][0]["error"]
    assert up.tables() == ["shop_customers", "shop_orders"] and up.rows("SELECT COUNT(*) FROM shop_orders") == [(2,)]
    assert bp_build_inputs._excel_tables() == before


def test_bad_columns_in_one_sheet_do_not_block_the_others(up):
    got = up.send(book(bad=[["a", "a"], [1, 2]], orders=ORDERS))
    assert got["tables"][0] == {"table": "shop.xlsx · bad", "error": "列名重复或清洗后冲突，请修改表头"}
    assert up.tables() == ["shop_orders"]


def test_formulas_without_saved_results_are_refused(up):
    got = up.send(book(s=[["a", "total"], [1, "=A2*2"]]))
    assert "公式" in got["tables"][0]["error"] and got["saved"] == ["shop.xlsx"]
    wb = raw(book(s=[["a", "note"], [1, "=A2&B9"]]))
    src, out = zipfile.ZipFile(io.BytesIO(wb)), io.BytesIO()
    with zipfile.ZipFile(out, "w") as dst:             # Excel 保存过、结果是空字符串的公式
        for i in src.infolist():
            data = src.read(i)
            if i.filename == "xl/worksheets/sheet1.xml":
                assert b'<c r="B2"><f>' in data
                data = data.replace(b'<c r="B2"><f>', b'<c r="B2" t="str"><f>')
            dst.writestr(i, data)
    assert up.send(out.getvalue())["tables"][0]["rows"] == 1


def test_unreadable_and_oversized_files_are_explained(up, monkeypatch):
    assert "另存为 .xlsx" in up.send(b"PK\x03\x04broken")["tables"][0]["error"]
    empty = io.BytesIO()
    with zipfile.ZipFile(empty, "w") as zf:
        zf.writestr("xl/workbook.xml", "<!DOCTYPE x><x/>")
    assert "另存为 .xlsx" in up.send(empty.getvalue())["tables"][0]["error"]
    assert "另存为 .xlsx" in up.send(b"old", "old.xls")["notes"][0]["note"]
    good = raw(book(a=ORDERS, b=ORDERS))
    monkeypatch.setattr(upload_excel, "MAX_SHEETS", 1)
    assert "工作表过多" in up.send(good)["tables"][0]["error"]
    monkeypatch.setattr(upload_excel, "MAX_UNPACKED", 10)
    assert "过大" in up.send(good)["tables"][0]["error"]


def test_sheets_whose_table_names_collide_are_reported(up):
    got = up.send(book(**{"a b": ORDERS, "a_b": ORDERS}))
    assert len(got["tables"]) == 1 and "重复" in got["notes"][0]["note"]


def test_text_forms_of_values():
    text = upload_excel._text
    assert [text(v, False) for v in (None, True, False, 129.0, 5, datetime.time(8, 0))] == ["", "TRUE", "FALSE", "129", "5", "08:00:00"]


def test_chart_sheets_are_ignored(up):
    wb = book(orders=ORDERS)
    chart = openpyxl.chart.BarChart()
    chart.add_data(openpyxl.chart.Reference(wb["orders"], min_col=4, min_row=1, max_row=3), titles_from_data=True)
    wb.create_chartsheet("chart").add_chart(chart)
    assert [t["table"] for t in up.send(wb)["tables"]] == ["shop_orders"]


def test_a_missing_reader_or_a_damaged_sheet_is_explained(up, monkeypatch):
    good = raw(book(s=ORDERS))
    monkeypatch.setattr(openpyxl, "load_workbook", lambda *a, **k: (_ for _ in ()).throw(KeyError("styles")))
    assert "另存为 .xlsx" in up.send(good)["tables"][0]["error"]
    monkeypatch.setitem(__import__("sys").modules, "openpyxl", None)
    assert "另存为 CSV" in up.send(good)["tables"][0]["error"]


def test_metrics_registered_from_the_command_line_are_asked_on_the_uploaded_tables(up, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_qa_db", lambda: str(tmp_path / "uploads.db"))
    up.send(book(orders=ORDERS, customers=CUSTOMERS))
    found = quick_build.registered_source(str(tmp_path / "uploads.db"), str(tmp_path))
    assert found == {"id": "uploads", "name": "上传数据库"}
    ir = quick_build.build(str(tmp_path / "uploads.db"), str(tmp_path / "built_shop.json"), "shop", source=found, metrics=[
        {"id": "shop.sales", "name": "Sales", "table": "shop_orders", "measure": {"col": "amount", "agg": "sum"},
         "time": {"col": "order_date", "grain": "month"}}])
    assert server._source_graph_path(ir) == str(tmp_path / "uploads.db")
    assert up.rows(server.fallback_plan("Sales by month", ir)["analyses"][0]["sql"]) == [("2026-01", 10.0), ("2026-02", 2.5)]
