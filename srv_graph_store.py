#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图谱文件的读取(DR-259):编号校验、原始快照与有效版本。"""
import contextvars
import os
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import content_quality
import sample_locale
from graph_view import _safe_fname
from runtime_settings import configured_path
from srv_context import WORK, confine
from srv_state import _read_record, _ReadProblem

_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_graph_store


def configure_graph_store(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


PLATFORM = configured_path("DATAMIND_ENGINE_DIR")
# ── IR 加载(本体图谱源:示例数据本体 / 应用本体 / 构建产物)──
IR_SOURCES = {
    # 只认 workdir 里的权威副本。/tmp 人人可写,从那里读图谱等于让本机任何用户替换本体内容
    "demo": {"name": sample_locale.name("示例企业数据本体(数据驱动)"), "paths": [os.path.join(WORK, "demo_ir.json")]},
    "app":  {"name": sample_locale.name("示例应用本体(概念+流程)"), "paths": [os.path.join(WORK, "app_ontology_ir.json")]},
    "cq":   {"name": "生产制造本体(上游引擎构建)", "paths": [os.path.join(PLATFORM, "web", "ontology-data.js")]},
}
_GKEY = re.compile(r"^[A-Za-z0-9_.\-]+$")


def _bad_gkey(key):
    """图谱键合法性:仅字母数字下划线点连字符,且不含 '..' —— 防 forged_../.. 之类路径穿越读/写任意文件"""
    return (not isinstance(key, str)) or (not _GKEY.match(key)) or (".." in key)


def _load_ir_original(key):
    if _bad_gkey(key): return None
    for path in _graph_files(key):
        raw = _read_record(path, "图谱快照")
        if raw is None:
            continue
        if not isinstance(raw, dict) or "objects" not in raw or any(
            not isinstance(raw.get(section, []), list)
            or any(not isinstance(item, dict) for item in raw.get(section, []))
            for section in ("objects", "relations", "links")
        ):
            raise _ReadProblem("图谱快照结构错误，请检查对象与关系列表", 422)
        return content_quality.sanitize_ir(raw) if key.startswith("built_") else raw
    return None


def load_ir(key):
    import asset_lifecycle
    fixed=asset_lifecycle.effective(_host.QA_HOST,key)
    return fixed if fixed is not None else _load_ir_original(key)


# DR-140 配对回放:{图谱键: 编辑条数}。设置后,本上下文里读到的这些图谱只回放前 n 条编辑,即反馈时的版本。
_IR_PIN = contextvars.ContextVar("ir_pin", default=None)


def _pinned(key):
    pin = _IR_PIN.get()
    return bool(pin) and key in pin  # type: ignore[operator]


# 铸造产物落盘位置。历史上写在上游引擎目录下,独立运行(引擎目录不存在或只读)时
# forge 会以 500 裸栈失败 —— 而独立运行正是本仓的默认形态。改为:装了引擎仍写引擎目录
# (老产物原地可用),否则写自己的 workdir。读取始终并两处,升级不丢已铸本体。
_FORGED_ENGINE = os.path.join(PLATFORM, "data", "forged")
FORGED_DIR = _FORGED_ENGINE if os.path.isdir(PLATFORM) else os.path.join(WORK, "forged")


def _forged_dirs():
    """读取时要看的目录:当前写入目录 + 引擎目录(去重,只保留真实存在的)"""
    out = []
    for d in (FORGED_DIR, os.path.join(WORK, "forged"), _FORGED_ENGINE):
        if d not in out and os.path.isdir(d): out.append(d)
    return out


def _forged_files():
    """按读取优先级列出图谱副本，同一标识只取第一份。"""
    files: dict = {}
    for directory in _forged_dirs():
        for path in sorted(Path(directory).glob("*.json")):
            if not _bad_gkey(path.stem) and not path.is_symlink():
                files.setdefault(path.stem, str(path))
    return files


def _forged_path(fid):
    """按 fid 找已存在的产物;都不存在时返回当前写入目录下的路径(供新建)。
    fid 经 _safe_fname 裁为单组件并过 _confined,杜绝穿越(纵深防御)。"""
    fid = _safe_fname(fid)
    for d in _forged_dirs():
        p = confine(d, fid + ".json")
        if os.path.exists(p): return p
    return confine(FORGED_DIR, fid + ".json")


def _graph_files(key):
    if key.startswith("built_"):
        return [confine(WORK, key + ".json")]
    if key.startswith("forged_"):
        return [_forged_path(key[7:])]
    return list(IR_SOURCES.get(key, {}).get("paths", []))
