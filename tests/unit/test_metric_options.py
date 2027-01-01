"""指标选项与简易版(DR-249):选项来自本体和数据,没认出的词不丢掉,答案与直接写 SQL 一致,构建和问数走与专业版相同的接口。"""
import datetime
import json
import sqlite3
from contextlib import closing

import pytest

import bp_metrics
import metric_contract
import quick_build
import server
import srv_graph_store
import metric_options
from tests.patching import patch_everywhere

TODAY = datetime.date(2026, 4, 10)


def _db(path):
    with closing(sqlite3.connect(path)) as con:
        con.executescript("""
            CREATE TABLE crm_client(client_id TEXT PRIMARY KEY, client_name TEXT, region TEXT);
            CREATE TABLE crm_bill(bill_id TEXT PRIMARY KEY, client_id TEXT, billed_on DATE, fee REAL, cost REAL, state TEXT);
        """)
        con.executemany("INSERT INTO crm_client VALUES(?,?,?)", [(f"C{i}", f"Firm {i}", "North" if i % 2 else "South") for i in range(1, 9)])
        con.executemany("INSERT INTO crm_bill VALUES(?,?,?,?,?,?)",
                        [(f"B{i:03d}", f"C{i % 8 + 1}", f"2026-{i % 3 + 1:02d}-{i % 27 + 1:02d}", 10.0 + i, 5.0, "open" if i % 4 == 0 else "closed") for i in range(120)])
        con.commit()
    return str(path)


def _metric(mid, name, col="fee", agg="sum", **more):
    return {"id": mid, "name": name, "layer": "atomic", "status": "verified", "table": "crm_bill", "measure": {"col": col, "agg": agg},
            "filters": [], "time": {"col": "billed_on", "grain": "month"}, **more}


@pytest.fixture
def shop(tmp_path):
    db = _db(tmp_path / "a.db")
    ir = quick_build.build(db, str(tmp_path / "g.json"), "x")
    ir["metric_layers"] = {"atomic": [_metric("m.fee", "收入", synonyms=["Revenue"])]}
    return db, ir


def rows(db, plan):
    return [tuple(r) for r in metric_contract.execute(db, plan["analysis"]["sql"], limit=1000)["rows"]]


def direct(db, sql):
    with closing(sqlite3.connect(db)) as con:
        return con.execute(sql).fetchall()


def ask(shop, text, english=False):
    return metric_options.understand(*shop, text, english, TODAY)


def test_catalog_lists_metrics_then_counts_with_their_dimensions(shop):
    items = metric_options.catalog(*shop)
    assert [i["name"] for i in items] == ["收入", "bill 数", "client 数"]
    dims = {d["id"].split(":")[0] for d in items[0]["dims"]}
    assert dims == {"time", "col", "obj"}
    assert any(d["label"] == "client 的 region" for d in items[0]["dims"])
    assert items[0]["range"][0].startswith("2026-01") and items[0]["how"] == "把“bill”里的“fee”加起来"


@pytest.mark.parametrize("text,sql", [
    ("收入是多少", "SELECT SUM(fee) FROM crm_bill"),
    ("上个月收入", "SELECT SUM(fee) FROM crm_bill WHERE billed_on LIKE '2026-03%'"),
    ("今年2月的收入", "SELECT SUM(fee) FROM crm_bill WHERE billed_on LIKE '2026-02%'"),
    ("今年收入", "SELECT SUM(fee) FROM crm_bill"),
    ("open的收入", "SELECT SUM(fee) FROM crm_bill WHERE state='open'"),
    ("Firm 3的收入", "SELECT SUM(fee) FROM crm_bill JOIN crm_client USING(client_id) WHERE client_name='Firm 3'"),
    ("按月统计收入", "SELECT substr(billed_on,1,7) m, SUM(fee) FROM crm_bill GROUP BY m ORDER BY m"),
    ("各客户的收入最高的前3个", "SELECT client_name, SUM(fee) s FROM crm_bill JOIN crm_client USING(client_id) GROUP BY client_id ORDER BY s DESC LIMIT 3"),
    ("按region统计收入", "SELECT region, SUM(fee) s FROM crm_bill JOIN crm_client USING(client_id) GROUP BY region ORDER BY s DESC"),
    ("有多少个客户", "SELECT COUNT(*) FROM crm_client"),
])
def test_understood_questions_match_direct_sql(shop, text, sql):
    pick = ask(shop, text)
    assert pick["metric"] and not pick["unknown"], pick
    got = rows(shop[0], metric_options.query(*shop, pick))
    assert [tuple(r) for r in got] == [pytest.approx(r) if len(r) == 1 else r for r in direct(shop[0], sql)]


def test_english_questions(shop):
    pick = ask(shop, "top 3 client by revenue last month", True)
    assert (pick["top"], pick["rank"], pick["period"], pick["unknown"]) == (3, "desc", ["2026-03", "2026-03"], [])
    plan = metric_options.query(*shop, pick, True)
    assert plan["analysis"]["title"].endswith("by client · 2026-03 · top 3") and len(rows(shop[0], plan)) == 3
    assert plan["analysis"]["explain"]["how"] == "Adds up “fee” in “bill”"


@pytest.mark.parametrize("text,word", [("各城市的收入", "城市"), ("除了open的收入", "除"), ("平均收入", "平均"), ("Firm 99的收入", "firm"), ("收入环比", "环比")])
def test_words_that_do_not_match_are_reported(shop, text, word):
    assert any(word in w.casefold().replace(" ", "") for w in ask(shop, text)["unknown"]), ask(shop, text)


def test_how_much_is_left_is_not_a_row_count(shop):
    assert ask(shop, "客户还有多少")["metric"] is None


def test_two_metrics_or_a_family_offer_choices(shop):
    db, ir = shop
    ir["metric_layers"]["atomic"].append(_metric("m.cost", "花费", "cost"))
    pick = ask((db, ir), "收入和花费")
    assert pick["metric"] is None and set(pick["choices"]) == {"m.fee", "m.cost"}
    ir["metric_layers"]["atomic"] = [_metric("m.a", "已收金额", family="金额"), _metric("m.b", "应付金额", "cost", family="金额")]
    assert set(ask((db, ir), "金额是多少")["choices"]) == {"m.a", "m.b"}
    assert ask((db, ir), "应付金额是多少")["metric"] == "m.b"


def test_reversed_period_is_not_answered(shop):
    assert ask(shop, "2026年3月到2026年1月的收入")["period"] is False


def test_scopes(shop):
    db, ir = shop
    ir["metric_layers"]["atomic"] = [_metric("m.fee", "收入", scopes=[
        {"name": "全部账单", "filters": []}, {"name": "未结账单", "synonyms": ["未结"], "filters": [{"col": "state", "op": "=", "value": "open"}]}])]
    assert metric_options.query(db, ir, {"metric": "m.fee"})["needs_scope"]
    pick = ask(shop, "未结的收入")
    assert pick["scope"] == "未结账单" and not pick["unknown"]
    plan = metric_options.query(db, ir, pick)
    assert rows(db, plan)[0][0] == direct(db, "SELECT SUM(fee) FROM crm_bill WHERE state='open'")[0][0]
    assert "只算“state”是open的行" in plan["analysis"]["explain"]["how"] and not plan["needs_scope"]


@pytest.mark.parametrize("pick", [
    {"metric": "gone"}, {"metric": "m.fee", "by": "col:nothing"}, {"metric": "m.fee", "scope": "x"}, {"metric": "m.fee", "period": ["2026-03", "2026-01"]},
    {"metric": "m.fee", "period": ["2026'--", "2026"]}, {"metric": "m.fee", "top": 0}, {"metric": "m.fee", "top": True}, {"metric": "m.fee", "rank": "up"},
    {"metric": "count:crm_client", "period": ["2026", "2026"]}, {"metric": "m.fee", "where": [{"col": "a b", "value": 1}]},
    {"metric": "m.fee", "where": [{"col": "state", "value": "x' OR 1=1"}]}, {"metric": "m.fee", "where": ["open"]}, {"metric": "m.fee", "period": "2026"}])
def test_choices_that_cannot_be_computed_are_refused(shop, pick):
    with pytest.raises(metric_options.Refused):
        metric_options.query(*shop, pick)


def test_period_can_span_years(shop):
    plan = metric_options.query(*shop, {"metric": "m.fee", "period": ["2025-12", "2026-01"]})
    assert rows(shop[0], plan)[0][0] == direct(shop[0], "SELECT SUM(fee) FROM crm_bill WHERE billed_on LIKE '2026-01%'")[0][0]
    assert metric_options._next("2026-12") == "2027-01" and metric_options._next("2026") == "2027-01"


def test_columns_with_exceptions_are_not_dates_or_numbers(tmp_path):
    path = tmp_path / "m.db"
    with closing(sqlite3.connect(path)) as con:
        con.execute("CREATE TABLE t(day TEXT, amt)")
        con.executemany("INSERT INTO t VALUES(?,?)", [(f"20{i:02d}-01-01", i) for i in range(10, 90)] + [("later", "n/a")])
        con.commit()
        assert metric_options._own_kinds(con, str(path), "t", set()) == ([], [], [])


def test_composite_measures_are_explained_in_words(shop):
    names = metric_options.Names(shop[1], False)
    base = {"table": "crm_bill", "filters": [{"col": "state", "op": "!=", "value": "open"}, {"col": "fee", "op": ">", "value": 3}, {"col": "cost", "op": "not_null"}]}
    text = metric_options.explain({**base, "measure": {"agg": "ratio", "col": "fee", "denominator": "cost"}}, names)
    assert text == "“bill”里“fee”的合计 ÷ “cost”的合计，只算“state”不是open、“fee” > 3、“cost”不为空的行"
    english = metric_options.Names(shop[1], True)
    assert metric_options.explain({**base, "measure": {"agg": "ratio", "col": "fee", "denominator": "cost"}}, english).startswith("Total “fee” ÷ total “cost” in “bill”, only where “state” is not open")
    assert metric_options.explain({"table": "crm_bill", "formula": "a/b", "measure": {"agg": "formula"}}, names) == "a/b（来自“bill”）"
    assert metric_options.explain({"table": "crm_bill", "formula": "a/b", "measure": {"agg": "formula"}}, english) == "a/b (“bill”)"


def test_definition_is_checked_against_the_data(shop):
    db, ir = shop
    good = {"name": "未结收入", "table": "crm_bill", "col": "fee", "agg": "sum", "time": "billed_on", "only": {"col": "state", "values": ["open"]}, "unit": "元"}
    metric = metric_options.definition(db, ir, good)
    ir["metric_layers"]["atomic"].append(metric)
    plan = metric_options.query(db, ir, {"metric": metric["id"]})
    assert rows(db, plan)[0][0] == direct(db, "SELECT SUM(fee) FROM crm_bill WHERE state='open'")[0][0] and plan["analysis"]["measures"] == {"未结收入": "未结收入_元"}
    with pytest.raises(metric_options.Refused, match="Please"):
        metric_options.definition(db, {**ir, "metric_layers": {}}, {**good, "name": "x" * 41}, True)
    for bad in ({"name": "a"}, {"name": "收入"}, {"name": "x1", "table": "nope"}, {"name": "x1", "agg": "median"}, {"name": "x1", "col": "client_id"},
                {"name": "x1", "time": "state"}, {"name": "x1", "only": {"col": "bad col", "values": ["1"]}}, {"name": "x1", "only": {"col": "state", "values": []}}, {"name": "x1", "only": {"col": "state", "values": ["zz"]}}):
        with pytest.raises(metric_options.Refused):
            metric_options.definition(db, ir, {**good, **bad})


def test_month_end_balance(shop):
    db, ir = shop
    ir["metric_layers"]["atomic"] = [_metric("m.end", "月末余额", measure={"agg": "period_end", "col": "fee", "keys": ["client_id"], "missing": "null"})]
    item = metric_options.catalog(db, ir)[0]
    assert {d["id"].split(":")[0] for d in item["dims"]} <= {"time"} and "bill" in item["how"]
    assert "bill" in metric_options.catalog(db, ir, True)[0]["how"]
    plan = metric_options.query(db, ir, {"metric": "m.end"})
    assert plan["analysis"]["chart"]["x"] == "月份" and len(rows(db, plan)) == 3


def test_overview_and_tables_that_are_gone(shop, monkeypatch):
    monkeypatch.setattr(metric_options, "CACHE_SIZE", 1)
    db, ir = shop
    ir["objects"].append({"id": "gone", "name": "gone", "table": "crm_gone", "attrs": []})
    seen = metric_options.overview(db, ir)
    assert [t["label"] for t in seen["tables"]] == ["bill", "client"] and [n["label"] for n in seen["numbers"]] == ["bill"]
    assert seen["numbers"][0]["splits"] == [{"col": "state", "label": "state", "values": ["closed", "open"]}]
    assert [(x["from"], x["to"], x["child"]) for x in seen["links"]] == [("bill", "client", "client_id")]
    assert "gone 数" not in [m["name"] for m in metric_options.catalog(db, ir)]


def test_split_that_would_repeat_rows_is_refused(shop):
    db, ir = shop
    by = next(d["id"] for d in metric_options.catalog(db, ir)[0]["dims"] if d["label"] == "client")
    with closing(sqlite3.connect(db)) as con:                      # 对方的编号重复后,按它分会把金额算两遍
        con.executescript("CREATE TABLE c2 AS SELECT * FROM crm_client; DROP TABLE crm_client; ALTER TABLE c2 RENAME TO crm_client;"
                          "INSERT INTO crm_client SELECT * FROM crm_client;")
    with pytest.raises(metric_options.Refused, match="不能这样分"):
        metric_options.query(db, ir, {"metric": "m.fee", "by": by})


def test_unusual_columns_are_left_out(tmp_path):
    path = tmp_path / "u.db"
    with closing(sqlite3.connect(path)) as con:
        con.execute('CREATE TABLE t("bad""col" TEXT, n REAL)')
        con.execute("INSERT INTO t VALUES('x', 1)")
        con.commit()
        assert metric_options._own_kinds(con, str(path), "t", set()) == ([], [], ["n"])
        assert metric_options._profile(con, str(tmp_path / "missing.db"), "t", "n")["number"]                  # 取不到文件时间时直接读


def test_dropped_parent_table_is_not_offered(shop):
    with closing(sqlite3.connect(shop[0])) as con:
        con.execute("DROP TABLE crm_client")
    assert not [d for d in metric_options.catalog(*shop)[0]["dims"] if d["id"].startswith("obj:")]
    assert ask(shop, "有多少个客户")["metric"] is None


def test_definition_that_the_contract_rejects(shop, monkeypatch):
    def fail(*a, **k):
        raise ValueError("x")
    real = metric_contract.normalize
    monkeypatch.setattr(metric_contract, "normalize", lambda raw, *a, **k: fail() if str(raw.get("id", "")).startswith("custom.") else real(raw, *a, **k))
    with pytest.raises(metric_options.Refused, match="不能这样登记"):
        metric_options.definition(*shop, {"name": "新的数", "table": "crm_bill", "col": "fee", "agg": "sum"})


def test_deactivated_metric_is_not_offered_but_keeps_its_name_unless_added_here(shop):
    db, ir = shop
    ir["metric_layers"]["atomic"][0]["status"] = "deprecated"
    assert "m.fee" not in [m["id"] for m in metric_options.catalog(db, ir)]
    body = {"table": "crm_bill", "col": "fee", "agg": "sum"}
    with pytest.raises(metric_options.Refused, match="已经有"):
        metric_options.definition(db, ir, {**body, "name": "收入"})
    ir["metric_layers"]["atomic"] = [{**metric_options.definition(db, {**ir, "metric_layers": {}}, {**body, "name": "收入"}), "status": "deprecated"}]
    assert metric_options.definition(db, ir, {**body, "name": "收入"})["name"] == "收入"


def test_compile_errors_reach_the_user(shop, monkeypatch):
    def fail(*a, **k):
        raise ValueError("内部原因")
    monkeypatch.setattr(metric_contract, "compile_sql", fail)
    with pytest.raises(metric_options.Refused, match="换一种"):
        metric_options.query(*shop, {"metric": "m.fee"})


# ── 简易版走的接口:构建、指标和问数都与专业版相同,不需要模型 ──
@pytest.fixture
def site(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    db = _db(tmp_path / "a.db")
    patch_everywhere(monkeypatch, "WORK", str(work))
    patch_everywhere(monkeypatch, "UPLOAD_DB", db)
    patch_everywhere(monkeypatch, "_drv_order", lambda *a, **k: [])
    monkeypatch.setattr(server, "narrative_llm", lambda *a, **k: "")
    quick_build.build(db, str(work / "built_x.json"), "x", source={"id": "uploads", "name": "上传数据库"})
    client = server.app.test_client()

    class Site:
        path = db

        def get(self, path):
            return client.get(path, headers={"X-DataMind-Source": "uploads"})

        def post(self, path, body):
            return client.post(path, json=body, headers={"X-DataMind-Source": "uploads"})

        def ask(self, q, **more):
            return self.post("/api/chat", {"q": q, "graphs": ["built_x"], "nocache": 1, **more}).get_json()
    return Site()


DEFINE = {"graph": "built_x", "name": "营业额", "table": "crm_bill", "col": "fee", "agg": "sum", "time": "billed_on"}


def test_simple_page_shares_the_backend():
    page = server.app.test_client().get("/simple")
    assert page.status_code == 200 and "simple.js" in page.get_data(as_text=True)
    script = open("ui/modules/simple.js", encoding="utf-8").read()
    assert "/api/simple" not in script
    routes = {str(r).split("<")[0].rstrip("/") for r in server.app.url_map.iter_rules()}
    for path in ("/api/build/upload", "/api/build/jobs", "/api/graphs", "/api/graph", "/api/metric/options", "/api/metric/define", "/api/metric/status", "/api/chat/stream"):
        assert path in script and path in routes, path


def test_define_then_ask_through_the_shared_chat(site):
    added = site.post("/api/metric/define", DEFINE).get_json()
    options = site.get("/api/metric/options?graph=built_x").get_json()
    assert options["metrics"][0]["id"] == added["id"] and options["metrics"][0]["own"] and options["unavailable"] == []
    by = next(d["id"] for d in options["metrics"][0]["dims"] if d["label"] == "client 的 region")
    d = site.ask("营业额 按地区", pick={"metric": added["id"], "by": by, "period": ["2026-01", "2026-02"]})
    want = direct(site.path, "SELECT region, SUM(fee) s FROM crm_bill JOIN crm_client USING(client_id) WHERE billed_on < '2026-03' GROUP BY region ORDER BY s DESC")
    result = d["results"][0]
    assert sorted(tuple(r.values()) for r in result["data"]["rows"]) == sorted(want)
    assert result["contracts"] == [added["id"]] and result["explain"]["pick"]["by"] == by and result["explain"]["how"]
    assert any(s["step"] == "ontology_gate" and s["ok"] for s in d["steps"]) and set(d["anchor"]["used"]) == {"crm_bill", "crm_client"}


def test_stream_accepts_the_same_choices(site):
    added = site.post("/api/metric/define", DEFINE).get_json()
    text = site.post("/api/chat/stream", {"q": "营业额", "graphs": ["built_x"], "pick": {"metric": added["id"]}}).get_data(as_text=True)
    done = next(e for e in (json.loads(x[6:]) for x in text.splitlines() if x.startswith("data: ")) if e["type"] == "done")
    assert done["results"][0]["explain"]["pick"]["metric"] == added["id"]


def test_words_not_in_the_ontology_come_back_as_choices(site):
    site.post("/api/metric/define", DEFINE)
    d = site.ask("各门店的营业额")
    assert not d["results"] and d["clarify"]["why"] == "words" and d["clarify"]["pick"]["unknown"] == ["门店"] and "门店" in d["narrative"]
    assert site.ask("哪个客户最好")["clarify"]["why"] == "metric"
    assert site.ask("营业额最高")["clarify"]["why"] == "by"
    assert site.ask("有多少个客户")["results"][0]["data"]["rows"] == [{"client 数": 8}]
    assert "clarify" not in site.ask("按月统计营业额")


def test_ranking_keeps_the_number_after_highest(site):
    site.post("/api/metric/define", DEFINE)
    assert len(site.ask("营业额最高的前3个客户")["results"][0]["data"]["rows"]) == 3


def test_scope_is_asked_before_calculating(site):
    path = server._confined(server.WORK, "built_x.json")
    ir = json.loads(open(path, encoding="utf-8").read())
    ir["metric_layers"] = {"atomic": [_metric("m.fee", "实收", family="收入", scopes=[{"name": "全部账单", "filters": []}, {"name": "未结账单", "filters": [{"col": "state", "op": "=", "value": "open"}]}])]}
    open(path, "w", encoding="utf-8").write(json.dumps(ir))
    d = site.ask("实收", pick={"metric": "m.fee"})
    assert d["clarify"]["scopes"] == ["全部账单", "未结账单"] and not d["results"]
    assert site.ask("实收是多少")["clarify"]["why"] == "scope"
    assert site.ask("net", pick={"metric": "m.fee"})["narrative"].startswith("Please choose")
    assert site.ask("实收", pick={"metric": "m.fee", "scope": "未结账单"})["results"]


def test_bad_or_suspended_choices_are_not_calculated(site, monkeypatch):
    added = site.post("/api/metric/define", DEFINE).get_json()
    assert not site.ask("x", pick="营业额")["results"] and not site.ask("x", pick={"metric": "gone"})["results"]
    monkeypatch.setattr(server.query_evidence, "metric_problem", lambda raw: "已暂停")
    assert "已暂停" in site.ask("营业额", pick={"metric": added["id"]})["narrative"]


def test_define_checks_and_replaces_a_removed_one(site):
    added = site.post("/api/metric/define", DEFINE).get_json()
    again = site.post("/api/metric/define", {**DEFINE, "lang": "en"})
    assert again.status_code == 400 and "already" in again.get_json()["error"]
    assert site.post("/api/metric/status", {"graph": "built_x", "metric": added["id"], "status": "deprecated"}).status_code == 200
    assert added["id"] not in [m["id"] for m in site.get("/api/metric/options?graph=built_x").get_json()["metrics"]]
    site.post("/api/metric/define", {**DEFINE, "agg": "avg"})
    saved = json.loads(open(server._confined(server.WORK, "built_x.json"), encoding="utf-8").read())["metric_layers"]["atomic"]
    assert len(saved) == 1 and saved[0]["measure"]["agg"] == "avg" and saved[0]["status_history"][0]["to"] == "deprecated"
    assert site.post("/api/metric/define", {**DEFINE, "graph": ""}).status_code == 400


def test_metrics_whose_columns_are_gone_are_named(site):
    site.post("/api/metric/define", DEFINE)
    with closing(sqlite3.connect(site.path)) as con:
        con.execute("ALTER TABLE crm_bill RENAME COLUMN fee TO total")
    assert site.get("/api/metric/options?graph=built_x").get_json()["unavailable"] == ["营业额"]


def test_options_need_a_readable_graph(site, monkeypatch):
    assert site.get("/api/metric/options?graph=../x").status_code == 400
    assert site.get("/api/metric/options?graph=built_none").status_code == 404
    monkeypatch.setitem(bp_metrics._deps, "db_for_source", lambda s: None)
    assert site.get("/api/metric/options?graph=built_x").status_code == 400
    assert site.post("/api/metric/define", DEFINE).status_code == 400


def _in_request(question):
    note, token = {"analyses": [], "unavailable": "未覆盖。"}, server._QA_DB.set(server.UPLOAD_DB)
    try:
        return server._option_plan(question, srv_graph_store.load_ir("built_x"), note)
    finally:
        server._QA_DB.reset(token)


def test_a_period_outside_the_data_is_explained(site):
    site.post("/api/metric/define", DEFINE)
    plan = _in_request("各 region 的营业额 2031年3月")
    assert not plan["analyses"] and plan["clarify"]["why"] == "range" and "2031-03" in plan["unavailable"]
    assert plan["clarify"]["range"][1] in plan["unavailable"]


def test_a_refused_choice_keeps_the_original_note(site):
    site.post("/api/metric/define", DEFINE)
    plan = _in_request("营业额最高的前0个 region")
    assert not plan["analyses"] and plan["unavailable"].startswith("未覆盖。最多")


def test_derived_metrics_accept_periods_and_conditions(shop):
    db, ir = shop
    ir["metric_layers"] = {"atomic": [_metric("m.fee", "收入"), _metric("m.n", "单数", col=None, agg="count")], "derived": [
        _metric("m.avg", "单均", col=None, agg="formula", inputs=["m.fee", "m.n"], formula="收入 / 单数")]}
    plan = metric_options.query(db, ir, {"metric": "m.avg", "period": ["2026-01", "2026-02"], "where": [{"col": "state", "value": "open"}]})
    assert rows(db, plan) == direct(db, "SELECT SUM(fee) * 1.0 / COUNT(*) FROM crm_bill WHERE billed_on >= '2026-01' AND billed_on < '2026-03' AND state = 'open'")


def test_a_whole_year_works_on_date_columns(shop):
    db, ir = shop
    plan = metric_options.query(db, ir, {"metric": "m.fee", "period": ["2026", "2026"]})
    assert rows(db, plan) == direct(db, "SELECT SUM(fee) FROM crm_bill")


def test_every_bundled_ontology_can_be_opened_in_the_simple_version():
    """没有连接列的候选关系曾让整个接口报 500,简易版随之打不开。"""
    import server
    client = server.app.test_client()
    ids = [g["id"] for g in client.get("/api/graphs").json if g["queryable"]]
    assert "app" in ids and len(ids) >= 3
    for graph in ids:
        response = client.get("/api/metric/options?graph=" + graph)
        assert response.status_code == 200, graph
        assert all(link["child"] and link["parent"] for link in response.json["links"]), graph
