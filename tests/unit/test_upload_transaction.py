"""Real-deployment regression: failed CSV refresh must preserve file and table."""
from io import BytesIO
import sqlite3

import pytest
import server
from tests.patching import patch_everywhere


@pytest.fixture
def uploads(tmp_path, monkeypatch):
    patch_everywhere(monkeypatch, "WORK", str(tmp_path))
    patch_everywhere(monkeypatch, "UPLOAD_DB", str(tmp_path / "uploads.db"))
    client = server.app.test_client()

    def send(raw, name="orders.csv"):
        return client.post("/api/build/upload", data={"files": (BytesIO(raw), name)},
                           content_type="multipart/form-data").get_json()

    return tmp_path, send


@pytest.mark.parametrize("invalid", [b"id,id\n3,99\n", b"item-id,item id\n3,99\n", b"id,amount\n3,99,extra\n"])
def test_invalid_refresh_preserves_original_file_and_table(uploads, invalid):
    directory, send = uploads
    original = b"id,amount\n1,10\n2,20\n"
    assert send(original)["saved"] == ["orders.csv"]
    result = send(invalid)
    assert result["tables"][0].get("error")
    assert result["saved"] == []
    assert (directory / "uploads_orders.csv").read_bytes() == original
    with sqlite3.connect(directory / "uploads.db") as con:
        assert con.execute("SELECT * FROM orders ORDER BY id").fetchall() == [(1, 10), (2, 20)]


def test_file_write_failure_rolls_back_csv_replacement(uploads, monkeypatch):
    directory, send = uploads
    original = b"id,amount\n1,10\n"
    send(original)

    def fail(*args):
        raise OSError("simulated disk failure")

    patch_everywhere(monkeypatch, "_atomic_bytes", fail)
    result = send(b"id,amount\n2,20\n")
    assert result["tables"][0].get("error")
    assert (directory / "uploads_orders.csv").read_bytes() == original
    with sqlite3.connect(directory / "uploads.db") as con:
        assert con.execute("SELECT * FROM orders").fetchall() == [(1, 10)]


def test_distinct_filenames_cannot_overwrite_same_normalized_table(uploads):
    directory, send = uploads
    send(b"id,amount\n1,10\n", "order-data.csv")
    result = send(b"id,amount\n2,20\n", "order_data.csv")
    assert result["tables"][0].get("error")
    assert not (directory / "uploads_order_data.csv").exists()
    with sqlite3.connect(directory / "uploads.db") as con:
        assert con.execute("SELECT * FROM order_data").fetchall() == [(1, 10)]


@pytest.mark.parametrize("replace_existing", [False, True])
def test_commit_failure_restores_file_and_database(uploads, monkeypatch, replace_existing):
    work, send = uploads
    path = work / "uploads_orders.csv"
    original = b"id,amount\n1,10\n"
    if replace_existing:
        table = send(original)["tables"][0]["table"]
    connect = sqlite3.connect

    class Failure(sqlite3.Connection):
        def commit(self):
            raise sqlite3.OperationalError("commit failed")

    def open_db(path, *args, **kwargs):
        if str(path) == server.UPLOAD_DB:
            kwargs["factory"] = Failure
        return connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", open_db)
    report = send(b"id,amount\n2,20\n")
    assert "commit failed" in report["tables"][0]["error"]
    assert not report["saved"]
    db = connect(server.UPLOAD_DB)
    try:
        if replace_existing:
            assert path.read_bytes() == original
            assert db.execute(f'SELECT * FROM "{table}"').fetchall() == [(1, 10)]
        else:
            assert not path.exists()
            assert not db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    finally:
        db.close()


def test_empty_upload_and_document_inventory(uploads):
    work, send = uploads
    assert send(b"")["tables"][0]["error"]
    assert not (work / "uploads_orders.csv").exists()
    send(b"dictionary", "terms.txt")
    client = server.app.test_client()
    assets = client.get("/api/build/sources").json["assets"]
    assert len(assets) == 1 and assets[0]["name"] == "terms.txt" and assets[0]["usable"]
    url = "/api/build/asset/delete"
    assert client.post(url, json={}).status_code == 400
    assert client.post(url, json={"name": "../terms.txt"}).status_code == 400
    assert client.post(url, json={"name": "terms.txt"}).json["removed"] == "terms.txt"
    assert not client.get("/api/build/sources").json["assets"]
