"""Governance boundaries on isolated SQLite files, including migration and bad inputs."""

import sqlite3

import pytest

import data_governance as gov
import server
from tests.unit import test_governance as base
from tests.unit.test_governance_cycle import approve, post, save

shop = base.shop

CARD = dict(table="orders", column="amount", name="含税金额", owner="销售", kind="required")
STANDARD = dict(
    cde_code="SALES.AMT",
    domain="销售",
    version="1",
    definition="含税金额",
    data_type="金额",
    unit="元",
    source="订单字段说明",
    technical="按订单汇总含税金额",
)


@pytest.mark.parametrize(
    "data,reason",
    [
        (dict(owner=""), "责任方"),
        (dict(asset_type="客户"), "资产类型"),
        (dict(data_type="百分之百"), "数据元类型"),
        (dict(cde_code="1id"), "编码"),
        (dict(table="sqlite_schema"), "数据表"),
        (dict(scope_column="state"), "范围列取值"),
        (dict(scope_value="done"), "范围列"),
        (dict(kind="enum", value=[" "]), "枚举值"),
        (dict(kind="maximum", value=True), "有效数值"),
        (dict(kind="minimum", value="Inf"), "有效数值"),
        (dict(kind="minimum"), "有效数值"),
        (dict(sql="SELECT amount AS a, id AS b FROM orders"), "输出字段"),
        (dict(STANDARD, unit=""), "单位"),
        (dict(STANDARD, kind="reference"), "字段约束"),
        (dict(STANDARD, data_type="枚举"), "允许值"),
        (dict(STANDARD, data_type="文本", kind="numeric"), "数值约束"),
        (dict(STANDARD, kind="date"), "不匹配"),
    ],
)
def test_invalid_draft_leaves_no_partial_record(shop, data, reason):
    client, _ = shop
    response = post(client, "draft", **{**CARD, **data})
    assert response.status_code == 400
    assert reason in response.get_json()["error"]
    assert not client.get("/api/governance").get_json()["items"]


def test_profile_handles_non_json_values_and_date_columns(shop):
    _, db = shop
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE imports(binary_value BLOB, amount REAL, day DATE)")
        con.execute("INSERT INTO imports VALUES(?,?,?)", (b"bytes", float("inf"), "2025-04-31"))
    assert gov.profile(db, "imports", "binary_value")["minimum"] == "[二进制]"
    assert gov.profile(db, "imports", "amount")["maximum"] is None
    assert "date" in [a["kind"] for a in gov.suggestions(gov.profile(db, "imports", "day"))]


def test_aliases_stay_with_the_named_field_within_a_sentence(shop):
    client, _ = shop
    document = (
        "发货单号又名发运号。含税金额，又称含税额。"
        "不含税金额（简称：未税额）；含税金额（别名：价税合计、含税总额）。"
        "发票总额的别名是开票额，含税金额另列。"
        "含税金额又称含税价，不含税金额又称未税价。含税金额（别名：含税额,价税合计）"
    )
    draft = save(client, **CARD, document=document)
    assert draft["suggested_aliases"] == ["含税额", "价税合计", "含税总额", "含税价"]


def test_only_matching_document_lines_give_reviewable_aliases(shop):
    client, _ = shop
    draft = save(client, **CARD, document="发货单号 又名：发运号\n含税金额为订单金额\n含税金额 简称：含税额")
    assert draft["suggested_aliases"] == ["含税额"]
    for op, params in [("technical", {}), ("publish", dict(accepted_aliases=["发运号"]))]:
        assert post(client, op, id=draft["id"], reviewer="财务", **params).status_code == 400
    res = post(
        client, "publish", id=draft["id"], reviewer="财务", definition="含增值税的金额", accept_aliases=True
    )
    assert res.get_json()["item"]["definition"] == "含增值税的金额"
    assert res.get_json()["item"]["aliases"] == ["含税额"]


def test_review_rejects_duplicate_releases_and_outdated_checks(shop):
    client, db = shop
    reg = gov.Registry(server.WORK, db)
    assert post(client, "unknown").status_code == 400
    assert post(client, "publish", id="absent", reviewer="财务").status_code == 400
    item = approve(client, **CARD, version="1")
    assert post(client, "draft", **CARD, version="1", replaces=item["id"]).status_code == 400
    revised = save(
        client, **CARD, version="2", replaces=item["id"], sql="select amount * 2 as value from orders"
    )
    assert revised["value_fields"] == ["orders.amount"]
    assert post(client, "publish", id=revised["id"], reviewer="财务").status_code == 200
    reg._check_and_store([item])
    previous = next(x for x in reg.items() if x["id"] == item["id"])
    assert previous["state"] == "retired" and previous["history"] == item["history"]
    assert post(client, "retire", id=item["id"], reviewer="财务").status_code == 400


def test_second_standard_cannot_bypass_replacement(shop):
    client, _ = shop
    for version, status in [("1", 200), ("2", 400)]:
        card = save(client, **CARD, **dict(STANDARD, version=version))
        assert post(client, "technical", id=card["id"], reviewer="技术").status_code == 200
        assert post(client, "publish", id=card["id"], reviewer="业务").status_code == status
    assert len(gov.Registry(server.WORK, shop[1]).items(True)) == 1


def test_unavailable_checks_never_count_as_passes(shop):
    client, db = shop
    item = save(client, **CARD, scope_column="state", scope_value="done")
    for key, changed, reason in [
        ("dtype", "TEXT", "源字段类型"),
        ("scope_dtype", "BLOB", "范围字段"),
        ("kind", "undefined", "未知规则"),
    ]:
        result = gov.check(db, {**item, key: changed})
        assert result["state"] == "error" and reason in result["reason"]
    assert gov.check(db + ".missing", item)["state"] == "error"


def test_scope_respects_sqlite_affinity(shop):
    client, db = shop
    item = save(client, **CARD, scope_column="id", scope_value="01")
    result = gov.check(db, item, "SELECT amount FROM orders WHERE id = '1'")
    assert result["state"] == "passed" and result["rows"] == 1


def test_upload_is_not_attributed_to_local_fields(shop, tmp_path):
    client, db = shop
    reg = gov.Registry(server.WORK, db)
    approve(client, **CARD)
    upload = tmp_path / "external.db"
    with sqlite3.connect(upload) as con:
        con.execute("CREATE TABLE orders(amount INT, extra INT)")
    sql = "SELECT a.amount, b.extra FROM orders a CROSS JOIN up.orders b"
    assert reg.read_fields(sql, upload) == {"orders.amount"}
    assert "未能完成" in reg.blocking(sql="SELECT absent_column FROM orders")


def test_cannot_acknowledge_missing_or_already_handled_alert(shop):
    client, _ = shop
    approve(client, **dict(CARD, kind="minimum", value=90))
    alert = client.get("/api/governance").get_json()["alerts"][0]
    for key, status in [("absent", 400), (alert["id"], 200), (alert["id"], 400)]:
        assert post(client, "ack", id=key, reviewer="值班员").status_code == status

def test_blank_values_are_missing_in_profiles_and_cannot_prove_uniqueness(shop):
    _, db = shop
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE imports(code TEXT);
            INSERT INTO imports VALUES ('A'), (' '), (char(9)), (NULL), ('B');
        """)
    profile = gov.profile(db, "imports", "code")
    assert (profile["missing"], profile["distinct"], profile["minimum"], profile["maximum"]) == (3, 2, "A", "B")
    with sqlite3.connect(db) as con:
        con.execute("DELETE FROM imports WHERE code IS NULL")
    assert [r["kind"] for r in gov.suggestions(gov.profile(db, "imports", "code"))] == ["required"]


def test_numeric_rule_rejects_nonfinite_storage(shop):
    client, db = shop
    item = save(client, **{**CARD, "kind": "numeric"})
    with sqlite3.connect(db) as con:
        con.execute("UPDATE orders SET amount=10")
        con.execute("UPDATE orders SET amount=? WHERE id=1", (float("-inf"),))
    result = gov.check(db, item)
    assert result["state"] == "failed" and result["reasons"] == {"type": 1}
