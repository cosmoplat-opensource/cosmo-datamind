"""DR-230:组织一次提问的上下文时,逐列读取共用同一个只读连接。"""
from tests.patching import patch_everywhere
import threading

import pytest

import server


@pytest.fixture
def opened(make_sqlite, monkeypatch):
    path = make_sqlite({"goods": ("a TEXT, b TEXT, price TEXT", [("x", "2024-01-01", "$1,200"), ("y", None, "$9")]),
                        "other": ("a TEXT", [("z",)])}, fname="shared.db")
    cons, real = [], server.ro_connect
    patch_everywhere(monkeypatch, "ro_connect", lambda p: cons.append(real(p)) or cons[-1])
    for name in ("_VALUES_CACHE", "_TEXT_NUMBER_CACHE", "_NULL_CACHE", "_SAMPLE_CACHE", "_UNIQUE_CACHE", "_DICT_CN_CACHE", "_EXT_DICT_CACHE"):
        monkeypatch.setattr(server, name, {})
    token = server._QA_DB.set(path)
    yield cons
    server._QA_DB.reset(token)


def _describe():
    return [server._obj_cols_text({"table": "goods", "attrs": [{"col": c} for c in ("a", "b", "price")]}),
            server._col_values("other", "a"), server._col_sample("goods", "b"), server._unique_columns("goods")]


def test_one_connection_serves_all_columns_and_is_closed(opened):
    alone = _describe()
    many = len(opened)
    for name in ("_VALUES_CACHE", "_TEXT_NUMBER_CACHE", "_NULL_CACHE", "_SAMPLE_CACHE", "_UNIQUE_CACHE"):
        getattr(server, name).clear()
    opened.clear()
    with server._shared_column_reads(), server._shared_column_reads():
        assert _describe() == alone
    assert many > 5 and len(opened) == 1
    with pytest.raises(server.sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")


def test_other_threads_open_their_own_connection(opened):
    out = []
    with server._shared_column_reads():
        server._col_values("goods", "a")
        ctx = server.contextvars.copy_context()
        t = threading.Thread(target=lambda: out.append(ctx.run(server._col_values, "other", "a")))
        t.start()
        t.join()
    assert out == [["z"]] and len(opened) == 2


def test_a_time_limit_does_not_leak_to_the_next_read(opened):
    with server._shared_column_reads():
        with server._column_con(server._qa_db()) as con:
            con.set_progress_handler(lambda: 1, 1)
        assert server._col_values("goods", "a") == ["x", "y"]


def test_building_the_context_does_not_reconnect_per_column(monkeypatch):
    for name in ("_VALUES_CACHE", "_TEXT_NUMBER_CACHE", "_NULL_CACHE", "_SAMPLE_CACHE", "_COLS_CACHE", "_DICT_CN_CACHE"):
        monkeypatch.setattr(server, name, {})
    uses, opened = [], []
    use, connect = server._column_con, server.ro_connect
    monkeypatch.setattr(server, "_column_con", lambda path: uses.append(path) or use(path))
    patch_everywhere(monkeypatch, "ro_connect", lambda path: opened.append(path) or connect(path))
    assert "fact_production_order" in server.build_context("各状态的工单数量", focus_tables=["fact_production_order"])
    assert len(uses) > 20 and len(opened) < 10 and server._COLUMN_CONS.get() is None
