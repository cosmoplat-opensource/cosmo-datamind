"""DR-195. Regression tests use an isolated synthetic source, no remote services."""

import json
from pathlib import Path
import sqlite3

import pytest
import server
import build_evidence
import bp_eval
from tests.patching import patch_everywhere
import srv_state
import metric_contract
from tests.ui_page import page_source


def sales_ir():
    metric = metric_contract.normalize(
        {
            "name": "已交付金额",
            "status": "certified",
            "table": "orders",
            "measure": {"col": "amount", "agg": "sum"},
            "filters": [{"col": "state", "op": "=", "value": "done"}],
            "unit": "元",
            "certified_by": "reviewer",
        }
    )
    return {
        "objects": [{"id": t, "cn": t, "name": t, "table": t} for t in ("orders", "production", "products")],
        "metric_layers": {"atomic": [metric]},
        "links": [
            {
                "source": t,
                "target": "products",
                "status": "verified",
                "evidence": {"child_key": "pid", "parent_key": "pid"},
            }
            for t in ("orders", "production")
        ],
    }


@pytest.fixture
def shop(make_sqlite, monkeypatch, tmp_path):
    db = make_sqlite(
        {
            "orders": (
                "id INT, state TEXT, amount REAL, margin REAL, pid INT",
                [(1, "done", 100, 20, 1), (2, "pending", 60, None, 1)],
            ),
            "production": ("id INT, pid INT", [(1, 2), (2, 1)]),
            "products": ("pid INT PRIMARY KEY", [(1,), (2,)]),
        }
    )
    ir = sales_ir()
    for k, v in dict(
        DB=db,
        WORK=str(tmp_path),
        UPLOAD_DB=db + ".missing",
        _active_ir=lambda: ir,
        _anchor_ir=lambda keys: (ir, ["demo"], ""),
        _metric_graph_ir=lambda: ir,
        _active_graph_key=lambda: "demo",
        _match_qa_skill=lambda q: None,
        _repair_sql=lambda *a, **kw: None,
        _verify_answer=lambda *a, **kw: None,
        narrative_llm=lambda *a, **kw: "结果",
        _QA_CACHE={},
    ).items():
        patch_everywhere(monkeypatch, k, v)
    return server.app.test_client(), db


def plan(monkeypatch, *sql):
    monkeypatch.setattr(
        server,
        "agent_sql_plan",
        lambda *a, **kw: {"analyses": [{"title": str(i), "sql": s} for i, s in enumerate(sql)]},
    )


def test_certified_contract_blocks_wrong_scope_in_all_modes(shop, monkeypatch):
    client, db = shop
    for sql in [
        "select sum(amount) from orders",
        "select avg(amount) from orders where state='done'",
        "select sum(amount) from orders where state='done' OR 1=1",
        "select sum(amount) from orders /* where state='done' */",
        "select sum(amount) from orders where state='done' union all select amount from orders",
    ]:
        plan(monkeypatch, sql)
        for style in ("exact", "report"):
            body = {"q": "核对已交付金额", "graphs": ["demo"], "answer_style": style, "nocache": True}
            d = client.post("/api/chat", json=body).get_json()
            assert not d["results"] and "口径" in d["narrative"] and not d["metric_cards"]
        stream = client.post("/api/chat/stream", json=body).get_data(as_text=True)
        assert "口径" in stream and '"type": "result"' not in stream
    plan(monkeypatch, "SELECT ROUND(SUM(o.amount),2) AS total FROM orders o WHERE o.state='done'")
    good = client.post("/api/chat", json=body).get_json()
    assert good["results"][0]["data"]["rows"][0]["total"] == 100
    assert good["metric_cards"][0]["status"] == "certified"


def test_relation_needs_evidence_and_trace_needs_business_key(shop, monkeypatch):
    import cq_check

    ir = sales_ir()
    for sql in [
        "SELECT * FROM orders s JOIN production p ON s.id=p.id",
        "select * from orders s join production p using(id)",
        'SELECT * FROM "orders" s JOIN "production" p ON ("p"."id" = s."id")',
        "SELECT * FROM orders s, production p WHERE p.id=s.id",
    ]:
        assert not server._validate_sql_ontology(sql, ir, strict=True)[0], sql
    assert server._validate_sql_ontology("select * from orders s join products p on s.pid=p.pid", ir, True)[0]
    trace = cq_check.check_one("追溯这笔订单的生产工单", ir, expect=["orders", "production"])
    assert trace["verdict"] == "partial" and "追溯" in trace["reason"]
    assert cq_check.check_one("按产品汇总", ir, expect=["orders", "production"])["verdict"] == "answerable"
    plan(
        monkeypatch,
        "select p.id from orders s join products d on s.pid=d.pid join production p on d.pid=p.pid where s.id=1",
    )
    data = shop[0].post("/api/chat", json={"q": "追溯这笔订单的生产工单", "answer_style": "exact"}).get_json()
    assert not data["results"] and "追溯" in data["narrative"]


def test_evaluation_recomputes_gold_distinguishes_filter_and_retrieves_chinese(monkeypatch, tmp_path):
    golds = bp_eval._eval_items()
    for it in (i for i in golds if not i.get("refuse")):
        assert all(t.lower() in bp_eval._ctx_graph(it["q"]).lower() for t in it["gold_tables"]), it["id"]
    patch_everywhere(monkeypatch, "_EVAL_RES_F", str(tmp_path / "run.json"))
    patch_everywhere(monkeypatch, "EVAL_JOB", {})

    def gen(question, ctx, model=None):
        it = next(i for i in golds if i["q"] == question)
        if it.get("refuse"):
            return "", it["why"]
        sql = it["gold_sql"]
        if it["id"] in ("Q1", "Q5"):
            sql += " WHERE status <> 'returned'"
        if it["id"] in ("Q2", "Q8"):
            sql += " AND status <> 'returned'"
        return sql, ""

    patch_everywhere(monkeypatch, "_eval_sql_gen", gen)
    bp_eval._run_eval_thread("offline")
    out = json.loads((tmp_path / "run.json").read_text())
    c = out["arms"]["C"]
    # 用参考 SQL 作答时,只有两期相减和两项相除的 3 题被本体约束误拦(待 PR #161 修复),其余全部答对
    blocked = [i["id"] for i in out["items"] if any("本体约束拦截" in (r.get("err") or "") for r in i["arms"]["C"]["runs"])]
    assert blocked == ["Q12", "Q27", "Q28"] and c["correct"] == len(golds) - len(blocked)
    assert c["strict"] == 22 and c["scope_match"] == 24
    assert out["items"][1]["arms"]["C"]["scope_match"] is False
    assert c["coverage"] == 27


def test_evaluation_reports_corrupt_input_and_history(tmp_path, monkeypatch):
    p = tmp_path / "bad.json"
    for k in ("_EVAL_SET_F", "_EVAL_RES_F"):
        patch_everywhere(monkeypatch, k, str(p))
    client = server.app.test_client()
    p.write_bytes(b"\xff\xfe")
    for url in ("/api/eval/set", "/api/eval/results"):
        r = client.get(url)
        assert r.status_code == 422 and "编码" in r.get_json()["error"]
    p.write_text('{"items":[{"q":"中文"}]}', encoding="utf-8-sig")
    assert bp_eval._eval_items()[0]["q"] == "中文"


def post(client, op, **fields):
    return client.post("/api/governance", json={"op": op, **fields})


def test_rule_review_quality_partial_and_action(shop, monkeypatch):
    client, db = shop
    before = Path(db).read_bytes()
    assert post(client, "profile", table="orders", column="margin").get_json()["profile"]["missing"] == 1
    rule = dict(
        table="orders",
        column="margin",
        kind="required",
        name="实际毛利",
        owner="财务",
        aliases=["实毛"],
        actions=["notify"],
        source="核算制度",
    )
    proposal = post(client, "draft", **rule).get_json()["item"]
    key = proposal["id"]
    assert proposal["state"] == "draft" and proposal["check"]["state"] == "failed"
    plan(monkeypatch, "select sum(amount) as total from orders", "select sum(margin) as total from orders")
    query = {"q": "金额和实际毛利", "graphs": ["demo"]}
    assert len(client.post("/api/chat", json=query).get_json()["results"]) == 2
    assert post(client, "publish", id=key).status_code == 400
    assert post(client, "publish", id=key, reviewer="复核员").status_code == 200
    d = client.post("/api/chat", json=query).get_json()
    assert len(d["results"]) == 1 and d["results"][0]["data"]["rows"] == [{"total": 160.0}]
    assert d["answer_status"]["state"] == "partial" and "margin" in d["narrative"]
    import bp_actions

    monkeypatch.setattr(bp_actions, "load_action_types", lambda: [{"id": "notify", "cn": "登记", "params": []}])
    monkeypatch.setattr(bp_actions, "ACTION_LOG_F", db + ".log")
    assert client.post("/api/action/invoke", json={"action_id": "notify", "operator": "测试"}).status_code == 409
    assert Path(db).read_bytes() == before
    assert "实毛" in server.build_context("实毛")
    with sqlite3.connect(db) as co:
        co.execute("UPDATE orders SET margin=10 WHERE margin IS NULL")
    assert len(client.post("/api/chat", json=query).get_json()["results"]) == 2
    assert post(client, "scan").get_json()["checks"][0]["state"] == "passed"
    assert post(client, "retire", id=key, reviewer="复核员").status_code == 200


def test_governance_lineage_and_scope_isolation(shop, monkeypatch, tmp_path):
    client, db = shop
    assert (
        post(client, "draft", table="orders", column="missing_field", kind="required", name="不存在的字段", owner="R").status_code == 400
    )
    sql = "select sum(o.amount) as total, sum(o.margin) as profit from orders o where o.state='done'"
    d = post(client, "lineage", sql=sql).get_json()
    assert d["outputs"]["total"] == ["orders.amount"] and d["outputs"]["profit"] == ["orders.margin"]
    assert "orders.state" in d["conditions"]
    assert post(client, "lineage", sql="delete from orders").status_code == 400
    item = post(
        client,
        "draft",
        table="orders",
        column="amount",
        kind="minimum",
        value=0,
        name="合同金额",
        owner="业务",
        source="制度",
        asset_type="数据产品",
        sql=sql,
        output="total",
    ).get_json()["item"]
    assert post(client, "publish", id=item["id"], reviewer="审核").status_code == 200
    assert "合同金额" in str(client.get("/api/governance?field=orders.state").get_json()["impact"])
    assert "合同金额" not in str(client.get("/api/governance?field=orders.margin").get_json()["impact"])
    patch_everywhere(monkeypatch, "DB", str(tmp_path / "another.db"))
    assert not client.get("/api/governance").get_json()["items"]


def test_governance_footprint_in_api_and_operator_review(shop, monkeypatch):
    client, db = shop
    import bp_actions

    monkeypatch.setattr(
        bp_actions, "load_action_types", lambda: [{"id": "notify", "cn": "登记", "risk": "high", "params": []}]
    )
    monkeypatch.setattr(bp_actions, "ACTION_LOG_F", db + ".log")
    saved = {"id": "op", "action_id": "notify", "status": "pending"}
    monkeypatch.setattr(bp_actions, "load_action_log", lambda: [saved])
    d = post(
        client,
        "draft",
        table="orders",
        column="margin",
        kind="required",
        name="实际毛利",
        owner="财务",
        aliases=["实毛"],
        actions=["notify"],
    ).get_json()
    assert post(client, "publish", id=d["item"]["id"], reviewer="R").status_code == 200
    assert (
        client.post("/api/action/approve", json={"id": "op", "decision": "approve", "approver": "test"}).status_code
        == 409
    )
    assert saved["status"] == "pending"
    assert "实毛" in str(client.get("/api/glossary").get_json()["terms"])
    patch_everywhere(monkeypatch, "load_ir_edited", lambda key: sales_ir())
    nodes = client.get("/api/graph/demo").get_json()["nodes"]
    assert nodes[0]["standards"][0]["check"]["state"] == "failed" and not nodes[1]["standards"]
    quality = client.get("/api/quality").get_json()
    assert quality["published"][0]["state"] == "failed"
    assert quality["checked_fields"] == 1 and quality["failed_fields"] == 1


def test_rule_scope_blocks_only_matching_partition(shop, monkeypatch):
    client, db = shop
    item = post(
        client,
        "draft",
        table="orders",
        column="margin",
        kind="required",
        name="销售毛利",
        owner="R",
        scope_column="state",
        scope_value="pending",
    ).get_json()["item"]
    post(client, "publish", id=item["id"], reviewer="R")
    for condition, ok in [
        ("where state='done'", True),
        ("where state='pending'", False),
        ("", False),
        ("where state='done' or state='pending'", False),
    ]:
        plan(monkeypatch, "select sum(margin) from orders " + condition)
        assert bool(client.post("/api/chat", json={"q": "毛利", "nocache": True}).get_json()["results"]) == ok


def test_card_terms_and_impact_read_only(shop):
    client, db = shop
    proposal = post(
        client,
        "draft",
        table="orders",
        column="amount",
        kind="reference",
        name="销售额",
        owner="财务",
        document="销售额（别名：销额、订单额）",
        source="业务说明",
        asset_type="知识文档",
    ).get_json()["item"]
    assert {"销额", "订单额"} <= set(proposal["suggested_aliases"])
    assert "销额" not in proposal["aliases"]
    assert (
        not post(client, "publish", id=proposal["id"], reviewer="R", accept_aliases=True).get_json()["item"]["state"]
        == "draft"
    )
    assert "销额" in str(client.get("/api/glossary").get_json())
    assert "已交付金额" in str(client.get("/api/governance?field=orders.state").get_json()["impact"])


def test_profile_and_candidate_never_auto_publish(shop, monkeypatch):
    client, db = shop
    patch_everywhere(monkeypatch, "_concept_ask", lambda *a: '{"kind":"required","reason":"复查缺失"}')
    d = post(client, "profile", column="margin", table="orders", model=True).get_json()
    assert d["candidates"][0]["model"] and not client.get("/api/governance").get_json()["items"]
    for k, v, wanted in [
        ("text", None, "passed"),
        ("enum", ["done"], "failed"),
        ("unique", None, "passed"),
        ("date", None, "failed"),
    ]:
        item = post(client, "draft", table="orders", column="state", name=k, kind=k, value=v, owner="R").get_json()[
            "item"
        ]
        assert item["check"]["state"] == wanted
    assert (
        post(client, "draft", table="orders", column="state", name="x", kind="enum", value=[], owner="R").status_code
        == 400
    )


def test_early_read_failure_is_retried_but_corruption_is_not(tmp_path, monkeypatch):
    import errno

    path = tmp_path / "history.json"
    path.write_text('{"items":[]}', encoding="utf-8")
    calls = []

    def intermittent(filename, **kwargs):
        calls.append(filename)
        if len(calls) == 1:
            raise OSError(errno.EBUSY, "occupied")
        return open(filename, **kwargs)

    monkeypatch.setattr(srv_state, "open", intermittent, raising=False)
    assert srv_state._read_record(path) == {"items": []} and len(calls) == 2
    path.write_text("{bad}", encoding="utf-8")
    with pytest.raises(srv_state._ReadProblem):
        srv_state._read_record(path)
    assert len(calls) == 3


def test_sql_evidence_is_structural_and_handles_ctes():
    import query_evidence as qe

    sql = "CREATE VIEW totals AS WITH v AS (SELECT x.amount AS n FROM orders x WHERE x.id>0) SELECT SUM(n) AS amount FROM v"
    got = qe.lineage(sql)
    assert got["outputs"] == {"amount": ["orders.amount"]} and got["conditions"] == ["orders.id"]
    assert qe.score_scope("select * from a where x='A'", "SELECT * FROM a WHERE x='a'") is False
    assert qe.score_scope("select n from a where k=1 and x=2", "select n from a where x=2 and k=1")
    assert qe.score_scope("delete from a", "select * from a") is None
    for bad in ["select * from a", "select n from a join b on a.id=b.id", "select 1; select 2"]:
        with pytest.raises(ValueError):
            qe.lineage(bad)


def test_quick_build_respects_scope_and_conflicting_identifiers(tmp_path):
    import quick_build

    ir = quick_build.build(
        server.DB,
        tmp_path / "ir.json",
        "scope",
        tables=["fact_sales_order", "fact_production_order", "fact_production_output", "dim_product"],
    )
    tabs = {o["name"] for o in ir["objects"]}
    assert all(r["target_concept"] in tabs for r in ir["relations"])
    for r in ir["relations"]:
        if r["target_concept"] == "fact_sales_order" and r["source_concept"].startswith("fact_production"):
            assert r["status"] == "candidate"
    assert any(r["target_concept"] == "fact_production_order" and r["status"] == "verified" for r in ir["relations"])


def test_review_and_query_ui():
    root = Path(__file__).resolve().parents[2] / "ui"
    html = page_source()
    assert 'id="gov_workspace"' in html and "governance.js" in html
    evaluation = (root / "modules/qa-evaluation.js").read_text()
    assert "qa-evaluation.js" in html
    assert "scope_match" in evaluation and "r.strict" in evaluation and "r.coverage" in evaluation
    assert "govNode(n)" in html
    assert "KCOL(x)" in html and "gvGraphLayer(g)" in html
    assert "只看有问题的题" in (root / "modules/i18n.js").read_text()
    js = (root / "modules/governance.js").read_text()
    assert 'data-op="publish"' in js and 'data-op="retire"' in js and "checked_at" in js


def test_published_cards_feed_only_matching_build_and_metric(shop):
    client, db = shop
    d = post(
        client,
        "draft",
        table="orders",
        column="amount",
        kind="reference",
        name="订单金额",
        owner="R",
        unit="元",
        aliases=["订单价款"],
        version="v3",
        source="口径表",
    ).get_json()["item"]
    assert "订单价款" not in build_evidence._gather_evidence(db, focus=["orders"])["schema"]
    post(client, "publish", id=d["id"], reviewer="Z")
    assert "订单价款" in build_evidence._gather_evidence(db, focus=["orders"])["schema"]
    assert "订单价款" not in build_evidence._gather_evidence(db, focus=["production"])["schema"]
    metric = client.get("/api/metric/lineage", query_string={"name": "已交付金额"}).get_json()
    assert set(metric["source_fields"]) == {"orders.state", "orders.amount"}
    assert metric["standards"][0]["version"] == "v3"


def test_contract_disambiguation_and_wrong_filters(shop, monkeypatch):
    import query_evidence as qe

    m = qe.contracts("已交付金额", sales_ir())[0]
    assert qe.contract_problem("select sum(amount) from orders where state='done' and id=1", [m])
    assert qe.contract_problem("select sum(amount) from orders where state='done' and state='returned'", [m])
    assert qe.contract_problem("select sum(amount),sum(margin) from orders where state='done'", [m])
    assert qe.contract_problem(
        "select sum(amount) from orders where state='done'",
        [m, dict(m, name="待交付金额", filters=[{"col": "state", "op": "=", "value": "open"}])],
    )
    # Additional filters on declared dimensions remain possible.
    assert not qe.contract_problem(
        "select sum(amount) from orders where state='done' and pid=1", [dict(m, dimensions=["pid"])]
    )
    assert not qe.contract_problem("select sum(amount) from orders where state='done'", [m])


def test_scoped_join_rejects_comments_and_disjunctions_as_evidence():
    ir = sales_ir()
    ir["links"][0]["evidence"]["valid_rows"] = {
        "state": "support",
        "rule": "soft_delete",
        "column": "del",
        "live_values": [0],
    }
    for bad in [
        'select * from orders a join products p on "a"."pid"="p"."pid"',
        "select * from orders a join products p on a.pid=p.pid where p.del=0 OR 1=1",
    ]:
        assert not server._validate_sql_ontology(bad, ir, True)[0]
    assert server._validate_sql_ontology(
        "select * from orders a join products p on a.pid=p.pid where p.del=0", ir, True
    )[0]


def test_simple_metric_offline_and_ambiguous_name(shop):
    ir = sales_ir()
    correct = server.fallback_plan("已交付金额是多少？", ir=ir)
    assert "'done'" in correct["analyses"][0]["sql"] and "SUM" in correct["analyses"][0]["sql"]
    # Explicit time constraints must not disappear on offline fallback.
    period = server.fallback_plan("2025年已交付金额是多少？", ir=ir)
    assert not period["analyses"] or "2025" in period["analyses"][0]["sql"]
    m = ir["metric_layers"]["atomic"][0]
    ir["metric_layers"]["atomic"].append(dict(m, id="other", table="production"))
    ambiguous = server.fallback_plan("已交付金额是多少？", ir=ir)
    assert not ambiguous["analyses"] and "口径" in ambiguous["unavailable"]


def test_reference_values_and_field_quality_are_separate(shop):
    client, db = shop
    d = client.get("/api/quality").get_json()
    assert d["checked_fields"] == 0 and d["field_status"] == "unchecked"
    item = post(
        client, "draft", table="orders", column="amount", name="订单额", owner="R", kind="minimum", value="0"
    ).get_json()["item"]
    assert post(client, "publish", id=item["id"], reviewer="R").status_code == 200
    with sqlite3.connect(db) as con:
        con.execute("ALTER TABLE orders RENAME COLUMN amount TO new_amount")
    checks = post(client, "scan").get_json()["checks"]
    assert checks[0]["state"] == "error"
    d = client.get("/api/quality").get_json()
    assert d["field_status"] == "error"
    assert post(client, "publish", id=item["id"], reviewer="R").status_code == 400


def test_lineage_keeps_predicates_and_invalidates_changed_inputs(shop):
    client, db = shop
    sql = "SELECT sum(o.amount) AS total FROM orders o WHERE o.state='done' /* drop comment */"
    line = post(client, "lineage", sql=sql).get_json()
    assert line["conditions_sql"] == ["WHERE o.state = 'done'"]
    item = post(
        client, "draft", kind="reference", table="orders", column="amount", name="销售额", owner="复核", sql=sql
    ).get_json()["item"]
    assert item["conditions_sql"] == line["conditions_sql"]
    assert post(client, "publish", id=item["id"], reviewer="R").status_code == 200
    assert client.get("/api/quality").get_json()["checked_fields"] == 0
    with sqlite3.connect(db) as con:
        con.execute("ALTER TABLE orders RENAME COLUMN state TO category")
    assert post(client, "scan").get_json()["checks"][0]["state"] == "error"
    quality = client.get("/api/quality").get_json()
    assert quality["field_status"] == "error" and quality["checked_fields"] == 0


def test_join_checks_actual_scope_and_fanout_even_when_quoted():
    ir = sales_ir()
    assert not server._validate_sql_ontology(
        'SELECT SUM("p"."pid") FROM orders a JOIN products p USING(pid)', ir, True
    )[0]
    ir["links"][0]["evidence"]["valid_rows"] = {
        "state": "support",
        "rule": "soft_delete",
        "column": "del",
        "live_values": [0],
    }
    for condition in ['"p"."del"=1', "p.del IN (0,1)", "(p.del=0 OR p.pid=2)", "p.del IS NOT NULL"]:
        sql = 'SELECT * FROM orders a JOIN products p ON "a"."pid"="p"."pid" WHERE ' + condition
        assert not server._validate_sql_ontology(sql, ir, True)[0], condition
    assert server._validate_sql_ontology(
        'SELECT * FROM orders a JOIN products p ON ("a"."pid"="p"."pid") WHERE "p"."del"=0', ir, True
    )[0]


def test_simple_metric_is_compiled_before_engine_or_saved_skill(shop, monkeypatch):
    client, db = shop
    calls = []
    monkeypatch.setattr(server, "_match_qa_skill", lambda q: calls.append(q))
    monkeypatch.setattr(server, "agent_sql_plan", lambda *a, **kw: calls.append(a[0]))
    for url in ["/api/chat", "/api/chat/stream"]:
        answer = client.post(url, json={"q": "已交付金额是多少", "nocache": True}).get_data(as_text=True)
        done = (
            json.loads(answer)
            if url == "/api/chat"
            else [json.loads(line[6:]) for line in answer.splitlines() if line.startswith("data: ")][-1]
        )
        assert done["results"][0]["data"]["rows"] == [{"已交付金额": 100}]
        assert "已确认指标口径" in done["note"]
    assert not calls


def test_product_line_ambiguity_and_partial_margin(tmp_path, monkeypatch):
    from tests.scenarios.fixtures import product_line_orders

    fx = product_line_orders(str(tmp_path / "order.db"))
    for key, value in dict(
        DB=fx["db"],
        WORK=str(tmp_path),
        _anchor_ir=lambda keys: (fx["ir"], ["demo"], ""),
        _match_qa_skill=lambda q: None,
        agent_sql_plan=lambda *a, **kw: None,
        narrative_llm=lambda *a, **kw: None,
    ).items():
        monkeypatch.setattr(server, key, value)
    client = server.app.test_client()

    def ask(scope, stream=False):
        body = {"q": "按产品线看" + scope + "销售额和实际毛利率", "nocache": True, "answer_style": "exact"}
        res = client.post("/api/chat/stream" if stream else "/api/chat", json=body)
        if stream:
            return [
                json.loads(line[6:]) for line in res.get_data(as_text=True).splitlines() if line.startswith("data: ")
            ][-1]
        return res.get_json()

    prompt = ask("")
    assert not prompt["results"] and "已交付" in prompt["narrative"] and "全部订单" in prompt["narrative"]
    for stream in (False, True):
        all_orders = ask("全部订单", stream)
        line = all_orders["results"][0]["data"]["rows"][0]
        assert line["销售额_元"] == fx["all"] and line["实际毛利率_pct"] is None
        assert all_orders["answer_status"]["state"] == "partial"
        delivered = ask("已交付订单", stream)
        assert [c["name"] for c in delivered["metric_cards"]] == ["销售额", "实际毛利率"]
        assert {c["table"] for c in delivered["metric_cards"]} == {"fact_sales_order"}
        assert {m["col"] for m in delivered["anchor"]["metrics"]} == {"amount", "gross_profit_actual"}
        assert all("已交付" in c["caliber"] for c in delivered["metric_cards"])
        lines = delivered["results"][0]["data"]["rows"]
        assert lines[0]["销售额_元"] == fx["delivered"] and lines[0]["实际毛利率_pct"] == fx["margin_pct"]
        assert lines[1]["实际毛利率_pct"] is None
    item = post(
        client,
        "draft",
        kind="required",
        name="实际毛利",
        owner="业务",
        table="fact_sales_order",
        column="gross_profit_actual",
    ).get_json()["item"]
    post(client, "publish", id=item["id"], reviewer="R")
    partial = ask("全部订单")
    assert partial["results"][0]["data"]["rows"][0]["销售额_元"] == fx["all"]
    assert partial["answer_status"]["state"] == "partial" and "数据质量" in partial["narrative"]
    assert "gross_profit_actual" not in partial["results"][0]["sql"]
    assert [c["name"] for c in partial["metric_cards"]] == ["销售额"]


def test_checks_show_real_coverage_and_are_separate_from_row_counts(shop, monkeypatch):
    client, db = shop
    plan(monkeypatch, "SELECT sum(amount) AS revenue FROM orders")

    def answer():
        return client.post("/api/chat/stream", json={"q": "总金额", "nocache": True}).get_data(as_text=True)

    raw = answer()
    assert "confidence=" not in raw and "未检查" in raw
    item = post(
        client, "draft", kind="minimum", name="合同金额", owner="财务", table="orders", column="amount", value=0
    ).get_json()["item"]
    post(client, "publish", id=item["id"], reviewer="R")
    for res in [
        client.post("/api/chat", json={"q": "总金额"}).get_json(),
        [json.loads(line[6:]) for line in answer().splitlines() if line.startswith("data: ")][-1],
    ]:
        check = res["results"][0]["quality_checks"][0]
        assert check["rows"] == 2 and check["state"] == "passed" and check["field"] == "orders.amount"
        assert check["checked_at"] and check["name"] == "合同金额"


def test_cte_join_still_needs_a_verified_key():
    ir = sales_ir()

    def ok(sql):
        return server._validate_sql_ontology(sql, ir, True)[0]

    assert not ok("WITH a AS (SELECT id AS x FROM orders) SELECT * FROM a JOIN production p ON p.id=a.x")
    assert not ok("WITH a AS (SELECT id AS pid FROM orders) SELECT * FROM a JOIN products p ON a.pid=p.pid")
    assert ok("WITH a AS (SELECT pid AS x FROM orders) SELECT * FROM a JOIN products p ON p.pid=a.x")
    assert ok(
        "WITH a AS (SELECT pid, sum(amount) AS n FROM orders GROUP BY pid) SELECT p.pid,a.n FROM products p JOIN a ON p.pid=a.pid"
    )


def test_annual_question_keeps_year_and_distinguishes_cost_basis(tmp_path, monkeypatch):
    from tests.scenarios.fixtures import product_line_orders

    fx = product_line_orders(str(tmp_path / "annual.db"))
    with sqlite3.connect(fx["db"]) as con:
        con.executescript("""
          ALTER TABLE fact_sales_order ADD COLUMN gross_profit_standard REAL;
          UPDATE fact_sales_order SET order_date='2025-05-01',gross_profit_standard=20 WHERE order_id=1;
          UPDATE fact_sales_order SET order_date='2026-01-01' WHERE order_id!=1;
        """)
    for key, value in dict(
        DB=fx["db"],
        WORK=str(tmp_path),
        _anchor_ir=lambda keys: (fx["ir"], ["demo"], ""),
        agent_sql_plan=lambda *a, **kw: None,
        narrative_llm=lambda *a, **kw: None,
        _match_qa_skill=lambda q: None,
    ).items():
        monkeypatch.setattr(server, key, value)
    client = server.app.test_client()

    def ask(q, history=None):
        return client.post("/api/chat", json={"q": q, "history": history or [], "nocache": True}).get_json()

    original = "2025 年各产品线的销售额和毛利率是多少？"
    prompt = ask(original)
    assert not prompt["results"] and all(x in prompt["narrative"] for x in ("2025", "实际毛利率", "标准毛利率"))
    for basis, rate in (("标准", 20), ("实际", 35)):
        for answer in (
            ask(f"2025年各产品线已交付订单销售额和{basis}毛利率是多少？"),
            ask(f"已交付订单，{basis}毛利率", [{"q": original}]),
        ):
            assert answer["answer_status"]["state"] == "answered"
            rows = answer["results"][0]["data"]["rows"]
            assert len(rows) == 1 and rows[0]["销售额_元"] == 100 and rows[0][basis + "毛利率_pct"] == rate
            assert "2025" in answer["metric_cards"][0]["caliber"]
    assert not ask("2025年各产品线华东区订单销售额和实际毛利率")["results"]
