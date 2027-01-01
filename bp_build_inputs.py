#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建资料接口(DR-259):上传文件建表、删除资料、构建前检查、默认值和参照标准。"""
import glob
import os
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from flask import Blueprint, jsonify, request

import build_prep
import build_references
import sample_locale
import upload_excel
from build_evidence import LONG_DOC_CAP, _glossary_columns, _read_asset_text
from srv_connections import _api_bound_tables, _find_conn, _load_conns, _resolve_src, _sqlite_tables
from srv_context import _WRITE_LOCK, UPLOAD_DB, WORK, _atomic_bytes, confine
from graph_view import _safe_fname
from srv_state import _load_json, _quote_ident, _sql_error_text

bp_build_inputs = Blueprint("build_inputs", __name__)
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_build_inputs


def configure_build_inputs(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


# ── 本体构建(上传多源数据 / 指向数据库 → 调技能)──
def _upload_table_name(filename):
    """文件名 → 表名。保留中文,其余符号逐个换成下划线:纯英文文件名的表名与此前完全一致,
    中文文件名不再变成一串下划线(「订单 表(1)」→ 订单_表_1_)。"""
    return re.sub(r"[^A-Za-z0-9_一-鿿]", "_", filename.rsplit(".", 1)[0])[:40]


def _upload_table_name_legacy(filename):
    """此前的规则(中文也换成下划线)。只用于删除资料时清掉按旧规则建的表。"""
    return re.sub(r"[^A-Za-z0-9_]", "_", filename.rsplit(".", 1)[0])[:40]


def _excel_tables_file():
    return os.path.join(WORK, "upload_excel.json")


def _excel_tables():
    """Excel 文件名 → 由它建的表。工作表可能不建表(说明资料、空表),升级前传的文件也没有建过表,所以要记下来。"""
    got = _load_json(_excel_tables_file())
    return got if isinstance(got, dict) else {}


def _file_tables(path):
    """一份已上传的文件建了哪些表。"""
    fn = os.path.basename(path)[8:]
    if fn.lower().endswith((".csv", ".tsv")):
        return [_upload_table_name(fn)]
    return list(_excel_tables().get(fn) or [])


def _uploaded_tables(files):
    return {t.casefold() for p in files for t in _file_tables(p)}


def _decode_upload(raw):
    """→ (文本, 编码名)。先按 UTF-8(含 BOM),不行再按 GB18030(覆盖 GBK/GB2312,国内导出文件常见)。"""
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc), ("utf-8" if enc == "utf-8-sig" else enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("无法识别文件编码(支持 UTF-8 与 GBK/GB18030),请另存为 UTF-8 后重传")


def _sniff_delimiter(text, default=","):
    """分隔符:按 CSV 规则(引号内的分隔符不算)解析前几行,列数一致且多于一列的分隔符胜出,默认分隔符优先。
    不能只看表头里有没有默认分隔符:带引号的列名(如 "Location, City")里的逗号不是列边界。"""
    import csv as _csv
    import io
    lines = [ln for ln in text.splitlines()[:20] if ln.strip()]
    if not lines:
        return default

    def consistent(cand):
        widths = {len(r) for r in _csv.reader(io.StringIO("\n".join(lines)), delimiter=cand)}
        return len(widths) == 1 and widths.pop() > 1

    for cand in (default, ",", ";", "\t", "|"):
        if cand in lines[0] and consistent(cand):
            return cand
    return default


_INT_RE, _REAL_RE = re.compile(r"-?(0|[1-9]\d{0,17})\Z"), re.compile(r"-?(0|[1-9]\d*)\.\d+\Z|-?(0|[1-9]\d*)(\.\d+)?[eE][-+]?\d+\Z")


def _column_types(rows, width):
    """逐列判型:非空值全是整数 → INTEGER;全是数值 → REAL;否则 TEXT。
    带前导零的编码(007)、超长数字串(证件号)、空列一律保持 TEXT,不改变原值。"""
    types = []
    for i in range(width):
        vals = [r[i].strip() for r in rows if r[i].strip()]
        if vals and all(_INT_RE.match(v) for v in vals):
            types.append("INTEGER")
        elif vals and all(_INT_RE.match(v) or _REAL_RE.match(v) for v in vals):
            types.append("REAL")
        else:
            types.append("TEXT")
    return types


def _upload_error(exc):
    """上传失败的说明:本服务自己抛出的校验说明原样给用户;数据库和文件系统的报错去掉路径或换成固定说明。"""
    return str(exc)[:80] if isinstance(exc, ValueError) else _sql_error_text(exc, 80)


def _parse_upload_table(fn, raw):
    """把一份 CSV/TSV 解析成待写入的表(列名、列类型、各行取值,以及多级表头展开出的长表)。
    只做计算、不碰数据库和磁盘,所以可以在全局写锁之外执行。"""
    import csv as _csv
    import io
    txt, encoding = _decode_upload(raw)
    delimiter = _sniff_delimiter(txt, "\t" if fn.lower().endswith(".tsv") else ",")
    rows = list(_csv.reader(io.StringIO(txt), delimiter=delimiter))
    if len(rows) < 2 or not rows[0]:
        raise ValueError("CSV/TSV 需要表头和至少一行数据")
    info = {"encoding": encoding} if encoding != "utf-8" else {}
    if delimiter not in (",", "\t") or (delimiter == "\t" and not fn.lower().endswith(".tsv")):
        info["delimiter"] = delimiter
    return _table_from_rows(_upload_table_name(fn), rows, info)


def _parse_upload_excel(fn, raw):
    """一份 Excel → (各工作表解析成的表, 没有建表的说明, 出错的工作表)。"""
    tables, notes, failed = [], [], []
    for item in upload_excel.read_sheets(fn, raw, lambda header: {"name", "desc"} <= set(_glossary_columns(header))
                                         or {"name", "formula"} <= set(_glossary_columns(header))):
        label = f"{fn} · {item['sheet']}"
        if item.get("skip"):
            notes.append({"file": fn, "sheet": item["sheet"], "note": f"工作表“{item['sheet']}”没有建表：{item['skip']}"})
            continue
        info = {"sheet": item["sheet"]}
        if item["title_rows"]: info["title_rows"] = item["title_rows"]
        if item["errors"]: info["error_cells"] = item["errors"]
        try:
            tables.append(_table_from_rows(item["table"], item["rows"], info))
        except ValueError as e:
            failed.append({"table": label, "error": _upload_error(e)})
    return tables, notes, failed


def _table_from_rows(table, rows, info):
    # DR-135 多级表头:合并单元格导出的两三行表头展开成一行列名;上层是期间时另存一张长表
    import header_parse
    _hp = header_parse.parse(rows)
    if _hp["header_rows"] > 1:
        rows = [_hp["columns"]] + _hp["data"]
    hdr = [re.sub(r"[^A-Za-z0-9_一-鿿]", "_", h) or f"c{i}" for i, h in enumerate(rows[0])]
    if len({h.casefold() for h in hdr}) != len(hdr):
        raise ValueError("列名重复或清洗后冲突，请修改表头")
    if len(hdr) > 1000:
        raise ValueError(f"列数过多({len(hdr)} 列),单表最多 1000 列,请拆分后上传")
    if any(len(row) != len(hdr) for row in rows[1:]):
        raise ValueError("数据行列数与表头不一致，请检查文件")
    types = _column_types(rows[1:], len(hdr))
    # 数值列里的空串存成 NULL(否则一格空值就让整列按文本比较);文本列原样保留
    data = [[(v.strip() or None) if ty != "TEXT" else v for v, ty in zip(row, types)] for row in rows[1:]]
    long = None
    lhdr = [re.sub(r"[^A-Za-z0-9_一-鿿]", "_", h) or f"c{i}"
            for i, h in enumerate((_hp["long"] or {}).get("columns") or [])]
    if _hp["long"] and len({h.casefold() for h in lhdr}) == len(lhdr):
        lrows = _hp["long"]["rows"]
        ltypes = _column_types(lrows, len(lhdr)) if lrows else ["TEXT"] * len(lhdr)
        long = (lhdr, ltypes, [[(v.strip() or None) if ty != "TEXT" else v for v, ty in zip(r, ltypes)] for r in lrows])
    return {"table": table, "hdr": hdr, "types": types, "data": data, "long": long,
            "header_rows": _hp["header_rows"], "info": info}


def _write_upload_table(con, parsed, claimed):
    """在调用方的事务里重建一张上传表(及长表),返回给界面的说明。claimed 是其他资料和 API 源占用的表名。"""
    def create(name, hdr, types, rows):
        con.execute(f"CREATE TABLE {_quote_ident(name)} ({', '.join(_quote_ident(h) + ' ' + ty for h, ty in zip(hdr, types))})")
        con.executemany(f"INSERT INTO {_quote_ident(name)} VALUES ({','.join('?' * len(hdr))})", rows)
    t = parsed["table"]
    con.execute(f"DROP TABLE IF EXISTS {_quote_ident(t)}")
    create(t, parsed["hdr"], parsed["types"], parsed["data"])
    info = {"table": t, "rows": len(parsed["data"])}
    if parsed["header_rows"] > 1:
        info["header_rows"] = parsed["header_rows"]
    if (t + "_long").casefold() not in claimed:           # 重新上传后不再是多级表头时,旧的长表一并删除
        con.execute(f"DROP TABLE IF EXISTS {_quote_ident(t + '_long')}")
        if parsed["long"]:
            create(t + "_long", *parsed["long"])
            info["long_table"] = t + "_long"
    return {**info, **parsed["info"]}


@bp_build_inputs.post("/api/build/upload")
def build_upload():
    """上传 CSV/TSV/Excel → 入 uploads.db 成表(Excel 每个工作表一张);其余文件存档供技能读取"""
    os.makedirs(os.path.dirname(UPLOAD_DB), exist_ok=True)
    saved, tables, notes = [], [], []
    # 先在锁外把文件读完、解析并判好列类型:一个 25 MB 的 CSV 要算好几秒,
    # 原先全程占着全局写锁,期间所有保存类操作(编辑、反馈、连接登记)都被堵住。
    pending = []
    for f in request.files.getlist("files"):
        fn = _safe_fname(f.filename or "file"); raw = f.read()
        path = confine(WORK, "uploads_" + fn)           # 落盘前再裁一次:上传文件名永远不可信
        excel = fn.lower().endswith(upload_excel.EXTENSIONS)
        parsed, said, failed = [], [], []
        try:
            if excel:
                parsed, said, failed = _parse_upload_excel(fn, raw)
            elif fn.lower().endswith((".csv", ".tsv")):
                parsed = [_parse_upload_table(fn, raw)]
            else:
                hint = "请另存为 .xlsx 后重传" if fn.lower().endswith(".xls") else "只有 CSV、TSV 和 Excel 会建表"
                said = [{"file": fn, "note": f"已存档，未解析为表（{hint}）"}]
        except Exception as e:                              # noqa: BLE001
            failed = [{"table": fn, "error": _upload_error(e)}]
        notes += said
        pending.append((fn, raw, path, parsed, failed, bool(parsed or excel or not failed)))   # 读不出的 CSV 不留档;Excel 另作资料使用,照常存档
    with _WRITE_LOCK:                                     # 只在写库、落盘和登记时持锁,避免 uploads.db "database is locked"
        api_tables = _api_bound_tables(_load_conns())
        con = sqlite3.connect(UPLOAD_DB)                  # 置于 with 内:connect 抛错也由上下文管理器释放锁
        try:
            for fn, raw, path, parsed, failed, keep in pending:
                tables += failed
                if not keep:
                    continue
                previous, wrote_file, made, registry = None, False, [], _excel_tables()
                try:
                    others = _uploaded_tables(p for p in glob.glob(os.path.join(WORK, "uploads_*")) if os.path.abspath(p) != path)
                    claimed = others | api_tables
                    old = {t.casefold() for t in _file_tables(path)} if os.path.isfile(path) else set()
                    existing = {n.casefold(): n for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    for one in parsed:
                        key = one["table"].casefold()
                        if key in others:
                            raise ValueError("文件名与另一资料的表名冲突，请更换文件名")
                        if key in api_tables or (key in existing and key not in old):
                            raise ValueError("目标表已存在且不属于同名上传资料，请更换文件名")
                    if os.path.exists(path):
                        with open(path, "rb") as fh:
                            previous = fh.read()
                    # Explicit BEGIN keeps DROP/CREATE transactional too.
                    con.execute("BEGIN")
                    for gone in {n for t in old for n in (t, t + "_long")} - claimed:      # 上一版有、这一版没有的工作表
                        if gone in existing:
                            con.execute(f"DROP TABLE {_quote_ident(existing[gone])}")
                    made = [_write_upload_table(con, one, claimed) for one in parsed]
                    _atomic_bytes(path, raw)
                    wrote_file = True
                    if parsed and fn.lower().endswith(upload_excel.EXTENSIONS) or fn in registry:
                        _host.atomic_json(_excel_tables_file(), {**registry, fn: [one["table"] for one in parsed]})
                    con.commit()
                    saved.append(fn)
                    tables += made
                except Exception as e:                       # noqa: BLE001
                    con.rollback()
                    if wrote_file:
                        if previous is None:
                            os.remove(path)
                        else:
                            _atomic_bytes(path, previous)
                        if _excel_tables() != registry:
                            _host.atomic_json(_excel_tables_file(), registry)
                    tables.append({"table": fn, "error": _upload_error(e)})
        finally:
            con.close()
    out = {"saved": saved, "tables": tables}
    if notes: out["notes"] = notes
    return jsonify(out)


@bp_build_inputs.post("/api/build/asset/delete")
def build_asset_delete():
    """删除已上传的辅助资料。

    上传是双落点的：文件存 WORK/uploads_<名>，CSV/TSV 另按同名规则物化为
    uploads.db 里的表。删除必须两处同步，否则「资料已删、表还在」会让
    构建继续引用一份界面上已不存在的证据。文件名沿用上传时的裁剪规则
    （_safe_fname + _confined），穿越形态在此路径上同样不可达。"""
    body = request.json or {}
    fn = str(body.get("name") or "").strip()
    if not fn or "\x00" in fn or fn != _safe_fname(fn):
        return jsonify({"error": "文件名缺失或不合法"}), 400
    path = confine(WORK, "uploads_" + fn)
    if not os.path.exists(path):
        return jsonify({"error": "文件不存在或已删除"}), 404
    dropped = ""
    with _WRITE_LOCK:
        own, registry = _file_tables(path), _excel_tables()
        os.remove(path)
        if registry.pop(fn, None) is not None:
            _host.atomic_json(_excel_tables_file(), registry)
        if own and os.path.exists(UPLOAD_DB):
            try:
                con = sqlite3.connect(UPLOAD_DB)
                try:
                    api_tables = _api_bound_tables(_load_conns())
                    file_tables = _uploaded_tables(glob.glob(os.path.join(WORK, "uploads_*")))
                    candidates = [n for t in own for n in (t, t + "_long")]
                    if not fn.lower().endswith(upload_excel.EXTENSIONS):
                        candidates.append(_upload_table_name_legacy(fn))
                    removable = {name.casefold() for name in candidates} - api_tables - file_tables
                    # DDL 标识符取自库内目录。文件名只决定哪些既有表属于要删除的资料。
                    names = con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                    for (name,) in names:
                        if name.casefold() in removable:
                            con.execute(f"DROP TABLE {_quote_ident(name)}")
                    con.commit()
                    dropped = "、".join(t for t in own if t.casefold() in removable)
                finally:
                    con.close()
            except Exception:
                pass                     # 表清理失败不阻断文件删除，前端以返回值区分
    return jsonify({"ok": True, "removed": fn, "dropped_table": dropped})


def _prep_texts():
    """上传资料全文(文本类),供检查计算资料覆盖与漂移。"""
    out = []
    for p in sorted(glob.glob(os.path.join(WORK, "uploads_*")))[:40]:
        fn = os.path.basename(p)[8:]
        txt = _read_asset_text(fn, cap=LONG_DOC_CAP)
        if txt.strip():
            out.append((fn, txt))
    return out


@bp_build_inputs.post("/api/build/prep")
def build_prep_check():
    """构建前检查:数据源概况、建模规律识别、资料覆盖、能源/碳排放参照建议、分轮计划。只读、不调模型。"""
    body = request.json or {}
    src = str(body.get("source") or "demo")
    try:
        max_tables = min(80, max(10, int(body.get("max_tables") or 45)))
    except (TypeError, ValueError):
        return jsonify({"error": "max_tables 须为整数"}), 400
    db, name = _resolve_src(src)
    if not db:
        conn = _find_conn(src)
        hint = ("该数据源是外部库,请先点「只读抽样」导入本地后再检查"
                if conn and conn.get("kind") not in ("sqlite", "api") else "数据源不可用")
        return jsonify({"error": hint, "external": bool(conn and conn.get("kind") not in ("sqlite", "api"))}), 400
    if not _sqlite_tables(db):
        return jsonify({"error": f"「{name}」没有可读的表"}), 400
    rep = build_prep.check(db, _prep_texts(), max_tables=max_tables)
    rep["source"] = {"id": src, "name": name}
    return jsonify(rep)


@bp_build_inputs.get("/api/build/defaults")
def build_defaults():
    """本体构建页各表单的可用默认参数(前端预填,可改):均指向本机真实可用资源"""
    return jsonify({
        "sqlite_path": os.path.abspath(_host.active_db()),                       # 示例库绝对路径(填入即可校验通过)
        "conn_name": "示例制造数据库",
        "build_name": "示例企业本体" if sample_locale.is_sample(_host.active_db()) else f"{Path(_host.active_db()).stem}本体",
        "build_query": "从当前数据库识别对象、事件与关系，构建附有数据证据且可人工复核的本体",
        "default_skill": "ontology-semi-auto",                      # 本仓自带,无上游引擎也真实可用
        "ext": {"kind": "hive", "host": "<hive-host>", "port": "10000", "db": "default"},
    })


@bp_build_inputs.get("/api/build/references")
def build_reference_catalog():
    """半自动构建可选的行业参照与本体标准目录。"""
    response = jsonify(build_references.catalog())
    response.headers["Cache-Control"] = "no-store"
    return response
