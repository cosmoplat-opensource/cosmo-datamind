#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""状态文件的读写、对外的错误文字和 SQL 标识符等底层函数,server 与各 blueprint 共用(DR-259)。"""
import json
import logging
import os
import re
import sqlite3
import uuid

import code_contracts
from file_publication import ReadBusy, read_with_retry

_LOG = logging.getLogger("datamind")


def _public_error(exc, public_msg):
    """异常原文(可能含绝对路径、SQL、连接串)只写日志;返回给调用方的是固定说明加一个编号,
    用户报障时凭编号即可在日志里找到完整异常。"""
    ref = uuid.uuid4().hex[:8]
    _LOG.error("[%s] %s: %s: %s", ref, public_msg, type(exc).__name__, exc,
               exc_info=exc if isinstance(exc, BaseException) else None)
    return f"{public_msg}（记录编号 {ref}）"


# 前面不是字母、数字或点的 "/" 才算路径起点,这样 SQL 里的除法 a/b/c 不会被误伤
_PATH_IN_TEXT = re.compile(r"(?<![\w.:/])(?:[A-Za-z]:)?[/\\](?:[^\s'\"/\\]+[/\\])+[^\s'\"]*")


def _sql_error_text(exc, limit=160):
    """SQL 工作台和图表取数的报错:数据库自己的报错原文(缺表、缺列、语法)留给用户改语句,只去掉文件路径;
    其余异常(打不开文件、驱动故障)不回显原文。"""
    text = str(exc)
    if isinstance(exc, sqlite3.Error) and ("not authorized" in text or "prohibited" in text):
        return "查询被拒绝：不允许读取数据库的系统表、使用 PRAGMA 或加载扩展。"
    if isinstance(exc, sqlite3.Error):
        return _strip_paths(text)[:limit]
    return _own_error_text(exc, "查询执行失败", limit)


def _own_error_text(exc, public_msg, limit=160):
    """本服务自己抛出的说明(只读校验、缺驱动、Hive 桥接的面向用户的提示)照原文给出并去掉地址和路径;
    驱动和系统抛出的异常原文可能带主机、账号、目录,换成固定说明。"""
    own = isinstance(exc, ValueError) or (isinstance(exc, RuntimeError) and type(exc).__module__ in ("builtins", "hive_bridge"))
    return code_contracts.scrub(_strip_paths(exc))[:limit] if own else _public_error(exc, public_msg)


def _strip_paths(text):
    """SQL 工作台要把数据库的报错原文给用户看(否则没法改语句),但其中的文件路径换成占位,
    不暴露服务器目录结构。"""
    return _PATH_IN_TEXT.sub("<文件路径>", str(text))


def _load_json(paths):
    """尽力而为的读取,只用于展示类路径:读不出来就当没有。
    读后还要写回的路径必须用 _read_state —— 把读失败当成空再保存,会抹掉文件里其余记录。"""
    for p in paths if isinstance(paths, list) else [paths]:
        if p and os.path.exists(p):
            try:
                with open(p, encoding="utf-8-sig") as src:      # 记事本等工具保存的文件带 BOM
                    txt = src.read()
                if p.endswith(".js"):
                    m = re.search(r"=\s*(\{.*\})\s*;?\s*$", txt, re.S)
                    return json.loads(m.group(1)) if m else None
                return json.loads(txt)
            except Exception as exc:
                _LOG.warning("读取 %s 失败,按不存在处理:%s", os.path.basename(str(p)), type(exc).__name__)
    return None


_SQL_IDENT = r"[A-Za-z_][A-Za-z0-9_]*"   # 标识符白名单(表名/列名),全站消毒共用


def _quote_ident(name):
    """把任意串包成合法的 SQL 双引号标识符/别名:内嵌 " 按 SQL 规范成对转义(" → "")。
    用于**必须允许任意字符**的位置(如中文指标名做结果列别名),此处白名单太严会误杀;
    转义后该值再也无法闭合引号越出标识符边界,注入面即被封死。"""
    return '"' + str(name or "").replace('"', '""') + '"'


def _sqlite_table(con, name):
    """库里真实存在的表名(大小写以库内为准),不存在返回 None。表名来自页面列表,可以是中文、
    带空格或引号的名字;只要库里确有此表就放行,拼 SQL 时一律经 _quote_ident 加引号。"""
    if not isinstance(name, str) or not name or "\x00" in name:
        return None
    row = con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name = ? COLLATE NOCASE "
                      "ORDER BY name = ? DESC LIMIT 1", (name, name)).fetchone()
    return row[0] if row else None


def _safe_argv(val, cap=60, default="untitled"):
    """把用户/LLM 给的自由文本裁成可安全传给子进程的单个 argv:
    去掉控制字符与引号反引号等 shell 元字符、限长、禁止以 '-' 开头(避免被当成选项)。
    调用点均为 list 形式的 subprocess(无 shell),这里另行校验输入。即便后续改成
    shell=True 或子进程内部再把参数丢进 shell,这个值也拼不出命令。"""
    s = re.sub(r"[\x00-\x1f\x7f]", "", str(val or ""))        # 控制字符/换行
    s = re.sub(r"[`$;&|<>\\\"'\n\r]", "", s).strip()          # shell 元字符
    s = s[:cap].strip().lstrip("-").strip()
    return s or default


_JS_SAFE_INT = 2 ** 53 - 1


def _json_safe_int(v):
    """浏览器用双精度解析 JSON 数字,超过 ±(2^53-1) 的整数(64 位编号等)会被改成相邻值;这类整数以十进制字符串给出。"""
    if isinstance(v, int) and not isinstance(v, bool) and abs(v) > _JS_SAFE_INT:
        return str(v)
    return v


def _result_columns(description):
    """Keep the first label and disambiguate repeats without taking another column's SQL alias."""
    names = [column[0] for column in description or ()]
    reserved = {name.casefold() for name in names}
    next_suffix: dict[str, int] = {}
    columns = []
    for name in names:
        key = name.casefold()
        if key in next_suffix:
            suffix = next_suffix[key]
            while f"{key}_{suffix}" in reserved:
                suffix += 1
            name = f"{name}_{suffix}"
            reserved.add(name.casefold())
            next_suffix[key] = suffix + 1
        else:
            next_suffix[key] = 2
        columns.append(name)
    return columns


class _ReadProblem(Exception):
    def __init__(self,message,code):
        super().__init__(message)
        self.code=code


def _read_record(path,label="文件"):
    def read():
        with open(path, encoding="utf-8-sig") as fp:
            return fp.read()

    try:
        raw = read_with_retry(read)
        if str(path).endswith(".js"):
            match = re.search(r"=\s*(\{.*\})\s*;?\s*$", raw, re.S)
            raw = match.group(1) if match else ""
        result = json.loads(raw)
        if result is None:
            raise _ReadProblem(label + "内容为空，请检查 JSON 格式", 422)
        return result
    except FileNotFoundError:
        return None
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise _ReadProblem(label + "编码或内容损坏，请核对 UTF-8 和 JSON 格式", 422) from exc
    except ReadBusy as exc:
        raise _ReadProblem(label + "暂时被占用，请稍后重试", 503) from exc
    except OSError as exc:
        raise _ReadProblem(label + "存在但无法读取，请检查访问权限", 503) from exc


def _blank_file(path):
    try:
        if os.path.getsize(path) > 4096:
            return False
        with open(path, "rb") as fp:
            return not fp.read().strip(b" \t\r\n\xef\xbb\xbf")
    except OSError:
        return False


def _read_state(path, label, kind=dict):
    """读-改-写路径专用的读取:文件不存在返回空容器;损坏、无权限、被占用一律报 503 并中止。
    绝不能把读不出来当成空再写回去 —— 那会用一条新记录覆盖掉文件里其余所有记录(如全部连接口令)。"""
    if _blank_file(path):
        return kind()          # 空文件(如部署时 touch 出来的)里没有可丢失的记录,与 JsonStore 一样按不存在处理
    try:
        value = _read_record(path, label)
    except _ReadProblem as exc:
        _LOG.error("%s无法读取(%s),已中止本次写入以免覆盖:%s", label, os.path.basename(str(path)), exc)
        # 被占用是暂时的,可以重试;内容损坏或无权限要有人处理文件,重试没有用。
        hint = "请稍后重试" if "占用" in str(exc) else f"请联系管理员检查工作目录中的 {os.path.basename(str(path))}"
        raise _ReadProblem(label + "当前无法读取，为避免覆盖已有内容，本次未做任何修改；" + hint, 503) from exc
    if value is None:
        return kind()
    if not isinstance(value, kind):
        _LOG.error("%s格式不符(%s),已中止本次写入以免覆盖", label, os.path.basename(str(path)))
        raise _ReadProblem(label + "格式不符，为避免覆盖已有内容，本次未做任何修改；请联系管理员", 503)
    return value


def _for_write(path, label, kind, load):
    """读后要写回的路径:先严格读一遍(读不出就报错中止,不会走到写入),再返回平时读取函数的结果。"""
    _read_state(path, label, kind)
    return load()


def _stat_sig(*paths):
    """一组文件的变更指纹(路径, mtime_ns, size)。文件不存在记 (path, 0, -1),
    使「从无到有」与「从有到无」都会改变指纹——进程内缓存以此判断失效。"""
    sig = []
    for p in paths:
        try:
            st = os.stat(p)
            sig.append((p, st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((p, 0, -1))
    return tuple(sig)


# ── 安全原语(防路径穿越 / SQL 标识符注入 / SSRF)──────────────────────
# 集中放这几条裁决,供所有「用户可影响 → 落盘/拼 SQL / 外联」的调用点复用;
# 即便上游已校验,在 sink 处再裁一次是纵深防御,也让静态分析能看见约束。
# SQL 标识符白名单:字母/下划线/中文开头,后随字母数字下划线中文。
# 表名/列名经此过滤后才可安全地拼进 "..." 引用——含双引号或路径符的值会越出标识符边界(SQL 注入)。
_IDENT = re.compile(r"^[A-Za-z_一-鿿][A-Za-z0-9_一-鿿]*$")


def _safe_ident(name):
    """SQL 标识符(表/列)合法性:非法返 None。IR/上传等可被编辑的来源里的表名列名,
    拼进 SQL 前必须过此关,否则一个含 " 的列名即可越出 "..." 注入任意 SQL 片段。"""
    if isinstance(name, str) and _IDENT.match(name):
        return name
    return None
