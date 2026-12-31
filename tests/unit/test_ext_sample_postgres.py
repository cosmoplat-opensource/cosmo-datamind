# -*- coding: utf-8 -*-
"""DR-228:PostgreSQL 源库的只读抽样。

目录查询和只读事务只有真库能验证:设置 DATAMIND_TEST_PG_DSN(可建库、建角色的账号)后运行标了 needs_postgres 的用例,
CI 的 PostgreSQL 任务对两个版本执行。其余用例用假连接锁住不依赖服务端的规则。"""
import json
import os
import sqlite3
import sys
import types
import uuid
from contextlib import closing

import pytest

import ext_sample
import ext_sample_postgres as pg
import server
from tests.patching import patch_everywhere

DSN = os.environ.get("DATAMIND_TEST_PG_DSN", "")
needs_postgres = pytest.mark.skipif(not DSN, reason="未设置 DATAMIND_TEST_PG_DSN")

SCHEMA = """
CREATE EXTENSION citext;
CREATE SCHEMA sales; CREATE SCHEMA hidden;
CREATE TYPE grade AS ENUM ('甲', '乙');
CREATE DOMAIN price AS numeric(10,2);
CREATE TABLE customer (id integer PRIMARY KEY, code citext UNIQUE, name text, level grade, vip boolean, tags text[],
                       span interval, profile jsonb, photo bytea, born date);
COMMENT ON TABLE customer IS '客户'; COMMENT ON COLUMN customer.name IS '客户名称';
INSERT INTO customer VALUES (1, 'C1', '甲方', '甲', true, '{x,y}', '2 days', '{}', 'x', '2020-01-02'),
                            (2, 'C2', '乙方', NULL, false, NULL, NULL, NULL, NULL, NULL);
CREATE TABLE sales.orders (id bigint PRIMARY KEY, customer_code citext REFERENCES customer (code), amount price, "Order" text, "update" text);
INSERT INTO sales.orders SELECT i, CASE WHEN i % 2 = 0 THEN 'c1' ELSE 'C2' END, 1.5, 'a', 'b' FROM generate_series(1, 30) i;
CREATE TABLE sales.customer (id integer PRIMARY KEY, note text);
CREATE TABLE sales.line (order_id bigint REFERENCES sales.orders, line_no integer, PRIMARY KEY (order_id, line_no));
CREATE TABLE sales.ship (id integer PRIMARY KEY, order_id bigint, line_no integer, FOREIGN KEY (order_id, line_no) REFERENCES sales.line);
CREATE TABLE sales.legacy (id integer, customer_id integer);
INSERT INTO sales.legacy VALUES (1, 99);
ALTER TABLE sales.legacy ADD CONSTRAINT unchecked FOREIGN KEY (customer_id) REFERENCES customer (id) NOT VALID;
CREATE TABLE sales.log (id integer, day date, PRIMARY KEY (id, day)) PARTITION BY RANGE (day);
CREATE TABLE sales.log_2025 PARTITION OF sales.log FOR VALUES FROM ('2025-01-01') TO ('2026-01-01');
CREATE TABLE sales.log_2026 PARTITION OF sales.log FOR VALUES FROM ('2026-01-01') TO ('2027-01-01');
INSERT INTO sales.log SELECT i, '2025-06-01'::date + i * 30 FROM generate_series(1, 12) i;
CREATE TABLE sales.tenant (id integer PRIMARY KEY, owner text);
INSERT INTO sales.tenant VALUES (1, 'a'), (2, 'b');
ALTER TABLE sales.tenant ENABLE ROW LEVEL SECURITY;
CREATE POLICY one ON sales.tenant USING (id = 1);
CREATE TABLE sales.mixed ("Code" text, code text);
INSERT INTO sales.mixed VALUES ('A', 'b');
CREATE TABLE sales.secret (id integer PRIMARY KEY); CREATE TABLE hidden.t (id integer);
CREATE VIEW sales.big_orders AS SELECT * FROM sales.orders;
ANALYZE;
"""


@pytest.fixture(scope="module")
def source():
    """一个独立的库和一个有写权限的普通账号(只读必须由会话保证,不能依赖账号)。"""
    import psycopg2
    from psycopg2.extensions import make_dsn, parse_dsn

    tag = "dm_" + uuid.uuid4().hex[:8]
    admin = psycopg2.connect(DSN)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f"CREATE DATABASE {tag}")
        cur.execute(f"CREATE ROLE {tag} LOGIN PASSWORD '{tag}'")
    try:
        with closing(psycopg2.connect(make_dsn(DSN, dbname=tag))) as con, con.cursor() as cur:
            cur.execute(SCHEMA)
            cur.execute(f"GRANT USAGE ON SCHEMA public, sales TO {tag}; GRANT ALL ON ALL TABLES IN SCHEMA public, sales TO {tag}; "
                        f"REVOKE ALL ON sales.secret FROM {tag}")
            con.commit()
        part = parse_dsn(DSN)
        yield {"host": part["host"], "port": int(part.get("port", 5432)), "user": tag, "password": tag, "dbname": tag}
    finally:
        with admin.cursor() as cur:
            cur.execute(f"DROP DATABASE {tag}")
            cur.execute(f"DROP ROLE {tag}")
        admin.close()


@pytest.fixture
def con(source):
    import psycopg2
    with closing(psycopg2.connect(**source)) as connection:
        yield connection


@needs_postgres
def test_catalog_rows_types_and_scope(con, tmp_path):
    out = str(tmp_path / "s.db")
    stats = ext_sample.sample(ext_sample.open_readonly(con, kind="postgres"), out, full=20, sample_rows=8)
    with closing(sqlite3.connect(out)) as db:
        coverage = dict(db.execute("SELECT table_name, coverage FROM _dm_tables"))
        # 视图、分区、没有权限的表和 schema 都不在内;同名表靠 schema 区分
        assert coverage == {"customer": "complete", "sales__customer": "complete", "sales__legacy": "complete", "sales__line": "complete",
                            "sales__log": "complete", "sales__mixed": "complete", "sales__orders": "truncated", "sales__ship": "complete",
                            "sales__tenant": "truncated"}
        assert db.execute("SELECT id, code, name, level, vip, tags, profile, photo, born FROM customer").fetchall() == [
            (1, "C1", "甲方", "甲", 1, '["x", "y"]', None, None, "2020-01-02"), (2, "C2", "乙方", None, 0, None, None, None, None)]
        assert db.execute("SELECT MIN(id), MAX(id), SUM(amount), typeof(amount) FROM sales__orders").fetchone() == (23, 30, 12.0, "real")
        assert db.execute("SELECT comment, rows_est FROM _dm_tables WHERE table_name='customer'").fetchone() == ("客户", 2)
        assert db.execute("SELECT source_table, rows_est FROM _dm_tables WHERE table_name='sales__log'").fetchone() == ("sales.log", 12)
        assert db.execute("SELECT type, comment FROM _dm_columns WHERE column_name='name'").fetchone() == ("text", "客户名称")
        assert db.execute("SELECT COUNT(*) FROM sales__log").fetchone()[0] == 12
        # citext 不区分大小写,本地连接结果一致
        assert db.execute("SELECT COUNT(*) FROM sales__orders o JOIN customer c ON o.customer_code = c.code").fetchone()[0] == 8
        keys = {t: sorted((r[2], r[3], r[4]) for r in db.execute(f"PRAGMA foreign_key_list({t})")) for t in coverage}
    assert {t: k for t, k in keys.items() if k} == {
        "sales__orders": [("customer", "customer_code", "code")], "sales__line": [("sales__orders", "order_id", "id")],
        "sales__ship": [("sales__line", "line_no", "line_no"), ("sales__line", "order_id", "order_id")]}
    assert stats["foreign_keys_error"] == "" and stats["sampled"] == ["sales__orders"]
    assert stats["failed"] == [{"table": "sales__mixed.code", "error": "duplicate_column"}]


@needs_postgres
def test_the_server_refuses_writes_and_a_failed_query_does_not_block_the_next(con):
    import psycopg2
    ro = ext_sample.open_readonly(con, statement_ms=300, kind="postgres")
    with pytest.raises(PermissionError):
        ro.q('SELECT * INTO copied FROM customer')
    ro.deny = types.SimpleNamespace(search=lambda sql: None)                    # 白名单失效时服务端仍拒写
    with pytest.raises(psycopg2.errors.ReadOnlySqlTransaction):
        ro.q("SELECT * INTO copied FROM customer")
    with pytest.raises(psycopg2.errors.QueryCanceled):
        ro.q("SELECT pg_sleep(5)")
    assert ro.q("SELECT 1 AS one") == [{"one": 1}]


@needs_postgres
def test_a_registered_postgres_source_can_be_browsed_sampled_and_checked(source, tmp_path, monkeypatch):
    dsn = f"jdbc:postgresql://{source['host']}:{source['port']}/{source['dbname']}"
    path = tmp_path / "connections.json"
    path.write_text(json.dumps([{"id": "conn_p", "name": "业务库", "kind": "postgresql", "dsn": dsn}]))
    patch_everywhere(monkeypatch, "WORK", str(tmp_path))
    patch_everywhere(monkeypatch, "_BUILD_CONN_F", str(path))
    patch_everywhere(monkeypatch, "_conn_secret", lambda cid: {"user": source["user"], "password": source["password"]})
    client = server.app.test_client()
    names = {t["name"] for t in client.get("/api/conn/tables?src=conn_p").json["tables"]}
    assert {"customer", "sales.orders", "sales.customer"} <= names
    assert client.get("/api/conn/preview?src=conn_p&table=sales.orders").json["rows"][0]["id"] == 1
    raw = client.post("/api/build/connect/sample", json={"ids": ["conn_p"]}).get_data(as_text=True)
    done = [json.loads(line[6:]) for line in raw.splitlines() if line.startswith("data: ")][-1]
    assert done["type"] == "done", done
    report = client.post("/api/build/prep", json={"src": done["conn"]["id"]})
    assert report.status_code == 200, report.json


# ── 不依赖服务端的规则 ─────────────────────────────────────────────

class Cursor:
    def __init__(self, con):
        self.con, self.rows, self.description = con, [], None

    def execute(self, sql, args=None):
        self.con.log.append(sql)
        if sql.startswith("SET LOCAL"):
            return
        rows = next((rows for query, rows in self.con.answers if query in sql), None)
        if rows is None:
            raise RuntimeError("denied")
        self.description = [(k,) for k in (rows[0] if rows else {})]
        self.rows = [tuple(r.values()) for r in rows]

    def fetchall(self):
        return self.rows

    def close(self):
        pass


class Source:
    def __init__(self, tables, columns, partitions=(), keys=(), data=()):
        def table(oid, schema, name, n=1, kind="r", filtered=False):
            return {"t": oid, "s": schema, "r": name, "kind": kind, "n": n, "c": None, "filtered": filtered, "home": schema == "public"}
        self.log, self.rollbacks, self.readonly, self.closed = [], 0, None, False
        self.answers = [("AS home", [table(*t) for t in tables]),
                        ("AS parent", [dict(zip(("parent", "child", "n"), p)) for p in partitions]),
                        ("AS readable", [dict(zip(("t", "c", "ty", "pk", "readable"), c), cm=None) for c in columns]),
                        ("contype = 'f'", [dict(zip(("n", "t", "rt", "c", "rc"), k)) for k in keys]), *data]

    def set_session(self, readonly):
        self.readonly = readonly

    def cursor(self):
        assert self.readonly, "在只读会话生效前执行了查询"
        return Cursor(self)

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def _sample(tmp_path, source, **kw):
    out = str(tmp_path / "s.db")
    return out, ext_sample.sample(ext_sample.open_readonly(source, kind="postgres"), out, **kw)


def test_every_query_runs_in_its_own_bounded_transaction(tmp_path):
    source = Source([(1, "public", "a"), (2, "s", "a")], [(1, "id", "integer", True, True), (2, "id", "integer", True, True)],
                    data=[('"public"."a"', [{"id": 1}])])
    out, stats = _sample(tmp_path, source)
    queries = [s for s in source.log if not s.startswith("SET LOCAL")]
    assert len(source.log) == 2 * len(queries) == 2 * source.rollbacks             # 读取失败的那条也回滚了
    assert source.log[-1] == 'SELECT "id" FROM "s"."a" ORDER BY "id" DESC LIMIT 50001'
    assert stats["failed"] == [{"table": "s__a", "error": "RuntimeError"}]
    with closing(sqlite3.connect(out)) as db:
        assert ext_sample.incomplete_tables(db) == {"s__a": {"state": "failed", "local_rows": 0, "source_rows": 1}}


def test_partition_estimates_policies_and_unreadable_key_columns(tmp_path):
    source = Source(
        [(1, "public", "log", 0, "p"), (2, "public", "tenant", 9, "r", True), (3, "public", "pair", 2)],
        [(1, "id", "integer", False, True), (2, "id", "integer", True, True), (3, "a", "integer", True, True), (3, "b", "integer", True, False)],
        partitions=[(1, 10, 0), (10, 11, 70), (10, 12, None), (1, 13, 5)],
        data=[('"log"', [{"id": 1}]), ('"tenant"', [{"id": 1}]), ('"pair"', [{"a": 1}, {"a": 1}])])
    out, stats = _sample(tmp_path, source)
    with closing(sqlite3.connect(out)) as db:
        assert db.execute("SELECT table_name, rows_est, coverage FROM _dm_tables ORDER BY 1").fetchall() == [
            ("log", 75, "complete"), ("pair", 2, "complete"), ("tenant", 9, "truncated")]
        assert db.execute("SELECT COUNT(*) FROM pair").fetchone()[0] == 2           # 主键读不全时不当主键,行不会被去重丢掉
    assert stats["failed"] == []


def test_names_differing_only_in_case_do_not_share_a_foreign_key(tmp_path):
    source = Source([(1, "public", "p"), (2, "public", "c")],
                    [(1, "ID", "integer", False, True), (1, "id", "integer", True, True), (2, "p_id", "integer", False, True)],
                    keys=[(7, 2, 1, "p_id", "id")], data=[('"p"', [{"ID": 1}]), ('"c"', [{"p_id": 1}])])
    out, stats = _sample(tmp_path, source)
    assert stats["foreign_keys"] == 0 and stats["failed"] == [{"table": "p.id", "error": "duplicate_column"}]


@pytest.mark.parametrize("declared,affinity,skipped", [
    ("integer", "INTEGER", False), ("bigint", "INTEGER", False), ("boolean", "INTEGER", False), ("numeric(10,2)", "REAL", False),
    ("double precision", "REAL", False), ("interval", "TEXT", False), ("int4range", "TEXT", False), ("integer[]", "TEXT", False),
    ("bit(3)", "TEXT", False), ("timestamp(3) without time zone", "TEXT", False), ("jsonb", "TEXT", True), ("bytea[]", "TEXT", True),
    ("public.geometry(Point,4326)", "TEXT", True), ("json_status", "TEXT", False),
])
def test_types(declared, affinity, skipped):
    cursor = pg.PostgresCursor(None)
    assert (cursor.affinity(declared), cursor.skipped(declared)) == (affinity, skipped)


@pytest.fixture
def api(tmp_path, monkeypatch):
    path = tmp_path / "connections.json"
    patch_everywhere(monkeypatch, "WORK", str(tmp_path))
    patch_everywhere(monkeypatch, "_BUILD_CONN_F", str(path))
    patch_everywhere(monkeypatch, "_conn_secret", lambda cid: {"user": "reader", "password": "x"})

    def sample(connection, source):
        path.write_text(json.dumps([{"id": "conn_p", "name": "业务库", **connection}]))
        calls = []
        driver = types.SimpleNamespace(connect=lambda **kw: calls.append(kw) or source)
        monkeypatch.setitem(sys.modules, "psycopg2", driver if source else None)
        raw = server.app.test_client().post("/api/build/connect/sample", json={"ids": ["conn_p"]}).get_data(as_text=True)
        return [json.loads(line[6:]) for line in raw.splitlines() if line.startswith("data: ")][-1], calls
    return sample


@pytest.mark.parametrize("connection", [
    {"kind": "postgresql", "dsn": "jdbc:postgresql://db:6432/shop"}, {"kind": "external", "dsn": "postgres://db:6432/shop"}])
def test_endpoint_accepts_postgres(api, connection):
    source = Source([(1, "public", "a")], [(1, "id", "integer", True, True)], data=[('"a"', [{"id": 1}])])
    done, calls = api(connection, source)
    assert done["type"] == "done" and done["tables"] == 1 and source.closed
    assert {k: calls[0][k] for k in ("host", "port", "dbname", "user")} == {"host": "db", "port": 6432, "dbname": "shop", "user": "reader"}


def test_endpoint_explains_missing_driver_and_missing_privileges(api):
    connection = {"kind": "postgresql", "dsn": "jdbc:postgresql://db/shop"}
    assert "psycopg2" in api(connection, None)[0]["error"]
    result, _ = api(connection, Source([], []))
    assert result["type"] == "error" and "权限" in result["error"]
