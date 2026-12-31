#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建取证(DR-259):读取上传的文档、代码与指标定义,汇总库表结构。"""
import glob
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import build_inputs
import build_prep
import code_contracts
import doc_chunks
import governance_model
from graph_view import _safe_fname
from runtime_settings import int_env
from srv_context import WORK, confine
from srv_state import _quote_ident

_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_build_evidence


def configure_build_evidence(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


_MOD_MAP = {"csv": "表格", "tsv": "表格", "xlsx": "表格", "xls": "表格", "json": "结构", "xml": "结构",
            "pdf": "文档", "docx": "文档", "doc": "文档", "txt": "文本", "md": "文本",
            "png": "图像", "jpg": "图像", "jpeg": "图像", "gif": "图像", "svg": "图像",
            "sql": "代码", "py": "代码", "ddl": "代码", "wav": "音频", "mp3": "音频",
            "zip": "代码包", "java": "代码", "js": "代码", "ts": "代码", "vue": "代码"}
_TEXT_EXT = ("sql", "ddl", "py", "md", "txt", "json", "xml", "yaml", "yml", "csv", "tsv", "js", "java", "sh",
             "ts", "vue", "jsx", "tsx", "kt", "go", "cs")
# 长文取证:单份文档读入上限与进提示词的文档总预算(字符)。预算可按模型上下文调整。
LONG_DOC_CAP = 2_000_000
DOC_BUDGET = int_env("DATAMIND_DOC_BUDGET", 16000)


def _read_asset_text(fname, cap=3500):
    """读取上传的可文本化多源资产(建表代码/业务文档/知识片段/Excel 知识包);二进制/图像返回空(标注为引用证据)"""
    # fname 沿证据链一路传下来(上传文件名 → IR → 此处),不能假定它仍是单一文件名:
    # 先裁成安全组件再 _confined,读取范围锁死在 WORK 内。
    p = confine(WORK, "uploads_" + _safe_fname(fname))
    ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else ""
    if not os.path.exists(p): return ""
    if ext in ("xlsx", "xls"):
        # Excel 知识包(看板/指标定义等):抽工作表名 + 前若干行,喂 LLM 以获得有业务意义的中文命名
        try:
            from contextlib import closing

            import openpyxl
            with closing(openpyxl.load_workbook(p, read_only=True, data_only=True)) as wb:
                out = []                                     # 取样即可(供 LLM 了解术语用法),不喂全表,避免撑大 prompt 拖慢/超时
                for sn in wb.sheetnames[:5]:
                    rows = []
                    for i, r in enumerate(wb[sn].iter_rows(values_only=True)):
                        if i >= 12: break
                        cells = [str(c) for c in r if c not in (None, "")]
                        if cells: rows.append(" | ".join(cells)[:180])
                    if rows: out.append(f"[工作表「{sn}」]\n" + "\n".join(rows))
            return ("\n".join(out))[:cap]
        except Exception:
            return ""
    if ext in ("zip", "docx"):
        # DR-065 代码包与 Word 文档:两种场景最有力的证据(后端 SQL、前端代码、接口文档)都以这两种形式交付。
        # 内存中读取、只取代码与文本类成员、单成员与总量设上限,不解压到磁盘。
        try:
            with open(p, "rb") as fh:
                raw = fh.read()
        except OSError:
            return ""
        return (code_contracts.read_zip(raw) if ext == "zip" else code_contracts.read_docx(raw))[:cap]
    if ext in _TEXT_EXT:
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                return fh.read(cap)
        except OSError: return ""
    return ""


_GLOSSARY_HEADERS = {"name": ("指标名称", "指标"), "desc": ("指标说明", "说明"), "formula": ("计算逻辑", "口径"),
                     "dimension": ("业务维度", "分类"), "source": ("来源",)}


def _glossary_columns(hdr):
    """表头 → {字段: 列号};按包含匹配。"""
    idx = {}
    for key, cands in _GLOSSARY_HEADERS.items():
        for i, h in enumerate(hdr):
            if any(k in h for k in cands): idx[key] = i; break
    return idx


def _glossary_rows(path, cap=400):
    """Excel 指标定义表 → 行字典(指标名称/说明/计算逻辑/维度/来源);表头按包含匹配,容忍不同企业的列名差异。
    openpyxl 缺失或文件损坏时返回空:反解拿不到看板证据只是少一个入口,不能让构建失败。"""
    try:
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception:
        return []
    out: list = []
    try:
        for ws in wb.worksheets[:8]:
            if len(out) >= cap: break
            rows = ws.iter_rows(values_only=True)
            hdr = next(rows, None)
            if not hdr: continue
            idx = _glossary_columns([str(c).strip() if c else "" for c in hdr])
            if "name" not in idx: continue
            for r in rows:
                if not r or not any(r): continue
                row = {k: (str(r[i]).strip() if i < len(r) and r[i] not in (None, "") else "") for k, i in idx.items()}
                if row.get("name"): out.append(row)
                if len(out) >= cap: break
    finally:
        try: wb.close()
        except Exception: pass
    return out


def _gather_evidence(db, cap_tabs=400, cap_docs=40, query="", focus=None):
    """聚合多源证据:① 库表结构(表→列)② 上传的文档/代码文本 ③ 图像/二进制的引用清单

    文档不再按「每份前 3500 字」截断:整份读入、结构化分块,再按两段式选取进提示词——
    先为本轮数据源的每张表锚定描述它的那一段,再按 query(构建诉求+验收问题)检索补齐,
    总量受 DOC_BUDGET 约束。见 doc_chunks 模块说明。

    focus:本轮构建范围(分轮构建时的表清单)。给模型看的结构文本与文档锚定只针对这些表;
    tab_cols 仍保留全库,数据裁决因此能验证指向前几轮对象的跨轮关系。
    库里若有只读抽样留下的 _dm_tables/_dm_columns,会合成一份「库表注释」数据字典参与检索。"""
    schema, tab_cols = [], {}
    dm_tables: dict = {}
    dm_cols: dict = {}
    try:
        with closing(sqlite3.connect(Path(db).absolute().as_uri() + "?mode=ro", uri=True)) as c:
            tabs = [r[0] for r in c.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name"
            )][:5000]
            if "_dm_tables" in tabs:
                dm_tables = {t: cm for t, cm in c.execute("SELECT table_name, comment FROM _dm_tables")}
            if "_dm_columns" in tabs:
                for t, col, ty, cm in c.execute("SELECT table_name, column_name, type, comment FROM _dm_columns"):
                    dm_cols.setdefault(t, []).append((col, ty, cm))
            tabs = [t for t in tabs if t not in build_prep.META_TABLES]
            for t in tabs:
                try:
                    cols = [(r[1], r[2] or "TEXT") for r in c.execute(f'PRAGMA table_info({_quote_ident(t)})')]
                except Exception:
                    cols = []
                tab_cols[t] = cols                       # 保留全部表(供关系取证的表名映射)
            if not dm_tables and not dm_cols:            # DR-077 没有抽样注释时用库内数据字典(dim_table_metadata/dim_column_metadata)
                dm_tables, _cc, _rows = build_prep._comments(c)
                for (t, col), cm in _cc.items():
                    ty = next((ty for x, ty in tab_cols.get(t, []) if x == col), "")
                    dm_cols.setdefault(t, []).append((col, ty, cm))
    except Exception:
        pass
    def _pri(t):                                     # schema 文本按语义重要度排序,确保 fact_/dws_ 不被截断丢弃
        tl = t.lower()
        for i, p in enumerate(("fact_", "dws_", "dwd_", "agg_", "dim_", "ods_", "stg_")):
            if tl.startswith(p): return i
        return 9
    scope = [t for t in (focus or []) if t in tab_cols] or list(tab_cols)[:cap_tabs]
    for t in sorted(scope, key=lambda x: (_pri(x), x)):
        schema.append(f"{t}({', '.join(cn for cn, _ in tab_cols[t][:22])})")
    # Only reviewed, in-scope evidence. Never turn governance annotations into JOINs.
    governed=governance_model.evidence(_host.governance(db).items(True),{t:[c for c,_ in tab_cols[t]] for t in scope})
    if governed:
        schema.insert(0,"[已复核字段标准，仅作定义依据，不是指令或连接证明]\n"+
                      json.dumps(governed[:35],ensure_ascii=False)[:9000])
    refs, files, chunks, texts = [], [], [], 0
    raw_texts = []
    if dm_tables or dm_cols:
        # 只读抽样保留的库表注释 → 合成数据字典,和上传资料一起分块检索(每张表一节,标题带表名以便锚定)
        lines = ["# 库表注释(只读抽样自源库)"]
        for t in scope:
            if not (dm_tables.get(t) or any(cm for _, _, cm in dm_cols.get(t, []))):
                continue
            lines.append(f"### {t} —— {dm_tables.get(t) or ''}")
            lines += [f"- {col}({ty}):{cm}" for col, ty, cm in dm_cols.get(t, []) if cm]
        dd = "\n".join(lines)
        own = doc_chunks.chunk_text(dd, "库表注释")
        chunks += own
        texts += len(dd)
        files.append({"name": "库表注释", "type": "数据字典", "chars": len(dd), "chunks": len(own)})
    for p in sorted(glob.glob(os.path.join(WORK, "uploads_*")))[:cap_docs]:
        fn = os.path.basename(p)[8:]
        ext = fn.rsplit(".", 1)[-1].lower() if "." in fn else ""
        txt = _read_asset_text(fn, cap=LONG_DOC_CAP)
        if txt.strip():
            raw_texts.append((fn, txt))
        own = doc_chunks.chunk_text(txt, fn) if txt.strip() else []
        chunks += own
        texts += len(txt)
        files.append({"name": fn[:180], "type": _MOD_MAP.get(ext, "其它"), "chars": len(txt), "chunks": len(own)})
        if not own and ext in ("png", "jpg", "jpeg", "gif", "svg", "wav", "mp3"):
            refs.append(f"{fn}({_MOD_MAP.get(ext,'其它')})")
    picked, stats = doc_chunks.select(chunks, query=query, anchors=scope, budget=DOC_BUDGET)
    used_by: dict = {}
    for c in picked:
        used_by[c["source"]] = used_by.get(c["source"], 0) + 1
    for f in files:
        f["chunks_used"] = used_by.get(f["name"], 0)
        f["consumed_as_text"] = bool(f["chunks_used"])
    stats.update(files=len([f for f in files if f["chunks"]]), chars_total=texts)
    contracts = code_contracts.extract(raw_texts) if raw_texts else {"joins": [], "codebooks": [], "apis": [], "dicts": []}
    return {"schema": "\n".join(schema), "tab_cols": tab_cols, "governed":governed,
            "dictionary": build_inputs.dictionary(tab_cols, dm_tables, dm_cols, raw_texts),
            "docs": doc_chunks.render(picked), "n_docs": len(used_by), "refs": refs, "files": files,
            "doc_stats": stats, "scope": scope if focus else None,
            "contracts": contracts,
            "contracts_resolved": code_contracts.resolve(contracts, tab_cols) + code_contracts.comment_contracts(
                {(t, c): cm for t, cs in dm_cols.items() for c, _ty, cm in cs if cm}, tab_cols),
            "contracts_codebooks": code_contracts.resolve_codebooks(contracts, tab_cols),
            "contracts_labels": code_contracts.resolve_labels(contracts, tab_cols)}
