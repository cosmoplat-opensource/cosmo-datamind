"""Public review workflow and aggregate quality results. All order rows are local fixtures."""

import csv
import io
import sqlite3

import pytest
import data_governance as gov
import server
from tests.unit import test_governance as examples
from tests.unit.test_governance_cycle import approve, save, post

shop = examples.shop


def report(client, view, **params):
    r = client.get("/api/governance", query_string={"view": view, **params})
    assert r.status_code == 200, r.get_json()
    return r.get_json()


@pytest.mark.parametrize(
    "kind,value,expected",
    [
        ("minimum", 50, {"missing": 1, "type": 1, "below": 1}),
        ("maximum", 75, {"missing": 1, "type": 1, "above": 2}),
        ("numeric", None, {"missing": 1, "type": 1}),
        ("unique", None, {"missing": 1, "duplicate": 1}),
        ("text", None, {"missing": 1, "type": 4}),
        ("required", None, {"missing": 1}),
    ],
)
def test_quality_reason_counts_partition_failures(shop, kind, value, expected):
    client, db = shop
    with sqlite3.connect(db) as con:
        con.executemany(
            "INSERT INTO orders(amount,state) VALUES(?, 'done')",
            [(None,), ("unknown",), (45,), (70,), (100,)],
        )
    c = save(client, kind=kind, value=value, scope_column="state", scope_value="done")
    ck = c["check"]
    assert ck["rows"] == 6 and ck["reasons"] == expected
    assert sum(expected.values()) == ck["invalid"]
    assert "unknown" not in str(ck)


def test_enum_dates_spaces_and_empty_range_are_distinct(shop):
    client, db = shop
    with sqlite3.connect(db) as con:
        con.executemany(
            "INSERT INTO orders(state) VALUES(?)", [("2024-02-29",), ("2025-02-29",), (" ",), (None,)]
        )
    assert save(client, kind="date", column="state")["check"]["reasons"] == {"date": 3, "missing": 2}
    assert save(client, kind="enum", value=["done", "pending"], column="state")["check"]["reasons"] == {
        "enum": 2,
        "missing": 2,
    }
    assert save(client, kind="unique", column="state")["check"]["reasons"] == {"missing": 2}
    c = save(client, kind="required", scope_column="state", scope_value="missing")
    assert c["check"]["state"] == "unchecked" and not c["check"]["reasons"]


def test_recheck_updates_diagnosis_even_when_error_count_is_constant(shop):
    client, db = shop
    c = approve(client, kind="minimum", value=80)
    assert c["check"]["reasons"] == {"below": 1}
    with sqlite3.connect(db) as con:
        con.execute("UPDATE orders SET amount=NULL WHERE amount=60")
    reg = gov.Registry(server.WORK, db)
    reg.refresh()
    current = reg.items()[0]
    assert len(current["history"]) == len(c["history"]) + 1
    assert current["check"]["reasons"] == {"missing": 1}
    assert reg.alerts([current])[0]["check"]["reasons"] == {"missing": 1}


def test_register_filter_csv_one_snapshot_and_ambiguity(shop):
    client, _ = shop
    c = approve(
        client,
        kind="minimum",
        value=80,
        name="销售金额",
        domain="销售",
        owner="  =1+1",
        version="1",
        aliases=["单号"],
        definition="金额,含税",
    )
    approve(
        client,
        name="工单号",
        aliases=["单号"],
        table="production",
        column="id",
        domain="生产",
        asset_type="数据产品",
    )
    save(client, name="不可见草稿", domain="销售")
    data = report(
        client,
        "register",
        domain="销售",
        state="published",
        q="单号",
        outcome="failed",
        asset_type="物理表",
        download="csv",
    )
    assert data["count"] == 1 and data["total"] == 3 and data["ids"] == [c["id"]]
    assert data["domains"] == ["生产", "销售"] and data["summary"]["failed"] == 1
    assert data["csv"].startswith("\ufeff")
    rows = list(csv.DictReader(io.StringIO(data["csv"].lstrip("\ufeff"))))
    assert len(rows) == 1
    assert rows[0]["业务定义"] == "金额,含税" and rows[0]["责任方"] == "'=1+1"
    assert rows[0]["异常数"] == "1" and rows[0]["业务域"] == "销售"
    assert "不可见草稿" not in data["csv"]
    assert report(client, "register", q="不存在")["count"] == 0
    assert report(client, "register", owner="核算组", asset_type="数据产品")["count"] == 1
    assert report(client, "register", outcome="reference")["count"] == 2
    assert report(client, "register", state="draft")["count"] == 1
    assert "csv" not in report(client, "register")
    assert report(client, "review", id=c["id"])["conflicts"][0]["domain"] == "生产"


def test_revision_differences_include_removed_actions_and_pending_synonyms(shop):
    client, _ = shop
    a = approve(
        client,
        name="销售净额",
        domain="销售",
        kind="minimum",
        value=80,
        actions=["review"],
        version="v1",
        aliases=["净金额"],
    )
    approve(client, name="产量", table="production", column="id", aliases=["合计额"], domain="生产")
    b = save(
        client,
        name="销售净额",
        domain="销售",
        version="v2",
        kind="minimum",
        value=0,
        replaces=a["id"],
        document="销售净额（又名：合计额）",
        actions=["issue"],
        aliases=["净金额"],
    )
    panel = report(client, "review", id=b["id"])
    assert panel["changes"] == [
        {"label": "阈值或允许值", "before": 80.0, "after": 0.0},
        {"label": "关联动作", "before": ["review"], "after": ["issue"]},
    ]
    assert panel["actions_added"] == ["issue"] and panel["actions_removed"] == ["review"]
    assert panel["versions"][0]["version"] == "v2" and panel["versions"][1]["version"] == "v1"
    assert panel["conflicts"][0]["term"] == "合计额" and panel["conflicts"][0]["pending"]
    assert any(i["type"] == "指标" for i in panel["impact"])
    assert all(i["id"] not in {a["id"], b["id"]} for i in panel["impact"])
    assert post(client, "publish", id=b["id"], reviewer="乙").status_code == 200
    assert not report(client, "review", id=b["id"])["conflicts"]
    assert report(client, "review", id=b["id"])["versions"][1]["state"] == "retired"
    assert report(client, "register", state="retired")["ids"] == [a["id"]]


def test_review_detects_superseded_base_and_incomplete_revision_chain(shop):
    client, db = shop
    v1 = approve(client, version="v1")
    other = save(client, replaces=v1["id"], version="v2b")
    approve(client, replaces=v1["id"], version="v2")
    assert report(client, "review", id=other["id"])["stale"]
    assert post(client, "publish", id=other["id"], reviewer="乙").status_code == 400
    assert client.get("/api/governance?view=review&id=missing").status_code == 400
    for query in [
        "view=register&state=other",
        "view=register&download=other",
        "view=register&outcome=other",
        "view=other",
    ]:
        assert client.get("/api/governance?" + query).status_code == 400


def test_batch_impact_combines_paths_without_drafts_or_duplicate_actions(shop):
    client, _ = shop
    card = approve(
        client,
        name="订单合计",
        column="pid",
        asset_type="指标",
        sql="SELECT SUM(amount) AS total FROM orders WHERE margin>0",
        actions=["ship"],
    )
    save(client, name="待核对", actions=["draft"])
    r = post(client, "impact", fields=["orders.amount", "orders.margin", "orders.amount", "orders.unknown"])
    assert r.status_code == 200
    data = r.get_json()
    assert data["unknown"] == ["orders.unknown"] and data["actions"] == ["ship"]
    row = next(x for x in data["dependents"] if x["id"] == card["id"])
    assert len(row["paths"]) == 2 and data["affected_fields"] == ["orders.amount", "orders.margin"]
    for fields in [[], ["orders"], [1], ["orders.id"] * 51]:
        assert post(client, "impact", fields=fields).status_code == 400


def test_status_change_invalidates_display_without_count_change(shop):
    client, _ = shop
    card = approve(client, kind="minimum", value=40)
    loaded = client.get("/api/governance").get_json()["snapshot"]
    assert report(client, "register", state="published")["snapshot"] == loaded
    assert post(client, "retire", id=card["id"], reviewer="复核人").status_code == 200
    after = report(client, "register")
    assert after["total"] == 1 and after["snapshot"] != loaded
    assert report(client, "review", id=card["id"])["snapshot"] == after["snapshot"]
    assert post(client, "impact", fields=["orders..amount"]).status_code == 400
