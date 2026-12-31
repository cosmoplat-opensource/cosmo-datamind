#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据源连接的底层:连接清单、可登记的 SQLite 位置、连接凭据,以及外部库的只读查询(DR-259)。"""
import logging
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import build_prep
import database_scope
import srv_context
from srv_context import DB, UPLOAD_DB, WORK, _WRITE_LOCK, _atomic_json, sql_code, sql_is_readonly
from srv_state import _for_write, _json_safe_int, _load_json, _read_state, _ReadProblem, _result_columns, _stat_sig

_LOG = logging.getLogger("datamind")


def _single_postgres(local):
    """抽样库只来自一个 PostgreSQL 连接时返回该连接。"""
    ids = local.get("sampled_from") or []
    source = _find_conn(ids[0]) if len(ids) == 1 else None
    return source if source and _ext_kind(source) == "postgres" else None


def _api_bound_tables(conns):
    return {c["table"].casefold() for c in conns if c.get("kind") == "api" and c.get("table")}


# ── 本体构建·问询台:多源数据源 + 多库连接 + 技能编排 + Hermes agentic 构建 ──
_BUILD_CONN_F = os.path.join(WORK, "build_connections.json")


def _load_conns():
    v = _load_json(_BUILD_CONN_F)
    return v if isinstance(v, list) else []


def _source_dialect(path):
    """这个库文件里的数据来自哪种数据库:登记数据源时写明,或由只读抽样记下;不清楚时为空。"""
    sig = _stat_sig(_BUILD_CONN_F)
    if _DIALECTS.get("sig") != sig:
        _DIALECTS.update(sig=sig, by={os.path.realpath(c["path"]): c["dialect"] for c in _load_conns() if c.get("path") and c.get("dialect")})
    return _DIALECTS["by"].get(os.path.realpath(path), "") if path else ""


_DIALECTS: dict = {}


def _conns_for_write():
    # 登记、删除、更新连接等读后写回的路径使用:清单读不出时报错中止,不拿空列表覆盖
    return _for_write(_BUILD_CONN_F, "数据源连接清单", list, _load_conns)


def _dsn_authority_start(dsn):
    if dsn.startswith("//"):
        return 2
    prefix, sep, _ = dsn.partition("://")
    if not sep or any(mark in prefix for mark in "/?#@"):
        return 0
    return len(prefix) + len(sep)


def _without_dsn_userinfo(dsn, marker=""):
    """仅处理地址部分。以最后一个 @ 为界，保留路径、查询参数和片段。"""
    start = _dsn_authority_start(dsn)
    authority = re.split(r"[/?#]", dsn[start:], maxsplit=1)[0]
    at = authority.rfind("@")
    return dsn if at < 0 else dsn[:start] + marker + dsn[start + at + 1:]


def _split_dsn_creds(dsn):
    """DSN → (去凭据的 DSN, user, password)。

    连接串常写成 mysql://user:pass@host/db。原样存进 build_connections.json 意味着
    密码落在一个 0644 的文件里,并且 /api/build/sources 会把它整条回给前端 ——
    「凭据只写不回显」的承诺在这条路径上是不成立的。故登记时就把 userinfo 摘出来,
    密码走 0600 的加密凭据库,DSN 只留 scheme://host:port/db。
    """
    s = (dsn or "").strip()
    if not s: return "", "", ""
    u = _parse_dsn(s)
    return _without_dsn_userinfo(s), u.get("user") or "", u.get("password") or ""


def _mask_conn(c):
    """对外回显用:抹掉 DSN 里可能残留的凭据(旧版本存下的记录仍带 userinfo)。"""
    if not isinstance(c, dict) or not c.get("dsn"): return c
    return {**c, "dsn": _without_dsn_userinfo(c["dsn"], "***@")}


def _sqlite_tables(path):
    try:
        with closing(sqlite3.connect(Path(path).absolute().as_uri() + "?mode=ro", uri=True)) as c:
            return [r[0] for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'"
            ) if r[0] not in build_prep.META_TABLES]
    except Exception:
        return []


MAX_CONNS = 30


def _sqlite_dirs():
    """可登记为 SQLite 数据源的位置 → [(目录, 是否含子目录)]。
    工作目录和主库所在目录只认直接放在其中的文件(子目录里有本服务自己的资产库,不对外登记);
    部署方另在 DATAMIND_SQLITE_DIRS 里列出的目录(多个用系统路径分隔符隔开)连同子目录一并允许。"""
    # 外部库抽样落在 WORK/samples 下,由本服务自己生成和登记,同样允许(删掉后可经登记接口重新登记)。
    own = [(os.path.realpath(p), False) for p in (WORK, os.path.dirname(DB), os.path.join(WORK, "samples")) if p]
    extra = [(os.path.realpath(p.strip()), True) for p in os.environ.get("DATAMIND_SQLITE_DIRS", "").split(os.pathsep) if p.strip()]
    return own + extra


def _dir_identity(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_dev, st.st_ino


def _sqlite_path_allowed(path):
    """原先任何本进程读得到的 SQLite 文件都能登记,登记后即可经 SQL 工作台读出(实测读到了别的目录下的工资库)。
    按文件系统身份(设备号+inode)比较目录:不受 macOS 大小写不敏感、符号链接和 ../ 写法影响。"""
    roots = [(ident, deep) for root, deep in _sqlite_dirs() if (ident := _dir_identity(root))]
    real = os.path.realpath(path)
    # 治理库(governance_<摘要>.sqlite)是本服务自己的状态库,放在工作目录顶层,经治理接口受控读取,不作数据源登记
    if re.fullmatch(r"governance_[0-9A-Za-z]+\.sqlite", os.path.basename(real)) and \
            _dir_identity(os.path.dirname(real)) == _dir_identity(WORK):
        return False
    parent, direct = os.path.dirname(real), True
    while True:
        ident = _dir_identity(parent)
        if ident and any(ident == root and (direct or deep) for root, deep in roots):
            return True
        upper = os.path.dirname(parent)
        if upper == parent:
            return False
        parent, direct = upper, False


def _conn_sqlite_path(c):
    """登记的 SQLite 连接 → 当前可读的文件路径;不可用时返回 None。所有读取登记路径的地方都经这里。
    登记时已解析过的路径(resolved)在读取时若不再解析到自身(文件或上级目录被换成了链接),拒绝读取,
    避免「登记时检查、读取时换文件」。不在允许目录内的(旧登记,或允许目录事后收紧)照常可读,只提醒管理员。"""
    path = c.get("path") if isinstance(c, dict) and c.get("kind", "sqlite") == "sqlite" else None
    if not isinstance(path, str) or not path or not os.path.exists(path):
        return None
    if c.get("resolved") and os.path.realpath(path) != path:
        _LOG.warning("数据源 %s 的 SQLite 路径在登记后被替换为链接,已停止读取", c.get("id"))
        return None
    if not _sqlite_path_allowed(path) and path not in _OUTSIDE_WARNED:
        # 已登记的连接可能在允许目录之外:照常可读(不让已有数据源失效),但提醒管理员处理
        _OUTSIDE_WARNED.add(path)
        _LOG.warning("数据源 %s 的 SQLite 文件不在允许登记的目录内;如需继续使用,请把所在目录加入 DATAMIND_SQLITE_DIRS",
                     c.get("id"))
    return path


_OUTSIDE_WARNED: set = set()
# ── 数据连接浏览 + 数据可视化(对齐平台『配置数据源·连接原始数据库』与『数据看板/大屏』)──
# ── C7 外部库实连:连接器层(mysql/doris=pymysql, postgres=psycopg2;只读约束;凭据 0600 只写不回显)──
_CONN_SECRETS_F = os.path.join(WORK, "conn_secrets.json")
_CONN_KEY_F = os.path.join(WORK, ".conn_key")     # 本机主密钥(0600);与密文分文件存放


def _conn_key():
    """只在密钥不存在时创建，已有文件无法读取或内容损坏时保留原件。"""
    import base64
    with _WRITE_LOCK:
        try:
            fd = os.open(_CONN_KEY_F, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            with open(_CONN_KEY_F, "rb") as fp:
                return fp.read().strip()
        with os.fdopen(fd, "wb") as fp:
            raw = base64.urlsafe_b64encode(os.urandom(32))
            fp.write(raw)
        return raw


def _fernet():
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        return None
    return Fernet(_conn_key())


def _enc_secret(plain):
    """明文 → 存储形态。装了 cryptography 存 'enc:v1:<密文>',否则存 'plain:<明文>' 并告警。
    带前缀是为了让读侧无歧义,也让运维一眼看出哪些记录还没加密。"""
    if not plain: return ""
    f = _fernet()
    if f is None:
        _LOG.warning("未安装 cryptography,外部库密码将以明文落盘(文件权限 0600)。"
                     "建议 pip install cryptography 后在界面重存一次凭据以启用静态加密。")
        return "plain:" + plain
    return "enc:v1:" + f.encrypt(plain.encode()).decode()


def _dec_secret(stored):
    """存储形态 → 明文。兼容三种:enc:v1: 密文、plain: 明文、以及历史遗留的裸明文。"""
    s = str(stored or "")
    if s.startswith("enc:v1:"):
        try:
            f = _fernet()
            if f is None:
                _LOG.error("未安装 cryptography，无法解密连接凭据。")
                return ""
            return f.decrypt(s[7:].encode()).decode()
        except Exception:
            _LOG.error("凭据解密失败(主密钥变更或文件损坏),请在界面重新填写")
            return ""
    if s.startswith("plain:"): return s[6:]
    return s                                       # 旧版本写下的裸明文,读得到但下次保存即升级为密文


def _conn_secret(cid):
    """→ {user, password}(password 已解密)。仅供发起连接时内部使用,永不回显给前端。"""
    try:
        rec = (_load_json(_CONN_SECRETS_F) or {}).get(cid) or {}
    except Exception:
        return {}
    if not rec: return {}
    return {"user": rec.get("user") or "", "password": _dec_secret(rec.get("password"))}


def _save_conn_secret(cid, user, password):
    with _WRITE_LOCK:
        # 严格读取:凭据文件带 BOM 能读;损坏或读不了就报错中止。原先读失败当成空字典再保存,
        # 保存一个连接(甚至删除一个无关连接)就会抹掉其余所有连接的口令
        d = _read_state(_CONN_SECRETS_F, "连接凭据")
        if user or password:
            d[cid] = {"user": (user or "")[:60], "password": _enc_secret((password or "")[:120])}
        else:
            d.pop(cid, None)
        _atomic_json(_CONN_SECRETS_F, d)
        try: os.chmod(_CONN_SECRETS_F, 0o600)
        except Exception: pass


def _migrate_conn_secrets():
    """把加固前存下的明文口令就地升级为密文(启动时跑一次)。

    只在读侧兼容明文是不够的:那意味着老部署的密码会一直明文躺在盘上,而本次整改
    要消除的正是这一条。故启动即改写 —— 内容与语义不变,只换存储形态,失败不影响启动。
    """
    try:
        cipher = _fernet()
        if cipher is None:
            return
        d = _load_json(_CONN_SECRETS_F)
    except Exception:
        return
    if not isinstance(d, dict) or not d: return
    changed = False
    for cid, rec in list(d.items()):
        if not isinstance(rec, dict): continue
        pw = rec.get("password") or ""
        if pw and not str(pw).startswith("enc:v1:"):
            d[cid] = {**rec, "password": "enc:v1:" + cipher.encrypt(_dec_secret(pw).encode()).decode()}
            changed = True
    if not changed: return
    try:
        with _WRITE_LOCK:
            _atomic_json(_CONN_SECRETS_F, d)
            try: os.chmod(_CONN_SECRETS_F, 0o600)
            except OSError: pass
        _LOG.info("已将明文连接口令升级为静态加密存储")
    except Exception:
        _LOG.warning("连接凭据加密升级失败,原文件未改动;下次保存凭据时会再试")


def _parse_dsn(dsn):
    """jdbc:mysql://host:port/db 或 mysql://user:pass@host/db → 部件字典"""
    from urllib.parse import urlsplit
    s = re.sub(r"^jdbc:", "", (dsn or "").strip())
    u = urlsplit(s if _dsn_authority_start(s) else "//" + s)
    return {"scheme": (u.scheme or "").lower(), "host": u.hostname or "", "port": u.port,
            "db": (u.path or "/").lstrip("/"), "user": u.username or "", "password": u.password or ""}


def _jsonable_rows(cols, rows):
    """外部驱动返回 Decimal/datetime/bytes → JSON 可序列化(其余转为 str)"""
    import decimal, datetime as _dt
    def cv(v):
        if isinstance(v, decimal.Decimal):
            # 定点数:float 能精确表示时保留数值,否则给出原样的十进制字符串,不丢精度
            f = float(v)
            return f if v.is_finite() and decimal.Decimal(repr(f)) == v else str(v)
        if isinstance(v, int): return _json_safe_int(v)
        if isinstance(v, (_dt.date, _dt.datetime, _dt.time)): return str(v)
        if isinstance(v, (bytes, bytearray, memoryview)):
            # 二进制按十六进制给出:稳定、可区分,不按文本解码成乱码
            return "0x" + bytes(v).hex()
        return v
    return [{c: cv(r[i]) for i, c in enumerate(cols)} for r in rows]


def _ext_kind(conn):
    k = (conn.get("kind") or "").lower()
    if k in ("external",):                       # 自定义 DSN:按 scheme 判型
        k = _parse_dsn(conn.get("dsn"))["scheme"] or "external"
    return {"postgresql": "postgres", "pg": "postgres"}.get(k, k)


def _single_statement(sql):
    """拒绝堆叠语句:只允许一条 SQL(末尾分号可有)。

    sqlite3 的 execute 本就只跑一条,但 pymysql/psycopg2 在部分配置下会执行多语句 ——
    "SELECT 1; DROP TABLE t" 这种堆叠能整个绕过 sql_is_readonly(它只看开头)。
    这里按引号感知地扫一遍:字符串字面量内的分号不算分隔符,语句间的分号则拦下。
    """
    code = sql_code(sql)
    if code is None:
        return False
    parts = code.split(";")
    return bool(parts[0].strip()) and (len(parts) == 1 or (len(parts) == 2 and not parts[1].strip()))


def _note_conn_status(conn, ok, engine=""):
    """记下外部连接最近一次实连的结果:列表据此区分「已登记未验证」「已连通」「连接失败」。
    只在状态变化时写盘,避免每次查询都改连接清单。"""
    status = "ok" if ok else "failed"
    with _WRITE_LOCK:
        try:
            conns = _conns_for_write()
        except _ReadProblem:
            return                      # 清单读不出时不记连通状态:这只是附带信息,不能为它覆盖清单或打断查询
        c = next((x for x in conns if x.get("id") == conn.get("id")), None)
        if c is None or (c.get("live_status") == status and (not engine or c.get("engine") == engine)):
            return
        c["live_status"], c["live_checked_at"] = status, time.strftime("%Y-%m-%d %H:%M:%S")
        if engine: c["engine"] = engine
        _atomic_json(_BUILD_CONN_F, conns)


def _ext_query(conn, sql, limit=500):
    """外部库真查询并记录连通状态,见 _ext_query_raw。"""
    try:
        out = _ext_query_raw(conn, sql, limit)
    except ValueError:
        raise                                    # 只读、单语句等前置校验失败,不代表连接状态
    except Exception:
        _note_conn_status(conn, False)
        raise
    _note_conn_status(conn, True, out.get("engine") or "")
    return out


def _ext_connect(conn, connect_timeout, read_timeout):
    """按连接类型建立驱动连接。驱动未装给明确报错;只读由调用方在取数前设置。"""
    kind, u, sec = _ext_kind(conn), _parse_dsn(conn.get("dsn")), _conn_secret(conn.get("id"))
    user, pwd = sec.get("user") or u["user"] or "root", sec.get("password") or u["password"] or ""
    if kind in ("mysql", "doris"):
        from importlib import import_module
        try: pymysql = import_module("pymysql")
        except ImportError: raise RuntimeError("未安装 MySQL 驱动:pip install pymysql 后重启服务") from None
        return pymysql.connect(host=u["host"], port=int(u["port"] or (9030 if kind == "doris" else 3306)),
                               user=user, password=pwd, database=u["db"] or None,
                               connect_timeout=connect_timeout, read_timeout=read_timeout, charset="utf8mb4")
    if kind == "postgres":
        try: import psycopg2
        except ImportError: raise RuntimeError("未安装 PostgreSQL 驱动:pip install psycopg2-binary 后重启服务") from None
        return psycopg2.connect(host=u["host"], port=int(u["port"] or 5432), user=user,
                                password=pwd, dbname=u["db"] or "postgres", connect_timeout=connect_timeout)
    raise RuntimeError(f"不支持的连接类型: {kind}")


def _ext_query_raw(conn, sql, limit=500):
    """外部库真查询:只读放行 SELECT/WITH;驱动未装/不可达给明确报错(不静默)。→ {columns, rows}"""
    if not sql_is_readonly(sql): raise ValueError("仅允许只读 SELECT/WITH 查询")
    if not _single_statement(sql): raise ValueError("仅允许单条查询语句(检测到堆叠 SQL)")
    kind = _ext_kind(conn)
    if kind == "hive":                             # HiveServer2(Hive 或 Spark Thrift Server)经 JDBC 桥接(DR-163)
        import hive_bridge
        u, sec = _parse_dsn(conn.get("dsn")), _conn_secret(conn.get("id"))
        out = hive_bridge.query(conn.get("dsn") or "", sec.get("user") or u["user"] or "",
                                sec.get("password") or u["password"] or "", sql, limit=limit)
        cols = out["columns"]
        rows = [{c: _json_safe_int(r[i]) for i, c in enumerate(cols)} for r in out["rows"]]
        return {"columns": cols, "rows": rows, "truncated": out["truncated"], "engine": out["engine"]}
    con = _ext_connect(conn, connect_timeout=6, read_timeout=20)
    try:
        if kind == "postgres":
            con.set_session(readonly=True)
        cur = con.cursor()
        cur.execute(sql)
        cols = _result_columns(cur.description)
        fetched = cur.fetchmany(limit)
        more = len(fetched) == limit and cur.fetchone() is not None
        return {"columns": cols, "rows": _jsonable_rows(cols, fetched), **({"truncated": True} if more else {})}
    finally:
        con.close()


def _ext_tables(conn):
    """外部库表清单(表名/行数估计/列数),经 information_schema/pg_stat 一次取回"""
    kind = _ext_kind(conn)
    if kind in ("mysql", "doris"):
        d = _ext_query(conn, "SELECT t.table_name AS name, COALESCE(t.table_rows,0) AS rows_, "
                             "(SELECT COUNT(*) FROM information_schema.columns c "
                             " WHERE c.table_schema=t.table_schema AND c.table_name=t.table_name) AS cols_ "
                             "FROM information_schema.tables t WHERE t.table_schema=DATABASE() ORDER BY 1", limit=500)
    elif kind == "postgres":
        d = _ext_query(conn, "SELECT CASE WHEN schemaname=current_schema() THEN relname ELSE schemaname||'.'||relname END AS name, n_live_tup AS rows_, "
                             "(SELECT COUNT(*) FROM information_schema.columns c WHERE c.table_schema=s.schemaname AND c.table_name=s.relname) AS cols_ "
                             "FROM pg_stat_user_tables s ORDER BY 1", limit=500)
    elif kind == "hive":                           # 只读 JDBC 元数据,不提交查询作业;行数未知时为 None
        import hive_bridge
        u, sec = _parse_dsn(conn.get("dsn")), _conn_secret(conn.get("id"))
        try:
            out = hive_bridge.tables(conn.get("dsn") or "", sec.get("user") or u["user"] or "",
                                     sec.get("password") or u["password"] or "")
        except Exception:
            _note_conn_status(conn, False)
            raise
        _note_conn_status(conn, True)
        return out
    else:
        raise RuntimeError(f"该类型不支持表清单: {kind}")
    return [{"name": r["name"], "rows": int(r["rows_"] or 0), "cols": int(r["cols_"] or 0)} for r in d["rows"]]


def _find_conn(src):
    return next((c for c in _load_conns() if c.get("id") == src), None)


def _resolve_src(src):
    """数据源 id → (sqlite 路径, 名称);外部库/离线返回 (None, 名称)"""
    if src == "demo": return DB, database_scope.main_source(DB)["name"]
    if src == "uploads": return UPLOAD_DB, "上传数据库"
    for c in _load_conns():
        if c.get("id") == src:
            path = _conn_sqlite_path(c)
            return (path, c.get("name")) if path else (None, c.get("name"))
    return None, src


srv_context.SOURCE_DIALECT = _source_dialect
