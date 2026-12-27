# -*- coding: utf-8 -*-
"""quick_build 单测 —— IR-007 的红→绿示范。

先红:quick_build.py 在 import 时解析 sys.argv 并连库(第 9-14 行、103-152 行都在模块顶层),
      纯 import 直接 IndexError,任何单测都跑不起来。
后绿:把 CLI/构建逻辑收进 build()+`if __name__=="__main__"` 守卫后,
      纯函数(key_stem/key_name_ok)可测,build() 也可编程调用(server 子进程行为不变)。
"""
import json
import sqlite3
import quick_build  # 先红:此行在守卫加入前即抛 IndexError


class TestPureHelpers:
    def test_key_stem_strips_id_suffix(self):
        assert quick_build.key_stem("customer_id") == "customer"
        assert quick_build.key_stem("OrderCode") == "order"
        assert quick_build.key_stem("id") == ""

    def test_key_name_ok_same_stem(self):
        # 词根相同/缩写相容 → 放行
        assert quick_build.key_name_ok("customer_id", "CustomerId") is True
        assert quick_build.key_name_ok("prod_id", "product_id") is True

    def test_key_name_ok_rejects_mismatch(self):
        # 已知盲区:自引用/角色键词根不一致 → 当前被拒(DR-036 将改进,此处锁现状)
        assert quick_build.key_name_ok("ReportsTo", "EmployeeId") is False
        assert quick_build.key_name_ok("order_id", "customer_id") is False


class TestBuildIntegration:
    def test_record_table_is_information_object_and_explicit_event_is_event(self, make_sqlite, tmp_path):
        db = make_sqlite({
            "fact_maintenance_record": ("id INTEGER PRIMARY KEY", [(1,)]),
            "equipment_failure_event": ("id INTEGER PRIMARY KEY", [(1,)]),
        })
        ir = quick_build.build(db, str(tmp_path / "ir.json"), "fx")
        kinds = {obj["name"]: obj["kind"] for obj in ir["objects"]}
        assert kinds["fact_maintenance_record"] == "ice"
        assert kinds["equipment_failure_event"] == "event"

    def test_build_ignores_sqlite_internal_tables(self, make_sqlite, tmp_path):
        db = make_sqlite({"business_table": ("id INTEGER PRIMARY KEY", [(1,)])})
        with sqlite3.connect(db) as con:
            con.execute("ANALYZE")
        out = str(tmp_path / "ir.json")
        ir = quick_build.build(db, out, "fx")
        assert [obj["name"] for obj in ir["objects"]] == ["business_table"]
        assert ir["scenario"]["object_count"] == 1

    def test_missing_action_types_file_is_tolerated(self, make_sqlite, tmp_path):
        """全新 workdir 没有 action_types.json:按无已登记动作处理,不崩构建。

        与服务端 load_action_types 的缺档处理规则一致;此前 FileNotFoundError 使
        /api/build/run 与 build_inquire 的 LLM 超时回退在干净环境全部无产物
        (DR-058 端到端实测发现)。"""
        db = make_sqlite({"dim_customer": ("id INTEGER PRIMARY KEY", [(1,)])})
        out = str(tmp_path / "ir.json")
        ir = quick_build.build(db, out, "fx", str(tmp_path / "no_such_action_types.json"))
        assert [obj["name"] for obj in ir["objects"]] == ["dim_customer"]

    def test_declared_fk_suppresses_inferred_reverse_edge(self, make_sqlite, tmp_path):
        db = make_sqlite({
            "parents": ("parent_id INTEGER PRIMARY KEY", [(1,), (2,), (3,)]),
            "children": (
                "child_id INTEGER PRIMARY KEY, parent_id INTEGER, "
                "FOREIGN KEY(parent_id) REFERENCES parents(parent_id)",
                [(10, 1), (11, 2), (12, 3)],
            ),
        })
        out = str(tmp_path / "ir.json")
        ir = quick_build.build(db, out, "fx")
        pairs = {(r["source_concept"], r["target_concept"]) for r in ir["relations"]}
        assert ("children", "parents") in pairs
        assert ("parents", "children") not in pairs

    def test_build_emits_verified_overlap_relation(self, make_sqlite, tmp_path):
        # orders.customer_id 100% 落在 customers.customer_id,且父键唯一、命名相容 → verified
        db = make_sqlite({
            "customers": ("customer_id INTEGER PRIMARY KEY, name TEXT",
                          [(1, "A"), (2, "B"), (3, "C")]),
            "orders": ("order_id INTEGER PRIMARY KEY, customer_id INTEGER",
                       [(10, 1), (11, 2), (12, 1), (13, 3)]),
        })
        out = str(tmp_path / "ir.json")
        quick_build.build(db, out, "fx")
        ir = json.loads(open(out, encoding="utf-8").read())
        rels = ir["relations"]
        verified = [r for r in rels if r["status"] == "verified"
                    and r["source_concept"] == "orders" and r["target_concept"] == "customers"]
        assert verified, f"应发现 orders→customers 的 verified 关系,实得: {rels}"
        assert verified[0]["overlap"] == 100.0

    def test_build_self_referential_fk_discovered(self, make_sqlite, tmp_path):
        # DR-036:employees.reports_to → employees.employee_id 自引用键须被发现。
        # reports_to distinct {1,2} 全落 employee_id {1,2,3} → 100% 重叠·父键唯一·角色 self 命名有据。
        db = make_sqlite({
            "employees": ("employee_id INTEGER PRIMARY KEY, name TEXT, reports_to INTEGER",
                          [(1, "CEO", None), (2, "VP", 1), (3, "IC", 2), (4, "IC2", 2)]),
        })
        out = str(tmp_path / "ir.json")
        quick_build.build(db, out, "fx")
        ir = json.loads(open(out, encoding="utf-8").read())
        self_rels = [r for r in ir["relations"]
                     if r["source_concept"] == "employees" and r["target_concept"] == "employees"]
        assert self_rels, "DR-036:自引用键应被发现"
        assert self_rels[0]["status"] == "verified"
        assert self_rels[0].get("self_ref") is True   # 标记为有意自引用(供 health_check 豁免自反误判)

    def test_direction_dim_pk_matched_by_fact_is_fact_to_dim(self, make_sqlite, tmp_path):
        # DR-037 接线:dim 的 PK(bu_id 唯一)与 fact 的非唯一列(bu_id 有重复)重叠。
        # 真方向是 fact→dim(多→一),不是 dim→fact。抑制反向边,让正向自然发现。
        # fact_budget 无声明 PK(常见于事实表),使 parent_key 落到 bu_id 列,复现反向边。
        db = make_sqlite({
            "dim_bu": ("bu_id INTEGER PRIMARY KEY, name TEXT", [(1, "A"), (2, "B"), (3, "C")]),
            "fact_budget": ("bu_id INTEGER, amt REAL",
                            [(1, 5.0), (1, 6.0), (2, 7.0), (3, 8.0)]),
        })
        out = str(tmp_path / "ir.json")
        quick_build.build(db, out, "fx")
        ir = json.loads(open(out, encoding="utf-8").read())
        pairs = {(r["source_concept"], r["target_concept"]) for r in ir["relations"]}
        assert ("fact_budget", "dim_bu") in pairs, f"应得正向 fact→dim,实得: {pairs}"
        assert ("dim_bu", "fact_budget") not in pairs, "反向 dim→fact 边应被抑制"

    def test_camelcase_role_key_discovered(self, make_sqlite, tmp_path):
        # 无下划线的驼峰角色键 ManagerId 也须识别(归一到 snake)
        db = make_sqlite({
            "staff": ("StaffId INTEGER PRIMARY KEY, name TEXT, ManagerId INTEGER",
                      [(1, "A", None), (2, "B", 1), (3, "C", 1), (4, "D", 2)]),
        })
        out = str(tmp_path / "ir.json")
        quick_build.build(db, out, "fx")
        ir = json.loads(open(out, encoding="utf-8").read())
        self_rels = [r for r in ir["relations"]
                     if r["source_concept"] == "staff" and r["target_concept"] == "staff"]
        assert self_rels, "DR-036:驼峰角色键 ManagerId 应被发现为自引用"

    def test_repeated_builds_do_not_reuse_uniqueness_cache(self, make_sqlite, tmp_path):
        first = make_sqlite({
            "customers": ("customer_id INTEGER", [(1,), (2,)]),
            "orders": ("customer_id INTEGER", [(1,), (2,)]),
        }, fname="first.db")
        second = make_sqlite({
            "customers": ("customer_id INTEGER", [(1,), (1,)]),
            "orders": ("customer_id INTEGER", [(1,), (1,)]),
        }, fname="second.db")
        first_out = str(tmp_path / "first.json")
        second_out = str(tmp_path / "second.json")
        quick_build.build(first, first_out, "first")
        quick_build.build(second, second_out, "second")
        second_ir = json.loads(open(second_out, encoding="utf-8").read())
        assert not any(
            relation["status"] == "verified"
            and relation["source_concept"] == "orders"
            and relation["target_concept"] == "customers"
            for relation in second_ir["relations"]
        )

def test_matching_fallbacks_without_primary_keys_and_empty_child_columns(make_sqlite, tmp_path):
    db = make_sqlite(
        {
            "region": ("area_code TEXT", [("CN",)]),
            "plant": ("label TEXT", [("A",)]),
            "item": ("region TEXT, region2 TEXT, plant TEXT", [(None, None, "A")]),
        }
    )
    result = quick_build.build(db, tmp_path / "out.json", "inventory", action_types=[])
    assert quick_build.parent_key("region", "region", "region") == "area_code"
    assert quick_build.parent_key("plant", "plant", "plant") is None
    assert not result["relations"]


def test_failed_publication_preserves_last_complete_file(make_sqlite, tmp_path, monkeypatch):
    import pytest
    import os

    db = make_sqlite({"dept": ("id INTEGER PRIMARY KEY", [(1,)]), "emp": ("dept_id INTEGER", [(1,)])})
    path = tmp_path / "existing.json"
    path.write_text("{}")
    for source, target, meta in [
        (tmp_path / "absent", path, None),
        (db, tmp_path / "absent" / "new", None),
        (db, path, {"id": 1}),
    ]:
        with pytest.raises(ValueError):
            quick_build.build(source, target, "test", source=meta)
    original = os.replace

    def reject_temp(src, dest):
        if str(dest) == str(path):
            raise OSError("storage full")
        return original(src, dest)

    monkeypatch.setattr(os, "replace", reject_temp)
    with pytest.raises(OSError):
        quick_build.build(db, path, "test")
    assert path.read_text() == "{}" and not list(tmp_path.glob(".quick_build-*"))


def test_partial_evidence_failure_is_recorded_without_exception_details(monkeypatch, make_sqlite, tmp_path):
    db = make_sqlite({"dept": ("id INTEGER PRIMARY KEY", [(1,)]), "emp": ("dept_id INTEGER", [(1,)])})

    def failure(*args):
        raise sqlite3.OperationalError("details")

    monkeypatch.setattr(quick_build, "relation_signals", failure)
    result = quick_build.build(db, tmp_path / "out.json", "test")
    assert not result["relations"] and quick_build.query_errors
    assert "details" not in str(quick_build.query_errors)
    monkeypatch.setattr(quick_build, "query_errors", [])
    for i in range(101):
        quick_build._record_query_error("table_info", str(i), "", ValueError())
    assert len(quick_build.query_errors) == 100


def test_invalid_command_line_returns_usage_error(monkeypatch, capsys):
    import runpy
    import sys
    import pytest

    for args in ([], ["db", "out", "name", "", "{}"]):
        monkeypatch.setattr(sys, "argv", ["quick_build.py", *args])
        with pytest.raises(SystemExit) as error:
            runpy.run_path(quick_build.__file__, run_name="__main__")
        assert error.value.code == 2 and capsys.readouterr().err


def test_metric_definitions_are_registered_or_rejected_by_name(make_sqlite, tmp_path, monkeypatch, capsys):
    import runpy
    import sys
    import pytest

    db = str(make_sqlite({"orders": ("id INTEGER PRIMARY KEY, day TEXT, amount REAL", [(1, "2026-01-02", 5)])}))
    base = {"table": "orders", "time": {"col": "day", "grain": "month"}}
    good = [{**base, "id": "a", "name": "金额", "measure": {"col": "amount", "agg": "sum"}},
            {"id": "d", "name": "翻倍", "layer": "composite", "measure": {"agg": "formula"},
             "inputs": ["a"], "formula": "金额 * 2"}]
    ir = quick_build.build(db, str(tmp_path / "ok.json"), "t", metrics=good)
    assert [m["name"] for m in ir["metric_layers"]["composite"]] == ["翻倍"]
    for bad, reason in (({"x": 1}, "对象列表"), ([{**good[0], "measure": {"col": "amount", "agg": "median"}}], "指标「金额」"),
                        ([{**good[0], "measure": {"col": "nope", "agg": "sum"}}], "指标「金额」")):
        with pytest.raises(ValueError, match=reason):
            quick_build.register_metrics({}, db, bad)
    spec = tmp_path / "metrics.json"
    spec.write_text(json.dumps(good), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["quick_build.py", db, str(tmp_path / "cli.json"), "t", "--metrics", str(spec)])
    runpy.run_path(quick_build.__file__, run_name="__main__")
    assert json.loads((tmp_path / "cli.json").read_text())["metric_layers"]["atomic"][0]["name"] == "金额"
    for args in (["--metrics"], ["--metrics", str(tmp_path / "absent.json")]):
        monkeypatch.setattr(sys, "argv", ["quick_build.py", db, "o", "t", *args])
        with pytest.raises(SystemExit) as error:
            runpy.run_path(quick_build.__file__, run_name="__main__")
        assert error.value.code == 2 and "指标定义文件" in capsys.readouterr().err


def test_command_line_records_where_a_registered_database_came_from(make_sqlite, tmp_path, monkeypatch):
    """外部库的抽样在连接清单里登记过;命令行建的图谱写明来源,问数才会到抽样库里取数。"""
    import runpy
    import sys

    db, out = make_sqlite({"orders": ("id INTEGER PRIMARY KEY", [(1,)])}), tmp_path / "built_x.json"
    registry = tmp_path / "build_connections.json"

    def source(*extra):
        monkeypatch.setattr(sys, "argv", ["quick_build.py", db, str(out), "t", *extra])
        runpy.run_path(quick_build.__file__, run_name="__main__")
        return (json.loads(out.read_text(encoding="utf-8")).get("build_manifest") or {}).get("source")

    assert source() is None                                                # 没有清单
    registry.write_text(json.dumps({"bad": 1}), encoding="utf-8")
    assert source() is None
    registry.write_text(json.dumps(["bad", {"id": "pg", "kind": "postgres", "dsn": "h/db"},
                                    {"id": "other", "kind": "sqlite", "path": str(tmp_path / "other.db")}]), encoding="utf-8")
    assert source() is None                                                # 登记的是别的库
    registry.write_text(json.dumps([{"id": "smp", "kind": "sqlite", "path": db, "name": "抽样"}]), encoding="utf-8")
    assert source() == {"id": "smp", "name": "抽样"}
    assert source("", "", json.dumps({"id": "given"})) == {"id": "given", "name": "given"}     # 显式给出的优先


class TestWalReadonlyDiagnostic:
    @staticmethod
    def _make_wal_db(tmp_path, fname="wal.db"):
        db = tmp_path / fname
        con = sqlite3.connect(str(db))
        try:
            con.execute("CREATE TABLE t(id INTEGER PRIMARY KEY)")
            con.execute("INSERT INTO t VALUES (1)")
            con.commit()
            con.execute("PRAGMA journal_mode=WAL")
            con.commit()
        finally:
            con.close()
        return db

    @staticmethod
    def _code_error(msg, code):
        class _CodeError(sqlite3.OperationalError):
            sqlite_errorcode = code

        return _CodeError(msg)

    def test_wal_readonly_and_cantopen_cli_diagnostics(self, tmp_path, monkeypatch, capsys):
        import runpy
        import sys
        import pytest

        db = self._make_wal_db(tmp_path)
        assert db.read_bytes()[18:20] == b"\x02\x02"
        out = tmp_path / "ir.json"
        for exc in (
            sqlite3.OperationalError("attempt to write a readonly database"),
            sqlite3.OperationalError("unable to open database file"),
            self._code_error("readonly dir", 1544),   # SQLITE_READONLY_DIRECTORY
            self._code_error("cantopen", 14),         # SQLITE_CANTOPEN
            self._code_error("dirty wal", 1294),      # SQLITE_CANTOPEN_DIRTYWAL
        ):
            def fail_connect(*args, _exc=exc, **kwargs):
                raise _exc

            monkeypatch.setattr(sqlite3, "connect", fail_connect)
            monkeypatch.setattr(sys, "argv", ["quick_build.py", str(db), str(out), "wal_test"])
            with pytest.raises(SystemExit) as error:
                runpy.run_path(quick_build.__file__, run_name="__main__")
            err = capsys.readouterr().err
            assert error.value.code == 1
            assert "WAL" in err and "VACUUM INTO" in err
            assert "sqlite3 app.db \"VACUUM INTO 'shop.db'\"" in err
            assert "shop.db" in err and "Traceback" not in err and not out.exists()

    def test_wal_failure_during_first_query_closes_connection(self, tmp_path, monkeypatch):
        import pytest

        db = self._make_wal_db(tmp_path)
        closed = []
        real_connect = sqlite3.connect

        class _FakeConn:
            def __init__(self, inner):
                object.__setattr__(self, "_inner", inner)

            def __setattr__(self, key, value):
                setattr(self._inner, key, value)

            def set_progress_handler(self, *args, **kwargs):
                return self._inner.set_progress_handler(*args, **kwargs)

            def execute(self, sql, *args, **kwargs):
                if sql == "BEGIN":
                    raise sqlite3.OperationalError("attempt to write a readonly database")
                return self._inner.execute(sql, *args, **kwargs)

            def close(self):
                closed.append(True)
                return self._inner.close()

        monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: _FakeConn(real_connect(*a, **kw)))
        with pytest.raises(quick_build._WalReadonlyError, match="WAL"):
            quick_build.build(str(db), str(tmp_path / "ir.json"), "wal_query")
        assert closed == [True] and quick_build.con is None

    def test_normal_rollback_and_readable_wal_databases_succeed(self, make_sqlite, tmp_path):
        normal_db = make_sqlite({"items": ("id INTEGER PRIMARY KEY", [(1,)])}, fname="normal.db")
        wal_db = self._make_wal_db(tmp_path, fname="readable_wal.db")
        assert quick_build._is_wal_database(normal_db) is False
        assert quick_build._is_wal_database(wal_db) is True
        assert [o["name"] for o in quick_build.build(normal_db, str(tmp_path / "normal.json"), "normal")["objects"]] == ["items"]
        assert [o["name"] for o in quick_build.build(str(wal_db), str(tmp_path / "wal.json"), "wal")["objects"]] == ["t"]

    def test_non_wal_readonly_and_unrelated_wal_errors_are_preserved(self, make_sqlite, tmp_path, monkeypatch):
        import pytest

        normal_db = make_sqlite({"items": ("id INTEGER PRIMARY KEY", [(1,)])}, fname="normal.db")
        wal_db = self._make_wal_db(tmp_path)
        for target, exc, match in (
            (normal_db, sqlite3.OperationalError("attempt to write a readonly database"), "readonly database"),
            (normal_db, sqlite3.OperationalError("unable to open database file"), "unable to open"),
            (str(wal_db), sqlite3.OperationalError("database is locked"), "locked"),
            (str(wal_db), self._code_error("busy", 5), "busy"),
            (str(wal_db), self._code_error("is dir", 526), "is dir"),       # SQLITE_CANTOPEN_ISDIR
            (str(wal_db), self._code_error("symlink", 1550), "symlink"),    # SQLITE_CANTOPEN_SYMLINK
            (str(wal_db), self._code_error("fullpath", 782), "fullpath"),   # SQLITE_CANTOPEN_FULLPATH
        ):
            def fail_connect(*args, _exc=exc, **kwargs):
                raise _exc

            monkeypatch.setattr(sqlite3, "connect", fail_connect)
            with pytest.raises(sqlite3.OperationalError, match=match) as caught:
                quick_build.build(target, str(tmp_path / "ir.json"), "fx")
            assert "VACUUM INTO" not in str(caught.value)

    def test_is_wal_database_header_edge_cases(self, make_sqlite, tmp_path):
        sig = b"SQLite format 3\x00"
        samples = {
            "empty.db": b"",
            "truncated.db": sig + b"\x04\x00\x02",
            "bad_sig.db": b"not sqlite file\x00\x04\x00\x02\x02",
            "mixed_12.db": sig + b"\x04\x00\x01\x02",
            "mixed_21.db": sig + b"\x04\x00\x02\x01",
        }
        for name, content in samples.items():
            path = tmp_path / name
            path.write_bytes(content)
            assert quick_build._is_wal_database(path) is False
        assert quick_build._is_wal_database(tmp_path / "missing.db") is False
        assert quick_build._is_wal_database(tmp_path) is False
        assert quick_build._is_wal_database(make_sqlite({"t": ("id INTEGER PRIMARY KEY", [(1,)])}, fname="rollback.db")) is False
        assert quick_build._is_wal_database(self._make_wal_db(tmp_path, fname="header_wal.db")) is True
