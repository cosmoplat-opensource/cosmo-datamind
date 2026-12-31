"""评审修复的行为回归：请求校验、报错回显、状态文件读写、只读查询白名单与 SPARQL 限时。"""

import json
import logging
import os
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import asset_lifecycle
import file_publication
import bp_skills
import srv_context
import server
import bp_build_inputs
import bp_viz
import ontology_shacl
import bp_sparql
import srv_graph_edits
import srv_graph_store
import srv_connections
import srv_state
from tests.patching import patch_everywhere
from ontology_assets.lifecycle import LifecycleError
from tests.unit.test_deepqa_application_http import qa_http

__all__ = ["qa_http"]


@pytest.fixture
def client():
    return server.app.test_client()


def events(response):
    return [json.loads(line[5:]) for line in response.get_data(as_text=True).splitlines() if line.startswith("data:")]


# ── 请求校验 ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/api/chat", "/api/chat/stream", "/api/diagnose/stream"])
@pytest.mark.parametrize("question", [None, 7, ["销售额"], "长" * (server.MAX_QUESTION_CHARS + 1)])
def test_question_must_be_a_string_of_reasonable_length(client, path, question):
    reply = client.post(path, json={"q": question})
    assert reply.status_code == 400 and reply.json["field"] == "q"
    assert ("过长" in reply.json["error"]) is isinstance(question, str)


def test_history_summary_may_be_null(client, monkeypatch):
    seen = {}

    def stop(body, question, focus, graphs):
        raise server.QAContractError("stop", "已收到")

    monkeypatch.setattr(server, "_qa_request_gate", stop)
    patch_everywhere(monkeypatch, "qa_contract_failure", lambda exc: seen.setdefault("reached", {"error": "已收到"}))
    body = {"q": "销售额", "history": [{"q": "上一问", "summary": None}, {"q": "再上一问"}]}
    assert client.post("/api/chat", json=body).status_code == 422 and seen
    assert client.post("/api/chat", json={"q": "销售额", "history": [{"q": "上一问", "summary": 3}]}).status_code == 400
    assert server._chat_history(body) == [{"q": "上一问", "summary": ""}, {"q": "再上一问", "summary": ""}]
    assert server._chat_history({}) == []


# ── 报错回显 ──────────────────────────────────────────────────────────────────

def test_public_error_hides_details_and_logs_them_with_a_reference(caplog):
    with caplog.at_level(logging.ERROR, logger="datamind"):
        text = srv_state._public_error(OSError("/srv/data/secret.db: permission denied"), "数据库不可用")
    assert text.startswith("数据库不可用（记录编号 ") and "secret" not in text
    reference = text.split("记录编号 ")[1].rstrip("）")
    assert reference in caplog.text and "secret.db" in caplog.text


def test_sql_errors_keep_the_database_message_without_file_paths(tmp_path):
    assert srv_state._strip_paths("unable to open /var/lib/app/main.db now") == "unable to open <文件路径> now"
    assert srv_state._strip_paths("no such column: a/b/c") == "no such column: a/b/c"
    assert srv_state._sql_error_text(sqlite3.OperationalError("no such table: orders")) == "no such table: orders"
    assert "系统表" in srv_state._sql_error_text(sqlite3.DatabaseError("not authorized"))
    hidden = srv_state._sql_error_text(FileNotFoundError("数据库不存在: /srv/private/x.db"))
    assert "private" not in hidden and "记录编号" in hidden
    assert srv_state._own_error_text(ValueError("仅允许只读查询，来源 http://10.1.2.3:8080/x"), "失败") == \
        "仅允许只读查询，来源 http://[地址]/x"
    assert "记录编号" in srv_state._own_error_text(KeyError("driver"), "外部库取数失败")


def test_database_check_and_workbench_do_not_expose_paths(client, tmp_path, monkeypatch):
    missing = str(tmp_path / "private" / "absent.db")
    monkeypatch.setattr(server, "_active_db", lambda: missing)
    reply = client.get("/api/db/check")
    assert reply.status_code == 500 and "private" not in reply.get_data(as_text=True)
    assert "记录编号" in reply.json["error"]
    patch_everywhere(monkeypatch, "DB", missing)
    reply = client.post("/api/query", json={"sql": "SELECT 1", "src": "demo"})
    assert reply.status_code == 400 and "private" not in reply.get_data(as_text=True)


def test_workbench_refuses_schema_and_pragma_reads(client, make_sqlite, monkeypatch):
    db = make_sqlite({"orders": ("id INTEGER, amount REAL", [(1, 2.5)])})
    patch_everywhere(monkeypatch, "DB", db)
    for sql in ("SELECT * FROM pragma_database_list", "SELECT name FROM sqlite_master",
                "SELECT sql FROM sqlite_schema", "SELECT load_extension('x')"):
        reply = client.post("/api/query", json={"sql": sql, "src": "demo"})
        assert reply.status_code == 400 and str(db) not in reply.get_data(as_text=True), sql
    assert "系统表" in client.post("/api/query", json={"sql": "SELECT name FROM sqlite_master", "src": "demo"}).json["error"]
    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        server.q("SELECT * FROM pragma_database_list", db=db)
    assert "no such column" in client.post("/api/query", json={"sql": "SELECT nope FROM orders", "src": "demo"}).json["error"]
    assert server.q("SELECT name FROM sqlite_master", db=db, internal=True)["rows"] == [{"name": "orders"}]
    with pytest.raises(sqlite3.Error, match="load_extension"):
        server.q("SELECT load_extension('x')", db=db)
    recursive = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<3) SELECT sum(x) AS s FROM n"
    assert server.q(recursive, db=db)["rows"] == [{"s": 6}]
    assert server.q("SELECT round(sum(amount), 1) AS total FROM orders", db=db)["rows"] == [{"total": 2.5}]


def test_shipped_graphs_are_read_only_from_the_work_directory():
    # 只认工作目录(或上游平台目录)里的权威副本,不读系统临时目录等任何人可写的位置。
    # 不能用 "/tmp/" 前缀判断:Linux 上测试沙箱的工作目录本身就在 /tmp 下。
    allowed = tuple(os.path.join(os.path.realpath(root), "") for root in (server.WORK, srv_graph_store.PLATFORM))
    for source in srv_graph_store.IR_SOURCES.values():
        assert all(os.path.realpath(path).startswith(allowed) for path in source["paths"]), source["paths"]


# ── 状态文件：读不出来就不写 ────────────────────────────────────────────────────

def test_best_effort_reader_accepts_bom_and_logs_unreadable_files(tmp_path, caplog):
    path = tmp_path / "state.json"
    path.write_text('﻿{"a": 1}', encoding="utf-8")
    assert srv_state._load_json(str(path)) == {"a": 1}
    path.write_text("{broken")
    with caplog.at_level(logging.WARNING, logger="datamind"):
        assert srv_state._load_json(str(path)) is None
    assert "state.json" in caplog.text


def test_strict_state_reader_separates_missing_from_unreadable(tmp_path):
    path = tmp_path / "state.json"
    assert srv_state._read_state(str(path), "记录") == {} and srv_state._read_state(str(path), "记录", list) == []
    path.write_text('﻿[1]', encoding="utf-8")
    assert srv_state._read_state(str(path), "记录", list) == [1]
    for content in ("[1]", "{broken"):
        path.write_text(content)
        with pytest.raises(srv_state._ReadProblem) as caught:
            srv_state._read_state(str(path), "记录")
        assert caught.value.code == 503 and "未做任何修改" in str(caught.value)


@pytest.fixture
def stores(tmp_path, monkeypatch):
    names = {"_BUILD_CONN_F": "conns.json", "_CONN_SECRETS_F": "secrets.json", "_VIZ_BOARDS_F": "boards.json",
             "_SKILL_TOMB_F": "tombs.json", "CHATS_F": "chats.json", "QA_FB": "feedback.json", "_RULES_F": "rules.json"}
    for attr, name in names.items():
        patch_everywhere(monkeypatch, attr, str(tmp_path / name))
    patch_everywhere(monkeypatch, "WORK", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("damage", ['﻿', "truncate"])
def test_saving_or_deleting_one_credential_keeps_the_others(stores, client, damage):
    srv_connections._save_conn_secret("conn_a", "reader", "pw-a")
    path = stores / "secrets.json"
    original = path.read_text(encoding="utf-8")
    if damage == "truncate":
        path.write_text(original[: len(original) // 2], encoding="utf-8")
        broken = path.read_text(encoding="utf-8")
        for action in (lambda: srv_connections._save_conn_secret("conn_b", "u", "p"), lambda: srv_connections._save_conn_secret("other", "", "")):
            with pytest.raises(srv_state._ReadProblem):
                action()
        assert path.read_text(encoding="utf-8") == broken
        (stores / "conns.json").write_text('[{"id": "conn_a", "kind": "mysql"}, {"id": "conn_x", "kind": "mysql"}]')
        assert client.post("/api/build/connect/delete", json={"id": "conn_x"}).status_code == 503
        assert len(json.loads((stores / "conns.json").read_text())) == 2
    else:
        path.write_text(damage + original, encoding="utf-8")
        srv_connections._save_conn_secret("conn_b", "u", "p")
        srv_connections._save_conn_secret("unrelated", "", "")
        assert srv_connections._conn_secret("conn_a")["password"] == "pw-a" and srv_connections._conn_secret("conn_b")["password"] == "p"


def test_connection_list_is_not_overwritten_when_unreadable(stores, client):
    path = stores / "conns.json"
    path.write_text("[{")
    assert srv_connections._load_conns() == []
    for call in (lambda: client.post("/api/build/connect", json={"kind": "mysql", "name": "仓库", "dsn": "mysql://h/db"}),
                 lambda: client.post("/api/build/connect/delete", json={"id": "conn_a"})):
        assert call().status_code == 503
    srv_connections._note_conn_status({"id": "conn_a"}, True)
    assert path.read_text() == "[{"
    path.write_text('﻿[{"id": "conn_a", "kind": "mysql", "name": "仓库"}]', encoding="utf-8")
    srv_connections._note_conn_status({"id": "conn_a"}, True)
    assert srv_connections._conns_for_write()[0]["live_status"] == "ok"
    assert client.post("/api/build/connect/delete", json={"id": "conn_a"}).json["ok"] and srv_connections._load_conns() == []


def test_boards_feedback_releases_and_skill_records_refuse_to_overwrite(stores, client, monkeypatch):
    board = {"name": "销售", "charts": [{"title": "月度", "sql": "SELECT 1"}]}
    (stores / "boards.json").write_text("{broken")
    assert client.get("/api/viz/boards").json == []
    assert client.post("/api/viz/save", json=board).status_code == 503
    assert client.post("/api/viz/delete", json={"id": "x"}).status_code == 503
    assert (stores / "boards.json").read_text() == "{broken"
    (stores / "boards.json").write_text('﻿[{"id": "kept", "name": "旧", "charts": []}]', encoding="utf-8")
    saved = client.post("/api/viz/save", json=board).json["id"]
    assert [b["id"] for b in bp_viz._load_boards()] == [saved, "kept"]

    (stores / "feedback.json").write_text("{broken")
    assert server._load_fb() == []
    with pytest.raises(srv_state._ReadProblem):
        server._fb_for_write()
    assert client.post("/api/chat/feedback/resolve", json={"id": "x"}).status_code == 503

    (stores / "releases.json").write_text("[]")
    assert server._release_records() == {}
    with pytest.raises(srv_state._ReadProblem):
        server._releases_for_write()
    (stores / "releases.json").unlink()
    assert server._releases_for_write() == {}

    (stores / "tombs.json").write_text("{broken")
    assert bp_skills.skill_tombs() == set()
    with pytest.raises(srv_state._ReadProblem):
        bp_skills._tombs_for_write()
    (stores / "tombs.json").write_text('﻿["gone"]', encoding="utf-8")
    assert bp_skills._tombs_for_write() == {"gone"}


def test_edit_journal_reads_bom_and_rejects_damaged_content(stores):
    path = stores / "edits_draft.json"
    assert srv_graph_edits._load_edits("draft") == {"version": 1, "ops": []}
    path.write_text('﻿{"version": 1, "ops": [{"op": "confirm"}]}', encoding="utf-8")
    assert srv_graph_edits._load_edits("draft")["ops"] == [{"op": "confirm"}]
    for content in ('{"ops": "all"}', "[]", "{broken"):
        path.write_text(content)
        with pytest.raises(srv_state._ReadProblem) as caught:
            srv_graph_edits._load_edits("draft")
        assert caught.value.code == 422


# ── SPARQL：超时的查询必须被终止 ───────────────────────────────────────────────

SMALL_GRAPH = "@prefix : <urn:t:> .\n" + "\n".join(f":n{i} :p :n{i + 1} ." for i in range(60))
EXPLOSIVE = "SELECT (COUNT(*) AS ?n) WHERE { ?a ?b ?c . ?d ?e ?f . ?g ?h ?i . ?j ?k ?l . ?m ?o ?q }"


def test_explosive_sparql_is_killed_and_the_next_query_succeeds():
    started = time.monotonic()
    assert bp_sparql._run_sparql(SMALL_GRAPH, EXPLOSIVE, secs=1.5) == (None, None, True)
    assert time.monotonic() - started < 6
    assert srv_context._RDF_LOCK.acquire(timeout=0.2)
    srv_context._RDF_LOCK.release()
    result, error, timed_out = bp_sparql._run_sparql(SMALL_GRAPH, "SELECT ?s WHERE { ?s <urn:t:p> <urn:t:n1> }")
    assert not timed_out and error is None and result == ["SELECT", ["s"], [{"s": "urn:t:n0"}], None, 1]
    assert bp_sparql._run_sparql(SMALL_GRAPH, "ASK { <urn:t:n0> ?p ?o }")[0][3] is True
    kind, names, rows, _, total = bp_sparql._run_sparql(SMALL_GRAPH, "CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }")[0]
    assert kind == "CONSTRUCT" and names == ["s", "p", "o"] and total == 60 == len(rows)
    result, error, timed_out = bp_sparql._run_sparql(SMALL_GRAPH, "NOT SPARQL")
    assert result is None and "Expected" in error and not timed_out
    with pytest.raises(ValueError):
        bp_sparql._run_sparql("@prefix broken", "ASK {}")


def test_sparql_child_that_dies_reports_an_error(monkeypatch):
    patch_everywhere(monkeypatch, "_SPARQL_CHILD", "import sys; sys.exit(3)")
    assert bp_sparql._run_sparql(SMALL_GRAPH, "ASK {}") == (None, "查询进程异常退出", False)


def test_sparql_child_processes_are_bounded(monkeypatch):
    import threading

    patch_everywhere(monkeypatch, "_SPARQL_SLOTS", threading.BoundedSemaphore(1))
    bp_sparql._SPARQL_SLOTS.acquire()
    started = time.monotonic()
    try:
        with pytest.raises(bp_sparql._SparqlBusy):
            bp_sparql._run_sparql(SMALL_GRAPH, "ASK { ?s ?p ?o }")
    finally:
        bp_sparql._SPARQL_SLOTS.release()
    assert 4 < time.monotonic() - started < 8
    # 空位释放后照常执行,且执行完归还空位
    assert bp_sparql._run_sparql(SMALL_GRAPH, "ASK { ?s ?p ?o }")[0][3] is True
    assert bp_sparql._SPARQL_SLOTS.acquire(timeout=0.1)
    bp_sparql._SPARQL_SLOTS.release()


def test_busy_rdf_lock_is_reported_instead_of_waiting_forever(monkeypatch):
    import threading

    rdflib = pytest.importorskip("rdflib")
    pytest.importorskip("pyshacl")
    graph = rdflib.Graph()
    graph.parse(data="<http://datamind.local/ont#A> a <http://www.w3.org/2002/07/owl#Class> .", format="turtle")
    patch_everywhere(monkeypatch, "RDF_LOCK_SECONDS", 0.05)
    held, release = threading.Event(), threading.Event()

    def hold():
        with srv_context._RDF_LOCK:
            held.set()
            release.wait(5)

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert held.wait(2)
        with pytest.raises(srv_state._ReadProblem) as caught:
            ontology_shacl._validate_shacl(graph)
        assert caught.value.code == 503 and "正忙" in str(caught.value)
    finally:
        release.set()
        thread.join()
    assert ontology_shacl._validate_shacl(graph)["status"] in ("conforms", "violations")


# ── SQLite 数据源登记范围 ──────────────────────────────────────────────────────

def test_sqlite_sources_are_limited_to_allowed_directories(stores, client, tmp_path_factory, monkeypatch, caplog):
    outside = tmp_path_factory.mktemp("payroll") / "payroll.db"
    inside = stores / "sample.db"
    nested = stores / "domain_assets"
    nested.mkdir()
    for path in (outside, inside, nested / "domain.sqlite3"):
        with sqlite3.connect(path) as con:
            con.execute("CREATE TABLE salary (amount REAL)")
    monkeypatch.delenv("DATAMIND_SQLITE_DIRS", raising=False)

    def register(path):
        return client.post("/api/build/connect", json={"kind": "sqlite", "name": "库", "path": str(path)})

    refused = [register(p) for p in (outside, outside.with_name("absent.db"), nested / "domain.sqlite3")]
    assert {r.status_code for r in refused} == {400} and len({r.json["error"] for r in refused}) == 1
    assert register(inside).json["ok"]
    monkeypatch.setenv("DATAMIND_SQLITE_DIRS", os.pathsep.join(["", str(outside.parent.parent)]))
    source = register(outside).json["conn"]["id"]
    # 允许目录收紧后，已登记的连接照常可读，只在日志里提醒一次
    monkeypatch.delenv("DATAMIND_SQLITE_DIRS")
    patch_everywhere(monkeypatch, "_OUTSIDE_WARNED", set())
    with caplog.at_level(logging.WARNING, logger="datamind"):
        assert srv_connections._resolve_src(source)[0] == str(outside) and srv_connections._resolve_src(source)[0] == str(outside)
    assert caplog.text.count("DATAMIND_SQLITE_DIRS") == 1


def test_sqlite_registration_stores_the_resolved_path_and_refuses_a_later_swap(stores, client, tmp_path_factory,
                                                                                    monkeypatch):
    outside = tmp_path_factory.mktemp("secret") / "payroll.db"
    real = stores / "real.db"
    for path in (outside, real):
        with sqlite3.connect(path) as con:
            con.execute("CREATE TABLE t (x)")
    monkeypatch.delenv("DATAMIND_SQLITE_DIRS", raising=False)
    link = stores / "link.db"
    link.symlink_to(outside)                       # 允许目录里放一个指向外面的链接:按真实位置判定,拒绝
    assert client.post("/api/build/connect", json={"kind": "sqlite", "name": "x", "path": str(link)}).status_code == 400
    link.unlink()
    link.symlink_to(real)
    conn = client.post("/api/build/connect", json={"kind": "sqlite", "name": "x", "path": str(link)}).json["conn"]
    saved = next(c for c in srv_connections._load_conns() if c["id"] == conn["id"])
    assert saved["path"] == os.path.realpath(real) and saved["resolved"] is True
    assert srv_connections._resolve_src(conn["id"])[0] == saved["path"]
    # 登记后把文件换成指向别处的链接:读取时发现路径不再解析到自身,停止读取
    real.unlink()
    real.symlink_to(outside)
    assert srv_connections._resolve_src(conn["id"])[0] is None and server._db_for_source(conn["id"]) is None


def test_sqlite_allowed_directory_comparison_ignores_letter_case_on_case_insensitive_disks(stores, monkeypatch):
    probe = stores / "CaseProbe"
    probe.mkdir()
    if not os.path.exists(str(stores / "caseprobe")):
        pytest.skip("文件系统区分大小写")
    db = stores / "x.db"
    sqlite3.connect(db).close()
    monkeypatch.delenv("DATAMIND_SQLITE_DIRS", raising=False)
    # 同一个目录换一种大小写写法:按文件系统身份比较,仍判为允许目录内
    patch_everywhere(monkeypatch, "WORK", str(stores).swapcase() if str(stores).isascii() else str(stores))
    assert srv_connections._sqlite_path_allowed(str(db))
    monkeypatch.setenv("DATAMIND_SQLITE_DIRS", str(stores.parent).upper())
    patch_everywhere(monkeypatch, "WORK", "/nonexistent-work")
    assert srv_connections._sqlite_path_allowed(str(db))


# ── 上传：解析在锁外，写入在锁内 ───────────────────────────────────────────────

def test_csv_is_parsed_before_the_write_lock_is_taken(stores, client, monkeypatch):
    import io

    patch_everywhere(monkeypatch, "UPLOAD_DB", str(stores / "uploads.db"))
    parse = bp_build_inputs._parse_upload_table
    locked = []

    def observed(name, raw):
        locked.append(server._WRITE_LOCK._is_owned())
        return parse(name, raw)

    patch_everywhere(monkeypatch, "_parse_upload_table", observed)
    files = [(io.BytesIO("id,amount\n1,2.5\n2,\n".encode()), "orders.csv"), (io.BytesIO(b"only-header\n"), "bad.csv"),
             (io.BytesIO(b"notes"), "readme.txt")]
    reply = client.post("/api/build/upload", data={"files": files}, content_type="multipart/form-data").json
    assert locked == [False, False]
    assert reply["tables"][0] == {"table": "orders", "rows": 2} and "表头" in reply["tables"][1]["error"]
    assert reply["saved"] == ["orders.csv", "readme.txt"] and reply["notes"][0]["file"] == "readme.txt"
    with sqlite3.connect(stores / "uploads.db") as con:
        assert con.execute("SELECT typeof(amount), amount FROM orders ORDER BY id").fetchall() == [("real", 2.5), ("null", None)]
    assert bp_build_inputs._upload_error(ValueError("列名重复")) == "列名重复"
    assert "记录编号" in bp_build_inputs._upload_error(OSError("/srv/work/uploads.db is read-only"))


# ── 资产生命周期：文件读取失败的分类 ────────────────────────────────────────────

def test_file_reader_waits_once_for_a_missing_file_and_counts_busy_separately(monkeypatch):
    import errno

    naps = []
    monkeypatch.setattr(file_publication.time, "sleep", naps.append)
    outcomes = [FileNotFoundError(), OSError(errno.EBUSY, "busy"), OSError(errno.EAGAIN, "busy"), b"content"]

    def read():
        item = outcomes.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    # 先遇到改名空档、再遇到两次占用：两类重试各自计数，最终读到内容
    assert file_publication.read_with_retry(read) == b"content"
    assert naps == [file_publication.MISSING_RETRY_SECONDS, 0.04, 0.08]
    outcomes[:] = [FileNotFoundError(), FileNotFoundError()]
    with pytest.raises(FileNotFoundError):
        file_publication.read_with_retry(read)
    outcomes[:] = [OSError(errno.EBUSY, "busy")] * 3
    with pytest.raises(file_publication.ReadBusy):
        file_publication.read_with_retry(read)
    outcomes[:] = [OSError(errno.EINTR, "interrupted")]
    with pytest.raises(OSError) as caught:
        file_publication.read_with_retry(read)
    assert not isinstance(caught.value, file_publication.ReadBusy)


def lifecycle_host(**overrides):
    problem = srv_state._ReadProblem
    host = SimpleNamespace(_ReadProblem=problem, _bad_gkey=lambda key: False, _graph_files=lambda key: [],
                           _edits_path=lambda key: "/nonexistent/edits.json", _pinned=lambda key: True,
                           _IR_PIN=SimpleNamespace(get=lambda: {"draft": 1}),
                           _replay_ir=lambda key, base, ops: {"base": base, "ops": ops},
                           _load_ir_original=lambda key: {"objects": []}, _load_edits=lambda key: {"ops": []})
    for name, value in overrides.items():
        setattr(host, name, value)
    return host


def snapshot_of(provenance):
    return object(), {"ontology_id": "o", "version_id": "v"}, {"metadata": {"provenance": provenance}}


def test_pinned_view_uses_recorded_edits_without_reading_the_edit_file(monkeypatch):
    reads = Mock(side_effect=srv_state._ReadProblem("编辑记录编码或内容损坏", 422))
    host = lifecycle_host(_load_edits=reads)
    monkeypatch.setattr(asset_lifecycle, "base", lambda host, key: {"objects": ["基线"]})
    monkeypatch.setattr(asset_lifecycle, "_snapshot", lambda host, key: snapshot_of({"edit_ops": [{"op": "a"}, {"op": "b"}]}))
    assert asset_lifecycle.effective(host, "draft") == {"base": {"objects": ["基线"]}, "ops": [{"op": "a"}]}
    reads.assert_not_called()
    # 快照没有记录编辑序列时才读文件；读不出来按存储问题上报，而不是 500
    monkeypatch.setattr(asset_lifecycle, "_snapshot", lambda host, key: snapshot_of({}))
    with pytest.raises(LifecycleError) as caught:
        asset_lifecycle.effective(host, "draft")
    assert caught.value.code == "legacy_snapshot_unavailable"
    host._load_edits = Mock(side_effect=srv_state._ReadProblem("编辑记录暂时被占用", 503))
    with pytest.raises(asset_lifecycle.LegacyFileUnavailable) as caught:
        asset_lifecycle.effective(host, "draft")
    assert caught.value.code == "storage_unavailable"
    with server.app.app_context():
        assert asset_lifecycle.failure(caught.value)[1] == 503


def test_baseline_and_provenance_report_busy_files_as_unavailable(monkeypatch, tmp_path):
    source = tmp_path / "graph.json"
    source.write_text("{}")
    host = lifecycle_host(_graph_files=lambda key: [str(source)])
    monkeypatch.setattr(asset_lifecycle, "_snapshot", lambda host, key: snapshot_of({"source_sha256": "old"}))
    monkeypatch.setattr(asset_lifecycle, "read_bytes", Mock(side_effect=file_publication.ReadBusy("busy")))
    with pytest.raises(asset_lifecycle.LegacyFileUnavailable):
        asset_lifecycle.base(host, "draft")
    monkeypatch.setattr(asset_lifecycle, "read_bytes", Mock(side_effect=FileNotFoundError()))
    with pytest.raises(FileNotFoundError):
        asset_lifecycle.provenance(host, "draft")
    monkeypatch.undo()
    reads = Mock(return_value={"ops": [{"op": "a"}]})
    host = lifecycle_host(_graph_files=lambda key: [str(source)], _load_edits=reads)
    record = asset_lifecycle.provenance(host, "draft")
    assert record["edit_count"] == 1 and record["edit_ops"] == [{"op": "a"}] and reads.call_count == 1
    host._load_ir_original = Mock(side_effect=srv_state._ReadProblem("图谱快照暂时被占用", 503))
    with pytest.raises(asset_lifecycle.LegacyFileUnavailable):
        asset_lifecycle.provenance(host, "draft")
    host._load_ir_original = Mock(side_effect=srv_state._ReadProblem("图谱快照结构错误", 422))
    with pytest.raises(LifecycleError) as caught:
        asset_lifecycle.provenance(host, "draft")
    assert caught.value.code == "legacy_snapshot_unavailable" and not isinstance(caught.value, asset_lifecycle.LegacyFileUnavailable)


def test_write_reports_an_unreadable_original_before_changing_anything(monkeypatch, tmp_path):
    target = tmp_path / "built_x.json"
    target.write_text("{}")
    host = lifecycle_host(WORK=str(tmp_path), _WRITE_LOCK=server._WRITE_LOCK)
    monkeypatch.setattr(asset_lifecycle, "enabled", lambda root: True)
    monkeypatch.setattr(asset_lifecycle, "root_for", lambda host: tmp_path)
    monkeypatch.setattr(asset_lifecycle, "binding", lambda host, key: None)
    monkeypatch.setattr(asset_lifecycle, "read_bytes", Mock(side_effect=PermissionError("denied")))
    writer = Mock()
    with pytest.raises(asset_lifecycle.LegacyFileUnavailable):
        asset_lifecycle.write_graph(host, str(target), {"objects": []}, writer)
    writer.assert_not_called()
    assert target.read_text() == "{}"


def test_startup_migration_skips_a_busy_graph_and_retries_it_next_time(qa_http, monkeypatch):
    client, work, *_ = qa_http
    monkeypatch.setattr(server, "_robotics_legacy_catalog",
                        lambda: [{"name": "在用", "key": "built_scope"}, {"name": "第二张", "key": "built_second"}])
    original, busy = srv_graph_store._load_ir_original, {"built_scope"}

    def load(key):
        if key in busy:
            raise srv_state._ReadProblem("图谱快照暂时被占用，请稍后重试", 503)
        return original(key)

    patch_everywhere(monkeypatch, "_load_ir_original", load)
    service = server.init_asset_lifecycle()
    assert asset_lifecycle.enabled(asset_lifecycle.root_for(server._QA_HOST))
    assert service.resolve_legacy("built_second")["lifecycle"]["state"] == "active"
    with pytest.raises(LifecycleError):
        service.resolve_legacy("built_scope")
    # 暂时读不了的图不记入「无效」名单：文件恢复后下次启动照常绑定
    assert "built_scope" not in asset_lifecycle.skipped(server._QA_HOST)
    busy.clear()
    assert server.init_asset_lifecycle().resolve_legacy("built_scope")["lifecycle"]["state"] == "active"


def test_blank_state_file_is_treated_as_missing_and_damage_names_the_file(tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(" \n")
    assert srv_state._read_state(str(path), "规则") == {}
    path.write_text("{broken")
    with pytest.raises(srv_state._ReadProblem) as caught:
        srv_state._read_state(str(path), "规则")
    assert "rules.json" in str(caught.value) and "稍后重试" not in str(caught.value)


@pytest.mark.parametrize("sql, multi", [
    ("SELECT a.k FROM (SELECT k, SUM(v) s FROM t1 GROUP BY k) a, (SELECT k, SUM(v) s FROM t2 GROUP BY k) b WHERE a.k=b.k", True),
    ("SELECT k FROM (SELECT k FROM t1) a, (SELECT k FROM t2) b", True),
    ("SELECT a, SUM(b) FROM t GROUP BY a", False),
    ("WITH c AS (SELECT a, b FROM t) SELECT a, b FROM c", False),
])
def test_derived_tables_listed_with_commas_count_as_multiple_sources(sql, multi):
    assert server._multi_source(None, sql) is multi


def test_runtime_listing_warns_when_the_configured_engine_fell_back(client, monkeypatch):
    import agent_runtime
    monkeypatch.setattr(agent_runtime, "available", lambda: ["hermes"])
    monkeypatch.setenv("CLAW_DRIVER", "openai")
    data = client.get("/api/ont/runtimes").json
    assert data["configured"] == "openai" and "CLAW_DRIVER=openai 未注册" in data["hint"]
    monkeypatch.setenv("CLAW_DRIVER", "hermes")
    assert client.get("/api/ont/runtimes").json["hint"] == ""


def test_question_limit_is_configurable_and_clamped(monkeypatch):
    """DR-217:默认 16000 字放得下带外部知识文档的题;环境变量可调,夹在 1000~64000。"""
    monkeypatch.delenv("DATAMIND_MAX_QUESTION_CHARS", raising=False)
    assert server._question_limit() == 16000
    for raw, want in (("8000", 8000), ("10", 1000), ("999999", 64000), ("abc", 16000)):
        monkeypatch.setenv("DATAMIND_MAX_QUESTION_CHARS", raw)
        assert server._question_limit() == want
    assert server.MAX_QUESTION_CHARS >= 6175
