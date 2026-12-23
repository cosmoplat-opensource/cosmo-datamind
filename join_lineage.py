# -*- coding: utf-8 -*-
"""联表校验用的两种推导(DR-221):一列的取值最终来自哪张表的哪一列,以及给定若干列时一个来源最多有几行。

子查询、CTE、并集、SELECT * 都按语法树逐层还原,不枚举写法。
- origins:列只是原样传递(改名、取最大最小、转换类型)时,取值仍属于原来的列;并集的每一支各给出一个来源。
- at_most_one:按函数依赖求闭包。已知的列能唯一确定某个来源的一行,这一行的列又能确定与它关联的来源,
  全部来源都被确定时,结果最多一行。
两者都只给出能证明的结论,证明不了时返回空集或 False。
"""
from sqlglot import exp
from sqlglot.optimizer.scope import Scope

import query_evidence

MAX_DEPTH = 24
_PASS = (exp.Paren, exp.Cast, exp.TryCast, exp.Min, exp.Max)     # 取值仍落在原列取值范围内的包装


def name_derived_tables(tree):
    """没有别名的子查询补上别名;否则同一层有两个时无法区分来源。"""
    for i, sub in enumerate(list(tree.find_all(exp.Subquery))):
        if isinstance(sub.parent, (exp.From, exp.Join)) and not sub.alias:
            sub.set("alias", exp.TableAlias(this=exp.to_identifier(f"_derived_{i}")))
    return tree


def _strip(node):
    while isinstance(node, _PASS) and not node.args.get("expressions"):
        node = node.this
    return node


def _inputs(scope):
    return {k.lower(): v for k, (_n, v) in scope.selected_sources.items()}


def _names(source, columns, depth):
    """来源有哪些列(小写,按出现顺序);不知道时返回 None。"""
    if isinstance(source, exp.Table):
        return [c.lower() for c in columns(query_evidence._table(source))] or None
    out = []
    for name, _expr, _scope in _outputs(source, columns, depth) or []:
        if name is None:
            return None
        out.append(name)
    return out or None


def _outputs(source, columns, depth):
    """子查询输出的列 → [(列名, 表达式, 所在作用域)];SELECT * 按来源展开,展开不了的记为 (None, 来源别名, 作用域)。"""
    if depth > MAX_DEPTH or not isinstance(source, Scope):
        return []
    if isinstance(source.expression, exp.SetOperation):
        return _outputs(source.union_scopes[0], columns, depth + 1) if source.union_scopes else []
    if not isinstance(source.expression, exp.Select):
        return []
    renamed = [c.lower() for c in (source.outer_columns or [])]
    out = []
    for p in source.expression.expressions:
        if not p.is_star:
            out.append((p.alias_or_name.lower(), p.unalias(), source))
            continue
        only = p.table.lower() if isinstance(p, exp.Column) else ""
        for alias, inner in _inputs(source).items():
            if only and alias != only:
                continue
            for c in _names(inner, columns, depth + 1) or [None]:
                out.append((c, exp.column(c, table=alias) if c else alias, source))
    if renamed:
        return [(r, e, s) for r, (_n, e, s) in zip(renamed, out, strict=False)]
    return out


def _owner(scope, column, columns, depth):
    """列属于本块的哪个来源;没写表名时只在唯一一个来源有这一列时才认。"""
    inputs = _inputs(scope)
    if column.table:
        return column.table.lower() if column.table.lower() in inputs else None
    if len(inputs) == 1:
        return next(iter(inputs))
    lists = {a: _names(s, columns, depth + 1) for a, s in inputs.items()}
    if any(v is None for v in lists.values()):
        return None
    hits = [a for a, v in lists.items() if column.name.lower() in v]
    return hits[0] if len(hits) == 1 else None


def origins(source, name, columns, depth=0):
    """来源的一列 → {(表, 列)};有任何一支还原不了时返回空集。"""
    name = name.lower()
    if isinstance(source, exp.Table):
        return {(query_evidence._table(source), name)} if name else set()
    if depth > MAX_DEPTH or not isinstance(source, Scope):
        return set()
    if isinstance(source.expression, exp.SetOperation):
        first = [n for n, _e, _s in _outputs(source, columns, depth)]
        if None in first or name not in first or not source.union_scopes:
            return set()
        at, found = first.index(name), set()
        for branch in source.union_scopes:                       # 并集按位置对应,列名以第一支为准
            outs = _outputs(branch, columns, depth + 1)
            if len(outs) != len(first) or outs[at][0] is None:
                return set()
            got = origins(branch, outs[at][0], columns, depth + 1)
            if not got:
                return set()
            found |= got
        return found
    outs = _outputs(source, columns, depth)
    hits = [(e, s) for n, e, s in outs if n == name]
    if not hits:
        unknown = [(e, s) for n, e, s in outs if n is None]
        if len(unknown) != 1:                                    # 列清单取不到的 SELECT *:只有一个来源时可以直接下钻
            return set()
        alias, scope = unknown[0]
        return origins(_inputs(scope)[alias], name, columns, depth + 1)
    if len(hits) > 1:
        return set()
    expr, scope = _strip(hits[0][0]), hits[0][1]
    if not isinstance(expr, exp.Column):
        return set()
    alias = _owner(scope, expr, columns, depth)
    return origins(_inputs(scope)[alias], expr.name, columns, depth + 1) if alias else set()


def computed(source, name, columns, depth=0):
    """这一列是算出来的(按年、按月截取的日期等),不是原样传递的编号。"""
    if depth > MAX_DEPTH or not isinstance(source, Scope):
        return False
    hits = [(_strip(e), s) for n, e, s in _outputs(source, columns, depth) if n == name.lower()]
    if len(hits) != 1:
        return False
    expr, scope = hits[0]
    if not isinstance(expr, exp.Column):
        return not isinstance(expr, exp.Literal)
    alias = _owner(scope, expr, columns, depth)
    return bool(alias) and computed(_inputs(scope)[alias], expr.name, columns, depth + 1)


def _equalities(select):
    """必然成立的等式:ON 与 WHERE 里用 AND 连接的部分。外连接的 ON 只约束被连接的一侧。"""
    where = select.args.get("where")
    for part in query_evidence._parts(where.this) if where else []:
        if isinstance(part, exp.EQ):
            yield part, None
    for join in select.args.get("joins") or []:
        side = join.this.alias_or_name.lower() if join.side else None
        on = join.args.get("on")
        for part in query_evidence._parts(on) if on else []:
            if isinstance(part, exp.EQ):
                yield part, side


def _closure(scope, bound, unique, columns, depth, fixed=()):
    """bound:{别名: 已确定的列}。返回每个来源都最多一行时为 True。"""
    inputs, select = _inputs(scope), scope.expression
    bound = {a: set(bound.get(a, ())) for a in inputs}
    links = []
    for part, side in _equalities(select):
        ends = []
        for x in (part.this, part.expression):
            x = _strip(x)
            ends.append((_owner(scope, x, columns, depth), x.name.lower()) if isinstance(x, exp.Column) else
                        "const" if isinstance(x, exp.Literal) else None)
        for me, other in (ends, ends[::-1]):
            if isinstance(me, tuple) and me[0] and (side is None or me[0] == side):
                if other == "const":
                    bound[me[0]].add(me[1])
                elif isinstance(other, tuple) and other[0] and other[0] != me[0]:
                    links.append((me, other))
    for join in select.args.get("joins") or []:
        for u in join.args.get("using") or []:
            right = join.this.alias_or_name.lower()
            for a in inputs:
                if a != right and u.name.lower() in (_names(inputs[a], columns, depth + 1) or ()):
                    links += [((right, u.name.lower()), (a, u.name.lower())), ((a, u.name.lower()), (right, u.name.lower()))]
    done = set(fixed)
    while True:
        new = {a for a, s in inputs.items() if a not in done and at_most_one(s, bound[a], unique, columns, depth + 1)}
        done |= new
        grown = False
        for me, other in links:
            if other[0] in done and me[1] not in bound[me[0]]:
                bound[me[0]].add(me[1])
                grown = True
        if done >= set(inputs):
            return True
        if not new and not grown:
            return False


def at_most_one(source, cols, unique, columns, depth=0):
    """cols 的取值给定后,来源最多一行。unique(表, 列集合) 说明这组列在该表里是否唯一。"""
    cols = {c.lower() for c in cols}
    if isinstance(source, exp.Table):
        return bool(cols) and bool(unique(query_evidence._table(source), cols))
    if depth > MAX_DEPTH or not isinstance(source, Scope):
        return False
    node, outs = source.expression, _outputs(source, columns, depth)
    names = [n for n, _e, _s in outs]
    whole = bool(names) and None not in names and set(names) <= cols
    limit = node.args.get("limit")
    if limit is not None and isinstance(limit.expression, exp.Literal) and limit.expression.this in ("0", "1"):
        return True
    if isinstance(node, exp.SetOperation):
        return whole and bool(node.args.get("distinct")) and isinstance(node, exp.Union)
    if not isinstance(node, exp.Select):
        return False
    if node.args.get("distinct") and whole:
        return True
    given = [(_strip(e) if isinstance(e, exp.Column) else e) for n, e, _s in outs if n in cols and isinstance(e, exp.Expression)]
    group = node.args.get("group")
    if group:
        if not group.expressions or set(k for k, v in group.args.items() if v) != {"expressions"}:
            return False                                         # ROLLUP、CUBE 等会让同一组键出现多行
        by_name = {n: e for n, e, _s in outs if n}
        for key in group.expressions:
            if isinstance(key, exp.Literal) and key.is_int and 0 < int(key.this) <= len(outs):
                key = outs[int(key.this) - 1][1]
            elif isinstance(key, exp.Column) and not key.table and not any(
                    isinstance(g, exp.Column) and g.name.lower() == key.name.lower() for g in given):
                key = by_name.get(key.name.lower(), key)
            if not any(_same(source, key, g, columns, depth) for g in given):
                return False
        return True
    if any(a.find_ancestor(exp.Select) is node and not a.find_ancestor(exp.Window) for a in node.find_all(exp.AggFunc)):
        return True                                              # 不分组的汇总只有一行
    bound: dict = {}
    for g in given:
        if isinstance(g, exp.Column):
            alias = _owner(source, g, columns, depth)
            if alias:
                bound.setdefault(alias, set()).add(g.name.lower())
    return _closure(source, bound, unique, columns, depth)


def _same(scope, a, b, columns, depth):
    if isinstance(a, exp.Column) and isinstance(b, exp.Column):
        return a.name.lower() == b.name.lower() and _owner(scope, a, columns, depth) == _owner(scope, b, columns, depth)
    return a == b


def key_domains(parents, skip=()):
    """已核实的单列关系 → {(表, 列): 它最终标识的父键集合}。两列有共同的父键时标识同一种对象,可以互相关联。"""
    up: dict = {}
    for ct, cc, pt, pc in parents:
        if (ct, cc, pt, pc) not in skip:
            up.setdefault((ct, cc), set()).add((pt, pc))
    out = {}
    for start in set(up) | {p for ps in up.values() for p in ps}:
        seen, todo = {start}, [start]
        while todo:
            for p in up.get(todo.pop(), ()):
                if p not in seen:
                    seen.add(p)
                    todo.append(p)
        out[start] = seen
    return out
