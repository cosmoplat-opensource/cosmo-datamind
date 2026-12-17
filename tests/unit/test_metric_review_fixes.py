# -*- coding: utf-8 -*-
"""指标契约、OSI 导出、指标状态留痕、使用统计与适配器落盘的评审修复。"""
import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

import pytest
import yaml

os.environ.setdefault("DATAMIND_ATH_STATE", tempfile.mkdtemp())

import bp_metrics  # noqa: E402
import metric_contract as M  # noqa: E402
import osi_export as OE  # noqa: E402
import server  # noqa: E402
import usage_stat  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
BASE = {"id": "m1", "name": "销售金额", "table": "orders", "measure": {"col": "amount", "agg": "sum"},
        "time": {"col": "order_date", "grain": ["month"]}}


# ── 14 指标契约 ──
@pytest.mark.parametrize("flt", [
    {"col": "status", "op": "=", "value": None},
    {"col": "status", "op": "!=", "value": None},
    {"col": "status", "op": "="},
    {"col": "amount", "op": ">", "value": None},
    {"col": "status", "op": "in", "value": ["a", None]},
    {"col": "status", "op": "not_in", "value": [None]},
])
def test_null_comparisons_are_rejected_with_a_pointer_to_is_null(flt):
    with pytest.raises(ValueError, match="is_null"):
        M.normalize({**BASE, "filters": [flt]})
    with pytest.raises(ValueError, match="is_null"):
        OE._cond("orders", {"op": "=", **flt})


def test_null_checks_and_ordinary_filters_still_compile():
    c = M.normalize({**BASE, "filters": [{"col": "status", "op": "is_null", "value": "ignored"},
                                         {"col": "region", "op": "not_null"},
                                         {"col": "kind", "op": "not_in", "value": ["x", 0, False]},
                                         {"col": "amount", "op": ">=", "value": 0}]})
    sql = M.compile_sql(c)
    assert '"status" IS NULL' in sql and '"region" IS NOT NULL' in sql and "NULL)" not in sql
    assert """"kind" NOT IN ('x', 0, 0)""" in sql and '"amount" >= 0' in sql


@pytest.mark.parametrize("grain,expected", [("day", ["day"]), (["day", "year"], ["day", "year"]),
                                             (("quarter",), ["quarter"]), (None, ["month"]), ([], ["month"]),
                                             (["day", "day"], ["day"])])
def test_time_grain_accepts_a_string_or_a_list(grain, expected):
    assert M.normalize({**BASE, "time": {"col": "order_date", "grain": grain}})["time"]["grain"] == expected


@pytest.mark.parametrize("grain", ["week", "daily", 7, {"day": True}, ["day", "week"], ["month", None], [{"x": 1}]])
def test_invalid_time_grain_is_rejected_not_replaced(grain):
    with pytest.raises(ValueError, match="粒度"):
        M.normalize({**BASE, "time": {"col": "order_date", "grain": grain}})


def test_period_end_accepts_month_as_string_or_list():
    spec = {**BASE, "measure": {"col": "amount", "agg": "period_end", "keys": ["sku"], "missing": "null"}}
    for grain in ("month", ["month"]):
        assert M.normalize({**spec, "time": {"col": "order_date", "grain": grain}})["time"]["grain"] == ["month"]
    for grain in ("day", ["month", "day"]):
        with pytest.raises(ValueError, match="月末"):
            M.normalize({**spec, "time": {"col": "order_date", "grain": grain}})


def test_unicode_identifiers_are_allowed_and_quoted(tmp_path):
    c = M.normalize({"id": "m", "name": "销售额", "table": "订单", "measure": {"col": "金额", "agg": "sum"},
                     "filters": [{"col": "状态", "op": "!=", "value": "作废"}], "dimensions": ["区域"],
                     "time": {"col": "下单日期", "grain": "month"}})
    assert (c["table"], c["measure"]["col"], c["dimensions"]) == ("订单", "金额", ["区域"])
    sql = M.compile_sql(c, grain="month")
    assert 'SUM("金额")' in sql and 'FROM "订单"' in sql and '"状态" != \'作废\'' in sql
    db = tmp_path / "cn.db"
    with closing(sqlite3.connect(db)) as con:
        con.execute('CREATE TABLE "订单"("金额" REAL, "状态" TEXT, "区域" TEXT, "下单日期" TEXT)')
        con.executemany('INSERT INTO "订单" VALUES (?,?,?,?)',
                        [(10, "有效", "华东", "2026-01-03"), (5, "作废", "华东", "2026-01-04"), (7, "有效", "华北", "2026-02-01")])
        con.commit()
        assert con.execute(sql).fetchall() == [("2026-01", 10.0), ("2026-02", 7.0)]
    expression = OE._metric_expression(c)
    assert expression == 'SUM(CASE WHEN "订单"."状态" != \'作废\' THEN "订单"."金额" END)'
    assert OE._metric_expression(M.normalize(BASE)) == "SUM(orders.amount)"       # 英文名的写法不变


@pytest.mark.parametrize("bad", ['a"b', "a b", "a;b", "a-b", "1abc", "a\tb", "a\x00b", "a'b", "a.b", "列 名", "a（b）", ""])
def test_identifiers_with_quotes_blanks_or_punctuation_are_still_rejected(bad):
    assert M._ident(bad) == ""
    if bad:
        with pytest.raises(ValueError):
            M.normalize({**BASE, "measure": {"col": bad, "agg": "sum"}})


@pytest.mark.parametrize("given,status", [({"status": "verified"}, "verified"), ({"status": "certified", "candidate": True}, "certified"),
                                          ({"status": "candidate", "candidate": False}, "candidate"), ({"candidate": False}, "candidate"),
                                          ({"status": "bogus"}, "candidate")])
def test_candidate_flag_always_follows_status(given, status):
    c = M.normalize({**BASE, **given})
    assert c["status"] == status and c["candidate"] is (status == "candidate")


def test_status_history_survives_normalisation():
    entry = {"by": "张三", "at": "2026-01-01T00:00:00", "from": "certified", "to": "deprecated", "reason": "口径调整", "x": 1}
    c = M.normalize({**BASE, "status_history": [entry, "junk", *[dict(entry, by=str(i)) for i in range(60)]],
                     "previous_certified_by": "李四", "previous_certified_at": "2025-12-01T00:00:00"})
    assert len(c["status_history"]) == M.STATUS_HISTORY_LIMIT and c["status_history"][-1]["by"] == "59"
    assert set(c["status_history"][0]) == set(M.STATUS_HISTORY_FIELDS) and c["previous_certified_by"] == "李四"
    assert "status_history" not in M.normalize({**BASE, "status_history": "bad"})
    assert "status_history" not in M.normalize(BASE)


# ── 14 OSI 导出 ──
@pytest.mark.parametrize("declared,expected", [
    ("DATETIME", "DateTime"), ("datetime(6)", "DateTime"), ("TIMESTAMP", "DateTime"),
    ("TIMESTAMP WITH TIME ZONE", "DateTime"), ("DATE", "Date"), ("TIME", "Time"),
    ("POINT", None), ("INTERVAL", None), ("BIGINT", "Integer"), ("INT", "Integer"), ("INT(11)", "Integer"),
    ("UNSIGNED BIG INT", "Integer"), ("VARCHAR(255)", "String"), ("DECIMAL(10,2)", "Decimal"),
    ("DOUBLE PRECISION", "Float"), ("CHARACTER", "String"), ("NUMERIC(10, 2)", "Decimal"), ("", None), (None, None),
    ("ENUM('DATE','TIME')", None),
    # 方言变体按前后缀兜底,不得因整词匹配丢掉类型
    ("NVARCHAR(50)", "String"), ("NCHAR", "String"), ("LONGTEXT", "String"), ("MEDIUMTEXT", "String"),
    ("CHARACTER VARYING(20)", "String"), ("BPCHAR", "String"), ("MEDIUMINT", "Integer"), ("UINT32", "Integer"),
    ("INT8", "Integer"), ("SMALLDATETIME", "DateTime"), ("TIMESTAMPTZ", "DateTime"), ("FLOAT8", "Float"),
])
def test_declared_types_map_by_whole_word(declared, expected):
    assert OE._datatype(declared) == expected


@pytest.mark.parametrize("text", ["line1\r\nline2", "tab\there", "bell\x07", "esc\x1b[0m", "nul\x00", "del\x7f",
                                  'quote " and \\ slash', "中文 · é", "next\x85line", "sep\u2028\u2029", "plain"],
                         ids=["crlf", "tab", "bell", "escape", "nul", "del", "quote", "unicode", "nel", "separators", "plain"])
def test_yaml_scalars_round_trip_control_characters(text):
    emitted = OE.emit({"value": text, "items": [text]})
    assert "\r" not in emitted and "\t" not in emitted and emitted.count("\n") == 2
    assert yaml.safe_load(emitted) == {"value": text, "items": [text]}


def _exported_instructions(metric):
    ir = {"objects": [{"id": "orders", "name": "orders", "table": "orders", "attrs": [{"col": "amount", "type": "DECIMAL(10,2)"}]}],
          "metric_layers": {"atomic": [metric]}}
    exported = OE.semantic_model(ir, "g")["semantic_model"][0]["metrics"][0]
    return exported["ai_context"]["instructions"], exported


def test_metric_instructions_keep_the_unit_without_a_time_column():
    text, exported = _exported_instructions({**BASE, "unit": "元", "status": "verified", "time": {}})
    assert text == "状态 verified;单位 元" and exported["datatype"] == "Decimal"
    text, _ = _exported_instructions({**BASE, "unit": "元", "status": "verified"})
    assert text == "状态 verified;单位 元;按时间列 order_date"
    text, _ = _exported_instructions({**BASE, "time": {}})
    assert text == "状态 candidate"
    text, _ = _exported_instructions(BASE)
    assert text == "状态 candidate;按时间列 order_date"


def test_metric_with_null_filter_is_reported_not_exported():
    ir = {"objects": [{"id": "orders", "table": "orders"}],
          "metric_layers": {"atomic": [{**BASE, "filters": [{"col": "status", "op": "=", "value": None}]}]}}
    model = OE.semantic_model(ir, "g")["semantic_model"][0]
    assert not model.get("metrics") and "is_null" in json.dumps(model, ensure_ascii=False)


# ── 15 指标状态留痕与核验数据源 ──
CONTRACT = {**BASE, "layer": "atomic", "status": "candidate", "filters": [], "dimensions": []}


def _wire(monkeypatch, tmp_path, ir):
    monkeypatch.setattr(bp_metrics, "_deps", {})
    writes, asked = [], []
    bp_metrics.configure_metrics(
        load_graph=lambda k: ir,
        open_writable=lambda k: (ir, str(tmp_path / "g.json"), None),
        db_for_source=lambda s: (asked.append(s), "fixture.db")[1],
        write_json=lambda path, data: writes.append(json.loads(json.dumps(data))),
        write_lock=server._WRITE_LOCK)
    return writes, asked


def test_status_changes_keep_a_history_and_the_certifier(monkeypatch, tmp_path):
    ir = {"metric_layers": {"atomic": [dict(CONTRACT)]}}
    _wire(monkeypatch, tmp_path, ir)
    client = server.app.test_client()

    def change(status, **extra):
        return client.post("/api/metric/status", json={"graph": "g", "metric": "销售金额", "status": status, **extra})

    assert change("certified", reviewer="张三", reason="口径已对齐").status_code == 200
    metric = ir["metric_layers"]["atomic"][0]
    assert metric["certified_by"] == "张三" and metric["candidate"] is False
    assert change("deprecated", reviewer="李四", reason="指标下线").status_code == 200
    assert "certified_by" not in metric and metric["previous_certified_by"] == "张三" and metric["previous_certified_at"]
    assert change("candidate").status_code == 200           # 页面目前不强制填写操作人:接受,如实记为空
    assert change("certified", reviewer="王五").status_code == 200
    assert change("candidate", reviewer="王五", reason="撤回").status_code == 200
    history = metric["status_history"]
    assert [(h["by"], h["from"], h["to"], h["reason"]) for h in history] == [
        ("张三", "candidate", "certified", "口径已对齐"), ("李四", "certified", "deprecated", "指标下线"),
        ("", "deprecated", "candidate", ""), ("王五", "candidate", "certified", ""), ("王五", "certified", "candidate", "撤回")]
    assert all(h["at"] for h in history) and metric["previous_certified_by"] == "王五"
    assert metric["review_reason"] == "撤回"
    # 历史只保留最近若干条;旧数据里的状态不合法或历史字段不是列表时照常工作
    metric.update(status="bogus", status_history="bad")
    assert change("deprecated").status_code == 200
    assert metric["status_history"] == [{"by": "", "at": metric["status_history"][0]["at"], "from": "candidate",
                                         "to": "deprecated", "reason": ""}]
    metric["status_history"] = [dict(history[0]) for _ in range(M.STATUS_HISTORY_LIMIT + 5)]
    assert change("candidate").status_code == 200 and len(metric["status_history"]) == M.STATUS_HISTORY_LIMIT


@pytest.mark.parametrize("manifest,own", [({"source": {"id": "conn_a"}}, "conn_a"), ({}, "demo"), (None, "demo")])
def test_adjudication_only_runs_against_the_graphs_own_source(monkeypatch, tmp_path, manifest, own):
    ir = {"metric_layers": {"atomic": [dict(CONTRACT)]}, **({} if manifest is None else {"build_manifest": manifest})}
    writes, asked = _wire(monkeypatch, tmp_path, ir)
    monkeypatch.setattr(bp_metrics.metric_pipeline, "readjudicate",
                        lambda db, snapshot: {"metric_layers": snapshot["metric_layers"], "report": {"contracts": 1}})
    client = server.app.test_client()
    refused = client.post("/api/metric/adjudicate", json={"graph": "g", "source": "conn_other"})
    assert refused.status_code == 400 and "不一致" in refused.json["error"]
    assert asked == [] and writes == []
    for body in ({"graph": "g"}, {"graph": "g", "source": own}, {"graph": "g", "source": ""}, {"graph": "g", "source": None}):
        assert client.post("/api/metric/adjudicate", json=body).status_code == 200
    assert asked == [own] * 4 and len(writes) == 4


# ── 16 使用统计 ──
def test_usage_file_with_bom_is_read_and_updated(tmp_path):
    path = tmp_path / "ont_usage.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"g": {"o": {"query": 4, "diagnose": 0, "action": 0, "last": ""}}}).encode())
    usage_stat.record(str(tmp_path), "g", ["o"])
    assert json.loads(path.read_text(encoding="utf-8"))["g"]["o"]["query"] == 5
    assert [f.name for f in tmp_path.iterdir()] == ["ont_usage.json"]


@pytest.mark.parametrize("content", ['{"g": {"o": {"query": 41', "[]", ""])
def test_corrupt_usage_file_is_kept_not_reset(tmp_path, caplog, content):
    path = tmp_path / "ont_usage.json"
    path.write_text(content, encoding="utf-8")
    with caplog.at_level("WARNING", logger="usage_stat"):
        usage_stat.record(str(tmp_path), "g", ["o"])
    assert path.read_text(encoding="utf-8") == content and [f.name for f in tmp_path.iterdir()] == ["ont_usage.json"]
    assert "无法读取" in caplog.text and str(tmp_path) not in caplog.text
    assert usage_stat.report(str(tmp_path), {"objects": [{"id": "o"}], "links": []}, "g")["top"][0]["calls"] == 0
    assert usage_stat._load(str(tmp_path)) == {}


def test_usage_write_does_not_follow_a_planted_tmp_link_or_leave_files(tmp_path, monkeypatch):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    os.symlink(victim, tmp_path / "ont_usage.json.tmp")
    usage_stat.record(str(tmp_path), "g", ["o"])
    assert victim.read_text(encoding="utf-8") == "keep"
    assert json.loads((tmp_path / "ont_usage.json").read_text(encoding="utf-8"))["g"]["o"]["query"] == 1
    monkeypatch.setattr(usage_stat.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    usage_stat.record(str(tmp_path), "g", ["o"])                       # 旁路失败不抛出,也不留临时文件
    assert sorted(f.name for f in tmp_path.iterdir()) == ["ont_usage.json", "ont_usage.json.tmp", "victim.txt"]


# ── 10 ATH 适配器 ──
def test_adapter_state_is_private_from_creation(monkeypatch):
    import ath_adapter.provider as P

    seen = []
    real_replace = os.replace

    def spy(src, dst):
        seen.append((os.path.basename(src), stat.S_IMODE(os.stat(src).st_mode)))
        return real_replace(src, dst)

    monkeypatch.setattr(P.os, "replace", spy)
    old_mask = os.umask(0)
    try:
        P._save("review_fix.json", {"client_secret": "s1"})
        P._save("review_fix.json", {"client_secret": "s2"})
    finally:
        os.umask(old_mask)
    target = P.STATE / "review_fix.json"
    assert [mode for _, mode in seen] == [0o600, 0o600] and seen[0][0] != seen[1][0]
    assert stat.S_IMODE(target.stat().st_mode) == 0o600 and P._load("review_fix.json", {}) == {"client_secret": "s2"}
    monkeypatch.setattr(P.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        P._save("review_fix.json", {"client_secret": "s3"})
    assert P._load("review_fix.json", {}) == {"client_secret": "s2"}
    assert [f.name for f in P.STATE.iterdir() if f.name.startswith("review_fix")] == ["review_fix.json"]
    target.unlink()


def test_adapter_resolves_workdir_and_address_like_the_server(tmp_path):
    script = ("import pathlib\npathlib.Path.mkdir = lambda *a, **k: None\n"
              "import ath_adapter.provider as P\nprint(P.STATE)\nprint(P.DATAMIND)\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("DATAMIND_")}
    env.update(PYTHONPATH=str(ROOT), DATAMIND_WORKDIR="relative-work", DATAMIND_PORT="18099", DATAMIND_HOST="127.0.0.1")
    out = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    state, address = out.stdout.split()
    assert state == str(ROOT / "relative-work" / "ath_state")       # 相对路径以仓库根为准,不随启动目录变
    assert address == "http://127.0.0.1:18099"
    env.update(DATAMIND_URL="http://datamind.internal:9000/", DATAMIND_ATH_STATE=str(tmp_path / "s"))
    out = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.split() == [str(tmp_path / "s"), "http://datamind.internal:9000"]
