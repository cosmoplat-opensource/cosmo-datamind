# -*- coding: utf-8 -*-
"""指标契约(DR-054):编译确定性、只读执行、参照比对、状态裁决与证据审计。"""
import pytest

import metric_contract as M


def _db(make_sqlite):
    return make_sqlite({
        "fact_sales_order": (
            "order_id INTEGER PRIMARY KEY, cust_id INTEGER, amount REAL, status TEXT, order_date TEXT",
            [(1, 10, 100.0, "done", "2025-03-01"), (2, 10, 50.0, "done", "2025-03-15"),
             (3, 11, 30.0, "cancelled", "2025-04-02"), (4, 12, 20.0, "done", "2025-04-20")]),
        "dim_customer": ("cust_id INTEGER PRIMARY KEY, region TEXT", [(10, "华东"), (11, "华北"), (12, "华南")]),
    })


IR = {
    "objects": [
        {"id": "sales_order", "cn": "销售订单", "table": "fact_sales_order",
         "attrs": [{"col": "order_id"}, {"col": "cust_id"}, {"col": "amount"}, {"col": "status"}, {"col": "order_date"}]},
        {"id": "customer", "cn": "客户", "table": "dim_customer", "attrs": [{"col": "cust_id"}, {"col": "region"}]},
    ],
    "links": [{"source": "sales_order", "target": "customer", "verb": "归属", "status": "verified",
               "evidence": {"child_key": "cust_id", "parent_key": "cust_id", "overlap": 100.0}}],
}

CONTRACT = {
    "id": "m.sales_amount", "name": "销售金额", "entity": "sales_order",
    "measure": {"col": "amount", "agg": "sum"},
    "filters": [{"col": "status", "op": "!=", "value": "cancelled"}],
    "time": {"col": "order_date", "grain": ["month"]},
    "unit": "元",
}


def test_normalize_binds_table_from_entity_and_mirrors_legacy_fields():
    c = M.normalize(CONTRACT, IR)
    assert c["table"] == "fact_sales_order" and c["value_col"] == "amount"
    assert c["status"] == "candidate" and c["measure"]["agg"] == "sum"


def test_normalize_keeps_legacy_shape_without_agg():
    c = M.normalize({"name": "计划产量", "table": "DWS_PRODUCTION_DAILY", "value_col": "planned_quantity"})
    assert not M.is_contract(c)
    assert c["table"] == "DWS_PRODUCTION_DAILY"


@pytest.mark.parametrize("bad", [
    {"name": "x", "measure": {"col": "amount", "agg": "median"}},
    {"name": "x", "measure": {"col": "amount; drop table t", "agg": "sum"}},
    {"name": "x", "measure": {"col": "amount", "agg": "sum"}, "filters": [{"col": "status", "op": "like", "value": "a"}]},
    {"name": "x", "measure": {"col": "amount", "agg": "sum"}, "filters": [{"col": "status", "op": "in", "value": []}]},
])
def test_normalize_rejects_structurally_invalid(bad):
    with pytest.raises(ValueError):
        M.normalize(bad)


def test_compile_is_deterministic_and_shapes_follow_arguments():
    c = M.normalize(CONTRACT, IR)
    scalar = M.compile_sql(c)
    assert scalar == M.compile_sql(c)
    assert scalar.startswith('SELECT SUM("amount") AS "销售金额" FROM "fact_sales_order" WHERE "status" != \'cancelled\'')
    monthly = M.compile_sql(c, grain="month")
    assert 'substr("order_date",1,7)' in monthly and "GROUP BY 1 ORDER BY 1" in monthly
    by_status = M.compile_sql(c, dimensions=["status"])
    assert '"status", SUM("amount")' in by_status and "GROUP BY 1" in by_status
    with pytest.raises(ValueError):
        M.compile_sql(c, dimensions=["status; --"])


def test_compile_requires_time_column_for_grain():
    c = M.normalize({**CONTRACT, "time": {}}, IR)
    with pytest.raises(ValueError):
        M.compile_sql(c, grain="month")


def test_execute_is_readonly_and_reports_errors(make_sqlite):
    db = _db(make_sqlite)
    assert M.execute(db, "DELETE FROM fact_sales_order").get("error")
    out = M.execute(db, "SELECT count(*) FROM fact_sales_order")
    assert out["rows"] == [[4]]


def test_compare_scalar_tolerance_and_rowsets():
    ok, _ = M.compare_results({"rows": [[100.4]]}, {"rows": [[100.0]]}, tol=0.01)
    assert ok
    ok, why = M.compare_results({"rows": [[103.0]]}, {"rows": [[100.0]]}, tol=0.01)
    assert not ok and "数值不一致" in why
    a = {"rows": [["2025-03", 150.0], ["2025-04", 20.0]]}
    b = {"rows": [["2025-04", 20.0], ["2025-03", 150.0]]}
    assert M.compare_results(a, b)[0]
    assert not M.compare_results(a, {"rows": [["2025-03", 150.0]]})[0]


def test_adjudicate_verified_only_with_matching_reference(make_sqlite):
    db = _db(make_sqlite)
    c = M.normalize(CONTRACT, IR)
    ref = {"kind": "sql", "sql": "SELECT sum(amount) FROM fact_sales_order WHERE status<>'cancelled'", "source": "gold:Q1"}
    out = M.adjudicate(db, c, IR, [ref])
    assert out["status"] == "verified" and out["evidence"]["match"] is True
    assert out["evidence"]["value"] == 170.0
    # 无参照:可执行但仍是 candidate——可执行不等于计算规则正确
    out2 = M.adjudicate(db, c, IR, [])
    assert out2["status"] == "candidate" and out2["evidence"]["executed"] is True and out2["evidence"]["match"] is None
    # 参照不一致:candidate,并把差异记进证据
    bad = {"kind": "sql", "sql": "SELECT sum(amount) FROM fact_sales_order", "source": "view:v_all"}
    out3 = M.adjudicate(db, c, IR, [bad])
    assert out3["status"] == "candidate" and out3["evidence"]["match"] is False


def test_adjudicate_grouped_reference_recompiles_to_reference_shape(make_sqlite):
    db = _db(make_sqlite)
    c = M.normalize(CONTRACT, IR)
    ref = {"kind": "sql", "source": "view:v_monthly", "grain": "month",
           "sql": "SELECT substr(order_date,1,7) m, sum(amount) FROM fact_sales_order WHERE status<>'cancelled' GROUP BY 1"}
    out = M.adjudicate(db, c, IR, [ref])
    assert out["status"] == "verified"


def test_adjudicate_records_error_and_never_promotes_on_missing_column(make_sqlite):
    db = _db(make_sqlite)
    c = M.normalize({**CONTRACT, "measure": {"col": "amt", "agg": "sum"}}, IR)
    out = M.adjudicate(db, c, IR, [{"kind": "value", "value": 170.0}])
    assert out["status"] == "candidate" and out["evidence"]["executed"] is False and out["evidence"]["error"]


def test_adjudicate_does_not_touch_human_status(make_sqlite):
    db = _db(make_sqlite)
    c = M.normalize({**CONTRACT, "status": "certified", "certified_by": "张三"}, IR)
    out = M.adjudicate(db, c, IR, [{"kind": "value", "value": 1.0}])   # 参照明显不符
    assert out["status"] == "certified" and out["evidence"]["match"] is False


def test_audit_flags_verified_without_evidence_and_certified_without_reviewer():
    ir = {"metric_layers": {"atomic": [
        {"name": "a", "status": "verified", "measure": {"col": "x", "agg": "sum"}},
        {"name": "b", "status": "certified", "measure": {"col": "x", "agg": "sum"}},
    ]}}
    types = {i["type"] for i in M.audit(ir)}
    assert types == {"verified_metric_missing_evidence", "certified_metric_missing_reviewer"}


def test_upsert_keeps_higher_human_status_and_merges_provenance():
    ir = {"metric_layers": {"atomic": [{"id": "m1", "name": "销售金额", "status": "certified", "certified_by": "李四",
                                        "measure": {"col": "amount", "agg": "sum"}, "provenance": [{"kind": "manual"}]}]}}
    new = M.normalize({"id": "m1", "name": "销售金额", "status": "verified", "measure": {"col": "amount", "agg": "sum"},
                       "provenance": [{"kind": "sql", "source": "v.sql"}]})
    layers, stat = M.upsert_layers(ir, [new])
    assert stat == {"added": 0, "updated": 0, "kept": 1}
    m = layers["atomic"][0]
    assert m["status"] == "certified" and len(m["provenance"]) == 2


def test_allowed_dimensions_follow_verified_relations_and_flag_fan_out():
    c = M.normalize(CONTRACT, IR)
    dims = M.allowed_dimensions(c, IR)
    assert "status" in dims["columns"]
    assert dims["objects"] == [{"object": "customer", "table": "dim_customer", "child_key": "cust_id",
                                "parent_key": "cust_id", "status": "verified"}]
    parent_side = M.normalize({"name": "客户数", "entity": "customer", "measure": {"col": "cust_id", "agg": "count"}}, IR)
    d2 = M.allowed_dimensions(parent_side, IR)
    assert d2["objects"][0]["fan_out_risk"] is True


# ── 指标的汇总方式(DR-130) ─────────────────────────────────────────

@pytest.mark.parametrize("agg,kind,word", [
    ("sum", "additive", "可以相加"), ("count", "additive", "可以相加"),
    ("min", "rollup", "不能相加"), ("max", "rollup", "不能相加"),
    ("avg", "reconstructible", "不能直接相加或再求平均"), ("count_distinct", "opaque", "回到明细重算"),
])
def test_how_a_metric_may_be_rolled_up_follows_from_its_aggregation(agg, kind, word):
    m = M.normalize({"name": "指标", "table": "t", "measure": {"col": "v", "agg": agg}})
    got = M.algebra(m)
    assert got["kind"] == kind and word in got["text"]
    assert got["text"] in M.describe(m)


def test_a_metric_without_a_declared_aggregation_has_no_rollup_rule():
    m = M.normalize({"name": "旧指标", "table": "t", "value_col": "v"})
    assert M.algebra(m) == {"kind": "", "text": ""}


def test_roll_up_text_tolerates_contracts_that_were_not_normalised():
    assert M.algebra({"measure": {"agg": "SUM"}})["kind"] == "additive"
    assert M.algebra({"measure": {"agg": ["sum"]}}) == {"kind": "", "text": ""}
    assert M.algebra({"measure": "sum"}) == {"kind": "", "text": ""}

@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"name": "x", "measure": {"agg": "sum"}},
        *[
            {"name": "m", "filters": [f]}
            for f in [
                None,
                {},
                {"col": "amount", "value": float("inf")},
                {"col": "amount", "op": "in", "value": list(range(51))},
            ]
        ],
    ],
)
def test_incomplete_or_lossy_filters_are_not_compiled(bad):
    with pytest.raises(ValueError):
        M.normalize(bad)


@pytest.mark.parametrize(
    "grain,keys",
    [("day", ["2025-03-01", "2025-03-15", "2025-04-20"]), ("year", ["2025"]), ("quarter", ["2025-Q1", "2025-Q2"])],
)
def test_distinct_customer_count_and_filter_sets(make_sqlite, grain, keys):
    filters = [
        dict(col="cust_id", op="in", value=[10, 11, 12]),
        dict(col="status", op="not_in", value=["cancelled"]),
        dict(col="order_date", op="not_null"),
    ]
    c = M.normalize(dict(CONTRACT, measure={"agg": "count_distinct", "col": "cust_id"}, filters=filters), IR)
    db = _db(make_sqlite)
    sql = M.compile_sql(c, grain=grain, order=False)
    assert "ORDER BY" not in sql
    assert sorted(r[0] for r in M.execute(db, sql)["rows"]) == keys
    assert M.execute(db, M.compile_sql(c))["rows"][0][0] == 2
    c["filters"] = [dict(col="status", op="is_null")]
    assert M.execute(db, M.compile_sql(c))["rows"][0][0] == 0


def test_bound_and_unbound_metric_metadata():
    c = M.normalize(dict(CONTRACT, aliases=list(map(str, range(40))), filters=[dict(col="order_id", value=True)]), IR)
    assert len(c["synonyms"]) == 20 and c["filters"][0]["value"] == 1
    for fn in (
        lambda: M.compile_sql(c, grain="weekend"),
        lambda: M._time_bucket("t", "bad"),
        lambda: M.compile_sql(dict(c, measure={})),
    ):
        with pytest.raises(ValueError):
            fn()
    assert M._lit(M._scalar(None)) == "NULL"
    assert not M.normalize(dict(c, table="", entity="unknown"), IR)["table"]
    assert M.allowed_dimensions({}, IR)["objects"] == []
    assert M.describe({"name": "旧指标"})


def test_relation_dimensions_require_bound_keys_and_strong_evidence():
    rel = dict(
        source_concept="sales_order", target_concept="customer", status="verified", evidence=IR["links"][0]["evidence"]
    )
    ir = {
        "objects": [IR["objects"][0], {"id": "customer", "tables": ["dim_customer"]}, {}],
        "relations": [
            rel,
            dict(rel, status="candidate"),
            dict(rel, evidence={}),
            dict(rel, target_concept="missing"),
            dict(rel, source_concept="unknown", target_concept="absent"),
        ],
    }
    (dim,) = M.allowed_dimensions({"table": "dim_customer"}, ir)["objects"]
    assert dim["fan_out_risk"] and dim["table"] == "fact_sales_order"
    assert [x["table"] for x in M.allowed_dimensions({"table": "fact_sales_order"}, ir)["objects"]] == ["dim_customer"]


@pytest.mark.parametrize(
    "left,right",
    [
        ([], [[0]]),
        ([[]], [[1]]),
        ([[True]], [[1]]),
        ([["a", 1], ["a", 2], ["b", 1]], [["a", 1], ["b", 1], ["b", 2]]),
        ([[1]], [["1"]]),
        ([["A"]], [["B"]]),
    ],
)
def test_malformed_or_different_reference_cannot_verify(left, right):
    assert not M.compare_results({"rows": left}, {"rows": right}, allow_text=True)[0]
    assert not M._close(None, 0, 0.1)
    assert M._close(0.01, 0, 0.1)


def test_missing_and_closed_databases_fail_without_creating_files(make_sqlite, tmp_path):
    import sqlite3

    path = str(tmp_path / "missing.db")
    c = M.normalize(CONTRACT, IR)
    assert M.schema_missing(path, {}) and M.schema_missing(path, c)
    assert M.execute(path, "SELECT 1")["error"]
    assert M.adjudicate(path, c)["status"] == "candidate"
    assert M.adjudicate(path, dict(c, status="certified"))["status"] == "certified"
    assert not (tmp_path / "missing.db").exists()
    db = _db(make_sqlite)
    closed = sqlite3.connect(db)
    closed.close()
    assert M.schema_missing(db, c, connection=closed)
    assert M.schema_missing(db, dict(c, table="absent"))
    assert M.execute(db, "SELECT 1", limit=True)["error"]
    assert M.execute(db, "SELECT nonexistent FROM absent")["error"]


@pytest.mark.parametrize("status", ["verified", "deprecated"])
def test_sql_errors_preserve_only_explicit_review_status(make_sqlite, monkeypatch, status):
    db = _db(make_sqlite)
    c = M.normalize(dict(CONTRACT, status=status), IR)
    monkeypatch.setattr(M, "execute", lambda *a, **kw: {"error": "interrupted"})
    failed = M.adjudicate(db, c)
    assert failed["status"] == ("candidate" if status == "verified" else status)
    assert "interrupted" in failed["evidence"]["error"]
    assert M.adjudicate(db, dict(c, table="missing", entity=""))["status"] == failed["status"]


def test_invalid_references_and_legacy_metadata_are_not_lost(make_sqlite):
    c = M.normalize(CONTRACT, IR)
    db = _db(make_sqlite)
    refs = [
        {"kind": "other"},
        {"kind": "sql", "sql": "SELECT unknown"},
        {"kind": "sql", "sql": "SELECT 0"},
        {"kind": "sql", "sql": "SELECT 1"},
    ]
    result = M.adjudicate(db, c, references=refs)
    assert result["evidence"]["match"] is False and result["status"] == "candidate"
    layers = {"atomic": [None, {}, dict(c, desc="税后口径")]}
    ir = {"metric_layers": layers}
    assert M.counts(ir)["candidate"] == 2 and not M.audit(ir)
    merged, stats = M.upsert_layers(ir, [c])
    assert stats["updated"] == 1 and merged["atomic"][-1]["desc"] == "税后口径"
    assert not M._same_caliber({}, c)
    passed = M.adjudicate(db, c, references=[{"kind": "value", "value": 170}])
    assert not M.audit({"metric_layers": {"atomic": [passed]}}) and passed["status"] == "verified"


def test_grouped_result_error_cannot_mask_a_non_scalar_total(make_sqlite, monkeypatch):
    from unittest.mock import Mock

    db = _db(make_sqlite)
    c = M.normalize(CONTRACT, IR)
    grouped = {"columns": ["month", "sales"], "rows": [["2025-01", 170]]}
    execute = Mock(side_effect=[grouped, {"rows": [[170]]}, grouped, {"error": "interrupted"}])
    monkeypatch.setattr(M, "execute", execute)
    refs = [{"kind": "value", "value": 170}, {"kind": "sql", "sql": "SELECT 1"}]
    wrong = M.adjudicate(db, c, IR, refs)
    assert wrong["status"] == "candidate" and "单行单列" in wrong["evidence"]["error"]
    checked = M.adjudicate(db, c, IR, [{"kind": "sql", "sql": "SELECT 1", "grain": "month"}])
    assert "interrupted" in checked["evidence"]["reference"]["note"]
    assert checked["status"] == "candidate"
