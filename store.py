#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""JSON store 抽象 —— DR-044。

server.py 现有 15 个手搓 JSON store + 64 处散落 json.load/dump,无 schema/校验/迁移,
加一个字段要改多处;`_atomic_json` 是安全叙事却无负向测试。本模块把「workdir 下单文件
JSON 持久化」收敛为一个可测抽象,供 server 增量迁移:

- **原子写**:tempfile + os.replace(与 server._atomic_json 同规范),崩溃不留半截文件;
- **坏文件优雅恢复**:读到非法 JSON 退回 default(显式记录),不让一处坏档打崩整个端点;
  但坏档存在时拒绝保存(StoreCorruptError),不让默认值覆盖掉原有内容;
- **可选 schema 校验**:save 前校验形状,非法抛 ValueError 且不破坏旧值;
- **可选迁移钩子**:load 时按版本迁移旧结构;
- **并发安全**:每 path 一把可重入锁,update() 读-改-写全程持锁,无丢更新。

零外部依赖;可被 server.py 的写端点逐个替换,不需一次性改 64 处。
"""
import json
import logging
import os
import secrets
import threading
from typing import Any

# 诊断信息走 logging(有级别、有时间戳、可被部署方重定向或降噪),
# 不用 print:后者混进 stdout 既无级别,也容易把内部绝对路径直接摊给使用者。
_LOG = logging.getLogger("datamind.store")

_LOCKS: dict[str, Any] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(path):
    """每个文件路径一把可重入锁(进程内共享,保证同文件的并发写串行)。"""
    with _LOCKS_GUARD:
        lk = _LOCKS.get(path)
        if lk is None:
            lk = _LOCKS[path] = threading.RLock()
        return lk


class StoreCorruptError(RuntimeError):
    """目标文件存在但读不出来。此时拒绝保存:照默认值写回会覆盖原有内容。"""


class JsonStore:
    def __init__(self, path, default=None, validate=None, migrate=None, mode=None):
        """mode:目标文件权限(如 0o600)。在 os.replace **之前**打到临时文件上,
        使目标文件从出现的第一刻起就是该权限——先落盘再 chmod 会留下一个可被读到的窗口,
        对存放密钥的文件不可接受。

        path 必须是**绝对**路径。本类是配置/凭据类文件的统一落盘口,相对路径会随进程
        cwd 漂移(同一个 store 在不同启动目录指向不同文件),也让「../ 拼出去」这类形态
        更难被看出来。注意:本类只保证路径确定,不做目录禁闭 —— 把值限制在某个目录内
        是调用方的责任(server 侧统一走 _confined)。"""
        if not path or not os.path.isabs(str(path)):
            raise ValueError(f"JsonStore 需要绝对路径(相对路径随 cwd 漂移): {path}")
        self.path = path
        self._default = default if default is not None else {}
        self._validate = validate
        self._migrate = migrate
        self._mode = mode
        self._lock = _lock_for(path)

    def _fresh_default(self):
        # 返回 default 的独立副本,避免多个 store 共享同一可变对象
        return json.loads(json.dumps(self._default))

    def _read(self):
        # utf-8-sig:记事本类工具存出来的带 BOM 文件也是合法内容,不能当成损坏
        with open(self.path, encoding="utf-8-sig") as fp:
            return json.load(fp)

    def load(self):
        with self._lock:
            try:
                data = self._read()
            except FileNotFoundError:
                return self._fresh_default()          # 首次使用,非异常
            except (ValueError, OSError) as e:
                # 坏文件/半截写:退回 default 保证不崩,但**必须留痕**——
                # 静默退回会把「文件损坏」伪装成「本来就是空的」,数据丢失被掩盖。
                # 只记文件名与异常类型:绝对路径与异常消息可能带出部署目录结构,
                # 需要完整现场时开 DEBUG(下一行)。
                _LOG.warning("无法解析 %s(%s);本次读取退回默认值,原文件未被改动,请人工核查是否损坏",
                             os.path.basename(self.path), type(e).__name__)
                _LOG.debug("JsonStore 读取失败详情:%s", self.path, exc_info=True)
                return self._fresh_default()
            if self._migrate is not None:
                data = self._migrate(data)
            return data

    def save(self, data):
        if self._validate is not None and not self._validate(data):
            raise ValueError(f"JsonStore 校验失败,拒绝写入: {self.path}")
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        with self._lock:
            try:
                self._read()
            except FileNotFoundError:
                pass
            except (ValueError, OSError) as e:
                # 现有文件读不出来时,刚才 load() 给出的是默认值;照此写回等于用空内容覆盖
                # 原有配置(含密钥)。停在这里,原文件留给人核查。
                # 0 字节的文件(预先 touch 出来的占位)里没有可丢的内容,按不存在处理
                if isinstance(e, OSError) or os.path.getsize(self.path):
                    raise StoreCorruptError(
                        f"{os.path.basename(self.path)} 已损坏或无法读取,为避免覆盖原有内容已拒绝保存;"
                        "请先核查并修复或移走该文件") from e
            # 临时文件:同目录、名字不可预测、O_EXCL|O_NOFOLLOW 新建(不会写进别人预先放好的
            # 文件或符号链接)、创建时即为目标权限(不存在先 0644 再收紧的窗口)
            tmp = f"{self.path}.{secrets.token_hex(8)}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                         0o666 if self._mode is None else self._mode)
            try:
                with os.fdopen(fd, "wb") as fp:
                    if self._mode is not None and hasattr(os, "fchmod"):      # Windows 3.13 之前没有 fchmod
                        os.fchmod(fp.fileno(), self._mode)   # umask 只会收紧权限;这里对齐成确切的值
                    fp.write(payload)
                    fp.flush()
                    os.fsync(fp.fileno())    # 先落盘再替换:断电后不会得到一个空的目标文件
                os.replace(tmp, self.path)   # 原子替换,读者绝不会看到半截文件
            finally:
                if os.path.lexists(tmp):
                    os.unlink(tmp)
        return data

    def update(self, fn):
        """读-改-写全程持锁:fn(当前值)->新值。并发下无丢更新。"""
        with self._lock:
            new = fn(self.load())
            self.save(new)
            return new
