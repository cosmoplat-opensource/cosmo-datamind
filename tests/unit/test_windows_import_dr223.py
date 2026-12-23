"""DR-223 示例服务要能在没有 fcntl、fchmod 的平台(Windows)上加载和写配置。"""
import importlib
import os
import sys

import file_lock
from domain_runs import design_executor, executor
from ontology_assets.storage import Storage
from store import JsonStore


def test_missing_fcntl_does_not_block_import(monkeypatch):
    monkeypatch.setitem(sys.modules, "fcntl", None)
    assert importlib.reload(file_lock).fcntl is None
    monkeypatch.undo()
    assert importlib.reload(file_lock).fcntl is not None


def test_a_store_with_a_file_mode_saves_without_fchmod(tmp_path, monkeypatch):
    monkeypatch.delattr(os, "fchmod")
    store = JsonStore(str(tmp_path / "x.json"), {}, mode=0o600)
    store.save({"a": 1})
    assert store.load() == {"a": 1}


def test_background_executors_do_not_start_without_file_locks(monkeypatch):
    started = []
    monkeypatch.setattr(executor.threading, "Thread", lambda **kw: started.append(kw))
    for module, cls in ((executor, executor.BuildExecutor), (design_executor, design_executor.DesignExecutor)):
        monkeypatch.setattr(module, "fcntl", None)
        cls.start(object.__new__(cls))
    assert started == []


def test_asset_files_are_written_without_directory_sync(tmp_path, monkeypatch):
    monkeypatch.delattr(os, "O_DIRECTORY")
    storage = Storage(tmp_path)
    assert storage.read_bytes("a/b.json", storage.write_bytes("a/b.json", b"x")) == b"x"
