#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""连接键运行时核验(DR-217)。

问数时 SQL 里的连接键不在本体强关系上,不直接拒绝,而是在当前数据源上只读核验:
库里声明的外键直接通过;否则要求取值类型一致、一侧唯一(父键)、子侧取值大多落在父侧、
且有足够多的取值能对上。两侧都是从小整数起的稠密编号时,包含关系几乎必然成立
(两张表各自的自增 id),此时还要求子键名与父表名或父键名有词元关联。
通过的连接只放行本次查询,并登记为待评审的候选关系,不写成已核实关系。
"""
import contextvars
import json
import os
import re
import sqlite3
import threading
import time

MIN_CONTAINMENT = 0.9          # 子侧不同取值落在父侧的比例下限(孤儿率 ≤ 10%)
MIN_MATCHED = 2                # 至少这么多个不同取值能对上,单个取值重合不算证据
SAMPLE_LIMIT = 5000            # 子侧最多取这么多个不同取值做包含检查
TIME_LIMIT = float(os.environ.get("DATAMIND_RUNTIME_JOIN_SECONDS") or 2.0)

_CACHE: dict = {}
_LOCK = threading.Lock()
# 本次校验放行的连接:[{child, parent, how, containment, ...}];调用方在校验前 reset,通过后读取
RECORDED: contextvars.ContextVar = contextvars.ContextVar("runtime_join_recorded", default=None)


def enabled():
    return (os.environ.get("DATAMIND_RUNTIME_JOIN") or "1").strip() not in ("0", "false", "off", "no")


def reset():
    RECORDED.set([])


def recorded():
    return list(RECORDED.get() or [])


def _q(name):
    return '"' + str(name).replace('"', '""') + '"'


def _tokens(name):
    """标识符拆成词元:驼峰、下划线都拆开,去掉 id/no/code/key 这类键后缀,复数还原为单数。"""
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(name)).lower()
    out = []
    for t in re.split(r"[^a-z0-9]+", snake):
        if len(t) < 3 or t in ("id", "ids", "key", "code", "num", "no"):
            continue
        out.append(t)
        if len(t) > 4 and t.endswith("ies"):
            out.append(t[:-3] + "y")
        elif len(t) > 3 and t.endswith("s") and not t.endswith(("ss", "us", "is")):
            out.append(t[:-1])
    return out


def name_related(child_col, parent_table, parent_col):
    """子键名与父表名、父键名是否有词元关联(hero_id → superhero.id、setCode → sets.code)。"""
    ck = re.sub(r"[^a-z0-9]", "", str(child_col).lower())
    if ck in ("id", "rowid"):
        return False
    pt = re.sub(r"[^a-z0-9]", "", str(parent_table).lower())
    pc = re.sub(r"[^a-z0-9]", "", str(parent_col).lower())
    if pc not in ("id", "rowid", "") and ck == pc:
        return True
    ctoks = _tokens(child_col)
    ptoks = _tokens(parent_table) + _tokens(parent_col)
    return any(t in pt or (pc and t in pc) for t in ctoks) or any(t in ck for t in ptoks)


def _declared(con, ta, ca, tb, cb):
    """库里声明了这对列的外键:返回 (子表, 子列, 父表, 父列),否则 None。"""
    for child, ccol, parent, pcol in ((ta, ca, tb, cb), (tb, cb, ta, ca)):
        try:
            rows = con.execute(f"PRAGMA foreign_key_list({_q(child)})").fetchall()
        except sqlite3.Error:
            continue
        for r in rows:
            ref_table, from_col, to_col = str(r[2]), str(r[3]), r[4]
            if ref_table.lower() == parent.lower() and from_col.lower() == ccol.lower() and (
                    to_col is None or str(to_col).lower() == pcol.lower()):
                return child, ccol, parent, pcol
    return None


def _kind(con, table, col):
    """列里非空取值的主要类型:integer / real / text;混杂或为空时返回 None。"""
    rows = con.execute(f"SELECT typeof({_q(col)}), COUNT(*) FROM (SELECT {_q(col)} FROM {_q(table)} "
                       f"WHERE {_q(col)} IS NOT NULL LIMIT {SAMPLE_LIMIT}) GROUP BY 1").fetchall()
    total = sum(n for _t, n in rows)
    if not total:
        return None
    t, n = max(rows, key=lambda x: x[1])
    if n < 0.95 * total:
        return None
    return "number" if t in ("integer", "real") else t


def _unique(con, table, col):
    r = con.execute(f"SELECT COUNT({_q(col)}), COUNT(DISTINCT {_q(col)}) FROM {_q(table)}").fetchone()
    return bool(r and r[0] and r[0] == r[1])


def _containment(con, ct, ck, pt, pk):
    # IN (子查询) 会先把父键物化成临时索引;逐值 EXISTS 在没有索引的大表上是 O(子×父),几万行就超时
    r = con.execute(
        f"SELECT COUNT(*), SUM(CASE WHEN c.v IN (SELECT {_q(pk)} FROM {_q(pt)}) THEN 1 ELSE 0 END) "
        f"FROM (SELECT DISTINCT {_q(ck)} AS v FROM {_q(ct)} WHERE {_q(ck)} IS NOT NULL AND {_q(ck)} <> '' "
        f"LIMIT {SAMPLE_LIMIT}) c").fetchone()
    return (r[0] or 0), (r[1] or 0)


def _dense_small_ints(con, table, col):
    """父键是从小整数起的稠密编号(典型的自增 id):最小值很小,最大值不超过行数的两倍。"""
    r = con.execute(f"SELECT MIN({_q(col)}), MAX({_q(col)}), COUNT(*) FROM {_q(table)} "
                    f"WHERE typeof({_q(col)}) = 'integer'").fetchone()
    if not r or r[2] in (None, 0) or r[0] is None:
        return False
    return r[0] >= 0 and r[0] <= 10 and r[1] <= 2 * r[2] + 10


def _check(con, ta, ca, tb, cb):
    if ta.lower() == tb.lower() and ca.lower() == cb.lower():
        return {"ok": False, "reason": "两侧是同一列"}
    fk = _declared(con, ta, ca, tb, cb)
    if fk:
        return {"ok": True, "how": "declared_fk", "child": fk[:2], "parent": fk[2:]}
    ka, kb = _kind(con, ta, ca), _kind(con, tb, cb)
    if ka is None or kb is None or ka != kb:
        return {"ok": False, "reason": f"{ta}.{ca} 与 {tb}.{cb} 取值类型不一致或为空"}
    ua, ub = _unique(con, ta, ca), _unique(con, tb, cb)
    if not (ua or ub):
        return {"ok": False, "reason": f"{ta}.{ca} 与 {tb}.{cb} 两侧取值都不唯一,按这对键连接会成为多对多"}
    best = None
    for child, ccol, parent, pcol, ok_parent in ((ta, ca, tb, cb, ub), (tb, cb, ta, ca, ua)):
        if not ok_parent:
            continue
        n, hit = _containment(con, child, ccol, parent, pcol)
        if n and (best is None or hit / n > best[4] / max(best[5], 1)):
            best = (child, ccol, parent, pcol, hit, n)
    if best is None:
        return {"ok": False, "reason": f"{ta}.{ca} 与 {tb}.{cb} 没有可比对的取值"}
    child, ccol, parent, pcol, hit, n = best
    rate = hit / n
    if hit < min(MIN_MATCHED, n) or n < 1:
        return {"ok": False, "reason": f"{child}.{ccol} 只有 {hit} 个取值能在 {parent}.{pcol} 中找到"}
    if rate < MIN_CONTAINMENT:
        return {"ok": False, "reason": f"{child}.{ccol} 的取值只有 {rate:.0%} 能在 {parent}.{pcol} 中找到"}
    if ka == "number" and _dense_small_ints(con, parent, pcol) and not name_related(ccol, parent, pcol):
        return {"ok": False, "reason": (f"{parent}.{pcol} 是从小整数起的连续编号,{child}.{ccol} 的取值落在其中"
                                        f"可能只是编号碰撞,且键名与 {parent} 无关")}
    return {"ok": True, "how": "data", "child": (child, ccol), "parent": (parent, pcol),
            "containment": round(rate, 3), "matched": hit}


def check_pair(db, ta, ca, tb, cb):
    """核验一对连接键 → {"ok", "reason"|("how","child","parent",...)}。只读、有时间上限、按库文件版本缓存。"""
    try:
        mtime = os.path.getmtime(db)
    except (OSError, TypeError):
        return {"ok": False, "reason": "数据源不可读,无法核验连接键"}
    key = (str(db), mtime, ta.lower(), ca.lower(), tb.lower(), cb.lower())
    with _LOCK:
        if key in _CACHE:
            return _CACHE[key]
    deadline = time.monotonic() + TIME_LIMIT
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1)
        try:
            con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
            res = _check(con, ta, ca, tb, cb)
        finally:
            con.close()
    except sqlite3.Error:
        res = {"ok": False, "reason": f"{ta}.{ca}={tb}.{cb} 核验超时或出错,未放行"}
    with _LOCK:
        if len(_CACHE) > 4096:
            _CACHE.clear()
        _CACHE[key] = res
    return res


def _tuple_unique(con, table, cols):
    nn = " AND ".join(f"{_q(c)} IS NOT NULL" for c in cols)
    sel = ", ".join(_q(c) for c in cols)
    total = con.execute(f"SELECT COUNT(*) FROM {_q(table)} WHERE {nn}").fetchone()[0]
    distinct = con.execute(f"SELECT COUNT(*) FROM (SELECT DISTINCT {sel} FROM {_q(table)} WHERE {nn})").fetchone()[0]
    return bool(total) and total == distinct


def _check_composite(con, ta, cols_a, tb, cols_b):
    for ca, cb in zip(cols_a, cols_b):
        ka, kb = _kind(con, ta, ca), _kind(con, tb, cb)
        if ka is None or ka != kb:
            return {"ok": False, "reason": f"{ta}.{ca} 与 {tb}.{cb} 取值类型不一致或为空"}
    best = None
    for child, ccols, parent, pcols in ((ta, cols_a, tb, cols_b), (tb, cols_b, ta, cols_a)):
        if not _tuple_unique(con, parent, pcols):
            continue
        nn = " AND ".join(f"{_q(c)} IS NOT NULL" for c in ccols)
        vs = ", ".join(f"{_q(c)} AS v{i}" for i, c in enumerate(ccols))
        tup = ", ".join(f"c.v{i}" for i in range(len(ccols)))
        r = con.execute(f"SELECT COUNT(*), SUM(CASE WHEN ({tup}) IN (SELECT {', '.join(_q(c) for c in pcols)} FROM {_q(parent)}) "
                        f"THEN 1 ELSE 0 END) FROM (SELECT DISTINCT {vs} FROM {_q(child)} WHERE {nn} LIMIT {SAMPLE_LIMIT}) c").fetchone()
        n, hit = r[0] or 0, r[1] or 0
        if n and (best is None or hit / n > best[4] / max(best[5], 1)):
            best = (child, ccols, parent, pcols, hit, n)
    if best is None:
        return {"ok": False, "reason": f"{ta} 与 {tb} 按 {len(cols_a)} 列组合连接,两侧组合都不唯一,会成为多对多"}
    child, ccols, parent, pcols, hit, n = best
    if hit < min(MIN_MATCHED, n) or hit / n < MIN_CONTAINMENT:
        return {"ok": False, "reason": f"{child} 的组合键只有 {hit / n:.0%} 能在 {parent} 中找到"}
    for cc, pc in zip(ccols, pcols):
        if (_kind(con, parent, pc) == "number" and _dense_small_ints(con, parent, pc)
                and cc.lower() != pc.lower() and not name_related(cc, parent, pc)):
            return {"ok": False, "reason": f"{child}.{cc} → {parent}.{pc} 可能只是编号碰撞,且键名与 {parent} 无关"}
    return {"ok": True, "how": "data", "child": (child, tuple(ccols)), "parent": (parent, tuple(pcols)),
            "containment": round(hit / n, 3), "matched": hit}


def check_composite(db, ta, cols_a, tb, cols_b):
    """组合键(多列同时相等)的运行时核验:与单列相同的规则,按列组合判断唯一和包含。"""
    try:
        mtime = os.path.getmtime(db)
    except (OSError, TypeError):
        return {"ok": False, "reason": "数据源不可读,无法核验连接键"}
    key = (str(db), mtime, ta.lower(), tuple(c.lower() for c in cols_a), tb.lower(), tuple(c.lower() for c in cols_b))
    with _LOCK:
        if key in _CACHE:
            return _CACHE[key]
    deadline = time.monotonic() + TIME_LIMIT
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1)
        try:
            con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
            res = _check_composite(con, ta, list(cols_a), tb, list(cols_b))
        finally:
            con.close()
    except sqlite3.Error:
        res = {"ok": False, "reason": f"{ta} 与 {tb} 的组合键核验超时或出错,未放行"}
    with _LOCK:
        _CACHE[key] = res
    return res


def sql_pairs(parsed):
    """从 sql_structure.analyze 的结果取连接键对 (表a, 列a, 表b, 列b);USING 列按两侧同名。"""
    out = []
    for pr in (parsed or {}).get("pairs") or []:
        if pr["ta"] != pr["tb"] or pr["ca"] != pr["cb"]:
            out.append((pr["ta"], pr["ca"], pr["tb"], pr["cb"]))
    for u in (parsed or {}).get("usings") or []:
        for _al, etab in u["earlier"]:
            out += [(u["table"], c, etab, c) for c in (u["cols"] or [])]
    return [p for p in dict.fromkeys(out) if not (p[0].startswith("up.") or p[2].startswith("up."))]


def augment(pairs, relkeys, parents, db, known_tables, companions=None):
    """把运行时核验通过的键对加进 relkeys / parents(只影响本次校验),并记录下来。
    同一对表之间有多个键对、逐列核验不过时,按组合键核验;通过后各列都放行,并要求连接时写全这组列。"""
    if not enabled() or not db:
        return []
    added = []
    failed: dict = {}
    for ta, ca, tb, cb in pairs:
        if (ta, ca, tb, cb) in relkeys or ta not in known_tables or tb not in known_tables:
            continue
        res = check_pair(db, ta, ca, tb, cb)
        if not res.get("ok"):
            failed.setdefault((ta, tb), []).append((ca, cb))
            continue
        (ct, ck), (pt, pk) = res["child"], res["parent"]
        child, parent = (ct.lower(), ck.lower()), (pt.lower(), pk.lower())
        relkeys.add(child + parent)
        relkeys.add(parent + child)
        parents[child + parent] = parent[0]
        entry = {"child": f"{child[0]}.{child[1]}", "parent": f"{parent[0]}.{parent[1]}", "how": res["how"]}
        if "containment" in res:
            entry["containment"] = res["containment"]
        added.append(entry)
    for (ta, tb), cols in failed.items():
        if len(cols) < 2:
            continue
        res = check_composite(db, ta, [a for a, _b in cols], tb, [b for _a, b in cols])
        if not res.get("ok"):
            continue
        (ct, ccols), (pt, pcols) = res["child"], res["parent"]
        ct, pt = ct.lower(), pt.lower()
        group = tuple(zip([c.lower() for c in ccols], [c.lower() for c in pcols]))
        for cc, pc in group:
            relkeys.add((ct, cc, pt, pc))
            relkeys.add((pt, pc, ct, cc))
            parents[(ct, cc, pt, pc)] = pt
            if companions is not None:
                companions.setdefault((ct, cc, pt, pc), set()).add(group)
                companions.setdefault((pt, pc, ct, cc), set()).add(tuple((y, x) for x, y in group))
        added.append({"child": f"{ct}.({', '.join(c for c, _p in group)})", "parent": f"{pt}.({', '.join(p for _c, p in group)})",
                      "how": res["how"], "containment": res["containment"]})
    if added:
        rec = RECORDED.get()
        if rec is not None:
            rec.extend(e for e in added if e not in rec)
    return added


def describe(entries):
    parts = []
    for e in entries:
        how = "库里声明的外键" if e["how"] == "declared_fk" else f"取值包含 {e.get('containment', 0):.0%}、父键唯一"
        parts.append(f"{e['child']} → {e['parent']}({how})")
    return "运行时核验的连接 · " + ";".join(parts) + "。该连接未经评审,已登记为候选关系"


def log_candidates(entries, graphs, workdir):
    """放行的连接追加到工作目录 runtime_join_candidates.jsonl,供评审时补成关系;写失败不影响问数。"""
    if not entries or not workdir:
        return
    try:
        with open(os.path.join(workdir, "runtime_join_candidates.jsonl"), "a", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps({"ts": round(time.time()), "graphs": list(graphs or []), **e}, ensure_ascii=False) + "\n")
    except OSError:
        pass
