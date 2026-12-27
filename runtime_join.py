#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""连接键运行时核验(DR-217)。

问数时 SQL 里的连接键不在本体强关系上,不直接拒绝,而是在当前数据源上只读核验:
库里声明的外键(组合外键须各列写全,父键不能有重复)直接通过;否则要求取值类型一致、一侧唯一(父键)、子侧取值大多落在父侧、
且有足够多的取值能对上。两侧都是从小整数起的稠密编号时,包含关系几乎必然成立
(两张表各自的自增 id),此时还要求子键名与父表名或父键名有词元关联。
通过的连接只放行本次查询,并登记为待评审的候选关系,不写成已核实关系。
"""
import contextlib
import contextvars
import json
import os
import re
import sqlite3
import threading
import time

import join_lineage
from data_catalog import key_enforced

MIN_CONTAINMENT = 0.9          # 子侧不同取值落在父侧的比例下限(孤儿率 ≤ 10%)
MIN_MATCHED = 2                # 至少这么多个不同取值能对上,单个取值重合不算证据
MIN_DOMAIN = 10                # 没有父表的共享编码至少要有这么多个不同取值,状态、类别这类短码不算
SAME_NAME_OVERLAP = 0.5         # 列名完全相同的共享编码,取值重合的比例下限
MAX_HUBS = 8                   # 找共同父键时最多核验这么多个候选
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


def _declared_key(con, ta, cols_a, tb, cols_b, repeated=False):
    """库里声明了恰好由这几对列组成的外键:返回 (子表, (子列…), 父表, (父列…)),否则 None。
    组合外键只写出其中几列不算:少写的列会让每一行连上多行(DR-227)。父键有重复时也不算,交给数据核验;repeated=True 时只找父键有重复的。"""
    for child, ccols, parent, pcols in ((ta, cols_a, tb, cols_b), (tb, cols_b, ta, cols_a)):
        wanted = {(c.lower(), p.lower()) for c, p in zip(ccols, pcols)}
        groups: dict = {}
        for r in con.execute(f"PRAGMA foreign_key_list({_q(child)})").fetchall():
            if str(r[2]).lower() == parent.lower():
                groups.setdefault(r[0], []).append(r)
        for rows in groups.values():
            rows.sort(key=lambda r: r[1])
            froms, tos = [str(r[3]) for r in rows], [r[4] for r in rows]
            if None in tos:                              # 没写父列时引用的是父表主键
                tos = [r[1] for r in sorted(con.execute(f"PRAGMA table_info({_q(parent)})"), key=lambda r: r[5]) if r[5]]
            if len(tos) == len(froms) and {(c.lower(), p.lower()) for c, p in zip(froms, tos)} == wanted \
                    and _repeated(con, parent, tos) == repeated:
                return child, tuple(froms), parent, tuple(tos)
    return None


def declared_repeated(db, ta, ca, tb, cb):
    """库里声明了这对列的单列外键,但父键在当前数据里有重复。组合外键只写其中一列不算。"""
    return bool(_cached(db, ("declared", ta.lower(), ca.lower(), tb.lower(), cb.lower()),
                        lambda con: {"ok": _declared_key(con, ta, (ca,), tb, (cb,), repeated=True) is not None}).get("ok"))


def _repeated(con, table, cols):
    """这组列在当前数据里有重复。有主键或唯一约束时不用扫描。"""
    if key_enforced(con, table, cols):
        return False
    filled = " AND ".join(f"{_q(c)} IS NOT NULL" for c in cols)
    return con.execute(f"SELECT 1 FROM {_q(table)} WHERE {filled} GROUP BY {', '.join(_q(c) for c in cols)} "
                       "HAVING COUNT(*) > 1 LIMIT 1").fetchone() is not None


def _declared(con, ta, ca, tb, cb):
    """库里声明了这对列的单列外键:返回 (子表, 子列, 父表, 父列),否则 None。"""
    fk = _declared_key(con, ta, (ca,), tb, (cb,))
    return (fk[0], fk[1][0], fk[2], fk[3][0]) if fk else None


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
        # DR-231 两侧各自唯一、名称相关,又有足够多的取值能对上:是同一套编码各自收录了一部分,一对一,不会重复计数
        if (ua and ub and rate >= SAME_NAME_OVERLAP and hit >= MIN_DOMAIN and (name_related(ccol, parent, pcol) or name_related(pcol, child, ccol))
                and not _dense_small_ints(con, parent, pcol) and not _dense_small_ints(con, child, ccol)):
            return {"ok": True, "how": "one_to_one", "child": (child, ccol), "parent": (parent, pcol),
                    "containment": round(rate, 3), "matched": hit}
        return {"ok": False, "reason": f"{child}.{ccol} 的取值只有 {rate:.0%} 能在 {parent}.{pcol} 中找到"}
    if ka == "number" and _dense_small_ints(con, parent, pcol) and not name_related(ccol, parent, pcol):
        return {"ok": False, "reason": (f"{parent}.{pcol} 是从小整数起的连续编号,{child}.{ccol} 的取值落在其中"
                                        f"可能只是编号碰撞,且键名与 {parent} 无关")}
    return {"ok": True, "how": "data", "child": (child, ccol), "parent": (parent, pcol),
            "containment": round(rate, 3), "matched": hit}


def check_pair(db, ta, ca, tb, cb):
    """核验一对连接键 → {"ok", "reason"|("how","child","parent",...)}。只读、有时间上限、按库文件版本缓存。"""
    return _cached(db, (ta.lower(), ca.lower(), tb.lower(), cb.lower()), lambda con: _check(con, ta, ca, tb, cb))


def _tuple_unique(con, table, cols):
    nn = " AND ".join(f"{_q(c)} IS NOT NULL" for c in cols)
    sel = ", ".join(_q(c) for c in cols)
    total = con.execute(f"SELECT COUNT(*) FROM {_q(table)} WHERE {nn}").fetchone()[0]
    distinct = con.execute(f"SELECT COUNT(*) FROM (SELECT DISTINCT {sel} FROM {_q(table)} WHERE {nn})").fetchone()[0]
    return bool(total) and total == distinct


def _check_composite(con, ta, cols_a, tb, cols_b):
    fk = _declared_key(con, ta, cols_a, tb, cols_b)
    if fk:
        return {"ok": True, "how": "declared_fk", "child": fk[:2], "parent": fk[2:]}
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
    return _cached(db, (ta.lower(), tuple(c.lower() for c in cols_a), tb.lower(), tuple(c.lower() for c in cols_b)),
                   lambda con: _check_composite(con, ta, list(cols_a), tb, list(cols_b)))


def _overlap(con, ta, ca, tb, cb, need=MIN_CONTAINMENT):
    if _kind(con, ta, ca) is None or _kind(con, ta, ca) != _kind(con, tb, cb):
        return {"ok": False}
    for x in ((ta, ca, tb, cb), (tb, cb, ta, ca)):
        n, hit = _containment(con, *x)
        if n and hit >= min(MIN_MATCHED, n) and hit / n >= need:
            return {"ok": True}
    return {"ok": False}


def overlaps(db, ta, ca, tb, cb):
    """两列取值类型一致,且一侧的取值大多出现在另一侧。只用来判断已有关联依据的两张表之间附加的等值条件。"""
    return bool(_cached(db, ("overlap", ta.lower(), ca.lower(), tb.lower(), cb.lower()),
                        lambda con: _overlap(con, ta, ca, tb, cb)).get("ok"))


def _cached(db, key, fn):
    """只读、限时、按库文件版本缓存地执行一次核验。"""
    try:
        key = (str(db), os.path.getmtime(db), *key)
    except (OSError, TypeError):
        return {"ok": False, "reason": "数据源不可读,无法核验连接键"}
    with _LOCK:
        if key in _CACHE:
            return _CACHE[key]
    deadline = time.monotonic() + TIME_LIMIT
    try:
        with contextlib.closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1)) as con:
            con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
            res = fn(con)
    except sqlite3.Error:
        res = {"ok": False, "reason": "核验超时或出错,未放行"}
    with _LOCK:
        if len(_CACHE) > 4096:
            _CACHE.clear()
        _CACHE[key] = res
    return res


def drop_redundant_companions(pairs, companions, db):
    """登记的是复合键,但其中写出的那一列在当前数据里已经能唯一确定父行时,其余列是多余的,不再要求写全(DR-221)。"""
    if not enabled() or not db:
        return
    for ta, ca, tb, cb in pairs:
        if (ta, ca, tb, cb) in companions and check_pair(db, ta, ca, tb, cb).get("ok"):
            companions.pop((ta, ca, tb, cb), None)
            companions.pop((tb, cb, ta, ca), None)


def _shared_parent(ta, ca, tb, cb, relkeys, parents, db, known_tables, columns, companions):
    """两列都指向同一个父键(同一种对象的编号)时可以互相关联(DR-221)。

    先看已核实的关系;只有一侧有登记时,在数据上核验另一侧是否也指向那个父键;两侧都没有时,
    在范围内的表里找同名列做父键。返回 (父表, 父键, 依据),找不到返回 None。"""
    domains = join_lineage.key_domains(parents, skip=companions or ())
    left, right = domains.get((ta, ca), {(ta, ca)}), domains.get((tb, cb), {(tb, cb)})
    if left & right:
        return (*sorted(left & right)[0], "shared")
    known = [p for p in sorted(left | right) if p not in ((ta, ca), (tb, cb))]
    named = [(t, c) for t in sorted(known_tables) if t not in (ta, tb)
             for c in {ca, cb} if columns and c in {x.lower() for x in columns(t)}]
    for hub in (known + named)[:MAX_HUBS]:
        found = [side in ds or _points_to(check_pair(db, *key, *hub), hub)
                 for side, ds, key in ((hub, left, (ta, ca)), (hub, right, (tb, cb)))]
        if all(found):
            for key in ((ta, ca), (tb, cb)):
                relkeys.update({key + hub, hub + key})
                parents.setdefault(key + hub, hub[0])
            return (*hub, "data")
    if name_related(ca, tb, cb) or name_related(cb, ta, ca):
        if _cached(db, ("domain", ta.lower(), ca.lower(), tb.lower(), cb.lower()),
                   lambda con: _same_domain(con, ta, ca, tb, cb)).get("ok"):
            return ("", "", "domain")
    return None


def _same_domain(con, ta, ca, tb, cb):
    """库里没有父表的共享编码:取值域一致、取值足够多,且不是从小整数起的连续编号(那只是各自的序号)。"""
    for t, c in ((ta, ca), (tb, cb)):
        n = con.execute(f"SELECT COUNT(*) FROM (SELECT DISTINCT {_q(c)} FROM {_q(t)} LIMIT {MIN_DOMAIN})").fetchone()[0]
        if n < MIN_DOMAIN or _dense_small_ints(con, t, c):
            return {"ok": False}
    # 列名完全相同时,两个独立来源的编码能对上一半已不可能是巧合;其余是孤儿值,不影响含义
    return _overlap(con, ta, ca, tb, cb, SAME_NAME_OVERLAP if ca.lower() == cb.lower() else MIN_CONTAINMENT)


def _points_to(res, hub):
    return bool(res.get("ok")) and res["how"] != "one_to_one" and tuple(x.lower() for x in res["parent"]) == hub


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


def augment(pairs, relkeys, parents, db, known_tables, companions=None, columns=None):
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
            if declared_repeated(db, ta, ca, tb, cb):
                # 声明过的关联有依据,只是父键不唯一:放行连接,不登记父子方向,重复计数检查按多对多处理(DR-227)
                relkeys.update({(ta, ca, tb, cb), (tb, cb, ta, ca)})
                added.append({"child": f"{ta}.{ca}", "parent": f"{tb}.{cb}", "how": "declared_repeated"})
                continue
            hub = ta != tb and _shared_parent(ta, ca, tb, cb, relkeys, parents, db, known_tables, columns, companions)
            if hub:
                relkeys.update({(ta, ca, tb, cb), (tb, cb, ta, ca)})
                added.append({"child": f"{ta}.{ca}", "parent": f"{tb}.{cb}", "how": "shared_parent",
                              "via": f"{hub[0]}.{hub[1]}"} if hub[0] else
                             {"child": f"{ta}.{ca}", "parent": f"{tb}.{cb}", "how": "shared_domain"})
                continue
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
                      "how": res["how"], **({"containment": res["containment"]} if "containment" in res else {})})
    if added:
        rec = RECORDED.get()
        if rec is not None:
            rec.extend(e for e in added if e not in rec)
    return added


def describe(entries):
    parts = []
    for e in entries:
        if e["how"] == "shared_parent":
            parts.append(f"{e['child']} 与 {e['parent']}(都指向 {e['via']})")
            continue
        if e["how"] == "shared_domain":
            parts.append(f"{e['child']} 与 {e['parent']}(列名相关、取值域一致,多对多)")
            continue
        if e["how"] == "declared_repeated":
            parts.append(f"{e['child']} 与 {e['parent']}(库里声明的外键,被引用的列有重复值,按多对多处理)")
            continue
        if e["how"] == "one_to_one":
            parts.append(f"{e['child']} 与 {e['parent']}(两侧各自唯一,{e['containment']:.0%} 的取值能对上,其余不会出现在结果里)")
            continue
        how = "库里声明的外键" if e["how"] == "declared_fk" else f"取值包含 {e.get('containment', 0):.0%}、父键唯一"
        parts.append(f"{e['child']} → {e['parent']}({how})")
    return "运行时核验的连接 · " + ";".join(parts) + "。该连接未经评审,已登记为候选关系"


def partial_note(entries, sqls, english=False):
    """答案里写明只有一部分取值能对上的连接。只写最终查询里两张表都用到的。"""
    parts = []
    for e in entries:
        tables = [e[k].rsplit(".", 1)[0] for k in ("child", "parent")]
        if any(all(re.search(r"(?<![A-Za-z0-9_])" + re.escape(t) + r"(?![A-Za-z0-9_])", s or "", re.I) for t in tables) for s in sqls):
            parts.append(f"{e['containment']:.0%} of the distinct values in {e['child']} match {e['parent']}" if english
                         else f"{e['child']} 的不同取值有 {e['containment']:.0%} 能在 {e['parent']} 中对上")
    if not parts:
        return ""
    return ("[Join coverage] " + "; ".join(parts) + ". Rows without a match may be missing from the result." if english
            else "【关联范围】" + "；".join(parts) + "。对不上的记录可能不在结果里。")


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
