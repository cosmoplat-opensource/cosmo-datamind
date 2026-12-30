#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""quick_build.py <sqlite.db> <out_ir.json> <图谱名> [动作类型文件] [本轮表名 JSON 列表] [--metrics 指标定义.json]
数据驱动快速建本体(沿用平台反幻觉规则):表→对象;关系=声明FK ∪ (命名配对+取值重叠≥60%→verified,否则candidate)。
产物为 DataMind 图谱 IR,可直接在 UI 可视化;深加工可再走 ontology-build / gov-app-ontology-build 技能。

结构(IR-007/DR-045):CLI/构建逻辑收进 build() + `if __name__=="__main__"` 守卫,
纯函数(key_stem/key_name_ok)与 build() 均可被测试/编程调用;server 子进程调用行为不变。
--metrics:登记一份指标契约(JSON 列表,DR-054/DR-202)。表和列须在本库中存在,组合指标的输入须一并登记;
指标以 candidate 状态写入,核验与人工确认照常走指标流程。"""
import json, os, re, sqlite3, sys
from pathlib import Path
import tempfile
import threading
import time
import dao_core   # DR-035:裁决决策与命名/重叠原语的集中实现
import build_quality
import action_ontology
import ontology_grounding
import content_quality
from sqlite_evidence import relation_signals

qi = lambda s: '"' + str(s).replace('"', '""') + '"'   # 安全转义 SQL 标识符(列名/表名含引号也不破格)
_KIND_BFO = ontology_grounding.KIND_DEFAULTS


_KEY_OVERLAP_REASON = "字段命名和取值重叠支持候选连接，但不能单独确定 BFO/IOF 关系语义"
_WAL_READONLY_MSG = (
    "该 SQLite 数据库使用 WAL（Write-Ahead Logging）模式，"
    "只读挂载可能阻止 SQLite 访问或创建所需的 WAL 文件。\n"
    "请在宿主机导出独立快照：\n\n"
    "  sqlite3 app.db \"VACUUM INTO 'shop.db'\"\n\n"
    "然后将 shop.db 作为只读数据库挂载。"
)
# Named constants were added in Python 3.11 alongside sqlite_errorcode.
_SQLITE_READONLY = getattr(sqlite3, "SQLITE_READONLY", 8)
_WAL_CANTOPEN_CODES = frozenset((
    getattr(sqlite3, "SQLITE_CANTOPEN", 14),
    getattr(sqlite3, "SQLITE_CANTOPEN_DIRTYWAL", 1294),
))


class _WalReadonlyError(RuntimeError):
    """Confirmed WAL-mode SQLite read-only/cantopen failure."""


def _is_wal_database(path):
    """Read the first 20 bytes of a SQLite file and check whether WAL mode is set."""
    try:
        with open(path, "rb") as fp:
            header = fp.read(20)
    except OSError:
        return False
    return (
        len(header) == 20
        and header.startswith(b"SQLite format 3\x00")
        and header[18:20] == b"\x02\x02"
    )


def _is_readonly_open_error(exc):
    """Match SQLITE_READONLY (incl. extended codes) or WAL-relevant SQLITE_CANTOPEN codes."""
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int):
        return (code & 0xFF) == _SQLITE_READONLY or code in _WAL_CANTOPEN_CODES
    msg = str(exc).lower()
    return "attempt to write a readonly database" in msg or "unable to open database file" in msg

# 以下连接和表结构只在一次持锁构建期间使用。
con: sqlite3.Connection | None = None
cols_of: dict[str, list[tuple[str, str]]] = {}
pk_of: dict[str, str | None] = {}
query_errors: list[dict[str, str]] = []
_BUILD_LOCK = threading.RLock()
_BUILD_TIMEOUT_SECONDS = 60.0


def _check_budget(deadline):
    if time.monotonic() >= deadline:
        raise TimeoutError("本体构建取证超时，请缩小数据范围或检查数据库性能")


def _record_query_error(operation, table, column, exc):
    """记录取证失败但不写入 SQL/路径/异常正文，避免把故障误当成零证据。"""
    if len(query_errors) < 100:
        query_errors.append({"operation": operation, "table": str(table)[:120],
                             "column": str(column or "")[:120], "error_type": type(exc).__name__})


# 命名校验/词根原语统一收敛到 dao_core(DR-035),此处再导出保持既有引用不破。
key_stem = dao_core.key_stem
key_name_ok = dao_core.key_name_ok


def parent_key(pt, child_col, stem):
    """父表连接键:声明PK优先;无PK时(如上传CSV建表全无PK)退而用同名列/词干_id·_code/id 列。
    不再因缺 PK 直接跳过——否则上传数据的取值重叠关系发现会全部静默失效。"""
    if pk_of.get(pt): return pk_of[pt]
    pcols = [c for c, _ in cols_of[pt]]
    lower = {c.lower(): c for c in pcols}
    for cand in (child_col.lower(), f"{stem}_id", f"{stem}_code", "id", f"{pt.lower()}_id"):
        if cand in lower: return lower[cand]
    for c in pcols:                         # 以上都没有时:退回父表任一 *_id/*_code 列
        if re.search(r"_(id|code)$", c, re.I): return c
    return None


def _checked_paths(db, out):
    """入参路径检查:源库须为已存在的普通文件,产物路径不得含上级目录引用且父目录须存在。

    本脚本既由人在命令行调用,也由 server 以子进程调用(argv 里带着用户可影响的路径)。
    在此处一次判死,好过在两个调用侧各判一遍——也让「路径从哪来」不再影响结论。
    """
    db_p = os.path.realpath(db)
    if not os.path.isfile(db_p):
        raise ValueError(f"源库不存在或不是文件: {db}")
    if ".." in os.fspath(out).split(os.sep):
        raise ValueError(f"产物路径不得含上级目录引用: {out}")
    out_p = os.path.normpath(out)
    if (os.path.realpath(out_p) == db_p or
            (os.path.exists(out_p) and os.path.samefile(db_p, out_p))):
        raise ValueError("产物不得覆盖源数据库或其链接")
    parent = os.path.dirname(os.path.realpath(out_p)) or "."
    if not os.path.isdir(parent):
        raise ValueError(f"产物目录不存在: {parent}")
    return db_p, out_p


def build(db, out, name, action_types=None, tables=None, source=None, metrics=None):
    """Serialize in-process builds and close the read snapshot on every exit path."""
    global con
    with _BUILD_LOCK:
        try:
            return _build(db, out, name, action_types, tables, source, metrics)
        finally:
            if con is not None:
                con.close()
                con = None


def register_metrics(ir, db, definitions):
    """把指标定义并入 ir["metric_layers"]:逐条归一校验,表或列不在本库中时报错,不静默丢弃。"""
    import metric_contract
    if not isinstance(definitions, list) or not all(isinstance(m, dict) for m in definitions) or len(definitions) > 200:
        raise ValueError("指标定义须为不超过 200 项的对象列表")
    layers = ir.setdefault("metric_layers", {})
    for m in definitions:
        layer = m.get("layer") if m.get("layer") in metric_contract.LAYERS else "atomic"
        layers.setdefault(layer, []).append({**m, "layer": layer, "status": "candidate"})
    for m in definitions:
        name = str(m.get("name") or m.get("id") or "?")
        try:
            c = metric_contract.normalize(m, ir)
        except ValueError as exc:
            raise ValueError(f"指标「{name}」:{exc}") from exc
        missing = metric_contract.schema_missing(db, c)
        if missing:
            raise ValueError(f"指标「{name}」:{'；'.join(missing)}")
    print(f"[quick_build] 登记指标 {len(definitions)} 个", flush=True)


def _build(db, out, name, action_types=None, tables=None, source=None, metrics=None):
    """数据驱动构建一张图谱 IR,写入 out 并返回 ir(供测试/编程调用)。"""
    global con, cols_of, pk_of
    db, out = _checked_paths(db, out)
    query_errors.clear()
    # 只读打开(mode=ro):建本体只取数、绝不改源库;缺库时显式报错而非静默新建空库
    try:
        con = sqlite3.connect(Path(db).as_uri() + "?mode=ro", uri=True, timeout=2.0)
        con.row_factory = sqlite3.Row
        deadline = time.monotonic() + _BUILD_TIMEOUT_SECONDS
        con.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        con.execute("BEGIN")
        # SQLite may create sqlite_stat1/sqlite_sequence and similar internal tables.
        # They are storage-engine metadata, not business entities, and must not enter
        # the ontology object count or relationship discovery space.
        tabs = [
            r[0]
            for r in con.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name"
            )
        ]
    except sqlite3.OperationalError as exc:
        if _is_readonly_open_error(exc) and _is_wal_database(db):
            raise _WalReadonlyError(_WAL_READONLY_MSG) from exc
        raise
    # 只读抽样写入的库表 / 字段注释是元数据,不是业务实体
    tabs = [t for t in tabs if t not in ("_dm_tables", "_dm_columns")]
    if tables:
        # 分轮构建的本轮范围:降级构建(模型不可用时的纯数据驱动构建)也只建这几张表,不把全库都建一遍
        scope = {str(t).lower() for t in tables}
        tabs = [t for t in tabs if t.lower() in scope]
    print(f"[quick_build] {len(tabs)} 张表", flush=True)

    objects, links = [], []
    cols_of, pk_of = {}, {}
    primary_keys = {}
    for t in tabs:
        _check_budget(deadline)
        try:
            info = con.execute(f'PRAGMA table_info({qi(t)})').fetchall()
        except Exception as exc:
            _record_query_error("table_info", t, "", exc)
            continue                                        # 表名异常不再让整轮构建崩溃
        cols_of[t] = [(r[1], r[2] or "TEXT") for r in info]
        pks = [r[1] for r in sorted(info, key=lambda row: row[5]) if r[5]]
        primary_keys[t] = pks
        # A component of a composite PK is not itself a key.
        pk_of[t] = pks[0] if len(pks) == 1 else None
        # 表名明确表示单据/记录时属于信息对象；只有显式事件/过程词才判为事件。
        # 旧规则把 fact_*_record/log 反向判为 Process，导致工单和记录同其描述的
        # 业务活动混为一谈。统一交由 content_quality 的可测试规则处理。
        kind, _kind_reason = content_quality.normalize_kind("object", name=t, table=t)
        objects.append({"name": t, "kind": kind, "tables": [t], "field_count": len(info),
                        "indicators": [], "remark": f"quick_build 自 {t}",
                        # 仅保存数据库能证明的字段信息，原始概念须由建模人员明确认定。
                        "attrs": [{"col": col, "type": dtype} for col, dtype in cols_of[t]],
                        "bfo": _KIND_BFO.get(kind, "MaterialEntity"), "definition": "", "isPrimitive": False,
                        "example": "", "counterExample": "", "maturity": "Provisional",
                        "provenance": {"directSource": t, "adaptedFrom": [], "excerptedFrom": None}})
    # Resolve implicit REFERENCES only after every table's ordered PK is known.
    tabs = [t for t in tabs if t in cols_of]
    declared = {}
    excluded = []
    for t in tabs:
        _check_budget(deadline)
        for link in _declared_links(t, primary_keys):
            target = link["target_concept"]
            key = (link.get("evidence") or {}).get("child_key")
            if key:
                declared.setdefault((t, key), set()).add(target)
            if tables and target not in cols_of:
                excluded.append({"source":t,"column":key,"target":target})
                continue
            links.append(link)

    # A declared FK fixes the child→parent direction.  Block overlap inference
    # in both directions for that pair; otherwise unique child values can create
    # a second, contradictory parent→child edge from the same data.
    seen = set()
    for link in links:
        pair = (link["source_concept"], link["target_concept"])
        seen.add(pair)
        seen.add((pair[1], pair[0]))
    for t in tabs:
        _check_budget(deadline)
        for c, _ in cols_of[t]:
            roles = dao_core.role_targets(c)                 # DR-036 自引用/角色键
            m = re.match(r"(.+?)_(id|code)$", c, re.I)
            if m:
                stem = m.group(1).lower()
            elif any(c.lower() == t2.lower() for t2 in tabs if t2 != t):
                stem = c.lower()                            # 无后缀键名(列名==某表名):Burr-micro 实证零精度代价
            elif any(len(t2) >= 4 and c.lower().startswith(t2.lower()) and c.lower()[len(t2):].isdigit()
                     for t2 in tabs if t2 != t):
                stem = next(t2.lower() for t2 in tabs if t2 != t and len(t2) >= 4
                            and c.lower().startswith(t2.lower()) and c.lower()[len(t2):].isdigit())   # 前缀键名 Country1→Country(DR-011)
            elif roles:
                stem = re.sub(r"(_?id|_?code)$", "", dao_core._snake(c)).strip("_")   # 角色键词根(reports_to 等无后缀)
            else:
                continue
            for pt in tabs:
                _check_budget(deadline)
                if (t, pt) in seen: continue
                self_ref = (pt == t)
                ptl = pt.lower()
                if self_ref:
                    if "self" not in roles: continue        # 自引用仅对含 self 的角色键开放(DR-036)
                else:
                    genus_hit = any(g != "self" and g in ptl for g in roles)   # 角色属类词命中父表名
                    if not (stem in ptl or genus_hit): continue   # 非角色键沿用原表名子串校验,不广泛放宽
                pk = parent_key(pt, c, stem)
                if not pk: continue
                if self_ref and pk == c: continue           # 自引用键不能指向自己这一列
                try:
                    signals = relation_signals(con, t, (c,), pt, (pk,))
                except Exception as exc:
                    _record_query_error("relation_signals", t, c, exc)
                    continue
                if not signals["child_distinct"]: continue
                ov = signals["overlap"]
                # 全量去重交集与双侧唯一性来自同一 SQL 取证；固定阈值和 compat
                # 规则(min_distinct=1、不排除PK作子键)继续由共享裁决核决定。
                punique = signals["parent_unique"]
                cunique = signals["child_unique"]
                # DR-037 接线:子键唯一而父键不唯一 → 方向反了(真方向 pt→t)。
                # 抑制这条反向边、且不污染 seen——让正向在处理多侧表(pt)的该列时自然发现。
                if ov >= 60 and not self_ref and dao_core.should_reverse(cunique, punique):
                    continue
                name_supported = dao_core.name_ok(c, pt, pk, child_table=t)
                verdict = dao_core.classify(overlap=ov, parent_unique=punique,
                                            name_ok=name_supported,
                                            child_distinct=signals["child_distinct"],
                                            min_distinct=1, exclude_pk_child=False)
                st = verdict["status"]
                if st == "drop": continue
                conflict = (declared.get((t,c)) and pt not in declared[(t,c)])
                own_key = not self_ref and punique and dao_core.own_key_coincidence(c, pk_of[t])
                if conflict or own_key:
                    st = "candidate"
                    reason = ("该列已有其他声明目标" if conflict else
                              "两侧均为独立同名主键" if c == pk else "子键是本表自己的主键")   # DR-215
                    note = f"{reason}，取值重叠不足以认定业务关系，待人工复核"
                    ev = {"child_key":c,"parent_key":pk,"overlap":round(ov,1),"source":"key_overlap",
                          "identity_conflict":reason}
                elif verdict.get("name_mismatch"):
                    note = (f"{c}→{pt}.{pk} 重叠{ov:.0f}% 但键名词根不一致"
                            f"({key_stem(c)}≠{key_stem(pk)}),疑为自增键值域巧合,送审")
                    ev = {"child_key": c, "parent_key": pk, "overlap": round(ov, 1),
                          "source": "key_overlap", "name_mismatch": True}
                elif st == "verified":
                    note = f"{c}→{pt}.{pk} 重叠{ov:.0f}%·父键唯一"
                    ev = {"child_key": c, "parent_key": pk, "overlap": round(ov, 1), "source": "key_overlap"}
                else:   # 弱重叠 candidate
                    note = "弱重叠,送审"
                    ev = {"child_key": c, "parent_key": pk, "overlap": round(ov, 1), "source": "key_overlap"}
                ev.update(signals)
                ev.update({"parent_unique": bool(punique), "child_unique": cunique,
                           "name_ok": bool(name_supported), "theta": dao_core.MIN_OVERLAP,
                           "direction": ("self" if self_ref else
                                         ("ambiguous" if cunique and punique else "child_to_parent")),
                           "decision": ev.get("identity_conflict", verdict["reason"])})
                link = {"source_concept": t, "target_concept": pt, "verb": "关联",
                        "status": st, "evidence_status": st,
                        "semantic": "not_reviewed", "semantic_status": "not_reviewed",
                        "overlap": round(ov, 1), "note": note, "evidence": ev,
                        "founded_relation": "", "grounding_iri": "", "grounding_status": "unmapped",
                        "grounding_reason": _KEY_OVERLAP_REASON, "temporal": ""}
                if self_ref:                                # DR-036:有意的层级自引用,语义化并标记
                    link["verb"] = "上级"
                    link["self_ref"] = True
                    ev["self_ref"] = True
                links.append(link)
                seen.add((t, pt)); seen.add((pt, t))
    print(f"[quick_build] 基础关系 {len(links)} 条 "
          f"(verified {sum(1 for l in links if l['status']=='verified')})", flush=True)
    con.close()
    con = None

    ir = {"scenario": {"name": name, "style": "quick_build(数据驱动)",
                       "object_count": len(objects), "relation_count": len(links),
                       "out_of_scope_references": excluded, "query_errors": list(query_errors)},
          "objects": objects, "relations": links}
    if action_types:
        if isinstance(action_types, (str, os.PathLike)):
            try:
                # 带 BOM 的登记文件照常读取,否则会被当成坏档而丢掉全部已登记动作。
                with open(action_types, encoding="utf-8-sig") as fp:
                    action_types = json.load(fp)
            except (OSError, ValueError, TypeError):
                # 与服务端 load_action_types 同一规则:缺档/坏档=无已登记动作。
                # 全新 workdir 没有该文件——此前直接 FileNotFoundError 让整轮
                # 构建崩掉,LLM 超时回退路径无产物。
                action_types = []
        action_ontology.project_registered_actions(ir, action_types, bound_only=bool(tables))
    print(f"[quick_build] 最终对象 {len(ir['objects'])} 个 · 关系 {len(ir['relations'])} 条 · "
          f"动作 {ir['scenario'].get('action_count', 0)} 个", flush=True)
    if metrics is not None:
        register_metrics(ir, db, metrics)
    if source is not None:
        if not isinstance(source, dict) or not isinstance(source.get('id'), str):
            raise ValueError('source 须包含登记的数据源 id')
        ir['build_manifest'] = {'source': {'id': source['id'], 'name': str(source.get('name') or source['id'])}}
    import data_governance, governance_model
    registry=data_governance.Registry(os.path.dirname(os.path.abspath(out)),db)
    evidence=governance_model.evidence(registry.items(True),{t:[c for c,_ in cols] for t,cols in cols_of.items()})
    governance_model.attach(ir,evidence)
    ir["build_quality"] = build_quality.evaluate(ir)
    ir["gaps"] = ir["build_quality"]["gaps"]
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=os.path.dirname(os.path.abspath(out)),
                                         prefix=".quick_build-", suffix=".json", delete=False) as _fp:
            tmp = _fp.name
            json.dump(ir, _fp, ensure_ascii=False, indent=1, allow_nan=False)
        os.replace(tmp, out)
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
    print(f"[quick_build] 完成 → {out}", flush=True)
    return ir


def _declared_links(table, primary_keys):
    """The same exact SQLite checks are used by both build paths (DR-093)."""
    import declared_fk
    return declared_fk.collect(con, table, cols_of, primary_keys, _record_query_error)


def registered_source(db, workdir):
    """这个库文件是工作目录里的上传库,或在连接清单里登记过(如外部库的只读抽样)时,返回它的 {id, name},否则返回 None。

    图谱要写明来自哪个数据源,问数才会到那个库里取数;命令行没有给出时从清单里认,不按主库处理。"""
    if os.path.realpath(db) == os.path.realpath(os.path.join(workdir, "uploads.db")):
        return {"id": "uploads", "name": "上传数据库"}
    try:
        with open(os.path.join(workdir, "build_connections.json"), encoding="utf-8") as fp:
            conns = json.load(fp)
    except (OSError, ValueError):
        return None
    target = os.path.realpath(db)
    for conn in conns if isinstance(conns, list) else []:
        if (isinstance(conn, dict) and conn.get("kind") == "sqlite" and isinstance(conn.get("path"), str)
                and isinstance(conn.get("id"), str) and os.path.realpath(conn["path"]) == target):
            return {"id": conn["id"], "name": conn.get("name")}
    return None


if __name__ == "__main__":
    _metrics = None
    if "--metrics" in sys.argv:
        _at = sys.argv.index("--metrics")
        if _at + 1 >= len(sys.argv):
            print("[quick_build] 参数错误:--metrics 后须给出指标定义文件", file=sys.stderr); sys.exit(2)
        try:
            with open(sys.argv[_at + 1], encoding="utf-8") as _fp:
                _metrics = json.load(_fp)
        except (OSError, ValueError) as e:
            print(f"[quick_build] 参数错误:无法读取指标定义文件:{e}", file=sys.stderr); sys.exit(2)
        del sys.argv[_at:_at + 2]
    if len(sys.argv) < 4:
        print(__doc__.splitlines()[0], file=sys.stderr); sys.exit(2)
    try:
        _tables = json.loads(sys.argv[5]) if len(sys.argv) > 5 and sys.argv[5] else None
        if _tables is not None and not (isinstance(_tables, list) and all(isinstance(t, str) for t in _tables)):
            raise ValueError("本轮表清单须为表名字符串组成的 JSON 列表")
        _source = json.loads(sys.argv[6]) if len(sys.argv) > 6 and sys.argv[6] else None
        if _source is None:
            _source = registered_source(sys.argv[1], os.path.dirname(os.path.abspath(sys.argv[2])))
        build(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else None, _tables, _source,
              _metrics)
    except ValueError as e:            # 路径检查不过:给一行清楚的原因,不抛裸栈
        print(f"[quick_build] 参数错误:{e}", file=sys.stderr); sys.exit(2)
    except _WalReadonlyError as e:
        print(f"[quick_build] 错误:{e}", file=sys.stderr); sys.exit(1)
