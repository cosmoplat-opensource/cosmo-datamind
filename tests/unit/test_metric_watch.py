"""指标预警与变化拆解(DR-265):数值逐一与直接写的 SQL 核对。"""
import sqlite3

import pytest

import bp_watch
import metric_options
import metric_watch
import server

client = server.app.test_client()
DB = "examples/demo_metrics.db"


@pytest.fixture(autouse=True)
def rules(tmp_path, monkeypatch):
    monkeypatch.setattr(bp_watch, "_WATCH_F", str(tmp_path / "watch.json"))


def sales():
    return next(m["id"] for m in client.get("/api/metric/options?graph=demo").json["metrics"] if m["id"].endswith("detail.sales"))


def add(**body):
    return client.post("/api/watch", json={"graph": "demo", "metric": sales(), "kind": "drop", "value": 5, **body})


def one(sql):
    with sqlite3.connect(f"file:{DB}?mode=ro", uri=True) as con:
        return con.execute(sql).fetchall()


def test_a_rule_is_checked_against_the_latest_complete_month():
    want = dict(one("SELECT substr(order_date,1,7), sum(amount) FROM fact_sales_order WHERE order_date>='2026-05' GROUP BY 1"))
    item = add(kind="rise", value=10).json
    assert item["month"] == "2026-06" and item["current"] == pytest.approx(want["2026-06"]) and item["before"] == pytest.approx(want["2026-05"])
    assert item["change"] == pytest.approx(100 * (want["2026-06"] / want["2026-05"] - 1))
    assert item["state"] == "alert" and item["value"] == 10                       # 阈值不被当前数值覆盖
    assert add(kind="drop").json["state"] == "ok" and add(kind="above", value=1).json["state"] == "alert"
    listed = client.get("/api/watch?graphs=demo").json
    assert listed["alerts"] == 2 and len(listed["items"]) == 3 and client.get("/api/watch?graphs=other").json["items"] == []


def test_breakdown_matches_the_detail_rows():
    d = client.get(f"/api/watch/breakdown?graph=demo&metric={sales()}&month=2026-02").json
    want = dict(one("SELECT p.prod_name, sum(CASE WHEN o.order_date>='2026-02' THEN o.amount ELSE -o.amount END) FROM fact_sales_order o "
                    "JOIN dim_product p USING(prod_id) WHERE o.order_date>='2026-01' AND o.order_date<'2026-03' GROUP BY 1"))
    product = next(x for x in d["dimensions"] if x["id"] == "obj:dim_product")
    assert d["additive"] and d["delta"] == pytest.approx(sum(want.values()))
    for move in product["moves"]:
        assert move["delta"] == pytest.approx(want[move["value"]]) and move["share"] == pytest.approx(100 * want[move["value"]] / d["delta"])
    assert all(x["values"] > 2 for x in d["dimensions"])
    assert not any(x["id"] == "obj:dim_product:spec" for x in d["dimensions"])      # 规格与产品一一对应,不重复列


def test_a_ratio_is_split_without_shares():
    ratio = next(m for m in client.get("/api/metric/options?graph=demo").json["metrics"] if m["id"].endswith("gross_margin"))
    assert add(metric=ratio["id"]).status_code == 400                              # 有几种统计范围,必须先选
    scope = ratio["scopes"][0]["name"]
    assert add(metric=ratio["id"], scope=scope).status_code == 200
    d = client.get("/api/watch/breakdown", query_string={"graph": "demo", "metric": ratio["id"], "scope": scope, "month": "2026-06"}).json
    assert not d["additive"] and d["dimensions"] and all("share" not in m for x in d["dimensions"] for m in x["moves"])


def test_an_unfinished_month_is_left_out_and_gaps_are_not_compared():
    assert metric_watch._complete("2026-02", "2026-02-28") and not metric_watch._complete("2026-02", "2026-02-27")
    assert metric_watch._previous("2026-01") == "2025-12" and metric_watch._previous("2026-12") == "2026-11"
    rule = {"kind": "drop", "value": 5}
    assert metric_watch.check(rule, {"series": []})["reason"] == "no_data"
    assert metric_watch.check(rule, {"series": [("2026-01", 5), ("2026-03", 1)]})["reason"] == "no_previous"
    assert metric_watch.check(rule, {"series": [("2026-02", 0), ("2026-03", 1)]})["state"] == "unknown"
    assert metric_watch.check(rule, {"series": [("2026-02", -10), ("2026-03", -20)]})["state"] == "alert"     # 负数变得更小也是下降


def test_bad_requests_are_explained():
    for bad in ({"kind": "x"}, {"value": True}, {"value": "5"}, {"value": 0}, {"kind": "above", "value": 1e300}, {"metric": ""}, {"metric": "none"}, {"graph": "none"}, {"scope": "没有"}):
        assert add(**bad).status_code == 400, bad
    assert add().status_code == 200 and add().status_code == 409
    rid = client.get("/api/watch").json["items"][0]["id"]
    assert client.post("/api/watch/delete", json={"id": rid}).status_code == 200 and client.post("/api/watch/delete", json={"id": rid}).status_code == 404
    for query in ("graph=demo&month=2026-13", "graph=demo&month=2026-06&metric=none", "graph=none&month=2026-06"):
        assert client.get("/api/watch/breakdown?" + query).status_code == 400


def test_one_failing_rule_does_not_hide_the_others(monkeypatch):
    add()
    add(kind="above", value=1)
    real, calls = metric_watch.monthly, []

    def sometimes(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("locked")
        return real(*args, **kwargs)
    monkeypatch.setattr(metric_watch, "monthly", sometimes)
    states = [i["state"] for i in client.get("/api/watch").json["items"]]
    assert states == ["unknown", "alert"]


def test_the_number_of_rules_is_limited(monkeypatch):
    monkeypatch.setattr(metric_watch, "MAX_RULES", 1)
    assert add().status_code == 200 and add(value=6).status_code == 409
    assert metric_options.Refused("x").message == "x"
