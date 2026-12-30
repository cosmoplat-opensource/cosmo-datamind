"""简易版(DR-249):选项来自本体和数据,一句话对应到选项,没认出的词不丢掉,答案与直接写 SQL 一致。"""
import datetime
import io
import sqlite3
from contextlib import closing

import openpyxl
import pytest

import bp_simple
import metric_contract
import quick_build
import server
import simple_mode

TODAY = datetime.date(2026, 4, 10)


def _db(path):
    with closing(sqlite3.connect(path)) as con:
        con.executescript("""
            CREATE TABLE crm_client(client_id TEXT PRIMARY KEY, client_name TEXT, region TEXT);
            CREATE TABLE crm_bill(bill_id TEXT PRIMARY KEY, client_id TEXT, billed_on TEXT, fee REAL, cost REAL, state TEXT);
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
    return [tuple(r) for r in metric_contract.execute(db, plan["sql"], limit=1000)["rows"]]


def direct(db, sql):
    with closing(sqlite3.connect(db)) as con:
        return con.execute(sql).fetchall()


def ask(shop, text, english=False):
    return simple_mode.understand(*shop, text, english, TODAY)


def test_catalog_lists_metrics_then_counts_with_their_dimensions(shop):
    items = simple_mode.catalog(*shop)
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
    ("按月统计收入", "SELECT substr(billed_on,1,7) m, SUM(fee) FROM crm_bill GROUP BY m ORDER BY m"),
    ("各客户的收入最高的前3个", "SELECT client_name, SUM(fee) s FROM crm_bill JOIN crm_client USING(client_id) GROUP BY client_id ORDER BY s DESC LIMIT 3"),
    ("按region统计收入", "SELECT region, SUM(fee) s FROM crm_bill JOIN crm_client USING(client_id) GROUP BY region ORDER BY s DESC"),
    ("有多少个客户", "SELECT COUNT(*) FROM crm_client"),
])
def test_understood_questions_match_direct_sql(shop, text, sql):
    pick = ask(shop, text)
    assert pick["metric"] and not pick["unknown"], pick
    got = rows(shop[0], simple_mode.query(*shop, pick))
    assert [tuple(r) for r in got] == [pytest.approx(r) if len(r) == 1 else r for r in direct(shop[0], sql)]


def test_english_questions(shop):
    pick = ask(shop, "top 3 client by revenue last month", True)
    assert (pick["top"], pick["rank"], pick["period"], pick["unknown"]) == (3, "desc", ["2026-03", "2026-03"], [])
    plan = simple_mode.query(*shop, pick, True)
    assert plan["title"].endswith("by client · 2026-03 · top 3") and len(rows(shop[0], plan)) == 3
    assert plan["how"] == "Adds up “fee” in “bill”"


@pytest.mark.parametrize("text,word", [("各城市的收入", "城市"), ("除了open的收入", "除"), ("平均收入", "平均"), ("Firm 3的收入", "firm"), ("收入环比", "环比")])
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
    assert simple_mode.query(db, ir, {"metric": "m.fee"})["needs_scope"]
    pick = ask(shop, "未结的收入")
    assert pick["scope"] == "未结账单" and not pick["unknown"]
    plan = simple_mode.query(db, ir, pick)
    assert rows(db, plan)[0][0] == direct(db, "SELECT SUM(fee) FROM crm_bill WHERE state='open'")[0][0]
    assert "只算“state”是open的行" in plan["how"] and not plan["needs_scope"]


@pytest.mark.parametrize("pick", [
    {"metric": "gone"}, {"metric": "m.fee", "by": "col:nothing"}, {"metric": "m.fee", "scope": "x"}, {"metric": "m.fee", "period": ["2026-03", "2026-01"]},
    {"metric": "m.fee", "period": ["2026'--", "2026"]}, {"metric": "m.fee", "top": 0}, {"metric": "m.fee", "top": True}, {"metric": "m.fee", "rank": "up"},
    {"metric": "count:crm_client", "period": ["2026", "2026"]}, {"metric": "m.fee", "where": [{"col": "a b", "value": 1}]},
    {"metric": "m.fee", "where": [{"col": "state", "value": "x' OR 1=1"}]}, {"metric": "m.fee", "where": ["open"]}, {"metric": "m.fee", "period": "2026"}])
def test_choices_that_cannot_be_computed_are_refused(shop, pick):
    with pytest.raises(simple_mode.Refused):
        simple_mode.query(*shop, pick)


def test_period_can_span_years(shop):
    plan = simple_mode.query(*shop, {"metric": "m.fee", "period": ["2025-12", "2026-01"]})
    assert rows(shop[0], plan)[0][0] == direct(shop[0], "SELECT SUM(fee) FROM crm_bill WHERE billed_on LIKE '2026-01%'")[0][0]
    assert simple_mode._next("2026-12") == "2027-01" and simple_mode._next("2026") == "2027"


def test_columns_with_exceptions_are_not_dates_or_numbers(tmp_path):
    path = tmp_path / "m.db"
    with closing(sqlite3.connect(path)) as con:
        con.execute("CREATE TABLE t(day TEXT, amt)")
        con.executemany("INSERT INTO t VALUES(?,?)", [(f"20{i:02d}-01-01", i) for i in range(10, 90)] + [("later", "n/a")])
        con.commit()
        assert simple_mode._own_kinds(con, str(path), "t", set()) == ([], [], [])


def test_composite_measures_are_explained_in_words(shop):
    names = simple_mode.Names(shop[1], False)
    base = {"table": "crm_bill", "filters": [{"col": "state", "op": "!=", "value": "open"}, {"col": "fee", "op": ">", "value": 3}, {"col": "cost", "op": "not_null"}]}
    text = simple_mode.explain({**base, "measure": {"agg": "ratio", "col": "fee", "denominator": "cost"}}, names)
    assert text == "“bill”里“fee”的合计 ÷ “cost”的合计，只算“state”不是open、“fee” > 3、“cost”不为空的行"
    english = simple_mode.Names(shop[1], True)
    assert simple_mode.explain({**base, "measure": {"agg": "ratio", "col": "fee", "denominator": "cost"}}, english).startswith("Total “fee” ÷ total “cost” in “bill”, only where “state” is not open")
    assert simple_mode.explain({"table": "crm_bill", "formula": "a/b", "measure": {"agg": "formula"}}, names) == "a/b（来自“bill”）"
    assert simple_mode.explain({"table": "crm_bill", "formula": "a/b", "measure": {"agg": "formula"}}, english) == "a/b (“bill”)"


def test_definition_is_checked_against_the_data(shop):
    db, ir = shop
    good = {"name": "未结收入", "table": "crm_bill", "col": "fee", "agg": "sum", "time": "billed_on", "only": {"col": "state", "values": ["open"]}, "unit": "元"}
    metric = simple_mode.definition(db, ir, good)
    ir["metric_layers"]["atomic"].append(metric)
    plan = simple_mode.query(db, ir, {"metric": metric["id"]})
    assert rows(db, plan)[0][0] == direct(db, "SELECT SUM(fee) FROM crm_bill WHERE state='open'")[0][0] and plan["columns"] == ["未结收入（元）"]
    with pytest.raises(simple_mode.Refused, match="Please"):
        simple_mode.definition(db, {**ir, "metric_layers": {}}, {**good, "name": "x" * 41}, True)
    for bad in ({"name": "a"}, {"name": "收入"}, {"name": "x1", "table": "nope"}, {"name": "x1", "agg": "median"}, {"name": "x1", "col": "client_id"},
                {"name": "x1", "time": "state"}, {"name": "x1", "only": {"col": "bad col", "values": ["1"]}}, {"name": "x1", "only": {"col": "state", "values": []}}, {"name": "x1", "only": {"col": "state", "values": ["zz"]}}):
        with pytest.raises(simple_mode.Refused):
            simple_mode.definition(db, ir, {**good, **bad})


def test_month_end_balance(shop):
    db, ir = shop
    ir["metric_layers"]["atomic"] = [_metric("m.end", "月末余额", measure={"agg": "period_end", "col": "fee", "keys": ["client_id"], "missing": "null"})]
    item = simple_mode.catalog(db, ir)[0]
    assert {d["id"].split(":")[0] for d in item["dims"]} <= {"time"} and "bill" in item["how"]
    assert "bill" in simple_mode.catalog(db, ir, True)[0]["how"]
    plan = simple_mode.query(db, ir, {"metric": "m.end"})
    assert plan["columns"][0] == "月份" and len(rows(db, plan)) == 3


def test_overview_and_tables_that_are_gone(shop, monkeypatch):
    monkeypatch.setattr(simple_mode, "CACHE_SIZE", 1)
    db, ir = shop
    ir["objects"].append({"id": "gone", "name": "gone", "table": "crm_gone", "attrs": []})
    seen = simple_mode.overview(db, ir)
    assert [t["label"] for t in seen["tables"]] == ["bill", "client"] and [n["label"] for n in seen["numbers"]] == ["bill"]
    assert seen["numbers"][0]["splits"] == [{"col": "state", "label": "state", "values": ["closed", "open"]}]
    assert [(x["from"], x["to"], x["child"]) for x in seen["links"]] == [("bill", "client", "client_id")]
    assert "gone 数" not in [m["name"] for m in simple_mode.catalog(db, ir)]


def test_split_that_would_repeat_rows_is_refused(shop):
    db, ir = shop
    by = next(d["id"] for d in simple_mode.catalog(db, ir)[0]["dims"] if d["label"] == "client")
    with closing(sqlite3.connect(db)) as con:                      # 对方的编号重复后,按它分会把金额算两遍
        con.executescript("CREATE TABLE c2 AS SELECT * FROM crm_client; DROP TABLE crm_client; ALTER TABLE c2 RENAME TO crm_client;"
                          "INSERT INTO crm_client SELECT * FROM crm_client;")
    with pytest.raises(simple_mode.Refused, match="不能这样分"):
        simple_mode.query(db, ir, {"metric": "m.fee", "by": by})


def test_unusual_columns_are_left_out(tmp_path):
    path = tmp_path / "u.db"
    with closing(sqlite3.connect(path)) as con:
        con.execute('CREATE TABLE t("bad""col" TEXT, n REAL)')
        con.execute("INSERT INTO t VALUES('x', 1)")
        con.commit()
        assert simple_mode._own_kinds(con, str(path), "t", set()) == ([], [], ["n"])
        assert simple_mode._profile(con, str(tmp_path / "missing.db"), "t", "n")["number"]                  # 取不到文件时间时直接读


def test_dropped_parent_table_is_not_offered(shop):
    with closing(sqlite3.connect(shop[0])) as con:
        con.execute("DROP TABLE crm_client")
    assert not [d for d in simple_mode.catalog(*shop)[0]["dims"] if d["id"].startswith("obj:")]
    assert ask(shop, "有多少个客户")["metric"] is None


def test_definition_that_the_contract_rejects(shop, monkeypatch):
    def fail(*a, **k):
        raise ValueError("x")
    real = metric_contract.normalize
    monkeypatch.setattr(metric_contract, "normalize", lambda raw, *a, **k: fail() if str(raw.get("id", "")).startswith("simple.") else real(raw, *a, **k))
    with pytest.raises(simple_mode.Refused, match="不能这样登记"):
        simple_mode.definition(*shop, {"name": "新的数", "table": "crm_bill", "col": "fee", "agg": "sum"})


def test_compile_errors_reach_the_user(shop, monkeypatch):
    def fail(*a, **k):
        raise ValueError("内部原因")
    monkeypatch.setattr(metric_contract, "compile_sql", fail)
    with pytest.raises(simple_mode.Refused, match="换一种"):
        simple_mode.query(*shop, {"metric": "m.fee"})


# ── 页面接口:上传自己的表格走完整个流程,不需要模型 ──
@pytest.fixture
def site(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(server, "WORK", str(work))
    monkeypatch.setattr(server, "UPLOAD_DB", str(work / "uploads.db"))
    monkeypatch.setattr(server, "_drv_order", lambda *a, **k: [])
    client = server.app.test_client()

    class Site:
        def upload(self, amount="amount"):
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "sales"
            ws.append(["sale_id", "sold_on", "kind", amount])
            for i in range(60):
                ws.append([f"S{i:03d}", datetime.datetime(2026, i % 3 + 1, i % 27 + 1), "a" if i % 3 else "b", i + 0.5])
            out = io.BytesIO()
            wb.save(out)
            return client.post("/api/build/upload", data={"files": (io.BytesIO(out.getvalue()), "s.xlsx")}, content_type="multipart/form-data").get_json()

        def get(self, path):
            return client.get(path, headers={"X-DataMind-Source": "uploads"})

        def post(self, path, body):
            return client.post(path, json=body, headers={"X-DataMind-Source": "uploads"})
    return Site()


DEFINE = {"name": "营业额", "table": "s", "col": "amount", "agg": "sum", "time": "sold_on"}


def _prepared(site):
    table = site.upload()["tables"][0]["table"]
    assert site.post("/api/simple/prepare", {}).get_json()["ok"]
    return {**DEFINE, "table": table}


def test_page_is_served():
    r = server.app.test_client().get("/simple")
    assert r.status_code == 200 and "simple.js" in r.get_data(as_text=True)


def test_uploaded_file_from_start_to_answer(site):
    body = _prepared(site)
    state = site.get("/api/simple/state").get_json()
    assert state["ready"] and state["editable"] and not state["has_model"] and state["found"]["numbers"][0]["columns"][0]["col"] == "amount"
    added = site.post("/api/simple/metric", body).get_json()
    assert added["ok"]
    d = site.post("/api/simple/ask", {"text": "按月统计营业额"}).get_json()
    assert d["state"] == "answer" and [r[0] for r in d["rows"]] == ["2026-01", "2026-02", "2026-03"] and sum(r[1] for r in d["rows"]) == 1800.0
    assert d["how"] and "SELECT" in d["sql"] and d["range"][1].startswith("2026-03")
    assert site.post("/api/simple/ask", {"text": "2025年营业额"}).get_json()["empty"]
    asked = site.post("/api/simple/ask", {"text": "各门店营业额"}).get_json()
    assert asked["state"] == "choose" and asked["why"] == "words" and asked["pick"]["unknown"] == ["门店"]
    assert site.post("/api/simple/ask", {"text": "你好"}).get_json()["why"] == "metric"
    assert site.post("/api/simple/ask", {"text": "营业额最高"}).get_json()["why"] == "by"
    assert site.post("/api/simple/ask", {"text": "2026年3月到2026年1月营业额"}).get_json()["why"] == "period"
    assert site.post("/api/simple/metric/delete", {"id": added["id"]}).get_json()["ok"]
    assert site.post("/api/simple/metric/delete", {"id": added["id"]}).status_code == 404


def test_new_upload_keeps_metrics_that_still_work(site):
    body = _prepared(site)
    site.post("/api/simple/metric", body)
    assert site.post("/api/simple/prepare", {}).get_json() == {"ok": True, "kept": 0, "dropped": []}      # 没有变化时不重做
    extra = openpyxl.Workbook()
    for row in (["k", "v"], ["a", 1], ["b", 2]):
        extra.active.append(row)
    out = io.BytesIO()
    extra.save(out)
    server.app.test_client().post("/api/build/upload", data={"files": (io.BytesIO(out.getvalue()), "more.xlsx")}, content_type="multipart/form-data")
    assert not site.get("/api/simple/state").get_json()["ready"]
    assert site.post("/api/simple/prepare", {}).get_json() == {"ok": True, "kept": 1, "dropped": []}
    site.upload(amount="total")
    server.app.test_client().post("/api/build/upload", data={"files": (io.BytesIO(b"k,v\nx,1\n"), "third.csv")}, content_type="multipart/form-data")
    assert site.post("/api/simple/prepare", {}).get_json()["dropped"] == ["营业额"]


def test_requests_that_cannot_be_served(site, monkeypatch):
    assert site.get("/api/simple/state").status_code >= 400                                              # 还没有上传
    table = site.upload()["tables"][0]["table"]
    assert site.post("/api/simple/ask", {"text": "x"}).status_code == 409
    with monkeypatch.context() as m:
        m.setitem(bp_simple._deps, "tables", lambda path: [])
        assert site.post("/api/simple/prepare", {}).status_code == 400 and site.get("/api/simple/state").get_json()["ready"] is False
    with monkeypatch.context() as m:
        m.setattr("bp_simple.MAX_TABLES", 0)
        assert site.post("/api/simple/prepare", {}).get_json()["code"] == "too_large"
    body = {**DEFINE, "table": table}
    assert site.post("/api/simple/prepare", {}).get_json()["ok"]
    assert site.post("/api/simple/ask", {"text": " "}).status_code == 400
    assert site.post("/api/simple/ask", {"metric": "gone"}).status_code == 422
    r = site.post("/api/simple/metric", {**body, "name": "a", "lang": "en"})
    assert r.status_code == 400 and r.get_json()["error"].isascii()
    sample = server.app.test_client()
    assert sample.post("/api/simple/metric", json=body).status_code == 409                               # 示例数据只读
    site.post("/api/simple/metric", body)
    monkeypatch.setitem(bp_simple._deps, "guard", lambda db, sql: ("规则未通过", ""))
    assert site.post("/api/simple/ask", {"text": "营业额"}).get_json()["code"] == "governance_blocked"
    monkeypatch.setitem(bp_simple._deps, "guard", lambda db, sql: ("", ""))
    monkeypatch.setattr(metric_contract, "execute", lambda *a, **k: {"error": "x"})
    assert site.post("/api/simple/ask", {"text": "营业额"}).status_code == 422


def test_unreadable_data_and_deleted_ontology(site, monkeypatch):
    site.upload()
    monkeypatch.setitem(bp_simple._deps, "deleted", lambda key: key == "built_simple_uploads")
    def fail(*a, **k):
        raise ValueError("x")
    with monkeypatch.context() as m:
        m.setattr(quick_build, "build", fail)
        assert site.post("/api/simple/prepare", {}).status_code == 422
    assert site.post("/api/simple/prepare", {}).get_json()["ok"]
    assert site.get("/api/simple/state").get_json()["graph"] == "built_simple_uploads_2"


def test_only_metrics_added_here_can_be_deleted(site):
    _prepared(site)
    assert site.post("/api/simple/metric/delete", {"id": "count:x"}).status_code == 404
    assert server.app.test_client().post("/api/simple/metric/delete", json={"id": "simple.x"}).status_code == 409


def test_sample_scope_is_asked_when_there_is_no_default():
    client = server.app.test_client()
    state = client.get("/api/simple/state").get_json()
    assert state["sample"] and not state["editable"]
    metric = next(m for m in state["metrics"] if m["scopes"] and not any(s["default"] for s in m["scopes"]))
    d = client.post("/api/simple/ask", json={"metric": metric["id"]}).get_json()
    assert d["why"] == "scope" and d["scopes"] == [s["name"] for s in metric["scopes"]]
    assert client.post("/api/simple/ask", json={"metric": metric["id"], "scope": d["scopes"][0]}).get_json()["state"] == "answer"
