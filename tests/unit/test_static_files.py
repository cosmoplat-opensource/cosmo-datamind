"""静态文件与 JSON 的压缩、协商缓存(DR-262)。"""
import gzip
import os

import pytest
from flask import Flask, Response, jsonify

import srv_static


@pytest.fixture
def client(tmp_path):
    app = Flask(__name__)
    script = tmp_path / "a.js"
    script.write_text("const text='" + "内容" * 2000 + "';", encoding="utf-8")
    (tmp_path / "small.css").write_text("a{}", encoding="utf-8")
    (tmp_path / "x.bin").write_bytes(b"\0" * 5000)
    app.get("/f/<name>", endpoint="f")(lambda name: srv_static.static_file(str(tmp_path / name)))
    app.get("/rows", endpoint="rows")(lambda: jsonify([{"n": i} for i in range(900)]))
    app.get("/few", endpoint="few")(lambda: jsonify({"n": 1}))
    app.get("/stream", endpoint="stream")(lambda: Response((c for c in ["[", "1" * 9000, "]"]), mimetype="application/json"))
    app.get("/bad", endpoint="bad")(lambda: (jsonify(error="x" * 9000), 400))
    app.after_request(srv_static.compress_json)
    srv_static._CACHE.clear()
    return app.test_client(), script


GZIP = {"Accept-Encoding": "gzip"}


def test_script_is_compressed_and_revalidated(client):
    http, script = client
    plain, zipped = http.get("/f/a.js"), http.get("/f/a.js", headers=GZIP)
    assert "Content-Encoding" not in plain.headers and zipped.headers["Content-Encoding"] == "gzip"
    assert gzip.decompress(zipped.data) == plain.data == script.read_bytes() and len(zipped.data) < len(plain.data) / 5
    assert zipped.headers["Cache-Control"] == "no-cache" and zipped.headers["Vary"] == "Accept-Encoding"
    assert plain.headers["ETag"] != zipped.headers["ETag"]
    again = http.get("/f/a.js", headers={**GZIP, "If-None-Match": zipped.headers["ETag"]})
    assert again.status_code == 304 and not again.data


def test_changed_file_is_sent_again(client):
    http, script = client
    etag = http.get("/f/a.js", headers=GZIP).headers["ETag"]
    script.write_text("const other=1;" + "b" * 3000, encoding="utf-8")
    os.utime(script, (1, 1))
    fresh = http.get("/f/a.js", headers={**GZIP, "If-None-Match": etag})
    assert fresh.status_code == 200 and gzip.decompress(fresh.data).startswith(b"const other")


def test_small_and_binary_files_are_sent_as_they_are(client):
    http, _ = client
    for name, size in (("small.css", 3), ("x.bin", 5000)):
        response = http.get("/f/" + name, headers=GZIP)
        assert "Content-Encoding" not in response.headers and len(response.data) == size


def test_only_large_successful_json_is_compressed(client):
    http, _ = client
    rows = http.get("/rows", headers=GZIP)
    assert rows.headers["Content-Encoding"] == "gzip" and gzip.decompress(rows.data) == http.get("/rows").data
    for path in ("/few", "/stream", "/bad"):
        assert "Content-Encoding" not in http.get(path, headers=GZIP).headers, path
