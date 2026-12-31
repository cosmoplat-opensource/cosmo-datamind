# -*- coding: utf-8 -*-
"""DR-227:抽样库按实际取数记录每张表是否取全;裁决、问数只认这个记录,不看源库的估计行数。

源库用 SQLite 冒充 MySQL(MySQLSource):估计行数可以与真实行数不一致,这正是要覆盖的情形。"""
import json
import sqlite3
import sys
import types
from contextlib import closing

import pytest

import build_quality
import declared_fk
import ext_sample
import qa_decision
import quick_build
import relation_triage
import runtime_join
import server
import bp_metric_view
import build_assembly
import srv_connections
from scripts import test_deployed_ontology as deployed
from tests.scenarios.fixtures import MySQLSource as Source
from tests.patching import patch_everywhere


def _numbers(n):
    return ("id INTEGER PRIMARY KEY, v INTEGER", [(i, i) for i in range(1, n + 1)])


def _sample(tmp_path, source, **kw):
    out = str(tmp_path / "sample.db")
    return out, ext_sample.sample(ext_sample.open_readonly(source), out, **{"full": 50, "sample_rows": 20, **kw})


def _incomplete(db, tables=None):
    with closing(sqlite3.connect(db)) as con:
        return ext_sample.incomplete_tables(con, tables)


# ── 取全记录 ──────────────────────────────────────────────────────

def test_coverage_comes_from_the_rows_fetched_not_from_the_estimate(tmp_path):
    source = Source({"under": _numbers(80), "over": _numbers(10), "exact": _numbers(50), "big": _numbers(90), "broken": _numbers(5)},
                    {"under": 30, "over": 900, "exact": 50, "big": 100, "broken": 5}, fail={"broken"})
    db, stats = _sample(tmp_path, source)
    assert _incomplete(db) == {
        "under": {"state": "truncated", "local_rows": 50, "source_rows": 30},      # 估计偏小,全量导出触顶
        "big": {"state": "truncated", "local_rows": 20, "source_rows": 100},
        "broken": {"state": "failed", "local_rows": 0, "source_rows": 5}}          # over 估计偏大、exact 恰好等于上限:都取全了
    assert stats["sampled"] == ["big"] and stats["truncated"] == ["under"]
    assert [f["table"] for f in stats["failed"]] == ["broken"]
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT MIN(id), MAX(id), COUNT(*) FROM big").fetchone() == (71, 90, 20)     # 仍取最新的行
        assert con.execute("SELECT rows_local, coverage FROM _dm_tables WHERE table_name='over'").fetchone() == (10, "complete")
    assert set(_incomplete(db, ["BIG", "over", "nowhere"])) == {"big"}


def test_a_table_without_exportable_columns_is_not_reported_as_complete(tmp_path):
    source = Source({"files": ("body blob", [(b"x",)])}, {"files": 1})
    db, _stats = _sample(tmp_path, source)
    assert _incomplete(db)["files"]["state"] == "failed"


def test_samples_made_before_coverage_was_recorded_are_judged_conservatively(make_sqlite, monkeypatch):
    monkeypatch.setattr(ext_sample, "FULL", 8)
    monkeypatch.setattr(ext_sample, "SAMPLE", 4)
    rows = {"at_full_cap": (8, 6), "at_sample_cap": (4, 4), "estimate_larger": (5, 60), "unread": (0, 7), "whole": (6, 6), "empty": (0, 0)}
    db = make_sqlite({
        "_dm_tables": ("table_name TEXT, rows_est INTEGER", [(t, est) for t, (_n, est) in rows.items()] + [("dropped", 9), ("untyped", "?")]),
        **{t: ("id INTEGER", [(i,) for i in range(n)]) for t, (n, _est) in rows.items()}, "untyped": ("id INTEGER", [(1,)])})
    assert set(_incomplete(db)) == {"at_full_cap", "at_sample_cap", "estimate_larger", "unread"}
    assert _incomplete(make_sqlite({"plain": ("id INTEGER", [(1,)])}, "plain.db")) == {}


@pytest.mark.parametrize("item,text", [
    ({"state": "truncated", "local_rows": 20000, "source_rows": 195000}, "本地 20,000 行，源库约 195,000 行"),
    ({"state": "truncated", "local_rows": 50000, "source_rows": 46000}, "本地 50,000 行，源库行数更多"),
    ({"state": "failed", "local_rows": 0, "source_rows": 5}, "未能读取，本地 0 行，源库约 5 行"),
])
def test_coverage_text_never_quotes_an_estimate_below_the_local_rows(item, text):
    assert ext_sample.coverage_text(item) == text


# ── 源库声明的外键 ──────────────────────────────────────────────────

ORDER_TABLES = {
    "customer": ("id INTEGER PRIMARY KEY, no TEXT", [(i, f"N{i}") for i in range(1, 101)]),
    "orders": ("id INTEGER PRIMARY KEY, customer_id INTEGER, amount INTEGER", [(i, i, 10) for i in range(1, 101)]),
}
ORDER_FK = [("orders", "fk_c", "customer_id", "customer", "id")]


def _links(db, table="orders"):
    with closing(sqlite3.connect(db)) as con:
        cols = {t: [r[1] for r in con.execute(f"PRAGMA table_info({t})")] for (t,) in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE '\\_dm%' ESCAPE '\\'").fetchall()}
        keys = {t: [r[1] for r in con.execute(f"PRAGMA table_info({t})") if r[5]] for t in cols}
        return declared_fk.collect(con, table, cols, keys)


def test_source_foreign_keys_are_carried_into_the_sample(tmp_path):
    source = Source({"region": ("a INTEGER, b INTEGER, PRIMARY KEY (a, b)", [(1, 1), (1, 2)]),
                     "shop": ("id INTEGER PRIMARY KEY, ra INTEGER, rb INTEGER, owner INTEGER", [(1, 1, 1, 7), (2, 1, 2, 7)])},
                    {"region": 2, "shop": 2},
                    [("shop", "fk_r", "RA", "region", "a"), ("shop", "fk_r", "rb", "region", "B"),
                     ("shop", "fk_o", "owner", "staff", "id"), ("gone", "fk_g", "x", "region", "a")])
    db, stats = _sample(tmp_path, source, prefix="erp__")
    with closing(sqlite3.connect(db)) as con:
        got = sorted((r[2], r[3], r[4]) for r in con.execute('PRAGMA foreign_key_list("erp__shop")'))
    assert got == [("erp__region", "ra", "a"), ("erp__region", "rb", "b")]          # 被引用的表不在抽样范围内时不写;列名不分大小写
    assert stats["foreign_keys"] == 1 and not stats["foreign_keys_error"]
    link, = _links(db, "erp__shop")
    assert link["status"] == "verified" and link["evidence"]["child_key"] == "ra,rb"


def test_unreadable_foreign_keys_are_reported_and_do_not_stop_the_sample(tmp_path):
    db, stats = _sample(tmp_path, Source(ORDER_TABLES, {}, foreign_keys=None))
    assert stats["foreign_keys_error"] == "RuntimeError" and stats["foreign_keys"] == 0 and stats["tables"] == 2


def test_merged_sources_never_point_a_foreign_key_at_another_databases_table(tmp_path):
    out = str(tmp_path / "merged.db")
    dst = ext_sample.open_target(out)
    first = Source({"customer": _numbers(3)}, {"customer": 3})
    ext_sample.sample_into(ext_sample.open_readonly(first), dst, prefix="db__")
    stats = ext_sample.sample_into(ext_sample.open_readonly(Source(ORDER_TABLES, {}, ORDER_FK)), dst, prefix="db__")
    ext_sample.finish_target(dst, out)
    assert [f["error"] for f in stats["failed"]] == ["duplicate_name"] and stats["foreign_keys"] == 0
    assert not _links(out, "db__orders")


def test_foreign_keys_follow_the_original_table_names(tmp_path):
    # 源库区分表名大小写:Orders 与 orders 是两张表。本地分不开,后一张按重名跳过,它的外键不能挂到前一张上
    tables = {"Orders": ("id INTEGER PRIMARY KEY, note TEXT", [(1, "x")]), "orders_b": ("id INTEGER PRIMARY KEY, customer_id INTEGER", [(1, 1)]),
              "customer": _numbers(3), "item": ("id INTEGER PRIMARY KEY, order_id INTEGER, v INTEGER", [(1, 1, 1)])}
    source = Source(tables, {}, [("orders", "fk_c", "customer_id", "customer", "id"), ("item", "fk_o", "order_id", "orders", "id"),
                                 ("item", "fk_v", "v", "customer", "id"), ("item", "fk_x", "dropped", "customer", "id"),
                                 ("item", "fk_y", "v", "customer", "dropped")], aliases={"orders_b": "orders"})
    db, stats = _sample(tmp_path, source)
    assert stats["failed"] == [{"table": "orders", "error": "duplicate_name"}] and stats["tables"] == 3
    with closing(sqlite3.connect(db)) as con:
        got = {t: [r[2:5] for r in con.execute(f"PRAGMA foreign_key_list({t})")] for t in ("Orders", "item")}
    assert got == {"Orders": [], "item": [("customer", "v", "id")]} and stats["foreign_keys"] == 1      # 两端的列都存在才写


CODES = {"customer": ("customer_code TEXT PRIMARY KEY, title TEXT", [(f"C{i:03d}", f"n{i}") for i in range(1, 41)]),
         "orders": ("id INTEGER PRIMARY KEY, customer_code TEXT, remark TEXT",
                    [(i, f"c{i:03d}" if i == 1 else f"C{i:03d}", "a") for i in range(1, 41)])}
CODE_FK = [("orders", "fk_c", "customer_code", "customer", "customer_code")]


@pytest.mark.parametrize("collation,status,joined", [("utf8mb4_0900_ai_ci", "verified", 40), ("utf8mb4_bin", "candidate", 39)])
def test_references_compare_like_the_source_collation(tmp_path, collation, status, joined):
    db, _ = _sample(tmp_path, Source(CODES, {}, CODE_FK, collation=collation))
    link, = _links(db)
    assert link["status"] == status and link["evidence"]["orphan_count"] == 40 - joined
    with closing(sqlite3.connect(db)) as con:              # 裁决与查询用同一种比较方式,不会核实了却连不上
        assert con.execute("SELECT COUNT(*) FROM orders o JOIN customer c ON c.customer_code = o.customer_code").fetchone()[0] == joined
        assert con.execute("SELECT COUNT(*) FROM orders WHERE remark = 'A'").fetchone()[0] == 0          # 外键以外的列不变
    out = str(tmp_path / "graph.json")
    quick_build.build(db, out, "t")
    with open(out, encoding="utf-8") as fh:
        relation, = json.load(fh)["relations"]
    assert relation["status"] == status


SKU = {**ORDER_TABLES, "product": ("id INTEGER PRIMARY KEY, sku TEXT", [(i, f"S{i}") for i in range(1, 6)]),
       "orders": ("id INTEGER PRIMARY KEY, customer_id INTEGER, sku TEXT", [(i, i, f"S{i % 5 + 1}") for i in range(1, 101)])}
SKU_FK = [*ORDER_FK, ("orders", "fk_s", "sku", "product", "sku")]


def test_each_foreign_key_is_judged_on_its_own(tmp_path):
    """product.sku 在源库唯一但不是主键,SQLite 的整表检查会因此报错;这不影响另一条引用主键的外键。"""
    from tests.unit.test_cross_check_skill import cc
    db, _ = _sample(tmp_path, Source(SKU, {"customer": 100, "orders": 40, "product": 5}, SKU_FK), full=60)
    links = {link["target_concept"]: link for link in _links(db)}
    customer = links["customer"]["evidence"]
    assert {t: link["status"] for t, link in links.items()} == {"customer": "verified", "product": "verified"}
    assert customer["parent_incomplete"] is True and customer["matched_rows"] == 20 and customer["orphan_count"] is None
    assert build_quality.audit_verified_evidence({"relations": list(links.values())})["valid"]
    handle = cc.Db(db)
    try:
        got = cc.declared_channel(handle, "orders", "customer_id", "customer", "id")
        assert got["state"] == "support" and got["parent_incomplete"] is True and got["referencing_rows"] == 20
    finally:
        handle.con.close()
    # 父表取全而有孤儿时,同样逐条核对,不因为整表检查报错就放过
    tables = {**SKU, "customer": _numbers(30)}
    db, _ = _sample(tmp_path, Source(tables, {}, SKU_FK), full=200)
    links = {link["target_concept"]: link for link in _links(db)}
    assert links["customer"]["status"] == "candidate" and links["customer"]["evidence"]["orphan_count"] == 70
    handle = cc.Db(db)
    try:
        assert cc.declared_channel(handle, "orders", "customer_id", "customer", "id")["state"] == "none"
    finally:
        handle.con.close()


def test_a_key_that_was_checked_on_its_own_is_not_a_failed_query(tmp_path, make_sqlite):
    """整表检查报错、但每条外键都已单独核对过:没有漏掉证据,不应提示「取证查询失败」;核对不了时照旧报告。"""
    db, _ = _sample(tmp_path, Source(SKU, {"customer": 100, "orders": 40, "product": 5}, SKU_FK), full=60)
    ir = quick_build.build(db, str(tmp_path / "graph.json"), "t")
    assert {r["target_concept"]: r["status"] for r in ir["relations"]} == {"customer": "verified", "product": "verified"}
    assert ir["scenario"]["query_errors"] == []
    assert not any(i["type"] == "adjudication_query_errors" for i in ir["build_quality"]["review_queue"])
    repeated = make_sqlite({"p": ("code TEXT", [("a",), ("a",)]), "c": ("ref TEXT REFERENCES p(code)", [("a",)])}, "repeated.db")
    errors = []
    with closing(sqlite3.connect(repeated)) as con:
        declared_fk.collect(con, "c", {"p": ["code"], "c": ["ref"]}, {}, lambda op, *_a: errors.append(op))
    assert errors == ["foreign_key_check"]


def _replay(db, links):
    ir = {"objects": [{"name": t, "table": t} for t in ("orders", "customer", "product")],
          "relations": [{**link, "status": "verified"} for link in links]}
    with closing(sqlite3.connect(db)) as con:
        return deployed.audit_relations(con, ir)


def test_the_deployed_replay_uses_the_same_rule_for_partial_parents(tmp_path):
    db, _ = _sample(tmp_path, Source(SKU, {"customer": 100, "orders": 40, "product": 5}, SKU_FK), full=60)
    report = _replay(db, _links(db))
    row = next(r for r in report["rows"] if r["parent_table"] == "customer")
    assert report["issue_count"] == 0 and row["parent_incomplete"] is True and row["matched_rows"] == 20      # 有对得上的行:不判失败
    # 父表没有取全,本地一行都对不上:失败
    far = {**ORDER_TABLES, "orders": ("id INTEGER PRIMARY KEY, customer_id INTEGER, amount INTEGER", [(i, 101 - i, 10) for i in range(1, 101)])}
    db, _ = _sample(tmp_path, Source(far, {"customer": 100, "orders": 100}, ORDER_FK))
    issue, = _replay(db, _links(db))["issues"]
    assert "no matching row" in issue["error"]
    # 父表取全了还有孤儿:照旧失败
    db, _ = _sample(tmp_path, Source({**ORDER_TABLES, "customer": _numbers(30)}, {}, ORDER_FK), full=200)
    issue, = _replay(db, _links(db))["issues"]
    assert "70 orphan rows" in issue["error"]


def test_rows_missing_from_a_partial_parent_are_not_counted_as_orphans(tmp_path):
    db, _ = _sample(tmp_path, Source(ORDER_TABLES, {"customer": 100, "orders": 40}, ORDER_FK), full=60)
    link, = _links(db)                              # 订单取到 41~100 共 60 行,客户只有 81~100 共 20 行
    ev = link["evidence"]
    assert link["status"] == "verified" and ev["decision"] == "declared_fk_parent_incomplete"
    assert ev["orphan_count"] is None and ev["matched_rows"] == 20 and ev["referencing_rows"] == 60
    assert "本地没有取全" in link["note"]
    relation = {**link, "source_concept": "o", "target_concept": "c"}
    assert build_quality.audit_verified_evidence({"relations": [relation]})["valid"]
    second = {**relation, "evidence": {**ev, "orphan_count": 0, "role_keys": [dict(ev)]}}
    assert build_quality.audit_verified_evidence({"relations": [second]})["valid"]


def test_a_declared_key_without_any_match_or_unique_parent_still_needs_review(tmp_path):
    # 两表各取最新的行,没有一行对得上:只有声明,没有数据见证
    tables = {**ORDER_TABLES, "orders": ("id INTEGER PRIMARY KEY, customer_id INTEGER, amount INTEGER", [(i, 101 - i, 10) for i in range(1, 101)])}
    db, _ = _sample(tmp_path, Source(tables, {"customer": 100, "orders": 100}, ORDER_FK))
    link, = _links(db)
    assert link["status"] == "candidate" and link["evidence"]["risk"] == "parent_incomplete"
    kind, reason, _score = relation_triage.classify(link, {}, {})
    assert kind == "review" and "父表" in reason and "没有取全" in reason
    # 引用的不是主键:父表没取全时证明不了它唯一
    tables = {**ORDER_TABLES, "orders": ("id INTEGER PRIMARY KEY, customer_no TEXT", [(i, f"N{i}") for i in range(1, 101)])}
    db, _ = _sample(tmp_path, Source(tables, {"customer": 100, "orders": 100}, [("orders", "fk_n", "customer_no", "customer", "no")]))
    link, = _links(db)
    assert link["status"] == "candidate" and link["evidence"]["data_validated"] is False and "不足以证实" in link["note"]


def test_orphans_against_a_complete_parent_still_refute_the_declaration(tmp_path):
    tables = {"customer": _numbers(5), "orders": ("id INTEGER PRIMARY KEY, customer_id INTEGER", [(1, 1), (2, 99)])}
    db, _ = _sample(tmp_path, Source(tables, {}, ORDER_FK))
    link, = _links(db)
    assert link["status"] == "candidate" and link["evidence"]["orphan_count"] == 1


def test_cross_check_accepts_a_declaration_whose_parent_is_partial(tmp_path):
    from tests.unit.test_cross_check_skill import cc
    db, _ = _sample(tmp_path, Source(ORDER_TABLES, {"customer": 100, "orders": 40}, ORDER_FK), full=60)
    handle = cc.Db(db)
    try:
        got = cc.declared_channel(handle, "orders", "customer_id", "customer", "id")
        assert got["state"] == "support" and got["parent_incomplete"] is True and got["referencing_rows"] == 20
    finally:
        handle.con.close()
    whole = str(tmp_path / "whole.db")
    ext_sample.sample(ext_sample.open_readonly(Source({"customer": _numbers(5), "orders": ("id INTEGER PRIMARY KEY, customer_id INTEGER", [(1, 1), (2, 99)])},
                                                      {}, ORDER_FK)), whole)
    handle = cc.Db(whole)
    try:                                            # 父表取全了,对不上就是真的孤儿
        assert cc.declared_channel(handle, "orders", "customer_id", "customer", "id")["state"] == "none"
    finally:
        handle.con.close()


# ── 关系裁决 ──────────────────────────────────────────────────────

def _relation(parent, status="verified", **evidence):
    return {"source_concept": "alarm", "target_concept": parent, "status": status, "evidence_status": status, "note": "",
            "evidence": {"child_key": "v", "parent_key": "id", "overlap": 100.0, "parent_unique": True, "name_ok": True,
                         "evidence_complete": True, "source": "key_overlap", **evidence}}


def test_adjudication_follows_the_recorded_coverage(tmp_path):
    source = Source({"alarm": _numbers(5), "device": _numbers(80), "region": _numbers(10), "site": _numbers(5)},
                    {"alarm": 5, "device": 30, "region": 12, "site": 5}, fail={"site"})
    db, _ = _sample(tmp_path, source)
    ir = {"objects": [{"name": t, "table": t} for t in ("alarm", "device", "region", "site")],
          "relations": [_relation("device"), _relation("region"), _relation("site", "candidate", overlap=0.0)]}
    assert build_assembly._mark_sample_limited(ir, db) == 2
    device, region, site = ir["relations"]
    assert device["status"] == "candidate" and device["evidence"]["evidence_complete"] is False       # 估计 30、实取 50:截断了
    assert device["evidence"]["sample_limited"] == {"parent": "本地 50 行，源库行数更多"}
    assert region["status"] == "verified" and "sample_limited" not in region["evidence"]              # 估计 12、实取 10:取全了
    relation_triage.triage(ir)
    assert site in ir["relations"]                  # 父表没读到时重叠率为 0 不是反证,不能自动驳回


# ── 问数 ──────────────────────────────────────────────────────────

ORDERS = "SELECT COUNT(*) AS 订单数 FROM orders"
STORES = "SELECT COUNT(*) AS 门店数 FROM store"


@pytest.fixture
def sampled_graph(tmp_path, monkeypatch, connection_workspace, isolated_model_caches):
    """在抽样库上建好的本体:orders 只取到 20/100 行,store 取全。"""
    source = Source({"orders": _numbers(100), "store": _numbers(5)}, {"orders": 100, "store": 5})
    db, _ = _sample(tmp_path, source)
    (connection_workspace / "build_connections.json").write_text(
        json.dumps([{"id": "conn_s", "name": "订单库", "kind": "sqlite", "path": db}]), encoding="utf-8")
    ir = {"build_manifest": {"source": {"id": "conn_s"}}, "relations": [],
          "objects": [{"name": t, "cn": t, "table": t, "kind": "object"} for t in ("orders", "store")]}
    (connection_workspace / "built_s.json").write_text(json.dumps(ir), encoding="utf-8")
    monkeypatch.setattr(server, "narrative_llm", lambda *a, **k: "查询完成。")
    monkeypatch.setattr(server, "_verify_answer", lambda *a, **k: None)
    return db


def _body(monkeypatch, sql, **extra):
    monkeypatch.setattr(server, "agent_sql_plan", lambda *a, **k: {"analyses": [{"title": "统计", "sql": sql}]})
    return {"q": "一共有多少条", "nocache": 1, "graphs": ["built_s"], **extra}


@pytest.mark.parametrize("style", ["", "exact"])
def test_answers_on_a_partial_table_say_so_first(sampled_graph, monkeypatch, style):
    answer = server.app.test_client().post("/api/chat", json=_body(monkeypatch, ORDERS, answer_style=style)).get_json()
    assert answer["results"][0]["data"]["rows"] == [{"订单数": 20}]
    assert answer["narrative"].startswith("【基于部分数据】") and "orders 本地 20 行，源库约 100 行" in answer["narrative"]
    assert answer["data_coverage"] == [{"table": "orders", "state": "truncated", "local_rows": 20, "source_rows": 100}]
    assert answer["summary"].startswith("【基于部分数据】")               # 追问沿用摘要,不能丢掉范围
    assert [s["ok"] for s in answer["steps"] if s["step"] == "data_coverage"] == [True]      # 是提示,不算失败步骤


def test_answers_on_complete_tables_are_unchanged(sampled_graph, monkeypatch):
    answer = server.app.test_client().post("/api/chat", json=_body(monkeypatch, STORES)).get_json()
    assert answer["narrative"] == "查询完成。" and "data_coverage" not in answer
    assert not any(s["step"] == "data_coverage" for s in answer["steps"])


def test_streamed_answer_shows_the_scope_before_the_text(sampled_graph, monkeypatch):
    raw = server.app.test_client().post("/api/chat/stream", json=_body(monkeypatch, ORDERS)).get_data(as_text=True)
    events = [json.loads(x[6:]) for x in raw.splitlines() if x.startswith("data: ")]
    deltas = [e["text"] for e in events if e["type"] == "narrative_delta"]
    assert deltas[0].startswith("【基于部分数据】")
    assert events[-1]["narrative"].startswith(deltas[0]) and events[-1]["narrative"].count("【基于部分数据】") == 1
    assert sum(e["type"] == "step" and e["step"] == "data_coverage" for e in events) == 1
    assert sum(s["step"] == "data_coverage" for s in events[-1]["steps"]) == 1


LINES = {"line": ("order_id INTEGER, line_no INTEGER, PRIMARY KEY (order_id, line_no)", [(o, n) for o in range(1, 41) for n in (1, 2, 3)]),
         "ship": ("id INTEGER PRIMARY KEY, order_id INTEGER, line_no INTEGER, amount INTEGER",
                  [(o * 10 + n, o, n, 100) for o in range(1, 41) for n in (1, 2, 3)])}
LINE_FK = [("ship", "fk_l", "order_id", "line", "order_id"), ("ship", "fk_l", "line_no", "line", "line_no")]


def test_a_composite_key_joined_on_one_column_is_refused(tmp_path, monkeypatch, connection_workspace, isolated_model_caches):
    """只按订单号关联会把每行发货乘以该订单的行数:12,000 变成 36,000。源库带入的组合外键不能让它通过校验。"""
    db, _ = _sample(tmp_path, Source(LINES, {}, LINE_FK), full=200)
    link, = _links(db, "ship")
    assert link["status"] == "verified" and link["evidence"]["child_key"] == "order_id,line_no"
    (connection_workspace / "build_connections.json").write_text(
        json.dumps([{"id": "conn_s", "name": "发货库", "kind": "sqlite", "path": db}]), encoding="utf-8")
    (connection_workspace / "built_s.json").write_text(json.dumps(
        {"build_manifest": {"source": {"id": "conn_s"}}, "relations": [link],
         "objects": [{"name": t, "cn": t, "table": t, "kind": "object"} for t in LINES]}), encoding="utf-8")
    monkeypatch.setattr(server, "narrative_llm", lambda *a, **k: "查询完成。")
    monkeypatch.setattr(server, "_verify_answer", lambda *a, **k: None)

    def ask(on):
        sql = f"SELECT SUM(s.amount) AS 金额 FROM ship s JOIN line l ON {on}"
        return server.app.test_client().post("/api/chat", json=_body(monkeypatch, sql)).get_json()
    partial = ask("l.order_id = s.order_id")
    assert not partial["results"] and any(s["step"] == "ontology_gate" and s["ok"] is False for s in partial["steps"])
    assert ask("l.order_id = s.order_id AND l.line_no = s.line_no")["results"][0]["data"]["rows"] == [{"金额": 12000}]


def test_runtime_join_reads_composite_and_repeated_keys_correctly(tmp_path):
    # 父表截断后组合键大多对不上,但源库声明了这组列:写全就放行,只写一列不放行
    tables = {**LINES, "memo": ("id INTEGER PRIMARY KEY, order_id INTEGER", [(i, i % 40 + 1) for i in range(1, 81)])}
    source = Source(tables, {"line": 500}, [*LINE_FK, ("memo", "fk_m", "order_id", "line", "order_id")])
    db, _ = _sample(tmp_path, source, full=200, sample_rows=20)
    pair = ("ship", "order_id", "line", "order_id")
    assert not runtime_join.check_pair(db, *pair)["ok"]
    whole = runtime_join.check_composite(db, "line", ["line_no", "order_id"], "ship", ["line_no", "order_id"])
    assert whole["ok"] and whole["how"] == "declared_fk" and whole["child"] == ("ship", ("order_id", "line_no"))
    keys: set = set()
    companions: dict = {}
    added = runtime_join.augment([pair, ("ship", "line_no", "line", "line_no")], keys, {}, db, {"ship", "line"}, companions)
    assert added == [{"child": "ship.(order_id, line_no)", "parent": "line.(order_id, line_no)", "how": "declared_fk"}]
    assert pair in keys and companions[pair] and "库里声明的外键" in runtime_join.describe(added)
    # 有的源库允许外键引用不唯一的列(组合主键的第一列):声明了也会放大行数,按数据核验
    repeated = runtime_join.check_pair(db, "memo", "order_id", "line", "order_id")
    assert not repeated["ok"] and "唯一" in repeated["reason"]



def test_a_declared_key_to_a_repeated_column_joins_as_many_to_many(make_sqlite):
    """声明的单列外键引用了有重复值的列:连接有依据,明细和按唯一键分组的统计放行,会放大的合计拦下。"""
    db = make_sqlite({"zone": ("code INTEGER PRIMARY KEY, region TEXT", [(1, "N"), (2, "N"), (3, "S")]),
                      "visit": ("id INTEGER PRIMARY KEY, region TEXT REFERENCES zone(region), fee INTEGER",
                                [(1, "N", 10), (2, "N", 10), (3, "S", 10)])}, "zones.db")
    keys: set = set()
    parents: dict = {}
    added = runtime_join.augment([("visit", "region", "zone", "region")], keys, parents, db, {"visit", "zone"})
    assert ("visit", "region", "zone", "region") in keys and not parents
    assert "多对多" in runtime_join.describe(added)
    ir = {"objects": [{"id": t, "name": t, "table": t} for t in ("zone", "visit")], "relations": []}
    token = server._QA_DB.set(db)
    try:
        def ok(select, tail=""):
            sql = f"SELECT {select} FROM visit v JOIN zone z ON v.region = z.region {tail}"
            return server._validate_sql_ontology(sql, ir, strict=True)[0]
        assert ok("v.id, z.code")
        assert ok("z.code, COUNT(*), SUM(v.fee)", "GROUP BY z.code")          # 每组只有一个区,费用不会重复
        assert not ok("SUM(v.fee)") and not ok("COUNT(*)")                    # 北区两个区号,费用会算两遍
        assert not ok("z.region, SUM(v.fee)", "GROUP BY z.region")            # 分组列不唯一
        assert not ok("v.id, SUM(v.fee)", "GROUP BY v.id")                    # 按自己的键分组,仍被对方重复
    finally:
        server._QA_DB.reset(token)


def _partial(results, card=None):
    token = server._QA_DB.set(results.pop("db"))
    try:
        with server.app.test_request_context("/"):
            return server._qa_attach_record({"steps": [], "results": results["results"], "narrative": "命中 3 行。", "summary": "", "evidence_card": card}, "q", [])
    finally:
        server._reset_qa_source(token)


def test_rule_based_answers_are_labelled_even_without_a_parsable_query(sampled_graph):
    monitor = {"title": "汇总", "sql": "", "data": {"columns": ["对象", "命中"], "rows": [{"对象": "orders", "命中": 3}]}}
    assert _partial({"db": sampled_graph, "results": [monitor]})["narrative"].startswith("【基于部分数据】")
    rowwise = {"title": "判定", "sql": "逐行求值 orders(规则含无法编译为 SQL 的条件)", "data": {"columns": [], "rows": []}}
    assert _partial({"db": sampled_graph, "results": [rowwise]})["data_coverage"][0]["table"] == "orders"
    card = {"basis": [{"kind": "sql", "text": ORDERS}, {"kind": "rule", "text": "reorders"}]}
    assert _partial({"db": sampled_graph, "results": []}, card)["data_coverage"]
    other = {"title": "汇总", "sql": "", "data": {"columns": ["对象"], "rows": [{"对象": "store"}, {"对象": "reorders"}]}}
    assert "data_coverage" not in _partial({"db": sampled_graph, "results": [other]})
    assert "data_coverage" not in _partial({"db": sampled_graph, "results": []})


def test_trace_answers_are_labelled_for_every_table_they_read(sampled_graph, make_sqlite):
    """追踪还会读起点、补充名称和判定状态的表,这些读取不在结果的 SQL 里。"""
    def ask(partial):
        tables = {"wo": ("wo_id TEXT PRIMARY KEY, due TEXT", [("W1", "2026-01-01")]),
                  "task": ("task_id TEXT PRIMARY KEY, wo_id TEXT, op_id TEXT", [("T1", "W1", "OP1")]),
                  "op": ("op_id TEXT PRIMARY KEY, op_name TEXT", [("OP9", "试验")]),
                  "wo_state": ("wo_id TEXT PRIMARY KEY, late INTEGER", [("W1", 0)])}
        db = make_sqlite({**tables, "_dm_tables": ("table_name TEXT, rows_est INTEGER, rows_local INTEGER, coverage TEXT",
                                                   [(t, 900, 1, "truncated" if t == partial else "complete") for t in tables])}, f"trace_{partial}.db")
        ir = {"objects": [{"name": t, "table": t} for t in tables],
              "relations": [{"source_concept": "task", "target_concept": p, "status": "verified", "evidence": {"child_key": k, "parent_key": k}}
                            for p, k in (("wo", "wo_id"), ("op", "op_id"))],
              "main_chain": {"root": {"table": "wo", "key": "wo_id", "label": "工单"}, "status": {"table": "wo_state", "key": "wo_id"},
                             "hops": [{"table": "task", "fk": "wo_id", "label": "任务",
                                       "lookups": [{"table": "op", "local": "op_id", "key": "op_id", "show": {"op_name": "工序名"}}]}]}}
        found = qa_decision.answer("工单 W1 现在到哪了?", ir, [], [], {"type": "trace", "root_id": "W1"}, lambda: sqlite3.connect(db), set())
        token = server._QA_DB.set(db)
        try:
            with server.app.test_request_context("/"):
                return server._qa_attach_record({"steps": [], "summary": "", **found}, "q", [])
        finally:
            server._reset_qa_source(token)
    for table in ("wo", "task", "op", "wo_state"):
        answer = ask(table)
        assert [p["table"] for p in answer["data_coverage"]] == [table] and answer["narrative"].startswith("【基于部分数据】")
        assert "read_tables" not in answer                 # 只供标注使用,不进响应
    whole = ask("none")
    assert "data_coverage" not in whole and "read_tables" not in whole and whole["narrative"].startswith("工单 W1")


def test_queries_mixing_uploaded_tables_are_still_checked(sampled_graph, connection_workspace, monkeypatch):
    uploads = str(connection_workspace / "uploads.db")
    with closing(sqlite3.connect(uploads)) as con:
        con.execute("CREATE TABLE extra (id INTEGER)")
        con.commit()
    patch_everywhere(monkeypatch, "UPLOAD_DB", uploads)
    mixed = {"title": "a", "sql": "SELECT COUNT(*) AS n FROM Orders o JOIN up.extra e ON e.id = o.id", "data": {"columns": ["n"], "rows": [{"n": 0}]}}
    assert _partial({"db": sampled_graph, "results": [mixed]})["data_coverage"][0]["table"] == "orders"


def test_a_failed_coverage_check_is_visible(sampled_graph, monkeypatch):
    def broken(*_a, **_k):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(server, "_PARTIAL_CACHE", {})
    monkeypatch.setattr(ext_sample, "incomplete_tables", broken)
    result = {"title": "a", "sql": ORDERS, "data": {"columns": ["n"], "rows": [{"n": 1}]}}
    answer = _partial({"db": sampled_graph, "results": [result]})
    step, = [s for s in answer["steps"] if s["step"] == "data_coverage"]
    assert step["ok"] is False and "未能核对" in step["info"] and "disk" not in step["info"]
    assert answer["narrative"].startswith("【数据范围未核对】")


def test_the_model_is_not_told_that_partial_data_is_complete(sampled_graph, monkeypatch, runtime_queue):
    monkeypatch.undo()
    _rt, calls = runtime_queue("共 20 条。", "共 5 条。")
    for sql, n in ((ORDERS, 20), (STORES, 5)):
        token = server._QA_DB.set(sampled_graph)
        try:
            server.narrative_llm("多少条", [{"title": "统计", "sql": sql, "data": {"columns": ["n"], "rows": [{"n": n}]}}], [])
        finally:
            server._reset_qa_source(token)
    partial, complete = (prompt for prompt, _kw in calls)
    assert "不要说数据不完整" not in partial and "只取到了一部分" in partial and "不要写成全部" in partial
    assert "每项查询结果都是完整的" not in partial and "每项查询结果都是完整的" in complete
    assert "不要说数据不完整" in complete and "只取到了一部分" not in complete


def test_quick_metrics_state_their_scope(sampled_graph):
    metric = {"name": "合计", "table": "orders", "layer": "atomic"}
    with server.app.test_request_context("/"):
        partial = bp_metric_view._execute_metric(sampled_graph, metric, "SELECT SUM(v) AS n FROM orders", "sum", "按月求和", "certified", "v",
                                         {"table": "orders", "measure": {"col": "v"}}).get_json()
        whole = bp_metric_view._execute_metric(sampled_graph, {**metric, "table": "store"}, "SELECT SUM(v) AS n FROM store", "sum", "按月求和", "certified",
                                       "v", {"table": "store", "measure": {"col": "v"}}).get_json()
    assert partial["agg_note"].startswith("按月求和；基于部分数据") and partial["data_coverage"][0]["table"] == "orders"
    assert whole["agg_note"] == "按月求和" and "data_coverage" not in whole


def test_quick_metrics_still_answer_when_coverage_cannot_be_read(sampled_graph, monkeypatch):
    def broken(*_a, **_k):
        raise sqlite3.OperationalError("disk I/O error")
    counted = []
    monkeypatch.setattr(server, "_PARTIAL_CACHE", {})
    monkeypatch.setattr(ext_sample, "incomplete_tables", broken)
    monkeypatch.setattr(server.observability, "count", lambda name, **_k: counted.append(name))
    with server.app.test_request_context("/"):
        got = bp_metric_view._execute_metric(sampled_graph, {"name": "合计", "table": "store", "layer": "atomic"}, "SELECT SUM(v) AS n FROM store",
                                     "sum", "按月求和", "certified", "v", {"table": "store", "measure": {"col": "v"}}).get_json()
    assert got["data"]["rows"] == [{"n": 15}] and "data_coverage" not in got
    assert got["agg_note"].startswith("按月求和；未能核对") and "disk" not in got["agg_note"]
    assert counted == ["qa.coverage_check_failed"]


# ── 接口 ──────────────────────────────────────────────────────────

def test_sampling_endpoint_reports_and_registers_incomplete_tables(monkeypatch, connection_workspace):
    source = Source({"big": _numbers(ext_sample.SAMPLE + 5), "small": _numbers(3)}, {"big": 195000, "small": 3}, foreign_keys=None)
    monkeypatch.setitem(sys.modules, "pymysql", types.SimpleNamespace(connect=lambda **_k: source))
    (connection_workspace / "build_connections.json").write_text(
        json.dumps([{"id": "conn_e", "name": "订单库", "kind": "external", "dsn": "jdbc:mysql://db.example:3306/shop"}]), encoding="utf-8")
    raw = server.app.test_client().post("/api/build/connect/sample", json={"ids": ["conn_e"]}).get_data(as_text=True)
    done = [json.loads(x[6:]) for x in raw.splitlines() if x.startswith("data: ")][-1]
    assert done["type"] == "done" and done["incomplete_tables"] == 1 and done["foreign_keys_unread"] == ["订单库"]
    conn = srv_connections._load_conns()[0]
    assert conn["sample_stats"] == {"tables": 2, "rows": ext_sample.SAMPLE + 3, "incomplete": 1}
