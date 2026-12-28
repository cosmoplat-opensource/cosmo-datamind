"""英文示例数据:译文完整、数值不变,只在使用随附示例库时启用(DR-226)。"""
import fnmatch
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import metric_contract
import sample_locale


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    home = tmp_path_factory.mktemp("sample")
    return sample_locale.prepare(str(sample_locale.SAMPLE_DB), str(home))


def _chinese(value):
    if isinstance(value, dict):
        return [x for k, v in value.items() for x in [*_chinese(k), *_chinese(v)]]
    if isinstance(value, list):
        return [x for v in value for x in _chinese(v)]
    return [value] if sample_locale.has_chinese(value) else []


def test_every_row_is_kept_and_nothing_stays_chinese(sample):
    with closing(sqlite3.connect(sample_locale.SAMPLE_DB)) as zh, closing(sqlite3.connect(sample[0])) as en:
        tables = [r[0] for r in zh.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        assert not en.execute("SELECT count(*) FROM sqlite_master WHERE sql GLOB '*[一-龥]*'").fetchone()[0]
        for table in tables:
            columns = [c[1] for c in zh.execute(f'PRAGMA table_info("{table}")')]
            # 每列的行数和不同取值数都不变:两个中文取值译成同一个英文,分组结果就会不同
            counts = "SELECT count(*), " + ", ".join(f'count(DISTINCT "{c}")' for c in columns) + f' FROM "{table}"'
            if table != "dim_column_metadata":              # 字段字典里不同的中文说明可以有相同的英文说明
                assert zh.execute(counts).fetchone() == en.execute(counts).fetchone(), table
            left = " + ".join(f'''sum("{c}" GLOB '*[一-龥]*')''' for c in columns)
            assert not en.execute(f'SELECT {left} FROM "{table}"').fetchone()[0], table
        total = "SELECT sum(amount), sum(quantity), sum(gross_profit_actual) FROM fact_sales_order"
        assert zh.execute(total).fetchone() == en.execute(total).fetchone()


def test_graphs_actions_and_rules_are_fully_translated(sample):
    for name in sample_locale.load().files:
        assert not _chinese(json.loads(Path(sample[1], name).read_text(encoding="utf-8"))), name
    ir = json.loads(Path(sample[1], "demo_ir.json").read_text(encoding="utf-8"))
    objects = {o["table"]: o for o in ir["objects"]}
    assert objects["dim_product_line"]["cn"] == "Product line" and "Salesperson" in objects["dim_employee"]["aliases"]
    assert len({o["cn"] for o in ir["objects"]}) == len(ir["objects"])
    for metric in ir["metric_layers"]["atomic"]:            # SQL 只能整句替换,不能被译文模式拆开
        for ref in metric.get("reconcile") or []:
            assert metric_contract.execute(sample[0], ref["sql"]).get("rows"), ref


def test_restart_keeps_edits_and_rebuilds_a_stale_database(sample):
    db, home = Path(sample[0]), Path(sample[1])
    (home / "action_types.json").write_text("[]", encoding="utf-8")
    before = db.stat().st_mtime_ns
    workdir = str(home.parent)
    sample_locale.prepare(str(sample_locale.SAMPLE_DB), workdir)
    assert (home / "action_types.json").read_text(encoding="utf-8") == "[]" and db.stat().st_mtime_ns == before
    (home / ".source").write_text("old", encoding="utf-8")
    sample_locale.prepare(str(sample_locale.SAMPLE_DB), workdir)
    assert db.stat().st_mtime_ns != before
    assert not [p for p in home.iterdir() if p.name.startswith(".sample-")]


def test_a_failed_build_leaves_no_partial_file(tmp_path, monkeypatch):
    monkeypatch.setattr(sample_locale, "_copy_table", lambda *_: (_ for _ in ()).throw(sqlite3.OperationalError("disk full")))
    with pytest.raises(sqlite3.OperationalError):
        sample_locale.translate_db(sample_locale.SAMPLE_DB, tmp_path / "x.db", sample_locale.load())
    assert not os.listdir(tmp_path)


def test_only_the_bundled_database_is_replaced(monkeypatch, caplog):
    demo = str(sample_locale.SAMPLE_DB)
    monkeypatch.delenv("DATAMIND_SAMPLE_LANG", raising=False)
    assert not sample_locale.wanted(demo) and sample_locale.name("示例主库") == "示例主库"
    monkeypatch.setenv("DATAMIND_SAMPLE_LANG", " EN ")
    assert sample_locale.wanted(demo) and not sample_locale.wanted("/data/mine.db")
    assert sample_locale.name("示例主库") == "Sample database"
    monkeypatch.setenv("DATAMIND_SAMPLE_LANG", "fr")
    assert not sample_locale.wanted(demo) and "只支持 zh 和 en" in caplog.text


def test_unknown_text_is_returned_unchanged():
    tr = sample_locale.load()
    assert tr.text("没有登记的词") == "没有登记的词" and tr.text("PP-T20") == "PP-T20" and tr.text(3) == 3
    assert tr.label("dim_line_id") == "Line ID" and tr.label("qty_per_ton") == "Quantity per ton"


def test_the_image_contains_every_file_the_english_sample_needs():
    """.dockerignore 按顺序匹配,后面的 ! 规则可以重新包含前面排除的文件。"""
    lines = [r.strip() for r in (sample_locale.HERE / ".dockerignore").read_text(encoding="utf-8").splitlines()]
    rules = [r for r in lines if r and not r.startswith("#")]
    for name in sample_locale.load().files:
        path, excluded = f"workdir/{name}", False
        for rule in rules:
            if fnmatch.fnmatch(path, rule.lstrip("!")):
                excluded = not rule.startswith("!")
        assert not excluded, path
