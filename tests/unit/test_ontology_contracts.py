"""业务口径在问数、复核和交付格式中的一致性。数据均由用例构造。"""

import sqlite3
from copy import deepcopy

import pytest

import governance_model as gm
import ir_relational
import metric_contract as mc
import osi_export
import query_evidence
import server
from tests.unit.test_governance import sales_ir, post
from tests.unit import test_governance as fixtures
from tests.unit.test_governance_cycle import save

shop = fixtures.shop


@pytest.fixture(autouse=True)
def isolated_model_caches(monkeypatch):
    # 合成模型和示例模型可能共用同一路径，避免将临时解析结果带到下一个测试。
    for attr in ("_DEMO_FITS", "_SOURCE_KEYS_CACHE"):
        monkeypatch.setattr(server, attr, {})


def amount(**kw):
    return {**sales_ir()["metric_layers"]["atomic"][0], **kw}


def test_multi_model_contract(monkeypatch):
    one = sales_ir()
    two = {"objects": [{"id": "products", "table": "products"}]}
    monkeypatch.setattr(server, "load_ir_edited", {"orders": one, "catalog": two}.get)
    for order in (["orders"], ["orders", "catalog"], ["catalog", "orders"]):
        ir = server._anchor_ir(order)[0]
        matches = query_evidence.contracts("已交付金额", ir)
        assert len(matches) == 1
        assert query_evidence.contract_problem("select sum(amount) from orders", matches)
        assert not query_evidence.contract_problem(mc.compile_sql(amount()), matches)
    assert one == sales_ir()


def test_same_name_two_ids(monkeypatch):
    other = amount(id="received", filters=[])
    layers, counts = mc.upsert_layers(sales_ir(), [other])
    assert counts["added"] == 1
    assert len(layers["atomic"]) == 2
    monkeypatch.setattr(server, "load_ir_edited", lambda key: {"metric_layers": {"atomic": [amount(id=key)]}})
    matches = query_evidence.contracts("已交付金额", server._anchor_ir(["a", "b"])[0])
    assert len(matches) == 2
    assert query_evidence.contract_problem(mc.compile_sql(amount()), matches)


@pytest.mark.parametrize(
    "change", [{"status": "deprecated"}, {"evidence": {"match": False}}, {"evidence": {"error": "字段已删除"}}]
)
def test_suspended_metric_preserves_history_and_blocks_reads(shop, monkeypatch, change):
    client, db = shop
    ir = sales_ir()
    item = ir["metric_layers"]["atomic"][0]
    item.update(change)
    monkeypatch.setattr(server, "_metric_graph_ir", lambda: ir)
    name = item["name"]
    assert client.get("/api/metric/quick", query_string={"name": name}).status_code == 409
    assert client.get("/api/metric/lineage", query_string={"name": name}).json["metric"]["status"] == item["status"]
    assert not server._direct_plan(name, ir)["analyses"]
    assert not server._checked_plan_sql(name, mc.compile_sql(item), ir)[0]
    assert not server._metric_cards(name, ir)
    assert not osi_export.semantic_model(ir)["semantic_model"][0].get("metrics")
    with sqlite3.connect(":memory:") as con:
        ir_relational.project(ir, con)
        assert con.execute("select status from ont_metric").fetchone()[0] == item["status"]
        assert not con.execute("select 1 from v_consumable_metric").fetchall()


def test_ratio_uses_observation_counts(make_sqlite):
    db = make_sqlite({"batches": ("ok int, inspected int, sku text", [(8, 10, "A"), (81, 90, "A"), (0, 0, "B")])})
    m = dict(
        name="一次交检合格率",
        table="batches",
        unit="%",
        dimensions=["sku"],
        measure={"agg": "ratio", "col": "ok", "denominator": "inspected", "basis": "初检件"},
    )
    sql = mc.compile_sql(m, dimensions=["sku"])
    with sqlite3.connect(db) as con:
        assert con.execute(sql).fetchall() == [("A", 89), ("B", None)]
    assert gm.metric_fields(m) == {"batches.ok", "batches.inspected", "batches.sku"}
    assert "inspected" in mc.describe(m)
    assert not query_evidence.contract_problem(mc.compile_sql(m), [m])
    assert "NULLIF" in osi_export._metric_expression(m)
    for key in ["basis", "denominator"]:
        broken = deepcopy(m)
        del broken["measure"][key]
        with pytest.raises(ValueError):
            mc.normalize(broken)
    m["measure"]["denominator"] = "absent"
    assert mc.schema_missing(db, m)


def test_month_end_per_warehouse(make_sqlite):
    db = make_sqlite(
        {
            "stock": (
                "day text, warehouse text, qty int",
                [
                    ("2024-01-01", "A", 10),
                    ("2024-01-31", "A", 40),
                    ("2024-01-31", "B", 8),
                    ("2024-02-01", "A", 2),
                    ("2024-02-29", "B", 5),
                    ("2024-03-31", "A", 5),
                    ("2024-03-31", "A", 5),
                ],
            )
        }
    )
    m = dict(
        name="期末库存",
        table="stock",
        unit="件",
        time={"col": "day", "grain": ["month"]},
        measure={"agg": "period_end", "col": "qty", "keys": ["warehouse"], "missing": "null"},
    )
    with sqlite3.connect(db) as con:
        assert con.execute(mc.compile_sql(m, grain="month")).fetchall() == [
            ("2024-01", 48),
            ("2024-02", None),
            ("2024-03", None),
        ]
        assert con.execute(mc.compile_sql(m, grain="month", dimensions=["warehouse"])).fetchone() == (
            "2024-01",
            "A",
            40,
        )
    assert "stock.warehouse" in gm.metric_fields(m)
    assert "期末" in mc.describe(m)
    with pytest.raises(ValueError):
        mc.compile_sql({**m, "time": {}})


@pytest.mark.parametrize("op", ["in", "not_in"])
def test_filter_limits_never_change_values(op):
    for vals in [list(range(51)), list(reversed(range(51))), ["长" * 201]]:
        with pytest.raises(ValueError):
            mc.compile_sql(amount(filters=[dict(col="state", op=op, value=vals)]))


@pytest.mark.parametrize("semantic,usable", [("rejected", False), ("disputed", False), ("pass", True)])
def test_semantic_review_in_projections(semantic, usable):
    ir = {
        "objects": [{"name": "发票", "tables": ["invoice"]}, {"name": "客户", "tables": ["client"]}],
        "relations": [
            {
                "id": "billing",
                "source_concept": "发票",
                "target_concept": "客户",
                "role": "购方",
                "status": "verified",
                "semantic_status": semantic,
                "evidence": {"child_key": "client_id", "parent_key": "id"},
            }
        ],
    }
    with sqlite3.connect(":memory:") as con:
        ir_relational.project(ir, con)
        assert con.execute("select count(bound_table) from ont_object").fetchone() == (2,)
        assert con.execute("select count(*) from ont_evidence").fetchone() == (1,)
        assert bool(con.execute("select * from v_verified_join").fetchall()) == usable
    assert bool(osi_export.semantic_model(ir)["semantic_model"][0].get("relationships")) == usable


def publish(client, **kw):
    fields = dict(
        kind="minimum",
        value=0,
        cde_code="ORD.AMT",
        domain="销售",
        version="1",
        definition="订单含税金额",
        technical="订单原值",
        unit="元",
        source="核算说明",
        data_type="金额",
    )
    entry = save(client, **{**fields, **kw})
    assert post(client, "technical", id=entry["id"], reviewer="甲").status_code == 200
    return entry["id"]


def test_technical_review_cannot_be_reused(shop):
    client, _ = shop
    code = publish(client)
    assert post(client, "publish", id=code, reviewer="乙", definition="订单不含税金额").status_code == 400
    assert post(client, "publish", id=code, reviewer="乙").status_code == 200
    future = publish(client, replaces=code, version="2", effective="2099-01-01")
    assert post(client, "publish", id=future, reviewer="乙").status_code == 400


def test_snapshot_and_current_units(shop, monkeypatch):
    client, db = shop
    ir = sales_ir()
    code = publish(client)
    first = post(client, "publish", id=code, reviewer="乙").json["item"]
    gm.attach(ir, [first])
    monkeypatch.setattr(server, "_metric_graph_ir", lambda: ir)
    monkeypatch.setattr(server, "_source_graph_path", lambda x: db)
    url = "/api/metric/quick?name=已交付金额"
    assert client.get(url).status_code == 200
    second = publish(client, replaces=code, version="2", unit="万元")
    assert post(client, "publish", id=second, reviewer="乙").status_code == 200
    info = client.get("/api/metric/lineage?name=已交付金额").json
    assert info["build_standards"][0]["unit"] == "元" and info["standards"][0]["unit"] == "万元"
    assert info["standard_changes"] and client.get(url).status_code == 409
    assert not server._checked_plan_sql("已交付金额", mc.compile_sql(amount()), ir)[0]


def test_terms_require_the_requested_measure_and_scale(shop):
    client, db = shop
    with sqlite3.connect(db) as con:
        con.executescript("""CREATE TABLE devices(id TEXT, rated REAL, measured REAL);
                             INSERT INTO devices VALUES ('M01',380,372);""")
    for col, term, domain in [("rated", "额定电压", "设备台账"), ("measured", "实测电压", "运行监测")]:
        code = publish(
            client,
            table="devices",
            column=col,
            cde_code="DEV." + col.upper(),
            name=term,
            aliases=["电压"],
            unit="V",
            data_type="数值",
            domain=domain,
            technical="伏特",
            definition=term,
        )
        assert post(client, "publish", id=code, reviewer="乙").status_code == 200
    ir = {"objects": [{"id": "devices", "table": "devices"}]}

    def check(sql, question="M01额定电压"):
        return server._checked_plan_sql(question, sql, ir)[0]

    raw = "select rated from devices where id='M01'"
    assert check(raw)
    assert not check(raw, "查询M01电压")
    assert not check("select measured from devices where rated>0")
    assert not check("select measured from devices", "设备台账电压")
    assert check("select count(*) as n from devices where rated>350", "额定电压超过350的设备数量")
    wrapped = "with d as (select rated as v from devices) select v from d"
    assert check(wrapped)
    assert not check(wrapped.replace("rated as", "rated/100 as"))
    assert check("select rated / 1000.0 as kv from devices", "查询额定电压（kV）")
    for expression in ("rated / 100.0", "rated / 1000", "rated", "rated * 0 + measured"):
        assert not check(f"select {expression} as kv from devices", "查询额定电压（kV）")


def test_role_bindings_survive_selection_order_and_review(monkeypatch):
    models = {}
    for verb, key in [("售达方", "sold_id"), ("送达方", "ship_id")]:
        models[key] = {
            "objects": [dict(id="o", table="orders"), dict(id="c", table="companies")],
            "links": [
                dict(
                    source="o",
                    target="c",
                    verb=verb,
                    relation_id=key,
                    status="asserted",
                    evidence=dict(child_key=key, parent_key="id"),
                )
            ],
        }
    monkeypatch.setattr(server, "load_ir_edited", models.get)
    keys = list(models)
    ir = server._anchor_ir(keys)[0]
    assert ir == server._anchor_ir(keys[::-1])[0]
    assert {r["verb"] for r in ir["links"]} == {"售达方", "送达方"}
    for key in keys:
        sql = f"SELECT c.name FROM orders o JOIN companies c ON o.{key}=c.id"
        assert server._validate_sql_ontology(sql, ir, strict=True)[0]
    models["ship_id"]["links"][0]["human_review"] = "rejected"
    denied = server._anchor_ir(keys)[0]
    assert not server._validate_sql_ontology(sql, denied, strict=True)[0]
    assert all("送达方" not in row for row in server._join_hints(denied, ["orders", "companies"]))


def test_metric_reads_reject_stale_version(shop):
    client, _ = shop
    record = client.get("/api/metrics").json["atomic"][0]
    params = dict(name=record["id"], version="stale")
    for endpoint in ["lineage", "quick"]:
        assert client.get("/api/metric/" + endpoint, query_string=params).status_code == 409
        response = client.get("/api/metric/" + endpoint, query_string={**params, "version": record["model_version"]})
        assert response.status_code == 200 and response.json["version"] == record["model_version"]


def test_matching_answer_card_requires_actual_calculation():
    ir = sales_ir()
    anchor = {"explanation": {"used_tables": ["orders"]}}
    for sql, count in [("SELECT id FROM orders", 0), (mc.compile_sql(amount()), 1)]:
        cards = server._answer_metric_cards("已交付金额", ir, [{"sql": sql}], anchor, "demo")
        assert len(cards) == count
        if count:
            assert cards[0]["id"] == amount()["id"]


def test_table_bindings_and_repeated_model_ids_are_unambiguous():
    entry = dict(name="多表对象", tables=["orders", "products", "orders"])
    with sqlite3.connect(":memory:") as con:
        ir_relational.project({"objects": [entry]}, con)
        assert con.execute("select count(*) from ont_object_table").fetchone() == (2,)
        assert con.execute("select bound_table from ont_object").fetchone() == (None,)
    import workload_concepts

    a = {"objects": [dict(id="x", table="orders")]}
    b = {
        "objects": [dict(id="x", table="products"), dict(id="c", table="companies")],
        "links": [dict(source="x", target="c", role="制造商")],
    }
    ir = workload_concepts.merge_models([("a", "1", a), ("b", "1", b)])
    ids = {o["id"]: o["table"] for o in ir["objects"]}
    assert len(ids) == 3 and ids[ir["links"][0]["source"]] == "products"


def test_reconciliation_blocks_and_recovers_from_real_reference(shop, monkeypatch):
    client, db = shop
    ir = sales_ir()
    m = amount(filters=[])
    ref = dict(kind="sql", sql="SELECT SUM(amount) FROM orders WHERE state='done'")
    item = mc.adjudicate(db, m, references=[ref])
    assert item["status"] == "certified" and item["evidence"]["match"] is False
    ir["metric_layers"]["atomic"] = [item]
    monkeypatch.setattr(server, "_metric_graph_ir", lambda: ir)
    monkeypatch.setattr(server, "_source_graph_path", lambda _: db)
    url = "/api/metric/quick?name=已交付金额"
    assert client.get(url).status_code == 409
    checked = mc.adjudicate(db, amount(), references=[ref])
    assert checked["evidence"]["match"] is True
    ir["metric_layers"]["atomic"] = [checked]
    assert client.get(url).json["data"]["rows"] == [{"已交付金额": 100}]


def test_automatic_period_end_calculation(shop, monkeypatch):
    client, db = shop
    with sqlite3.connect(db) as con:
        con.executescript("""CREATE TABLE stock(day TEXT,warehouse TEXT,qty INTEGER);
                             INSERT INTO stock VALUES('2024-02-01','A',10),('2024-02-29','A',40);""")
    m = dict(
        id="qty",
        name="期末库存",
        table="stock",
        unit="件",
        time={"col": "day", "grain": ["month"]},
        measure={"agg": "period_end", "col": "qty", "keys": ["warehouse"], "missing": "null"},
        status="certified",
    )
    ir = dict(objects=[dict(id="stock", name="stock", table="stock")], metric_layers={"atomic": [m]})
    monkeypatch.setattr(server, "_metric_graph_ir", lambda: ir)
    monkeypatch.setattr(server, "_source_graph_path", lambda _: db)
    result = client.get("/api/metric/quick?name=qty")
    assert result.json["data"]["rows"] == [{"期间": "2024-02", "期末库存": 40}]
    plan = server._direct_plan("期末库存", ir)
    sql = plan["analyses"][0]["sql"]
    assert server._checked_plan_sql("期末库存", sql, ir, strict=True) == (True, "")
    assert not server._checked_plan_sql("期末库存", "SELECT AVG(qty) FROM stock", ir)[0]
    assert not osi_export.semantic_model(ir)["semantic_model"][0].get("metrics")


@pytest.mark.parametrize("field,value", [("id", "a" * 257), ("dimensions", ["x"] * 21), ("inputs", ["M"] * 21)])
def test_definition_limits_do_not_change_identity_or_inputs(field, value):
    with pytest.raises(ValueError):
        mc.normalize(amount(**{field: value}))


def test_missing_counts_are_not_treated_as_zero(make_sqlite):
    db = make_sqlite({"pieces": ("ok int, n int, state text", [(8, 10, "A"), (None, 4, "B")])})
    m = dict(name="合格率", unit="%", table="pieces", measure=dict(agg="ratio", col="ok", denominator="n", basis="件"))
    with sqlite3.connect(db) as con:
        assert con.execute(mc.compile_sql(m)).fetchone() == (None,)
        m["filters"] = [dict(col="state", op="=", value="A")]
        assert con.execute(mc.compile_sql(m)).fetchone() == (80,)
        assert con.execute("SELECT " + osi_export._metric_expression(m) + " FROM pieces").fetchone() == (80,)


def test_failed_reference_is_retried(shop):
    client, db = shop
    import metric_pipeline

    m = amount()
    ref = {"kind": "sql", "sql": "SELECT SUM(amount) FROM ledger"}
    checked = mc.adjudicate(db, m, references=[ref])
    assert mc.suspension(checked)
    with sqlite3.connect(db) as con:
        con.execute("CREATE VIEW ledger AS SELECT amount FROM orders WHERE state='done'")
    out = metric_pipeline.readjudicate(db, {"metric_layers": {"atomic": [checked]}})
    item = out["metric_layers"]["atomic"][0]
    assert item["evidence"]["match"] is True and not mc.suspension(item)


def test_physical_table_names_are_not_object_ids():
    ir = {
        "objects": [dict(id="o", name="Order", tables=["orders"]), dict(id="c", name="Customer", tables=["customers"])],
        "relations": [
            dict(
                source_concept="Order",
                target_concept="Customer",
                role="buyer",
                relation_id="r1",
                evidence=dict(child_key="customer_id", parent_key="id"),
                status="verified",
            )
        ],
    }
    with sqlite3.connect(":memory:") as con:
        ir_relational.project(ir, con)
        assert con.execute("SELECT source_obj,target_obj,role,relation_ref FROM ont_relation").fetchone() == (
            "o",
            "c",
            "buyer",
            "r1",
        )
    model = osi_export.semantic_model(ir)["semantic_model"][0]
    assert model["relationships"][0]["from"] == "orders"
    assert model["relationships"][0]["to"] == "customers"
