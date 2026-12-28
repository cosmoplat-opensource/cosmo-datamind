# -*- coding: utf-8 -*-
"""连接被拦下后,给模型的修改依据(DR-235)。

拦截原因里常常只有查询内部的别名,模型不知道是哪两列、为什么不行、可以改用什么。
这里把别名还原成原始的表和列,逐对写明数据核对的结果,再列出当前数据中确实可用的关联键,
以及一侧自己就有、不必关联就能取到的列。全部由结构和数据得出;不写入任何取值。
"""
import time

from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import traverse_scope

import join_lineage
import query_evidence
import runtime_join

MAX_PAIRS = 6            # 最多说明几对列
MAX_CANDIDATES = 12      # 每两张表最多核对几对候选列
TIME_LIMIT = 8.0


def _keys(block, columns):
    """查询块里各个等值关联条件 → [((表, 列), (表, 列))];没有写关联条件的来源另外列出。"""
    node = block.expression
    sources = {k.lower(): v for k, (_, v) in block.selected_sources.items()}
    pairs, linked = [], set()
    conditions = [*query_evidence._predicates(node)]
    for join in node.args.get("joins") or []:
        conditions += list(query_evidence._parts(join.args["on"])) if join.args.get("on") else []
        linked |= set(sources) if join.args.get("using") else set()
    for part in conditions:
        if not isinstance(part, exp.EQ) or not all(isinstance(c, exp.Column) for c in (part.this, part.expression)):
            continue
        a, b = (join_lineage._owner(block, c, columns, 0) for c in (part.this, part.expression))
        if a is None or b is None or a == b or a not in sources or b not in sources:
            continue
        linked |= {a, b}
        for left in join_lineage.origins(sources[a], part.this.name.lower(), columns):
            for right in join_lineage.origins(sources[b], part.expression.name.lower(), columns):
                if left != right:
                    pairs.append((left, right))
    return pairs, sorted(set(sources) - linked) if len(sources) > 1 else []


def _candidates(ta, tb, columns):
    """两张表之间名称相关的列对,同名的在前。"""
    a, b = [c.lower() for c in columns(ta)], [c.lower() for c in columns(tb)]
    same = [(c, c) for c in a if c in set(b)]
    return (same + [(x, y) for x in a for y in b if x != y
                    and (runtime_join.name_related(x, tb, y) or runtime_join.name_related(y, ta, x))])[:MAX_CANDIDATES]


def _used_columns(tree, table, columns):
    names = {c.lower() for c in columns(table)}
    return {c.name.lower() for c in tree.find_all(exp.Column)} & names


def describe(sql, db, columns, verified=lambda pair: False, limit=TIME_LIMIT):
    """→ 说明文字的各行;解析不了或没有可说的时为空。
    columns(表) 返回列名;verified((表, 列, 表, 列)) 表示本体里已经核实过。"""
    stop = time.monotonic() + limit
    try:
        tree = join_lineage.name_derived_tables(query_evidence.parse(sql))
        blocks = [b for b in traverse_scope(tree) if isinstance(b.expression, exp.Select) and b.expression.args.get("joins")]
        found = [_keys(b, columns) for b in blocks]
    except (SqlglotError, ValueError, RecursionError, KeyError, IndexError):
        return []
    lines, tables = [], []
    for (ta, ca), (tb, cb) in dict.fromkeys(p for pairs, _alone in found for p in pairs):
        if len(lines) >= MAX_PAIRS or time.monotonic() > stop:
            break
        if verified((ta, ca, tb, cb)):
            continue
        res = runtime_join.check_pair(db, ta, ca, tb, cb)
        if not res.get("ok"):
            lines.append(f"- {ta}.{ca} = {tb}.{cb} 不能用:{res.get('reason') or '数据上得不到支持'}")
            if ta != tb and {ta, tb} not in tables:
                tables.append({ta, tb})
    for names in tables:
        if time.monotonic() > stop:
            break
        ta, tb = sorted(names)
        good = []
        for x, y in _candidates(ta, tb, columns):
            if time.monotonic() > stop or len(good) >= 3:
                break
            if verified((ta, x, tb, y)) or runtime_join.check_pair(db, ta, x, tb, y).get("ok"):
                good.append(f"{ta}.{x} = {tb}.{y}")
        lines.append(f"- {ta} 与 {tb} 在当前数据中可用的关联键:" + (";".join(good) if good else "没有找到"))
        for one, other in ((ta, tb), (tb, ta)):
            need = _used_columns(tree, other, columns)
            shared = sorted(need & {c.lower() for c in columns(one)})
            if shared:
                lines.append(f"- {one} 自己就有这些列,只用到它们时不必关联 {other}:{'、'.join(shared[:8])}")
    alone = sorted({name for _pairs, names in found for name in names})
    if alone and not lines:
        lines.append(f"- {'、'.join(alone[:4])} 与其他来源之间没有写出关联条件,每一行都会与对方的所有行组合。"
                     "有对应关系时写明关联键;互不相关的内容各自汇总成一行再并列")
    return lines
