# -*- coding: utf-8 -*-
"""JSON store 抽象单测(DR-044)。

补审计点名的空白:_atomic_json 是安全叙事却无负向持久化测试
(坏文件恢复 / 原子写不留残片 / 并发写)。本模块把这些变成回归锁。
"""
import json
import threading
import pytest
import store


def test_load_missing_returns_default(tmp_path):
    s = store.JsonStore(str(tmp_path / "x.json"), default={"a": 1})
    assert s.load() == {"a": 1}


def test_save_then_load_roundtrip(tmp_path):
    s = store.JsonStore(str(tmp_path / "x.json"), default={})
    s.save({"k": "值", "n": 3})
    assert s.load() == {"k": "值", "n": 3}


def test_corrupt_file_recovers_to_default(tmp_path):
    p = tmp_path / "x.json"
    p.write_text("{ this is not valid json ", encoding="utf-8")
    s = store.JsonStore(str(p), default={"safe": True})
    assert s.load() == {"safe": True}   # 坏文件不崩,退回 default


def test_corrupt_file_is_reported_not_swallowed(tmp_path, caplog):
    """坏档退回 default 但**不得静默**:必须留下可见告警,
    否则状态文件损坏会伪装成「本来就是空的」,数据丢失被掩盖。

    告警走 logging(不再是 print 到 stderr):断言改为读日志记录 —— 验的仍是
    「有留痕、指明是哪个文件」,只是渠道换成了可分级、可重定向的那条。
    """
    p = tmp_path / "x.json"
    p.write_text("{ broken", encoding="utf-8")
    with caplog.at_level("WARNING", logger="datamind.store"):
        store.JsonStore(str(p), default={}).load()
    msg = "\n".join(r.getMessage() for r in caplog.records)
    assert "x.json" in msg and ("损坏" in msg or "无法解析" in msg)


def test_relative_path_rejected():
    """构造期就拒绝相对路径:本类是配置/凭据文件的统一落盘口,
    相对路径随进程 cwd 漂移(同一个 store 在不同启动目录写不同文件),
    也让 '../ 拼出去' 这类形态更难被看出来。"""
    with pytest.raises(ValueError):
        store.JsonStore("../escape.json")
    with pytest.raises(ValueError):
        store.JsonStore("workdir/x.json")


def test_atomic_write_leaves_no_tmp(tmp_path):
    s = store.JsonStore(str(tmp_path / "x.json"), default={})
    s.save({"k": 1})
    leftovers = [f.name for f in tmp_path.iterdir() if f.name != "x.json"]
    assert leftovers == []   # 无 .tmp 残片


def test_validate_rejects_bad_shape(tmp_path):
    def must_be_list(d):
        return isinstance(d, list)
    s = store.JsonStore(str(tmp_path / "x.json"), default=[], validate=must_be_list)
    with pytest.raises(ValueError):
        s.save({"not": "a list"})
    assert s.load() == []   # 拒绝后旧值不被破坏


def test_migrate_runs_on_load(tmp_path):
    p = tmp_path / "x.json"
    p.write_text(json.dumps({"v": 1}), encoding="utf-8")

    def migrate(d):
        if d.get("v") == 1:
            d = {**d, "v": 2, "migrated": True}
        return d
    s = store.JsonStore(str(p), default={}, migrate=migrate)
    assert s.load()["v"] == 2 and s.load()["migrated"] is True


def test_mode_is_applied_before_publish(tmp_path):
    """含密钥的文件必须**全程**不可被他人读取。

    先 os.replace 落盘、再 chmod 的写法存在一个可被读到的窗口(期间是 0644);
    故权限须在替换**之前**打到临时文件上,使目标文件从出现的第一刻就是 0600。
    """
    import os
    import stat
    p = tmp_path / "secret.json"
    s = store.JsonStore(str(p), default={}, mode=0o600)
    s.save({"key": "sk-xxx"})
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600


def test_mode_survives_rewrite(tmp_path):
    import os
    import stat
    p = tmp_path / "secret.json"
    s = store.JsonStore(str(p), default={}, mode=0o600)
    s.save({"a": 1})
    s.save({"a": 2})                      # 覆盖写后权限不得回退
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert s.load() == {"a": 2}


def test_concurrent_update_is_atomic(tmp_path):
    s = store.JsonStore(str(tmp_path / "c.json"), default={"n": 0})

    def bump():
        for _ in range(50):
            s.update(lambda d: {"n": d["n"] + 1})
    threads = [threading.Thread(target=bump) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert s.load()["n"] == 200   # 4×50,无丢更新 → 锁生效


def test_bom_file_is_valid_content(tmp_path):
    p = tmp_path / "x.json"
    p.write_bytes(b"\xef\xbb\xbf" + json.dumps({"key": "sk-1"}).encode())
    s = store.JsonStore(str(p), default={})
    assert s.load() == {"key": "sk-1"}
    assert s.update(lambda d: {**d, "model": "m"}) == {"key": "sk-1", "model": "m"}
    assert json.loads(p.read_text(encoding="utf-8")) == {"key": "sk-1", "model": "m"}


def test_empty_placeholder_file_can_be_saved(tmp_path):
    p = tmp_path / "x.json"
    p.touch()                               # 部署时预先建好的空文件:没有内容可丢,允许写入
    s = store.JsonStore(str(p), default={})
    assert s.load() == {} and s.save({"a": 1}) == {"a": 1} and s.load() == {"a": 1}


@pytest.mark.parametrize("content", [b"{ broken", b" ", b"\xff\xfe\x00"])
def test_corrupt_file_is_never_overwritten(tmp_path, content):
    """读不出来的文件,load() 退回默认值;随后的保存如果照写,就把原有内容(可能含密钥)清掉了。"""
    p = tmp_path / "x.json"
    p.write_bytes(content)
    s = store.JsonStore(str(p), default={})
    assert s.load() == {}
    with pytest.raises(store.StoreCorruptError) as exc:
        s.save({"model": "m"})
    assert "x.json" in str(exc.value) and str(tmp_path) not in str(exc.value)
    with pytest.raises(store.StoreCorruptError):
        s.update(lambda d: {**d, "model": "m"})
    assert p.read_bytes() == content
    assert [f.name for f in tmp_path.iterdir()] == ["x.json"]
    p.unlink()                              # 人工移走坏文件后恢复正常
    assert s.save({"model": "m"}) == {"model": "m"}


def test_unreadable_file_is_not_overwritten(tmp_path, monkeypatch):
    p = tmp_path / "x.json"
    p.write_text("{}", encoding="utf-8")
    s = store.JsonStore(str(p), default={})
    monkeypatch.setattr(s, "_read", lambda: (_ for _ in ()).throw(PermissionError("denied")))
    assert s.load() == {}
    with pytest.raises(store.StoreCorruptError):
        s.save({"a": 1})
    assert p.read_text(encoding="utf-8") == "{}"


def test_temp_file_is_private_from_creation_and_unpredictable(tmp_path, monkeypatch):
    import os
    import stat
    p = tmp_path / "secret.json"
    planted = tmp_path / "victim.txt"
    planted.write_text("keep", encoding="utf-8")
    os.symlink(planted, str(p) + ".tmp")                 # 旧实现固定用这个名字,会顺着链接写进别的文件
    seen = []
    real_open, real_replace = os.open, os.replace

    def spy_open(path, flags, mode=0o777, **kw):
        fd = real_open(path, flags, mode, **kw)
        if str(path).endswith(".tmp"):
            seen.append((os.path.basename(path), flags, stat.S_IMODE(os.fstat(fd).st_mode)))
        return fd

    def spy_replace(src, dst):
        seen.append(("replace", stat.S_IMODE(os.stat(src).st_mode)))
        return real_replace(src, dst)

    monkeypatch.setattr(store.os, "open", spy_open)
    monkeypatch.setattr(store.os, "replace", spy_replace)
    old_mask = os.umask(0)
    try:
        store.JsonStore(str(p), default={}, mode=0o600).save({"key": "sk-1"})
        store.JsonStore(str(p), default={}, mode=0o600).save({"key": "sk-2"})
        store.JsonStore(str(tmp_path / "wide.json"), default={}, mode=0o640).save({})
    finally:
        os.umask(old_mask)
    opens = [entry for entry in seen if entry[0] != "replace"]
    assert len({name for name, _, _ in opens}) == 3 and all(name != "secret.json.tmp" for name, _, _ in opens)
    assert all(flags & os.O_EXCL and flags & os.O_NOFOLLOW for _, flags, _ in opens)
    assert [mode for _, _, mode in opens] == [0o600, 0o600, 0o640]      # 创建那一刻就是目标权限
    assert [entry[1] for entry in seen if entry[0] == "replace"] == [0o600, 0o600, 0o640]
    assert planted.read_text(encoding="utf-8") == "keep"
    assert json.loads(p.read_text(encoding="utf-8")) == {"key": "sk-2"}


def test_failed_write_leaves_target_and_no_leftover(tmp_path, monkeypatch):
    p = tmp_path / "x.json"
    s = store.JsonStore(str(p), default={})
    s.save({"a": 1})
    monkeypatch.setattr(store.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        s.save({"a": 2})
    assert s.load() == {"a": 1} and [f.name for f in tmp_path.iterdir()] == ["x.json"]
