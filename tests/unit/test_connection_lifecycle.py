"""Persistence, paging and failure handling at external database boundaries."""

import io
import json
import os
import sqlite3
import sys
from unittest.mock import Mock

import pytest
import server
import bp_build_inputs
import bp_connections
import srv_connections
from tests.patching import patch_everywhere


@pytest.fixture(autouse=True)
def _sqlite_sources_under_pytest_tmp(monkeypatch, tmp_path_factory):
    # 登记 SQLite 数据源只接受允许目录内的文件;用例的临时库都建在 pytest 的临时根目录下
    monkeypatch.setenv("DATAMIND_SQLITE_DIRS", str(tmp_path_factory.getbasetemp()))



@pytest.fixture
def registry(tmp_path, monkeypatch):
    for name in ("_CONN_KEY_F", "_CONN_SECRETS_F", "_BUILD_CONN_F", "UPLOAD_DB"):
        patch_everywhere(monkeypatch, name, str(tmp_path / name))
    patch_everywhere(monkeypatch, "WORK", str(tmp_path))
    return tmp_path / "_BUILD_CONN_F"


def test_migration_keeps_existing_ciphertext_and_recovers_legacy_records(registry, tmp_path, monkeypatch):
    store = tmp_path / "_CONN_SECRETS_F"
    srv_connections._save_conn_secret("a", "test", "value")
    first = json.loads(store.read_text())["a"]
    assert first["password"].startswith("enc:v1:")
    store.write_text(
        json.dumps({"a": first, "bad": 2, "legacy": {"password": "plain:example"}, "older": {"password": "value"}})
    )
    srv_connections._migrate_conn_secrets()
    srv_connections._migrate_conn_secrets()
    now = json.loads(store.read_text())
    assert now["a"] == first and now["bad"] == 2
    assert srv_connections._conn_secret("legacy")["password"] == "example" and "example" not in store.read_text()
    assert srv_connections._conn_secret("older")["password"] == "value"
    assert srv_connections._dec_secret("enc:v1:bad") == ""
    srv_connections._save_conn_secret("a", "", "")
    assert srv_connections._conn_secret("a") == {}
    (tmp_path / "_CONN_KEY_F").write_text("invalid")
    assert srv_connections._dec_secret(first["password"]) == ""
    monkeypatch.setitem(sys.modules, "cryptography.fernet", None)
    srv_connections._migrate_conn_secrets()
    assert srv_connections._fernet() is None


def test_invalid_secret_store_remains_unchanged(registry, tmp_path, monkeypatch):
    store = tmp_path / "_CONN_SECRETS_F"
    for raw in ("[]", "{}", "{"):
        store.write_text(raw)
        srv_connections._migrate_conn_secrets()
        assert store.read_text() == raw
    store.write_text('{"a":{"password":"v"}}')
    patch_everywhere(monkeypatch, "_atomic_json", Mock(side_effect=OSError()))
    srv_connections._migrate_conn_secrets()
    assert srv_connections._conn_secret("a")["password"] == "v"
    patch_everywhere(monkeypatch, "_load_json", Mock(side_effect=OSError()))
    srv_connections._migrate_conn_secrets()
    assert srv_connections._conn_secret("a") == {}


@pytest.mark.parametrize(
    "kind,driver,port", [("mysql", "pymysql", 3306), ("doris", "pymysql", 9030), ("pg", "psycopg2", 5432)]
)
def test_catalog_and_query_keep_pagination_and_close_session(registry, monkeypatch, kind, driver, port):
    conn = {"id": "a", "name": "orders", "dsn": "localhost/sales", "kind": kind}
    registry.write_text(json.dumps([conn]))
    session = Mock()
    connector = Mock(return_value=session)
    monkeypatch.setattr(driver + ".connect", connector)
    cursor = session.cursor.return_value
    cursor.description = [("name",), ("rows_",), ("cols_",)]
    cursor.fetchmany.return_value = [("orders", None, 2)]
    cursor.fetchone.return_value = ("next", 1, 2)
    client = server.app.test_client()
    assert client.get("/api/conn/tables?src=a").json["tables"] == [{"name": "orders", "rows": 0, "cols": 2}]
    assert srv_connections._ext_query(conn, "SELECT * FROM orders", 1)["truncated"]
    assert connector.call_args.kwargs["port"] == port and session.close.call_count == 2
    if kind == "pg":
        session.set_session.assert_called_with(readonly=True)
    assert client.get("/api/conn/preview?src=a&table=orders").json["live"]
    assert client.post("/api/viz/run", json={"src": "a", "sql": "SELECT 1"}).json["live"]
    cursor.execute.side_effect = TimeoutError()
    for url in ("/api/conn/tables?src=a", "/api/conn/preview?src=a&table=orders"):
        assert "error" in client.get(url).json
    assert "error" in client.post("/api/viz/run", json={"src": "a", "sql": "SELECT 1"}).json
    assert session.close.call_count == 7 and srv_connections._find_conn("a")["live_status"] == "failed"
    monkeypatch.setitem(sys.modules, driver, None)
    with pytest.raises(RuntimeError):
        srv_connections._ext_query(conn, "SELECT 1")


def test_unsupported_type_and_hive_catalog_failure(registry, monkeypatch):
    for op in (lambda c: srv_connections._ext_query(c, "SELECT 1"), srv_connections._ext_tables):
        with pytest.raises(RuntimeError):
            op({"kind": "other"})
    monkeypatch.setattr("hive_bridge.tables", Mock(side_effect=OSError()))
    with pytest.raises(OSError):
        srv_connections._ext_tables({"kind": "hive", "dsn": "hive://localhost"})
    with pytest.raises(ValueError):
        srv_connections._ext_query({}, "")


def test_api_asset_import_errors_and_rollback(registry, monkeypatch):
    item = {"id": "a", "name": "inventory", "kind": "api", "url": "https://example.invalid", "json_path": "data"}
    registry.write_text(json.dumps([item]))
    client = server.app.test_client()

    def fetch(raw, status):
        patch_everywhere(monkeypatch, "_open_api_url", lambda *a, **kw: io.BytesIO(raw))
        response = client.post("/api/conn/api_fetch", json={"id": "a"})
        assert response.status_code == status, response.json
        return response.json

    patch_everywhere(monkeypatch, "_check_fetch_url", lambda url: "offline")
    fetch(b"{}", 400)
    patch_everywhere(monkeypatch, "_check_fetch_url", lambda url: None)
    for payload in (b"bad", b"x" * 2000001):
        assert "error" in fetch(payload, 502)
    for payload in (b"{}", b'{"data":{}}'):
        assert "error" in fetch(payload, 400)
    record = b'{"data":{"id":1}}'
    with monkeypatch.context() as patch:
        patch_everywhere(patch, "_find_conn", lambda cid: item)
        registry.write_text("[]")
        fetch(record, 404)
    registry.write_text(json.dumps([item]))

    class Failure(sqlite3.Connection):
        def commit(self):
            raise sqlite3.OperationalError("storage error")

    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, **kw, factory=Failure))
    assert "error" in fetch(record, 502)
    assert srv_connections._find_conn("a") == item
    assert os.path.isfile(server.UPLOAD_DB)


def test_disconnected_sources_report_no_tables_or_values(registry):
    c = server.app.test_client()
    for src in ("absent", "removed"):
        registry.write_text(json.dumps([{"id": "removed", "kind": "sqlite", "name": "旧库", "path": "missing.db"}]))
        assert c.get("/api/conn/tables", query_string={"src": src}).json["tables"] == []
        assert "error" in c.get("/api/conn/preview", query_string={"src": src, "table": "sales"}).json
        assert "error" in c.post("/api/viz/run", json={"src": src, "sql": "SELECT 1"}).json
    for sql in ("", "SELECT 1; SELECT 2"):
        assert c.post("/api/viz/run", json={"sql": sql}).status_code == 400


def test_corrupt_database_returns_error_and_closes(registry, tmp_path, monkeypatch):
    client = server.app.test_client()
    db = tmp_path / "broken.db"
    db.write_bytes(b"not a database")
    registry.write_text(json.dumps([{"id": "broken", "kind": "sqlite", "path": str(db), "name": "损坏的库"}]))
    assert not srv_connections._sqlite_tables(str(db))
    assert "error" in client.get("/api/conn/tables?src=broken").json
    assert "error" in client.post("/api/viz/run", json={"src": "broken", "sql": "SELECT * FROM orders"}).json
    mock = Mock()
    mock.execute.side_effect = sqlite3.OperationalError("unavailable")
    patch_everywhere(monkeypatch, "ro_connect", lambda path: mock)
    assert "error" in client.get("/api/conn/tables?src=broken").json
    mock.close.assert_called_once()


def test_connection_config_validation_and_api_slug_collisions(registry, tmp_path):
    c = server.app.test_client()
    for data in (
        {},
        {"name": "a", "kind": "sqlite"},
        {"name": "a", "kind": "sqlite", "path": str(tmp_path)},
        {"name": "a", "kind": "mysql"},
    ):
        assert c.post("/api/build/connect", json=data).status_code == 400
    conn = {"kind": "api", "name": "orders", "id": "c1"}
    first = bp_connections._api_conn_table(conn, [], set(), set())
    second = bp_connections._api_conn_table(conn, [], {first}, set())
    third = bp_connections._api_conn_table(conn, [], {first, second}, set())
    assert len({first, second, third}) == 3
    assert srv_connections._split_dsn_creds("") == ("", "", "")


def test_preview_sqlite_table_and_read_error(registry, monkeypatch, make_sqlite):
    db = make_sqlite({"工单": ("id INTEGER, code TEXT", [(1, "A")])})
    client = server.app.test_client()
    patch_everywhere(monkeypatch, "_resolve_src", lambda src: (db, "本地"))
    assert client.get("/api/conn/tables").json["tables"] == [{"name": "工单", "rows": 1, "cols": 2}]
    patch_everywhere(monkeypatch, "_sqlite_table", Mock(side_effect=sqlite3.OperationalError("unavailable")))
    assert client.get("/api/conn/preview?table=bad").json["error"] == "unavailable"
    assert client.get("/api/table/bad/info").status_code == 404
    patch_everywhere(monkeypatch, "_resolve_src", lambda src: (None, src))
    patch_everywhere(monkeypatch, "_find_conn", lambda src: {"kind": "mysql", "dsn": "mysql://localhost"})
    assert client.get("/api/conn/preview?table=bad.name").status_code == 400


def test_key_reuse_and_serialization(registry, tmp_path, monkeypatch):
    from datetime import date

    key = srv_connections._conn_key()
    assert key == srv_connections._conn_key()
    patch_everywhere(monkeypatch, "_fernet", lambda: None)
    assert srv_connections._dec_secret(srv_connections._enc_secret("local")) == "local"
    assert srv_connections._jsonable_rows(["day"], [(date(2024, 2, 29),)]) == [{"day": "2024-02-29"}]
    with pytest.raises(ValueError):
        srv_connections._ext_query_raw({}, "select 1; select 2")
    import hive_bridge

    monkeypatch.setattr(
        hive_bridge, "query", lambda *a, **kw: dict(columns=["n"], rows=[[10**20]], engine="hive", truncated=True)
    )
    res = srv_connections._ext_query_raw({"id": "h", "kind": "hive", "dsn": "hive://localhost"}, "select 1")
    assert res["rows"] == [{"n": str(10**20)}] and res["truncated"]


def test_duplicate_and_full_registry_never_store_extra_passwords(registry, tmp_path, monkeypatch):
    client = server.app.test_client()
    url = "/api/build/connect"
    body = {"name": "orders", "kind": "mysql", "dsn": "mysql://localhost/orders", "password": "first"}
    first = client.post(url, json=body).json["conn"]
    assert client.post(url, json={**body, "password": "extra"}).json["deduped"]
    patch_everywhere(monkeypatch, "MAX_CONNS", 1)
    assert client.post(url, json={**body, "dsn": "mysql://localhost/other"}).status_code == 409
    assert list(json.loads((tmp_path / "_CONN_SECRETS_F").read_text())) == [first["id"]]
    assert srv_connections._conn_secret(first["id"])["password"] == "first"


@pytest.mark.parametrize("original", [b"", b"malformed"])
def test_damaged_master_key_blocks_secret_writes(registry, tmp_path, original):
    key = tmp_path / "_CONN_KEY_F"
    key.write_bytes(original)
    srv_connections._migrate_conn_secrets()
    response = server.app.test_client().post(
        "/api/build/connect",
        json={"name": "reports", "kind": "mysql", "dsn": "mysql://localhost/metrics", "password": "example"},
    )
    assert response.status_code == 503 and "example" not in response.text
    assert key.read_bytes() == original
    assert not registry.exists() and not (tmp_path / "_CONN_SECRETS_F").exists()


def test_connection_file_write_failure_restores_secret_store(registry, tmp_path, monkeypatch):
    srv_connections._save_conn_secret("existing", "reader", "prior")
    store = tmp_path / "_CONN_SECRETS_F"
    previous = store.read_bytes()
    save = server._atomic_json

    def failing(path, data):
        if path == str(registry):
            raise OSError("unavailable")
        save(path, data)

    patch_everywhere(monkeypatch, "_atomic_json", failing)
    response = server.app.test_client().post(
        "/api/build/connect",
        json={"name": "reports", "kind": "mysql", "dsn": "mysql://localhost/metrics", "password": "example"},
    )
    assert response.status_code == 503 and store.read_bytes() == previous


def test_stale_entries_no_credentials_and_empty_catalog(registry, make_sqlite, monkeypatch, tmp_path):
    client = server.app.test_client()
    registry.write_text(json.dumps([{"id": "remote", "kind": "api", "url": "invalid"}]))
    assert client.post("/api/conn/api_fetch", json={"id": "remote"}).status_code == 400
    assert client.post("/api/query", json={"src": "missing", "sql": "SELECT 1"}).status_code == 400
    db = make_sqlite({"orders": ("id INTEGER", [(1,)])})
    reply = client.post("/api/build/connect", json={"name": "orders", "kind": "sqlite", "path": db})
    assert reply.status_code == 200 and not (tmp_path / "_CONN_SECRETS_F").exists()
    patch_everywhere(monkeypatch, "_check_fetch_url", lambda url: "不可用")
    result = client.post("/api/build/connect", json={"name": "empty", "kind": "api", "url": "https://example.invalid"})
    assert result.status_code == 400 and result.json["error"] == "不可用"
    (tmp_path / "uploads_empty.txt").write_text("   ")
    assert not bp_build_inputs._prep_texts()
    patch_everywhere(monkeypatch, "_sqlite_tables", lambda db: [])
    assert client.post("/api/build/prep", json={"source": "demo"}).status_code == 400
    patch_everywhere(monkeypatch, "_fernet", lambda: None)
    assert srv_connections._dec_secret("enc:v1:invalid") == ""


@pytest.mark.parametrize("prefix", ["mysql://", "jdbc:mysql://", "//", ""])
def test_connection_uses_the_last_separator_in_the_authority(prefix):
    suffix = "db.local/orders@daily?owner=ops@example.org"
    dsn = prefix + "alice:ab@cd@" + suffix
    assert srv_connections._split_dsn_creds(dsn) == (prefix + suffix, "alice", "ab@cd")
    assert srv_connections._mask_conn({"dsn": dsn}) == {"dsn": prefix + "***@" + suffix}
    assert srv_connections._mask_conn({"dsn": prefix + suffix}) == {"dsn": prefix + suffix}


@pytest.mark.parametrize("suffix", ["?owner=ops@example.org", "#ops@example.org", "?next=https://ops@example.org"])
def test_connection_without_path_keeps_at_signs_outside_the_authority(suffix):
    dsn = "mysql://db.local" + suffix
    assert srv_connections._split_dsn_creds(dsn) == (dsn, "", "")
    assert srv_connections._mask_conn({"dsn": dsn}) == {"dsn": dsn}
