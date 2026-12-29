"""把内置中文示例生成一份英文副本。译文都在 examples/sample_en.json,数值和主键不变。"""

from __future__ import annotations

import filecmp
import functools
import hashlib
import json
import logging
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

HERE = Path(__file__).resolve().parent
SAMPLE_DB = HERE / "examples" / "demo_metrics.db"
SEEDS = HERE / "workdir"
TRANSLATION = HERE / "examples" / "sample_en.json"
_LOG = logging.getLogger("datamind")
_CJK = re.compile(r"[\u3400-\u9fff]")
_COMMENT = re.compile(r"/\*.*?\*/|--[^\n]*", re.S)
_LABELLED = ("cn", "definition", "example", "counterExample")


def has_chinese(value):
    return isinstance(value, str) and bool(_CJK.search(value))


class Translator:
    """先查整句,再按模式拆开逐段翻译。查不到的原样返回,由单元测试保证示例里没有漏译。"""

    def __init__(self, table):
        self.tables = table["tables"]
        self.columns = table["columns"]
        self.words = table["words"]
        self.concepts = table["concepts"]
        self.files = table["files"]
        self._text = dict(table["text"])
        self._patterns = [(re.compile(rx, re.S), out) for rx, out in table["patterns"]]
        self._cache = {}

    def text(self, value):
        if not has_chinese(value):
            return value
        if value not in self._cache:
            self._cache[value] = self._resolve(value)
        return self._cache[value]

    def _resolve(self, value):
        if value in self._text:
            return self._text[value]
        for rx, out in self._patterns:
            m = rx.fullmatch(value)
            if m:
                return re.sub(r"\{(\d)\}", lambda g, found=m: self.text((found.group(int(g.group(1))) or "").strip()), out)
        return value

    def label(self, column):
        """字段的英文名由列名拆词得出,例外写在 columns 里。"""
        if column in self.columns:
            return self.columns[column]
        words = [w for w in column.lower().split("_") if w and w != "dim"]
        text = " ".join(self.words.get(w, w) for w in words)
        return text[:1].upper() + text[1:]


@functools.lru_cache(maxsize=1)
def load():
    return Translator(json.loads(TRANSLATION.read_text(encoding="utf-8")))


def language():
    """DATAMIND_SAMPLE_LANG 只决定内置示例用哪种语言,与界面语言、回答语言无关。"""
    value = (os.environ.get("DATAMIND_SAMPLE_LANG") or "").strip().lower()
    if value not in ("", "zh", "en"):
        _LOG.warning("DATAMIND_SAMPLE_LANG 只支持 zh 和 en,当前值无效,按 zh 处理")
    return "en" if value == "en" else "zh"


def wanted(db):
    """只替换随附的示例库。DATAMIND_DB 指向使用者自己的库时不做任何改动。"""
    return language() == "en" and os.path.realpath(db) == str(SAMPLE_DB)


_COPIES: set = set()                   # prepare() 生成的英文示例库


@functools.lru_cache(maxsize=16)
def _same_file(path, size, mtime):
    return size == SAMPLE_DB.stat().st_size and filecmp.cmp(path, SAMPLE_DB, shallow=False)


def is_sample(db):
    """是不是随附的示例库:原文件、内容相同的副本(MCP 示例和容器会复制一份),或由它生成的英文库。"""
    path = os.path.realpath(db)
    if path == str(SAMPLE_DB) or path in _COPIES:
        return True
    try:
        stat = os.stat(path)
        return _same_file(path, stat.st_size, stat.st_mtime_ns)
    except OSError:
        return False


def name(label):
    """示例库和示例图谱的显示名称。"""
    return load().text(label) if language() == "en" else label


def prepare(db, workdir):
    """在工作目录下建 sample_en 子目录,放英文库和英文图谱。返回 (英文库, 英文工作目录)。

    示例库或译文更新后重建英文库。图谱等文件只在不存在时生成,使用者在页面上的修改会保留。"""
    home, tr = Path(workdir) / "sample_en", load()
    home.mkdir(parents=True, exist_ok=True)
    target, stamp = home / "demo_metrics.db", home / ".source"
    stat = os.stat(db)
    source = hashlib.sha256(TRANSLATION.read_bytes() + Path(__file__).read_bytes()
                            + f"{stat.st_size}:{stat.st_mtime_ns}".encode()).hexdigest()
    if not target.exists() or not stamp.exists() or stamp.read_text(encoding="utf-8") != source:
        translate_db(db, target, tr)
        _write(stamp, source)
    translate_workdir(SEEDS, home, tr, [f for f in tr.files if not (home / f).exists()])
    _COPIES.add(os.path.realpath(target))
    return str(target), str(home)


def _write(path, text):
    """先写临时文件再改名:多个进程同时启动时,不会读到写了一半的文件。"""
    handle, tmp = tempfile.mkstemp(prefix=".sample-", dir=path.parent)
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        out.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def translate_db(src, dst, tr):
    """按原表结构新建一份库。只改含中文的文本列;库内字典按英文表名和列名重写。"""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    handle, tmp = tempfile.mkstemp(prefix=".sample-", suffix=".db", dir=dst.parent)
    os.close(handle)
    try:
        with closing(sqlite3.connect(tmp, isolation_level=None)) as con:
            con.create_function("en_text", 1, tr.text, deterministic=True)
            con.create_function("en_label", 1, tr.label, deterministic=True)
            con.create_function("en_table", 2, lambda name, key: tr.tables[name][key], deterministic=True)
            con.execute("ATTACH DATABASE ? AS src", (str(src),))
            con.execute("PRAGMA synchronous=OFF")
            con.execute("BEGIN")
            schema = con.execute("SELECT type, name, sql FROM src.sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
                                 "ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1 ELSE 2 END, rowid").fetchall()
            for kind, _, sql in schema:
                if kind == "table":
                    # 注释去掉;默认值与数据一起翻译
                    con.execute(re.sub(r"'([^']*)'", lambda m: "'" + tr.text(m[1]).replace("'", "''") + "'", _COMMENT.sub("", sql)))
            for kind, name, _ in schema:
                if kind == "table":
                    _copy_table(con, name)
            for kind, _, sql in schema:
                if kind != "table":
                    con.execute(sql)
            con.execute("COMMIT")
        os.chmod(tmp, 0o644)
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return dst


_DICTIONARY = {("dim_table_metadata", "table_name_cn"): "en_table(table_name, 'name')",
               ("dim_table_metadata", "table_desc"): "en_table(table_name, 'desc')",
               ("dim_column_metadata", "column_name_cn"): "en_label(column_name)"}


def _copy_table(con, name):
    columns = [(c[1], c[2].upper()) for c in con.execute(f'PRAGMA src.table_info("{name}")')]
    textual = [c for c, kind in columns if not any(k in kind for k in ("INT", "REAL", "NUM", "DEC", "FLOA", "DOUB"))]
    picked = []
    for column, _ in columns:
        quoted = f'"{column}"'
        picked.append(_DICTIONARY.get((name, column)) or (f"en_text({quoted})" if column in textual else quoted))
    names = ", ".join(f'"{c}"' for c, _ in columns)
    con.execute(f'INSERT INTO main."{name}" ({names}) SELECT {", ".join(picked)} FROM src."{name}"')


def translate_json(value, tr):
    """图谱、动作和规则文件:对象按表名取英文定义,字段按列名取英文名,其余文字逐条翻译。"""
    if isinstance(value, list):
        return [translate_json(v, tr) for v in value]
    if not isinstance(value, dict):
        return tr.text(value)
    if "source_concept" in value and "target_concept" in value:
        value = {**value, **{k: _concept(value[k], tr) for k in ("source_concept", "target_concept")}}
    out = {tr.text(k): translate_json(v, tr) for k, v in value.items()}
    entry = tr.tables.get(value.get("table"))
    if entry and "cn" in value:
        out.update({key: entry["name" if key == "cn" else key] for key in _LABELLED if key in value})
        if entry.get("aliases"):                      # 英文里的常用叫法,如 Employee 也叫 Salesperson
            out["aliases"] = entry["aliases"]
    elif "col" in value and "cn" in value:
        out["cn"] = tr.label(value["col"])
    elif value.get("name") in tr.concepts and "remark" in value:
        out["name"], out["remark"] = tr.concepts[value["name"]]
    return out


def _concept(name, tr):
    return tr.concepts[name][0] if name in tr.concepts else tr.text(name)


def translate_workdir(src, dst, tr, files):
    src, dst = Path(src), Path(dst)
    dst.mkdir(parents=True, exist_ok=True)
    for name in files:
        data = translate_json(json.loads((src / name).read_text(encoding="utf-8")), tr)
        _write(dst / name, json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    return dst
