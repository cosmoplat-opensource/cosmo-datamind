# -*- coding: utf-8 -*-
"""把上传的 .xlsx 读成表格行(DR-247)。每个可见工作表各成一张表,取值统一转成 CSV 那样的字符串,
列类型、多级表头和列名规则沿用 CSV 上传的同一套代码。

指标定义表和数据字典这两种说明性工作表不建表:它们由构建流程按资料读取。
"""
from __future__ import annotations

import datetime
import io
import re
import zipfile
import xml.etree.ElementTree as ET

__all__ = ["EXTENSIONS", "read_sheets"]

EXTENSIONS = (".xlsx", ".xlsm")
MAX_UNPACKED = 400 * 1024 * 1024
MAX_SHEETS = 50
_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
# 公式没有保存计算结果的单元格:有 <f>,后面没有取值。结果为空字符串的公式带 t="str",不算
_UNSAVED = re.compile(rb'<c(?![^>]*\bt="str")[^>]*><f(?:[^>]*/>|[^>]*>[^<]*</f>)(?:<v\s*/>|<v></v>)?</c>')
_DICTIONARY = {"table_name", "表名", "物理表名"}
_DICTIONARY_COLUMN = {"column_name", "字段名", "列名"}


def clean_name(text):
    return re.sub(r"[^A-Za-z0-9_一-鿿]", "_", text)[:40]


def _open(raw):
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, OSError, ValueError, EOFError):
        raise ValueError("无法读取这个 Excel 文件，请用 Excel 打开后另存为 .xlsx") from None
    if sum(i.file_size for i in zf.infolist()) > MAX_UNPACKED:
        zf.close()
        raise ValueError("Excel 文件解压后过大，请拆分后上传")
    return zf


def _visible_sheets(zf):
    try:
        xml = zf.read("xl/workbook.xml")
        if b"<!DOCTYPE" in xml:
            raise KeyError
        sheets = ET.fromstring(xml).iter(_NS + "sheet")
        return [s.get("name") or "" for s in sheets if (s.get("state") or "visible") == "visible"]
    except (KeyError, ET.ParseError, RuntimeError, zipfile.BadZipFile, NotImplementedError):
        raise ValueError("无法读取这个 Excel 文件，请用 Excel 打开后另存为 .xlsx") from None


def _names(stem, sheets):
    """工作表 → 表名。只有一个可见工作表时用文件名,否则为「文件名_工作表名」。"""
    if len(sheets) == 1:
        return {sheets[0]: clean_name(stem)}
    return {s: f"{clean_name(stem)}_{clean_name(s)}" for s in sheets}


def _text(value, date_only):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        return format(value, ".15g")             # Excel 的有效位数是 15 位
    if isinstance(value, datetime.datetime):
        return value.strftime("%Y-%m-%d" if date_only else "%Y-%m-%d %H:%M:%S")
    return str(value)


def _rows(ws):
    """→ (字符串行, 出错单元格数)。去掉全空的行和列;一列日期都没有时分秒时只写日期。"""
    errors, grid = 0, []
    for cells in ws.iter_rows():
        row = []
        for c in cells:
            bad = c.value is not None and c.data_type == "e"
            errors += bad
            blank = bad or (isinstance(c.value, str) and not c.value.strip())
            row.append(None if blank else c.value)
        if any(v is not None for v in row):
            grid.append(row)
    width = max((len(r) for r in grid), default=0)
    grid = [r + [None] * (width - len(r)) for r in grid]
    out = []
    for column in zip(*grid):
        if all(v is None for v in column):
            continue
        dates = [v for v in column if isinstance(v, datetime.datetime)]
        date_only = all(v.time() == datetime.time() for v in dates)
        out.append([_text(v, date_only) for v in column])
    return [list(r) for r in zip(*out)], errors


def _drop_titles(rows):
    """表头上方只有第一格有字的行是标题,不是表头。→ (其余行, 去掉的行数)"""
    n = 0
    while n < len(rows) - 2 and len(rows[n]) > 1 and rows[n][0] and not any(rows[n][1:]):
        n += 1
    return rows[n:], n


def _is_reference(header, is_glossary):
    cells = {h.strip().lower() for h in header}
    return bool(cells & _DICTIONARY and cells & _DICTIONARY_COLUMN) or is_glossary(header)


def read_sheets(filename, raw, is_glossary=lambda header: False):
    """→ [{"sheet", "table", "rows", "title_rows", "errors"} 或 {"sheet", "skip": 原因}]。
    整个文件读不出时抛 ValueError。"""
    with _open(raw) as zf:
        sheets = _visible_sheets(zf)
        for info in zf.infolist():
            if info.filename.startswith("xl/worksheets/") and info.filename.endswith(".xml") and _UNSAVED.search(zf.read(info)):
                raise ValueError("文件里有公式没有保存计算结果，请用 Excel 打开并保存后重传")
    if len(sheets) > MAX_SHEETS:
        raise ValueError(f"工作表过多({len(sheets)} 个)，最多 {MAX_SHEETS} 个，请拆分后上传")
    try:
        import openpyxl
    except ImportError:
        raise ValueError("服务端没有安装 openpyxl，读不了 Excel，请另存为 CSV 上传") from None
    try:
        book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception:
        raise ValueError("无法读取这个 Excel 文件，请用 Excel 打开后另存为 .xlsx") from None
    names, out, used = _names(filename.rsplit(".", 1)[0], sheets), [], set()
    try:
        for sheet in sheets:
            ws = book[sheet]
            if not hasattr(ws, "iter_rows"):
                continue                                     # 图表工作表没有单元格
            ws.reset_dimensions()                            # 有些导出工具写的数据范围不对
            rows, errors = _rows(ws)
            rows, titles = _drop_titles(rows)
            table = names[sheet]
            if len(rows) < 2:
                out.append({"sheet": sheet, "skip": "没有数据"})
            elif _is_reference(rows[0], is_glossary):
                out.append({"sheet": sheet, "skip": "是说明资料，构建时按资料读取"})
            elif table.casefold() in used:
                out.append({"sheet": sheet, "skip": "表名与同一文件的另一个工作表重复，请改名后重传"})
            else:
                used.add(table.casefold())
                out.append({"sheet": sheet, "table": table, "rows": rows, "title_rows": titles, "errors": errors})
    finally:
        book.close()
    return out
