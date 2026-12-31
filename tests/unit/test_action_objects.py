# -*- coding: utf-8 -*-
"""从问数结果选中对象、核对当前状态后发起动作(DR-243)。"""
import json
import sqlite3

import pytest

import action_objects as A
import bp_actions
import mcp_action_server as mcp
import server
from tests.patching import patch_everywhere

KEYS = {"machine": ("machine_id",), "stop": ("stop_id",), "orders": ("id",), "lines": ("id",), "mix": ("a", "b")}
REFS = [("stop", "machine_ref", "machine", "machine_id"), ("stop", "stop_id", "machine", "machine_id")]


def key_of(table):
    return KEYS.get(table, ())


@pytest.mark.parametrize("sql,columns,tables,target,expected", [
    ("SELECT machine_id, name FROM machine", ["Machine_ID", "name"], ["machine"], "MACHINE", {"machine_id": "Machine_ID"}),
    ("SELECT * FROM machine", ["machine_id"], ["machine"], "machine", {"machine_id": "machine_id"}),
    ("SELECT m.* FROM machine m", ["machine_id"], ["machine"], "machine", {"machine_id": "machine_id"}),
    ("SELECT machine_ref, count(*) n FROM stop GROUP BY 1", ["machine_ref", "n"], ["stop"], "machine", {"machine_id": "machine_ref"}),
    ("SELECT count(*) AS machine_id FROM machine", ["machine_id"], ["machine"], "machine", None),
    ("SELECT name AS machine_id FROM machine", ["machine_id"], ["machine"], "machine", None),
    ("SELECT o.id FROM orders o JOIN lines l ON l.oid = o.id", ["id"], ["orders", "lines"], "orders", None),
    ("SELECT stop_id FROM stop", ["stop_id"], ["stop"], "machine", None),
    ("SELECT a, b FROM mix", ["a", "b"], ["mix"], "mix", {"a": "a", "b": "b"}),
    ("SELECT a FROM mix", ["a"], ["mix"], "mix", None), ("SELECT x FROM nokey", ["x"], ["nokey"], "nokey", None),
    ("not sql (", ["machine_id"], ["machine"], "machine", None), ("DROP TABLE machine", ["machine_id"], ["machine"], "machine", None)])
def test_which_results_carry_an_object_key(sql, columns, tables, target, expected):
    assert A.key_columns(sql, columns, tables, target, key_of, REFS) == expected


@pytest.mark.parametrize("value,op,want,holds", [
    ("运行", "eq", "运行", True), (1, "eq", "1.0", True), ("运行", "ne", "停机", True), (None, "ne", "停机", False),
    ("b", "in", ["a", "b"], True), ("c", "not_in", ["a", "b"], True), (5, "gt", "3", True), (3, "gte", "3", True), (2, "lt", "3", True),
    (4, "lte", "3", False), ("2026-01-02", "gt", "2026-01-01", True), ("x", "gt", "3", False), (None, "is_null", None, True),
    (0, "not_null", None, True), ("nan", "eq", "nan", True)])
def test_conditions(value, op, want, holds):
    condition = {"col": "Status", "op": op, **({"value": want} if want is not None else {})}
    assert (A.unmet({"status": value}, [condition]) == []) is holds
    assert "Status" in A.describe(condition)


@pytest.mark.parametrize("raw", ["x", [1], [{"col": "s", "op": "like", "value": "x"}], [{"col": "nope", "op": "eq", "value": "x"}],
                                 [{"col": "s", "op": "eq"}], [{"col": "s", "op": "in", "value": " , "}], [{"col": "s", "op": "in", "value": 3}],
                                 [{"col": "s", "op": "is_null"}] * 9])
def test_invalid_conditions(raw):
    assert A.valid_conditions(raw, ["s"]) is None


def test_conditions_are_normalised():
    assert A.valid_conditions([{"col": "S", "op": "in", "value": "a, b、c"}, {"col": "s", "op": "is_null", "value": "x"}], ["s"]) == [
        {"col": "s", "op": "in", "value": ["a", "b", "c"]}, {"col": "s", "op": "is_null"}]


@pytest.mark.parametrize("raw", [None, [], "x", [1], [{"id": None}], [{"id": True}], [{"id": ""}], [{"other": 1}], [{"id": i} for i in range(51)]])
def test_invalid_objects(raw):
    assert A.clean_objects(raw, ("id",)) is None


def test_objects_keep_only_the_key_and_drop_repeats():
    assert A.clean_objects([{"ID": 1, "x": 2}, {"id": 1}], ("id",)) == [{"id": 1}]


def test_problem_lists_at_most_five_objects():
    rows = A.examine([{"id": i} for i in range(7)], [], lambda key: None)
    assert "等 7 个" in A.problem(rows) and A.problem([]) == ""
    missing = A.examine([{"id": 1}], [{"col": "s", "op": "eq", "value": "a"}], lambda key: {"s": None})
    assert "当前为 空" in A.problem(missing)


@pytest.fixture
def shop(tmp_path, monkeypatch):
    db = str(tmp_path / "shop.db")
    with sqlite3.connect(db) as con:
        con.executescript("""CREATE TABLE machine (machine_id INTEGER PRIMARY KEY, name TEXT, status TEXT, photo BLOB);
            CREATE TABLE stop (stop_id INTEGER PRIMARY KEY, machine_ref INTEGER, hours REAL); CREATE TABLE nokey (x TEXT);
            INSERT INTO machine VALUES (1, 'A', '运行', x'00'), (2, 'B', '停机', NULL); INSERT INTO stop VALUES (1, 1, 2.5);""")
    patch_everywhere(monkeypatch, "DB", db)
    ir = {"objects": [{"id": "machine", "table": "machine"}, {"id": "stop", "table": "stop"}],
          "links": [{"source": "stop", "target": "machine", "status": "verified", "evidence": {"child_key": "machine_ref", "parent_key": "machine_id"}},
                    {"source": "stop", "target": "machine", "status": "candidate", "evidence": {"child_key": "hours", "parent_key": "machine_id"}}]}
    monkeypatch.setattr(server, "_active_ir", lambda *a: ir)
    monkeypatch.setattr(bp_actions, "_table_list_fn", None)
    types, log = tmp_path / "types.json", tmp_path / "log.json"
    monkeypatch.setattr(bp_actions, "ACTION_TYPES_F", str(types))
    monkeypatch.setattr(bp_actions, "ACTION_LOG_F", str(log))
    monkeypatch.setattr(bp_actions.srv_actions, "ACTION_TYPES_F", str(types))
    monkeypatch.setattr(bp_actions.srv_actions, "ACTION_LOG_F", str(log))
    client = server.app.test_client()

    def create(**extra):
        r = client.post("/api/action/type", json={"cn": "停机检修", "creator": "李工", "risk": "low", "object_table": "machine",
                                                  "preconditions": [{"col": "status", "op": "eq", "value": "停机"}], **extra})
        return r.status_code, r.get_json()

    def status(value, key=2):
        with sqlite3.connect(db) as con:
            con.execute("UPDATE machine SET status = ? WHERE machine_id = ?", (value, key))
    return client, create, status, log


def post(client, path, **body):
    r = client.post(path, json=body)
    return r.status_code, r.get_json()


def test_only_objects_in_the_required_state_can_be_acted_on(shop):
    client, create, _status, log = shop
    tid = create()[1]["type"]["id"]
    assert post(client, "/api/action/invoke", action_id=tid, operator="王工")[1]["code"] == "object_required"
    code, out = post(client, "/api/action/invoke", action_id=tid, operator="王工", objects=[{"machine_id": 1}, {"machine_id": 9}])
    assert code == 409 and out["code"] == "object_state" and "当前为 运行" in out["error"] and "没有这一行" in out["error"]
    assert post(client, "/api/action/invoke", action_id=tid, operator="王工", objects=["x"])[1]["code"] == "invalid_object"
    assert not log.exists() or json.loads(log.read_text()) == []
    assert post(client, "/api/action/invoke", action_id=tid, operator="王工", objects=[{"machine_id": 2}])[1]["status"] == "executed"
    assert json.loads(log.read_text())[0]["objects"] == [{"key": {"machine_id": 2}, "state": {"status": "停机"}}]


def test_trying_an_action_writes_nothing(shop):
    client, create, _status, log = shop
    tid = create()[1]["type"]["id"]
    before = log.read_text() if log.exists() else ""
    code, out = post(client, "/api/action/check", action_id=tid, objects=[{"machine_id": 2}])
    assert code == 200 and out["ok"] and out["next"] == "record" and out["conditions"] == ["status = 停机"]
    code, out = post(client, "/api/action/check", action_id=tid, objects=[{"machine_id": 1}])
    assert code == 200 and not out["ok"] and out["objects"][0]["unmet"][0]["actual"] == "运行"
    assert post(client, "/api/action/check", action_id="none")[0] == 404
    assert post(client, "/api/action/check", action_id=tid)[1]["code"] == "object_required"
    post(client, "/api/action/type/update", id=tid, enabled=False, operator="李工")
    assert "停用" in post(client, "/api/action/check", action_id=tid, objects=[{"machine_id": 2}])[1]["problem"]
    assert (log.read_text() if log.exists() else "").count("王工") == before.count("王工")


def test_state_is_checked_again_before_approval(shop):
    client, create, status, log = shop
    tid = create(risk="high")[1]["type"]["id"]
    assert post(client, "/api/action/check", action_id=tid, objects=[{"machine_id": 2}])[1]["next"] == "approval"
    rid = post(client, "/api/action/invoke", action_id=tid, operator="王工", objects=[{"machine_id": 2}])[1]["id"]
    status("运行")
    code, out = post(client, "/api/action/approve", id=rid, decision="approve", approver="赵工")
    assert code == 409 and out["code"] == "object_state"
    status("停机")
    assert post(client, "/api/action/approve", id=rid, decision="approve", approver="赵工")[1]["status"] == "executed"


def test_the_executor_receives_the_objects(shop, monkeypatch):
    client, create, _status, _log = shop
    tid = create()[1]["type"]["id"]
    monkeypatch.setenv("DATAMIND_ACTION_EXECUTORS", json.dumps({tid: "http://127.0.0.1:9/x"}))
    sent = []

    class Reply:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"ok": true, "real_writeback": false}'
    monkeypatch.setattr(bp_actions._OPENER, "open", lambda req, timeout: sent.append(json.loads(req.data)) or Reply())
    assert post(client, "/api/action/check", action_id=tid, objects=[{"machine_id": 2}])[1]["next"] == "execute" and not sent
    post(client, "/api/action/invoke", action_id=tid, operator="王工", objects=[{"machine_id": 2}])
    assert sent[0]["objects"] == [{"machine_id": 2}]


def test_actions_offered_for_a_result(shop):
    client, create, _status, _log = shop
    tid = create()[1]["type"]["id"]
    create(object_table="nokey", preconditions=[])
    ask = lambda sql, cols: post(client, "/api/action/targets", sql=sql, columns=cols)[1]["actions"]  # noqa: E731
    assert [(a["id"], a["key"]) for a in ask("SELECT machine_ref, sum(hours) h FROM stop GROUP BY machine_ref", ["machine_ref", "h"])] == [(tid, {"machine_id": "machine_ref"})]
    assert ask("SELECT hours FROM stop", ["hours"]) == [] and ask("SELECT nope FROM stop", ["nope"]) == []
    assert post(client, "/api/action/targets", sql=1)[0] == 400


def test_conditions_need_a_table_with_a_key_and_changes_are_signed(shop):
    client, create, _status, log = shop
    for table in ("", "nokey"):
        assert create(object_table=table)[1]["code"] == "invalid_precondition"
    tid = create()[1]["type"]["id"]
    update = lambda **b: post(client, "/api/action/type/update", id=tid, **b)  # noqa: E731
    assert update(object_table="stop", operator="李工")[1]["code"] == "invalid_precondition"
    assert update(preconditions=[])[1]["code"] == "operator_required"
    assert "preconditions" not in update(preconditions=[], operator="李工")[1]["type"]
    assert json.loads(log.read_text())[0]["effects"] == ["前置条件:status = 停机→无(已记录)"]
    assert update(preconditions=[{"col": "name", "op": "not_null"}], operator="李工")[1]["type"]["preconditions"]
    assert update(desc="说明")[1]["type"]["preconditions"] == [{"col": "name", "op": "not_null"}]


def test_objects_cannot_be_named_without_a_bound_table(shop):
    client, create, _status, _log = shop
    tid = create(object_table="", preconditions=[])[1]["type"]["id"]
    assert post(client, "/api/action/invoke", action_id=tid, operator="王工", objects=[{"id": 1}])[1]["code"] == "object_not_supported"
    assert post(client, "/api/action/invoke", action_id=tid, operator="王工")[0] == 200


def test_reading_defaults_to_nothing():
    access = bp_actions.ObjectAccess()
    assert (access.key("t"), access.columns("t"), access.row("t", {}), access.tables_read("x"), access.references()) == ((), [], None, [], [])


def test_agents_see_the_conditions_and_pass_the_objects():
    sent = []

    def http(method, path, payload=None):
        sent.append(payload)
        if method == "GET":
            return {"types": [{"id": "a", "cn": "检修", "params": [], "object_table": "machine",
                               "preconditions": [{"col": "status", "op": "eq", "value": "停机"}, {"col": "name", "op": "not_null"}]}]}, None
        return {"ok": True, "id": "1", "status": "executed", "real_writeback": False}, None
    text, bad = mcp.call_tool("list_actions", {}, http=http)
    assert not bad and 'status eq "停机"; name not_null' in text and "machine" in text
    mcp.call_tool("invoke_action", {"action_id": "a", "params": {}, "operator": "x", "objects": [{"machine_id": 2}]}, http=http)
    assert sent[-1]["objects"] == [{"machine_id": 2}]
