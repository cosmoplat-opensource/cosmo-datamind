# -*- coding: utf-8 -*-
"""到 PostgreSQL 源库全表上查询和核对关系(DR-244)。真库用例与 test_ext_sample_postgres 用同一个环境变量。"""
import json
import os
import sqlite3
import uuid
from contextlib import closing, contextmanager
from decimal import Decimal

import pytest

import ext_sample
import ext_sample_postgres as pg
import server
from tests.patching import patch_everywhere
import source_query as Q

DSN = os.environ.get("DATAMIND_TEST_PG_DSN", "")
needs_postgres = pytest.mark.skipif(not DSN, reason="未设置 DATAMIND_TEST_PG_DSN")
TABLES = {"orders": {"source": "sales.orders", "columns": {"id": ("id", "bigint"), "day": ("day", "date"), "amount": ("Amount", "numeric(10,2)"),
                                                            "cust": ("cust", "text"), "ts": ("ts", "timestamp with time zone")}},
          "customer": {"source": "customer", "columns": {"id": ("id", "integer"), "name": ("name", "text"), "amount": ("amount", "integer")}},
          "odd": {"source": "a.b.c", "columns": {"x": ("x", "integer")}}}


@pytest.mark.parametrize("sql,parts", [
    ("SELECT c.name AS N FROM orders O JOIN customer c ON O.cust = c.id WHERE c.name LIKE '%A%' ORDER BY n LIMIT 5",
     ['"c"."name" AS "n"', '"sales"."orders" AS "o"', "ILIKE '%A%'", "NULLS FIRST", "LIMIT 5"]),
    ("SELECT strftime('%Y-%m', day) AS m, COUNT(*) FROM orders GROUP BY 1", ["'YYYY-MM'", "COUNT(*)", "LIMIT 501"]),
    ("SELECT CAST(COUNT(*) AS REAL) / 3 FROM orders LIMIT 9000", ["DOUBLE PRECISION", "LIMIT 501"]),
    ("SELECT MAX(name) FROM customer WHERE name IS NOT NULL", ['MAX("name" COLLATE "C")', 'NOT "name" IS NULL']),
    ("WITH t AS (SELECT cust, COUNT(*) AS k FROM orders GROUP BY cust) SELECT orders.cust, t.k FROM orders JOIN t ON t.cust = orders.cust",
     ['WITH "t" AS', 'JOIN "t"', '"sales"."orders" AS "orders"'])])
def test_translation(sql, parts):
    out = Q.to_postgres(sql, TABLES)
    assert all(p in out for p in parts), out


@pytest.mark.parametrize("sql", [
    "not sql (", "DELETE FROM orders", "SELECT * FROM orders", "SELECT ts FROM orders", "SELECT nope FROM orders", "SELECT id FROM missing",
    "SELECT id FROM up.orders", "SELECT julianday(day) FROM orders", "SELECT CAST(id AS INTEGER) FROM orders", "SELECT id FROM orders WHERE id IS 3",
    "SELECT cust || 'x' FROM orders", "SELECT strftime('%W', day) FROM orders", "SELECT id FROM orders WHERE cust LIKE id",
    "SELECT id FROM orders WHERE cust LIKE 'a\\_b'", "SELECT id FROM orders LIMIT 1 + 1", "SELECT x FROM odd",
    "SELECT amount FROM orders JOIN customer ON orders.cust = customer.id", "WITH t(id) AS (SELECT id FROM orders) SELECT id FROM t", "PRAGMA table_info(orders)", "SELECT o.* FROM orders o"])
def test_anything_that_may_mean_something_else_is_left_alone(sql):
    with pytest.raises(Q.NotPortable):
        Q.to_postgres(sql, TABLES)


class Reader:
    def __init__(self, *answers, filtered=False):
        self.answers, self.filtered, self.sent = list(answers), filtered, []

    def rows(self, sql, args=None):
        self.sent.append(sql)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def row_filtered(self, tables):
        self.tables = tables
        return self.filtered


def test_results_keep_the_local_column_names_and_plain_values():
    out = Q.run(Reader([(Decimal("3"), Decimal("1.50"), True, None)]), "SELECT id, cust, id, id FROM orders", TABLES, ["a", "b", "c", "d"])
    assert out == {"columns": ["a", "b", "c", "d"], "rows": [{"a": 3, "b": 1.5, "c": 1, "d": None}]}
    assert Q.run(Reader([(i,) for i in range(501)]), "SELECT id FROM orders", TABLES, ["id"])["truncated"]
    with pytest.raises(Q.NotPortable):
        Q.run(Reader([(1, 2)]), "SELECT id FROM orders", TABLES, ["id"])
    with pytest.raises(Q.NotPortable, match="部分行"):
        Q.run(Reader(filtered=True), "SELECT id FROM orders", TABLES, ["id"])


def relation(**ev):
    return {"status": "candidate", "note": "原说明(在抽样数据上成立;子表本地 1 行,须在全量数据上核对后才能认定)", "evidence": {"child_key": "cust", "parent_key": "id", "verified_on_sample": True, "evidence_complete": False, **ev}}


def test_relations_are_restored_only_when_every_row_matches():
    good, orphans, repeated, empty, broken, bad_key = (relation(), relation(), relation(), relation(), relation(), relation(child_key="nope"))
    pairs = [(r, "orders", "customer") for r in (good, orphans, repeated, empty, broken, bad_key)] + [(relation(child_key="id,cust"), "orders", "customer")]
    out = Q.recheck(Reader([(9, 0)], [], [(9, 2)], [], [(9, 0)], [(1,)], [(0, 0)], [], OSError("x")), TABLES, pairs)
    assert out == {"verified": 1, "refuted": 3, "failed": 3}
    assert good["note"].startswith("原说明(源库全表 9 行")
    assert good["status"] == "verified" and good["evidence"]["evidence_complete"] and "verified_on_sample" not in good["evidence"]
    assert orphans["status"] == "candidate" and "对不上的 2 行" in orphans["note"] and "有重复" in repeated["note"]
    assert broken["evidence"]["source_check"] == {"error": "OSError"}
    late = relation()
    assert Q.recheck(Reader(), TABLES, [(late, "orders", "customer")], seconds=-1)["failed"] == 1 and late["status"] == "candidate"


def test_a_database_without_sampling_records_has_no_catalog():
    assert Q.readable(lambda: sqlite3.connect(":memory:")) == {}


def test_generated_queries_still_pass_the_read_only_check():
    with pytest.raises(PermissionError):
        pg.PostgresCursor(None).rows("DROP TABLE x")
    done = []

    class Con:
        def cursor(self): return self
        def execute(self, sql, args=None): done.append(sql)
        def fetchall(self): return [(True,)]
        def close(self): done.append("close")
        def rollback(self): done.append("rollback")
    assert pg.PostgresCursor(Con()).row_filtered(['"t"'])
    assert done[0].startswith("SET LOCAL statement_timeout") and done[-2:] == ["close", "rollback"]


# ── 接到问数与构建 ──

@pytest.fixture
def sampled(tmp_path, monkeypatch):
    path = str(tmp_path / "s.db")
    with closing(ext_sample.open_target(path)) as db:
        db.executescript("""CREATE TABLE orders (id INTEGER, cust INTEGER); INSERT INTO orders VALUES (1, 1);
            CREATE TABLE customer (id INTEGER PRIMARY KEY); INSERT INTO customer VALUES (1);
            INSERT INTO _dm_tables VALUES ('orders', 'orders', '', 9, 1, 'truncated'), ('customer', 'customer', '', 1, 1, 'complete');
            INSERT INTO _dm_columns VALUES ('orders','id','integer',''), ('orders','cust','integer',''), ('customer','id','integer','');""")
        ext_sample.finish_target(db, path)
    conns = tmp_path / "conns.json"
    conns.write_text(json.dumps([{"id": "s", "kind": "sqlite", "name": "s", "path": path, "sampled_from": ["p"], "full_table": True},
                                 {"id": "p", "kind": "postgresql", "name": "p", "dsn": "postgresql://h/db"},
                                 {"id": "m", "kind": "sqlite", "name": "m", "path": path + "2", "sampled_from": ["p", "q"], "full_table": True}]))
    patch_everywhere(monkeypatch, "_BUILD_CONN_F", str(conns))
    patch_everywhere(monkeypatch, "DB", path)
    box = {}

    @contextmanager
    def reader(conn):
        assert conn["id"] == "p"
        if isinstance(box["reader"], Exception):
            raise box["reader"]
        yield box["reader"]
    monkeypatch.setattr(server, "_source_reader", reader)
    return path, box


def test_answers_use_the_whole_table_when_the_local_copy_is_partial(sampled):
    path, box = sampled
    sql, local = "SELECT COUNT(*) AS n FROM orders", {"columns": ["n"], "rows": [{"n": 1}], "labels": {"n": "数"}}
    box["reader"] = Reader([(9,)])
    data, step = server._at_source(sql, local)
    assert data["rows"] == [{"n": 9}] and data["labels"] and step["ok"] and "全表" in step["info"]
    assert server._answer_coverage([{"sql": sql, "data": data}], {"basis": [{"kind": "sql", "text": sql}]}) == []
    assert server._answer_coverage([{"sql": sql, "data": local}])[0]["table"] == "orders"
    assert server._from_source([{"data": data}]) and not server._from_source([{"data": local}])
    for reader, query, why in ((OSError("x"), sql, "OSError"), (Reader(), "SELECT cust || '' AS n FROM orders", "含义相同")):
        box["reader"] = reader
        data, step = server._at_source(query, local)
        assert data is local and step["status"] == "skipped" and why in step["info"]
    assert server._at_source("SELECT id FROM customer", local) == (local, None)
    assert server._at_source(sql, {**local, "cleaning": [1]})[1] is None
    assert server._full_table_source(path + "2") is None and server._full_table_source("/nope") is None


def test_the_switch_is_off_by_default_and_only_for_one_postgres_source(sampled):
    path, _box = sampled
    client = server.app.test_client()
    turn = lambda **b: client.post("/api/build/connect/full_table", json=b)  # noqa: E731
    assert turn(id="s", enabled=False).get_json() == {"ok": True, "enabled": False}
    assert server._full_table_source(path) is None
    assert [turn(id="m", enabled=True).status_code, turn(id="x", enabled=True).status_code, turn(id="s", enabled=1).status_code] == [400] * 3
    listed = {s["id"]: s.get("can_full_table") for s in client.get("/api/build/sources").get_json()["sources"]}
    assert listed["s"] is True and listed["m"] is False


def test_build_rechecks_relations_on_the_source(sampled):
    path, box = sampled
    ir = {"objects": [{"name": "O", "table": "orders"}, {"name": "C", "table": "customer"}],
          "relations": [{"source_concept": "O", "target_concept": "C", **relation()}]}
    box["reader"] = Reader([(9, 0)], [])
    assert server._recheck_at_source(ir, path) == {"verified": 1, "refuted": 0, "failed": 0}
    assert server._recheck_at_source(ir, path) is None           # 已经核对过,没有待核对的
    ir["relations"][0].update(relation())
    box["reader"] = OSError("x")
    assert server._recheck_at_source(ir, path)["failed"] == 1


# ── 真库:取全时两边结果必须一致 ──

SOURCE = """
CREATE SCHEMA shop;
CREATE TABLE customer (id integer PRIMARY KEY, name text, "Level" varchar(9));
INSERT INTO customer SELECT i, (ARRAY['b','A','a','B','甲', NULL])[1 + i % 6], CASE WHEN i % 5 = 0 THEN NULL ELSE 'L' || i % 3 END FROM generate_series(1, 40) i;
CREATE TABLE shop.orders (id bigint PRIMARY KEY, customer_id integer, qty integer, amount numeric(10,2), rate double precision, day date, at timestamp);
INSERT INTO shop.orders SELECT i, 1 + i % 40, i % 7, i * 1.25, i / 8.0, '2025-01-01'::date + i, '2025-01-01 08:00:00'::timestamp + i * interval '1 hour' FROM generate_series(1, 400) i;
CREATE TABLE shop.bad (id integer PRIMARY KEY, customer_id integer); INSERT INTO shop.bad SELECT i, i FROM generate_series(1, 60) i;
CREATE TABLE shop.tenant (id integer PRIMARY KEY); INSERT INTO shop.tenant VALUES (1), (2);
ALTER TABLE shop.tenant ENABLE ROW LEVEL SECURITY; CREATE POLICY one ON shop.tenant USING (id = 1);
ANALYZE;"""
QUERIES = [
    "SELECT COUNT(*) AS n, SUM(amount) AS s, AVG(qty) AS a, MIN(day) AS d, MAX(rate) AS r FROM shop__orders",
    "SELECT c.name AS name, SUM(o.amount) AS s FROM shop__orders o JOIN customer c ON c.id = o.customer_id GROUP BY c.name ORDER BY c.name",
    "SELECT strftime('%Y-%m', day) AS m, ROUND(AVG(amount), 2) AS v FROM shop__orders WHERE day >= '2025-03-01' GROUP BY strftime('%Y-%m', day) ORDER BY m",
    "SELECT id, qty / 2 AS half, amount / 2 AS part, qty * 1.0 / 4 AS q FROM shop__orders ORDER BY id DESC LIMIT 20",
    "SELECT name FROM customer WHERE name LIKE 'a%' OR name > 'B' ORDER BY name, id",
    "SELECT Level, COUNT(*) AS n FROM customer GROUP BY Level ORDER BY n DESC, Level LIMIT 3",
    "WITH t AS (SELECT customer_id, COUNT(*) AS k FROM shop__orders GROUP BY customer_id) SELECT c.id, t.k FROM customer c LEFT JOIN t ON t.customer_id = c.id ORDER BY c.id",
    "SELECT id, ROW_NUMBER() OVER (PARTITION BY qty ORDER BY amount DESC) AS r FROM shop__orders ORDER BY id LIMIT 30",
    "SELECT SUM(CASE WHEN qty > 3 THEN 1 ELSE 0 END) * 100.0 / COUNT(*) AS pct, qty / 0 AS z FROM shop__orders GROUP BY qty ORDER BY pct, qty",
    "SELECT strftime('%Y-%m-%d', at) AS d, COUNT(DISTINCT customer_id) AS n FROM shop__orders WHERE at < '2025-01-05' GROUP BY 1 ORDER BY 1"]


@pytest.fixture(scope="module")
def database():
    import psycopg2
    from psycopg2.extensions import make_dsn
    tag = "dm_" + uuid.uuid4().hex[:8]
    admin = psycopg2.connect(DSN)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f"CREATE DATABASE {tag}")
        cur.execute(f"CREATE ROLE {tag} LOGIN PASSWORD '{tag}'")
    try:
        with closing(psycopg2.connect(make_dsn(DSN, dbname=tag))) as con, con.cursor() as cur:
            cur.execute(SOURCE + f"GRANT USAGE ON SCHEMA public, shop TO {tag}; GRANT SELECT ON ALL TABLES IN SCHEMA public, shop TO {tag};")
            con.commit()
        yield make_dsn(DSN, dbname=tag, user=tag, password=tag)
    finally:
        with admin.cursor() as cur:
            cur.execute(f"DROP DATABASE {tag}")
            cur.execute(f"DROP ROLE {tag}")
        admin.close()


@pytest.fixture
def live(database, tmp_path):
    import psycopg2
    with closing(psycopg2.connect(database)) as con:
        reader = ext_sample.open_readonly(con, kind="postgres")
        path = str(tmp_path / "s.db")
        ext_sample.sample(reader, path)
        with closing(sqlite3.connect(path)) as local:
            yield reader, local, Q.catalog(local)


@needs_postgres
@pytest.mark.parametrize("sql", QUERIES)
def test_both_databases_give_the_same_answer(live, sql):
    reader, local, tables = live
    cur = local.execute(sql)
    columns = [d[0] for d in cur.description]
    expected = [dict(zip(columns, r)) for r in cur.fetchall()]
    got = Q.run(reader, sql, tables, columns)["rows"]
    assert len(got) == len(expected)
    for a, b in zip(got, expected):
        assert a == {k: pytest.approx(v, abs=1e-9) if isinstance(v, float) else v for k, v in b.items()}


@needs_postgres
def test_relations_and_row_filters_on_a_real_source(live):
    reader, _local, tables = live
    assert Q.check_relation(reader, tables, "shop__orders", "customer_id", "customer", "id") == {"child_rows": 400, "orphans": 0, "parent_unique": True}
    assert Q.check_relation(reader, tables, "shop__bad", "customer_id", "customer", "id")["orphans"] == 20
    assert Q.check_relation(reader, tables, "customer", "id", "shop__orders", "customer_id")["parent_unique"] is False
    with pytest.raises(Q.NotPortable, match="部分行"):
        Q.run(reader, "SELECT id FROM shop__tenant", tables, ["id"])
