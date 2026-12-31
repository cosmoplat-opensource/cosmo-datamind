"""Read-only SQL evidence. ASTs are inspected locally, never executed or logged here."""

from __future__ import annotations

import re
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import traverse_scope, Scope

import fanout_proof
import metric_contract
from governance_model import GovernanceInputError


def numeric_sql(column):
    """SQLite SUM accepts text as zero. Count only finite numbers in trusted column expressions."""
    return f"(typeof({column}) IN ('integer','real') AND {column} BETWEEN -1.7976931348623157e308 AND 1.7976931348623157e308)"


def numeric_count(column):
    return f"COUNT(CASE WHEN {numeric_sql(column)} THEN 1 END)"


def parse(sql, *, etl=False):
    if not isinstance(sql, str) or not sql.strip() or len(sql) > 64000:
        raise GovernanceInputError("请提供一条不超过 64000 字符的查询")
    try:
        roots = [r for r in sqlglot.parse(sql, read="sqlite") if r is not None]
    except (SqlglotError, RecursionError, ValueError) as exc:
        raise GovernanceInputError("无法解析查询结构，请检查 SQL") from exc
    if len(roots) != 1:
        raise GovernanceInputError("一次只处理一条查询")
    root = roots[0]
    if etl and isinstance(root, (exp.Insert, exp.Create)):
        root = root.expression
    if not isinstance(root, (exp.Select, exp.SetOperation)):
        raise GovernanceInputError("需要 SELECT 查询或带 SELECT 的加工脚本")
    return root


def _table(t):
    return ".".join(x.lower() for x in (t.db if t.db != "main" else "", t.name) if x)


def _sources(node):
    origin = node.args.get("from_")
    return ([origin.this] if origin else []) + [j.this for j in node.args.get("joins") or []]


def _parts(x):
    if isinstance(x, exp.Paren):
        yield from _parts(x.this)
    elif isinstance(x, exp.And):
        yield from _parts(x.this)
        yield from _parts(x.expression)
    elif x is not None:
        yield x


def _normal(node, aliases=None):
    """Preserve literal case, normalize identifiers and remove syntactic alias differences."""

    def norm(x):
        x.comments = []
        if isinstance(x, exp.Identifier):
            x.set("quoted", False)
            x.set("this", x.name.lower())
        elif isinstance(x, exp.Column):
            x.set(
                "table",
                exp.to_identifier(aliases[x.table.lower()])
                if aliases and x.table.lower() in aliases
                else None,
            )
        return x

    return node.transform(norm).sql(dialect="sqlite", comments=False)


def _predicates(node):
    where = node.args.get("where")
    return list(_parts(where.this)) if where else []


def _main_measure(x):
    x = x.unalias()
    while isinstance(x, (exp.Round, exp.Paren)):
        x = x.this
    return x


def contracts(question, ir):
    layers = ir.get("metric_layers") or {}
    if not isinstance(layers, dict):
        return []
    hits = []
    for arr in layers.values():
        for m in arr if isinstance(arr, list) else []:
            if (
                not isinstance(m, dict)
                # DR-233 条件未读入的候选不参与核对,也不因名称相同而拦下问题
                or metric_contract.unread_filter(m)
                or not (metric_contract.suspension(m) or
                        (m.get("status") == "certified" and metric_contract.is_contract(m)))
            ):
                continue
            if m.get("id") and m.get("id") == question.strip():
                hits.append((0, len(question), m))
            for word in [m.get("name"), *(m.get("synonyms") or [])]:
                if not isinstance(word, str) or len(word.strip()) < 2:
                    continue
                pattern = (
                    r"(?<![a-zA-Z0-9_])" + re.escape(word) + r"(?![a-zA-Z0-9_])"
                    if word.isascii()
                    else re.escape(word)
                )
                hits.extend((h.start(), h.end(), m) for h in re.finditer(pattern, question, re.I))
    selected = []
    for a, b, m in hits:
        if not any(i <= a and j >= b and j - i > b - a for i, j, _ in hits) and m not in selected:
            selected.append(m)
    return selected


def metric_problem(metrics):
    seen = set()
    for m in metrics:
        problem = metric_contract.suspension(m)
        if problem:
            return problem
        name = str(m.get("name") or m.get("id") or "").casefold()
        if name in seen:
            return "同名指标对应多项计算口径，请选择指标标识或限定本体版本。"
        seen.add(name)
    return ""


def contract_problem(sql, metrics):
    """Prove the measured expression and every required predicate on the same binding."""
    problem = metric_problem(metrics)
    if not metrics or problem:
        return problem
    try:
        if len(metrics) == 1 and (metrics[0].get("measure") or {}).get("agg") == "period_end":
            m = metrics[0]
            if any(parse(sql) == parse(metric_contract.compile_sql(m, grain=g)) for g in (None, "month")):
                return ""
            return "期末值须按已登记对象键核对月末快照。"
        query = parse(sql)
        if not isinstance(query, exp.Select) or len(list(query.find_all(exp.Select))) != 1:
            return "指标口径待核实，复杂查询无法确认所用的计算与筛选条件"
        if any(query.args.get(k) for k in ("limit", "offset", "having", "qualify")):
            return "指标口径待核实，查询对汇总结果另有限制"
        sources = _sources(query)
        # The current compiler certifies measures on one table. A JOIN can
        # duplicate or suppress rows even when the selected SUM is unchanged.
        if len(sources) != 1:
            return "指标口径待核实，关联其他表可能改变汇总范围，请先按登记的来源表计算"
        measures = [_main_measure(x) for x in query.expressions]
        if any(not isinstance(t, exp.Table) for t in sources):
            return "指标口径待核实，无法定位原始表"
        if len(metrics) == 1 and sum(bool(x.find(exp.AggFunc)) for x in measures) != 1:
            return "指标口径待核实，请将多个计算拆成独立的指标查询"
        for m in metrics:
            name = m["name"]
            compiled = parse(metric_contract.compile_sql(m))
            table = m["table"].lower()
            bound = [t.alias_or_name.lower() for t in sources if _table(t) == table]
            if len(bound) != 1:
                return f"指标口径不符，{name} 需要唯一的数据来源 {table}"

            def matches_binding(x, bound=bound):
                return all(
                    (c.table.lower() == bound[0] if c.table else len(sources) == 1)
                    for c in x.find_all(exp.Column)
                )

            wanted = _normal(_main_measure(compiled.expressions[-1]))
            if not any(_normal(x) == wanted and matches_binding(x) for x in measures):
                return f"指标口径不符，{name} 应使用 {wanted}"
            actual = {_normal(x) for x in _predicates(query) if matches_binding(x)}
            required = {_normal(f) for f in _predicates(compiled)}
            dims = {x.lower() for x in m.get("dimensions", []) if isinstance(x, str)}
            timecol = (m.get("time") or {}).get("col")
            if timecol:
                dims.add(timecol.lower())
            group = query.args.get("group")
            for dim in group.expressions if group else []:
                keys = {c.name.lower() for c in dim.find_all(exp.Column)}
                if not keys or not keys.issubset(dims) or not matches_binding(dim):
                    return f"指标口径不符，{name} 使用了未声明的分组维度"
            for extra in _predicates(query):
                if matches_binding(extra) and _normal(extra) not in required:
                    cols = {c.name.lower() for c in extra.find_all(exp.Column)}
                    if not cols or not cols.issubset(dims):
                        return f"指标口径不符，{name} 使用了未声明的额外筛选，请确认适用范围"
            for f in _predicates(compiled):
                if _normal(f) not in actual:
                    return f"指标口径不符，{name} 缺少生效条件 {_normal(f)}"
    except (ValueError, SqlglotError, RecursionError, KeyError, TypeError):
        return "指标口径待核实，无法比对计算规则"
    return ""


def scope_signature(sql):
    """Structural comparison, independent of numeric tolerance. No logical equivalence claim."""
    tree = parse(sql)
    sig = [
        (
            type(op).__name__,
            bool(op.args.get("distinct")),
            *(_normal(op.args[k]) if op.args.get(k) else "" for k in ("limit", "offset", "order")),
        )
        for op in tree.find_all(exp.SetOperation)
    ]
    for node in tree.find_all(exp.Select):
        src = _sources(node)
        # Bind by position so that a self-join keeps its two sides even if the aliases change.
        names = tuple(_table(t) if isinstance(t, exp.Table) else type(t).__name__ for t in src)
        aliases = (
            {t.alias_or_name.lower(): f"t{i}" for i, t in enumerate(src) if t.alias_or_name}
            if len(src) > 1
            else {}
        )
        terms = _predicates(node)
        # In an outer join a predicate in ON does not discard the same rows as one in WHERE.
        joins = []
        for j in node.args.get("joins") or []:
            on = tuple(sorted(_normal(x, aliases) for x in _parts(j.args.get("on"))))
            using = tuple(sorted(_normal(x, aliases) for x in j.args.get("using") or []))
            joins.append((j.side, j.kind, j.method, on, using))
        # Conditional aggregates may restrict the input even without a WHERE clause.
        conditional = tuple(
            _normal(x, aliases)
            for col in node.expressions
            for x in col.find_all(exp.Filter, exp.Case, exp.If)
            if x.find_ancestor(exp.Select) is node
        )
        for k in ("having", "group", "qualify"):
            if node.args.get(k):
                terms.append(node.args[k])
        sig.append(
            (
                names,
                bool(node.args.get("distinct")),
                tuple(
                    _normal(node.args[k], aliases) if node.args.get(k) else "" for k in ("limit", "offset")
                ),
                _normal(node.args["order"], aliases)
                if node.args.get("limit") and node.args.get("order")
                else "",
                tuple(sorted(_normal(x, aliases) for x in terms)),
                tuple(joins),
                conditional,
            )
        )
    return sig


def _plain(item, columns, keep=()):
    """分组、排序里的一项:列序号和列别名换成所指的表达式,keep 里的名称不换。"""
    if isinstance(item, exp.Literal) and item.is_int and 0 < int(item.this) <= len(columns):
        return columns[int(item.this) - 1].unalias().copy()
    if isinstance(item, exp.Column) and not item.table and item.name.lower() not in keep:
        named = next((e.this for e in columns if isinstance(e, exp.Alias) and e.alias.lower() == item.name.lower()), None)
        return named.copy() if named is not None else item
    return item


def _spelled_out(sql, returned=None):
    """把分组、排序里的列序号和列别名还原成表达式。结果行数少于最外层 LIMIT 时没有截断,去掉 LIMIT。"""
    tree = parse(sql)
    for node in tree.find_all(exp.Select):
        columns = list(node.expressions)
        own = {c.name.lower() for e in columns for c in e.find_all(exp.Column)}        # 与源表列同名的别名,分组时指源表列
        if group := node.args.get("group"):
            group.set("expressions", [_plain(x, columns, own) for x in group.expressions])
        for item in node.args["order"].expressions if node.args.get("order") else []:
            item.set("this", _plain(item.this, columns))
    limit = tree.args.get("limit")
    if returned is not None and limit and isinstance(limit.expression, exp.Literal) and returned < int(limit.expression.this):
        tree.set("limit", None)
    return tree.sql(dialect="sqlite")


def score_scope(sql, reference, returned=None):
    """取数范围是否一致。returned 是 sql 实际返回的行数,用来判断 LIMIT 有没有截断结果。"""
    try:
        return scope_signature(_spelled_out(sql, returned)) == scope_signature(_spelled_out(reference))
    except (ValueError, SqlglotError, RecursionError):
        return None


def _is_column(c, alias, name):
    return isinstance(c, exp.Column) and c.table.lower() == alias and c.name.lower() == name.lower()


def _matches_values(predicate, alias, col, values, deleted=()):
    """Reject unrelated disjuncts and mixed IN lists, retaining explicit NULL semantics."""

    def scalar(v):
        return str(int(v)) if isinstance(v, (int, float)) and v == int(v) else str(v)

    live = {scalar(x) for x in values if x is not None}
    dead = {scalar(x) for x in deleted if x is not None}
    need_null = None in values
    parts = list(predicate.flatten()) if isinstance(predicate, exp.Or) else [predicate]
    null_ok = False
    matched = False
    for part in parts:
        part = part.unnest()
        if (
            isinstance(part, exp.Is)
            and isinstance(part.expression, exp.Null)
            and _is_column(part.this, alias, col)
        ):
            if not need_null:
                return False
            null_ok = True
            continue
        negative = isinstance(part, exp.NEQ)
        if isinstance(part, exp.Not) and isinstance(part.this, exp.In):
            negative = True
            part = part.this
        if not isinstance(part, (exp.In, exp.EQ, exp.NEQ)):
            return False
        target = part.this
        terms = part.expressions if isinstance(part, exp.In) else [part.expression]
        if not terms or not all(isinstance(v, exp.Literal) for v in terms):
            return False
        items = {v.this for v in terms}
        if negative:
            if not dead or not dead.issubset(items) or items & live:
                return False
        elif not items.issubset(live):
            return False
        if isinstance(target, exp.Coalesce):
            if len(target.expressions) != 1 or not isinstance(target.expressions[0], exp.Literal):
                return False
            default = target.expressions[0].this
            if not need_null or default not in live or (default in items) == negative:
                return False
            null_ok = True
            target = target.this
        if not _is_column(target, alias, col):
            return False
        matched = True
    return (matched or not live) and (not need_null or null_ok)


def _check_join_scope(scope, owners, keys, left, clauses):
    st, tt, tn, gp, lv, cd = scope
    if tn and (left, tn.lower(), tn.lower()) not in keys:
        return f"编号按 {tn} 分租户复用，须同时按 {tn} 关联"
    if gp and not any(_matches_values(p, owners[tt], gp[0], [gp[1]]) for p in clauses):
        return f"{tt} 按分组复用，须限定 {gp[0]} = '{gp[1]}'"
    if cd and not any(_matches_values(p, owners[st], cd[0], [cd[1]]) for p in clauses):
        return f"多态引用须限定 {cd[0]} = {cd[1]}"
    if lv and not any(
        _matches_values(p, owners[tt], lv["column"], lv["live"], lv["deleted"]) for p in clauses
    ):
        return f"{tt} 须加 {lv['hint']}，避免重复计入已删除行"
    return ""


def _measure_columns(expr):
    """Yield value operands, excluding CASE tests and independent query scopes."""
    if isinstance(expr, exp.Column):
        yield expr
    elif isinstance(expr, exp.Case):
        for branch in expr.args.get("ifs") or []:
            yield from _measure_columns(branch)
        yield from _measure_columns(expr.args.get("default"))
    elif isinstance(expr, exp.If):
        for key in ("true", "false"):
            yield from _measure_columns(expr.args.get(key))
    elif isinstance(expr, exp.Expression) and not isinstance(expr, exp.Query):
        for operand in expr.iter_expressions():
            yield from _measure_columns(operand)


def _totals(node):
    """Whether this query block computes a total that repeated rows would change."""
    return any(agg.find_ancestor(exp.Select) is node and not fanout_proof.distinct(agg)
               for agg in fanout_proof.aggregates(node))


def _fanout_problem(node, parents, no_repeats=None):
    for agg in fanout_proof.aggregates(node):
        if agg.find_ancestor(exp.Select) is not node or fanout_proof.distinct(agg):
            continue
        columns = list(_measure_columns(agg.this if isinstance(agg.this, exp.Expression) else agg.expressions[0]))
        for c in columns:
            parent = parents.get(c.table.lower())
            if not parent or (no_repeats is not None and no_repeats(c.table.lower())):
                continue
            # An order quantity times a customer rate is an order-level value.
            product = c.find_ancestor(exp.Mul)
            if (
                product is not None
                and product.find_ancestor(exp.AggFunc) is agg
                and any(v.table and v.table.lower() not in parents for v in _measure_columns(product))
            ):
                continue
            hint = (
                f"扇出风险，聚合父侧表 {parent} 的 {c.name} 会按子表行数放大。"
                "请先按键汇总子表再关联"
            )
            if isinstance(agg, exp.Count):
                return hint + f"，去重计数可用 COUNT(DISTINCT {c.table}.{c.name})"
            return hint
    return ""


def relation_keys(child, parent, evidence):
    """Emit oriented keys with every required column, including verified alternative roles."""
    for spec in [evidence, *(evidence.get("role_keys") or [])]:
        if not isinstance(spec, dict):
            continue
        left, right = (
            [k.strip().lower() for k in str(spec.get(role) or "").split(",")]
            for role in ("child_key", "parent_key")
        )
        if not all(left + right) or len(left) != len(right):
            continue
        keys = tuple(zip(left, right, strict=True))
        reverse = tuple((y, x) for x, y in keys)
        for x, y in keys:
            yield (child, x, parent, y), keys
            yield (parent, y, child, x), reverse


def join_problem(sql, allowed, companions, scopes, parents, *, matched=None, unverifiable=None, verify=None,
                 single=None, columns=None, redundant=None, no_repeats=None):
    """Each physical JOIN must bind to earlier inputs via an evidenced key, including USING.
    ``unverifiable(table)`` marks inputs that can never carry relation evidence (uploaded tables in
    compatibility mode): a join touching one still needs an explicit key, but not an evidenced one.
    ``single(table, column)`` tells whether a column is declared unique: such a join is one-to-one
    and does not repeat the other row. ``columns(table)`` lists a table's columns, to expand ``*``.
    ``redundant(pair)`` tells whether this column alone already identifies the row of a composite key.
    ``no_repeats(alias)`` counts on the data whether that input's totalled rows really repeat (DR-231).

    DR-221: keys are traced to their base columns through any nesting of subqueries, CTEs and unions, and
    whether a join repeats rows is derived from what each input is unique on (see join_lineage)."""
    import join_lineage

    if not re.search(r"\bjoin\b|\bfrom\b[^;]*,", sql, re.I):
        return ""
    columns = columns or (lambda table: ())
    keys_of = {(pair[2], pair[3]) for pair in parents if pair not in companions}
    composite = {(pair[2], frozenset(r for _l, r in cols)) for pair, alts in companions.items() if pair in parents for cols in alts}

    def unique(table, cols):
        return any((table, c) in keys_of or (single is not None and single(table, c)) for c in cols) or any(
            t == table and group <= cols for t, group in composite)

    try:
        tree = join_lineage.name_derived_tables(parse(sql))
        for block in traverse_scope(tree):
            node = block.expression
            if not isinstance(node, exp.Select) or not node.args.get("joins"):
                continue
            src = _sources(node)
            sources = {k.lower(): v for k, (_, v) in block.selected_sources.items()}
            derived = {k: not isinstance(v, exp.Table) for k, v in sources.items()}
            aliases = {k: k if derived[k] else _table(v) for k, v in sources.items()}

            group = node.args.get("group")
            grouped = {}                         # alias → its plain GROUP BY columns
            for c in group.expressions if group else ():
                if isinstance(c, exp.Column) and c.table:
                    grouped.setdefault(c.table.lower(), set()).add(c.name.lower())
            seen = {src[0].alias_or_name.lower()}
            repeated = {}
            # A comma list may name the tables in any order: what matters is that every input ends up connected.
            waiting, stuck = list(node.args["joins"]), 0
            while waiting:
                join = waiting.pop(0)
                right = join.this.alias_or_name.lower()
                keys = set()
                on = join.args.get("on")
                for part in _parts(on) if on else _predicates(node):
                    if not isinstance(part, exp.EQ) or not all(
                        isinstance(c, exp.Column) for c in (part.this, part.expression)
                    ):
                        continue
                    x, y = part.this, part.expression
                    ax, ay = (join_lineage._owner(block, c, columns, 0) for c in (x, y))
                    if ax == right:
                        x, y, ax, ay = y, x, ay, ax
                    if ay == right and ax in seen:
                        keys.add((ax, x.name.lower(), y.name.lower()))
                if join.args.get("using") and len(seen) == 1:
                    keys.update(
                        (next(iter(seen)), u.name.lower(), u.name.lower()) for u in join.args["using"]
                    )
                traced = {
                    (a, x, y): (join_lineage.origins(sources[a], x, columns), join_lineage.origins(sources[right], y, columns))
                    for a, x, y in keys
                }
                base = {(a, l[1], r[1]) for (a, _x, _y), (ls, rs) in traced.items() for l in ls for r in rs}

                def one_per(alias, cols):
                    return join_lineage.at_most_one(sources[alias], cols, unique, columns)  # noqa: B023

                # A single-row input (an ungrouped total, LIMIT 1) can be combined with anything.
                valid = one_per(right, ()) or all(one_per(a, ()) for a in seen)
                for a in sorted({a for a, _x, _y in keys}):
                    mine = [(k, traced[k]) for k in keys if k[0] == a]
                    left_one, right_one = one_per(a, {k[1] for k, _ in mine}), one_per(right, {k[2] for k, _ in mine})
                    # Two computed keys (both sides summed by month) carry no identifier; one row per key is enough.
                    evidenced = (left_one or right_one) and all(
                        join_lineage.computed(sources[a], x, columns) and join_lineage.computed(sources[right], y, columns)
                        for (_a, x, y), _ in mine)
                    for _key, (ls, rs) in mine:
                        if ls and ls == rs:
                            # Both sides are the same column of the same table, so the key needs no cross-table
                            # evidence. Without a unique side the rows repeat: fine for a listing, not for a total.
                            evidenced |= left_one or right_one or not _totals(node)
                            continue
                        pairs = [(*left, *other) for left in ls for other in rs]
                        if not pairs or not all(p in allowed or (verify is not None and verify(p)) for p in pairs):
                            continue
                        for pair in pairs:
                            alternatives = companions.get(pair)
                            if alternatives and not any(
                                all((a, lcol, rcol) in base for lcol, rcol in cols) for cols in alternatives
                            ) and not (redundant is not None and redundant(pair)):
                                return f"复合键关联 {pair[0]} 与 {pair[2]} 须同时包含全部键列"
                            if pair in scopes:
                                if derived[a] or derived[right]:
                                    return "带有效行约束的关联须显式保留来源表和限制条件"
                                issue = _check_join_scope(
                                    scopes[pair], {aliases[a]: a, aliases[right]: right}, base, a,
                                    [*_parts(on), *_predicates(node)],
                                )
                                if issue:
                                    return issue
                            if matched is not None:
                                matched.add(pair)
                        evidenced = True
                    if not evidenced:
                        continue
                    valid = True
                    # verify() may have just registered a key as unique, so look again.
                    left_one, right_one = one_per(a, {k[1] for k, _ in mine}), one_per(right, {k[2] for k, _ in mine})
                    for alias, other, other_one, cols in ((a, right, right_one, 0), (right, a, left_one, 1)):
                        # Grouping by the other input's unique key leaves one of its rows per group, so nothing repeats.
                        if not other_one and not (grouped.get(other) and one_per(other, grouped[other])):
                            tables = sorted({t for _k, sides in mine for t, _c in sides[cols]})
                            repeated[alias] = aliases[alias] if not derived[alias] else "、".join(tables) or alias
                if not valid and keys and unverifiable and (
                    unverifiable(aliases[right]) or all(unverifiable(aliases[a]) for a, _x, _y in keys)
                ):
                    valid = True
                if not valid and stuck < len(waiting):
                    waiting.append(join)
                    stuck += 1
                    continue
                if not valid:
                    right = (waiting or [join])[0].this.alias_or_name.lower()
                    if not keys and len(waiting) <= 1:
                        return f"JOIN 键不在本体已验证关系上，{aliases[right]} 与其他来源之间没有写出能核实的等值关联条件"
                    return f"JOIN 键不在本体已验证关系上，{aliases[right]} 不能仅凭同名编号或取值重叠关联，请补充关联证据"
                seen.add(right)
                stuck = 0
            problem = _fanout_problem(node, repeated, no_repeats)
            if problem:
                return problem
    except (SqlglotError, ValueError, RecursionError, KeyError, IndexError):
        return "无法核实 JOIN 键，请简化联表或补充关联证据"
    return ""


def ask_trace(question):
    return bool(
        re.search(r"追溯|溯源|逐单|哪(?:一)?(?:张|笔|个)?(?:生产)?工单|哪个批次|哪一批|履约工单", question)
    )


def trace_conflict(question, links):
    if not ask_trace(question):
        return False
    parents: dict = {}
    for child, parent in links:
        parents.setdefault(parent, set()).add(child)
    return any(len(v) > 1 for v in parents.values())


def trace_problem(question, sql, ir):
    if not ask_trace(question):
        return ""
    import cq_check
    import ir_shape

    try:
        tree = parse(sql)
        used = {_table(t) for t in tree.find_all(exp.Table)}
    except (ValueError, SqlglotError, RecursionError):
        return "追溯路径无法核实"
    tables = {
        k: (o.get("table") or "").lower()
        for o in ir.get("objects", [])
        for k in (o.get("name"), o.get("id"), o.get("table"))
        if k
    }
    required = used.intersection(tables.values())
    if len(required) < 2:
        return ""
    # Match both endpoints on the actual JOIN. Seeing a key in a projection or a
    # separate query block does not establish a trace between the source rows.
    rows, sk, tk = ir_shape.rels(ir)
    directions = {}
    companions = {}
    for r in rows:
        a, b = tables.get(r.get(sk)), tables.get(r.get(tk))
        if a not in required or b not in required or not cq_check.relation_is_strong(r):
            continue
        for pair, keys in relation_keys(a, b, r.get("evidence") or {}):
            directions[pair] = (a, b)
            companions.setdefault(pair, set()).add(keys)
    matched = set()
    problem = join_problem(sql, directions, companions, {}, {}, matched=matched)
    links = {directions[key] for key in matched}
    reachable = {min(required)}
    while True:
        adjacent = {v for edge in links if reachable.intersection(edge) for v in edge}
        if adjacent.issubset(reachable):
            break
        reachable.update(adjacent)
    if problem or not required.issubset(reachable):
        return "缺少已核实的跨表追溯关系，请先确认业务关联键。"
    if trace_conflict(question, links):
        return "追溯依据不足，两类记录只共用上级对象。请补充订单分配、履约批次等明细关系"
    return ""


def _calibers(tree, line):
    """Conservative drafts. Describe only simple top-level aggregates, never infer business meaning."""
    descriptions = {
        exp.Sum: "求和",
        exp.Max: "取最大值",
        exp.Min: "取最小值",
        exp.Avg: "求平均值",
        exp.Count: "计数",
        exp.Stddev: "求标准差",
        exp.Variance: "求方差",
    }
    result = {}
    conditions = " · ".join(line["conditions_sql"])
    for p in tree.expressions:
        name = p.alias_or_name.lower()
        expr = p.unalias()
        technical = name + " = " + line["expressions"][name] + (" · " + conditions if conditions else "")
        inputs = "、".join(line["outputs"][name])
        op = descriptions.get(type(expr)) if isinstance(expr.this, (exp.Column, exp.Star)) else None
        explanation = (
            "对 " + inputs + " " + op if op and inputs else "按表达式 " + line["expressions"][name] + " 计算"
        )
        if conditions:
            explanation += "，适用条件为 " + conditions
        # Never silently drop part of a formula to fit the review form.
        result[name] = {
            "definition": explanation if len(explanation) <= 500 else "",
            "technical": technical if len(technical) <= 500 else "",
        }
    return result


def _projection_unit(node, sources, projected):
    """只承认原值传递和可复核的伏特换算，跨查询块逐层追踪。"""
    if isinstance(node, (exp.Paren, exp.Avg, exp.Sum, exp.Min, exp.Max)):
        return _projection_unit(node.this, sources, projected)
    if isinstance(node, exp.Column):
        source = sources.get(node.table.lower()) if node.table else next(iter(sources.values()))
        if isinstance(source, Scope):
            return projected[id(source)].get(node.name.lower())
        return "raw"
    if isinstance(node, (exp.Div, exp.Mul)) and isinstance(node.expression, exp.Literal) and node.expression.is_number:
        literal = node.expression.this
        if ((isinstance(node, exp.Div) and literal == "1000.0") or
                (isinstance(node, exp.Mul) and literal == "0.001")):
            if _projection_unit(node.this, sources, projected) == "raw":
                return "kV"
    return None


def projection_problem(sql, required):
    terms = [r for r in required if r.get("use")]
    if not terms:
        return ""
    try:
        line = lineage(sql, projection=True)
    except (ValueError, SqlglotError, RecursionError):
        return "无法核对业务术语对应的查询结果，请明确列名、来源和计算方式。"
    for term in terms:
        key = (term["table"] + "." + term["column"]).lower()
        if term["use"] == "condition":
            if key not in line["predicate_fields"]:
                return f"筛选条件应使用 {key}，请核对术语“{term['name']}”。"
            continue
        unit = term.get("target_unit") or "raw"
        if not any(fields == [key] and (not term.get("unit") or line["units"][name] == unit)
                   for name, fields in line["outputs"].items()):
            return f"请核对业务域“{term.get('domain') or term['table']}”中“{term['name']}”的结果列和单位，来源应为 {key}。"
    return ""


def lineage(sql, *, suggest=False, projection=False):
    """Resolve SELECT / CREATE AS / INSERT SELECT with joins and nonrecursive CTEs.

    Do not execute the script. Ambiguous names and stars require explicit binding.
    """
    tree = parse(sql, etl=True)
    if any(clause.args.get("recursive") for clause in tree.find_all(exp.With)):
        raise GovernanceInputError("无法确认递归查询的字段来源，请按步骤分别登记")
    if not isinstance(tree, exp.Select):
        raise GovernanceInputError("暂不合并集合运算，请按分支解析")
    outputs: dict = {}
    conditions = set()
    clauses = []
    projected = {}
    predicates = set()
    blocks = list(traverse_scope(tree))
    needed = {id(blocks[-1])}
    tables = {}
    for block in reversed(blocks):
        if id(block) not in needed:
            continue
        if block.subquery_scopes or block.outer_columns:
            raise GovernanceInputError("请将条件子查询或重命名列列表改写为显式的连接和列别名")
        needed.update(id(v) for _, v in block.selected_sources.values() if isinstance(v, Scope))
    for block in blocks:
        if id(block) not in needed:
            continue
        select = block.expression
        if not isinstance(select, exp.Select):
            raise GovernanceInputError("暂不支持该子查询类型")
        sources = {k.lower(): v for k, (_, v) in block.selected_sources.items()}

        rows = set()
        for src in sources.values():
            if isinstance(src, exp.Table):
                if not isinstance(src.this, exp.Identifier):
                    raise GovernanceInputError("表值函数未绑定来源表，请先确认输入字段")
                rows.add(_table(src) + ".*")
            else:
                # Nonrecursive scopes are visited after all their referenced children.
                rows.update(tables[id(src)])
        tables[id(block)] = rows

        def resolve(c, sources=sources):
            key = c.table.lower()
            if not key and len(sources) == 1:
                key = next(iter(sources))
            src = sources.get(key)
            if isinstance(src, exp.Table) and c.name != "*":
                return {_table(src) + "." + c.name.lower()}
            if isinstance(src, Scope) and c.name.lower() in outputs.get(id(src), {}):
                return outputs[id(src)][c.name.lower()]
            raise GovernanceInputError("字段归属不明确，请展开 * 并指定表别名")

        named = {}
        units = {}
        for index, item in enumerate(select.expressions):
            name = item.alias_or_name or (f"_expr_{index}" if projection else "")
            if not name or item.is_star or name.lower() in named or item.find(exp.Subquery):
                raise GovernanceInputError("请显式列出字段并为每项计算提供唯一别名")
            deps = set()
            for c in item.find_all(exp.Column):
                deps.update(resolve(c))
            if not deps and item.find(exp.Count):
                if not rows:
                    raise GovernanceInputError("COUNT 没有可追溯的来源表")
                deps.update(rows)
            named[name.lower()] = deps
            if projection:
                units[name.lower()] = _projection_unit(item.unalias(), sources, projected)
        projected[id(block)] = units
        outputs[id(block)] = named
        for node in [
            *select.args.get("joins", []),
            *(select.args.get(k) for k in ("where", "having", "group", "qualify", "order")),
        ]:
            if node is None:
                continue
            if node.args.get("using") or node.args.get("method") == "NATURAL":
                raise GovernanceInputError("加工血缘需要显式 ON 连接条件")
            if isinstance(node, exp.Join):
                if node.args.get("on") is not None:
                    clauses.append("ON " + node.args["on"].sql(dialect="sqlite", comments=False))
            else:
                clauses.append(node.sql(dialect="sqlite", comments=False))
            for c in node.find_all(exp.Column):
                if (
                    not c.table
                    and c.name.lower() in named
                    and isinstance(node, (exp.Order, exp.Group, exp.Having))
                ):
                    conditions.update(named[c.name.lower()])
                else:
                    conditions.update(resolve(c))
                    if isinstance(node, exp.Where):
                        predicates.update(resolve(c))
    line = {
        "outputs": {k: sorted(v) for k, v in named.items()},
        "conditions": sorted(conditions),
        "conditions_sql": clauses,
        "expressions": {
            p.alias_or_name.lower(): p.unalias().sql(dialect="sqlite", comments=False)
            for p in tree.expressions
        },
    }
    if projection:
        line.update(units=units, predicate_fields=sorted(predicates))
    if suggest:
        line["calibers"] = _calibers(tree, line)
    return line


def table_score(question, obj):
    """Rank using Chinese bigrams plus a bonus for the discriminating table name."""

    def tokens(s):
        for word in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", s.lower()):
            if word.isascii() or len(word) == 1:
                yield word
            else:
                yield from (word[i : i + 2] for i in range(len(word) - 1))

    cn = obj.get("cn") or ""
    stem = re.sub(r"(?:明细表|事实表|维度表|维表|记录|汇总|表)+$", "", cn)
    blob = " ".join(
        [cn, obj.get("table") or ""]
        + [str(a.get(k) or "") for a in obj.get("attrs", []) for k in ("cn", "col")]
    )
    return len(set(tokens(question)) & set(tokens(blob))) + (5 if len(stem) >= 2 and stem in question else 0)


def in_context(ctx, reference, tables):
    """Check each qualified column against its source, not a different table's namesake."""

    def word(token, text):
        return re.search(r"(?<![\w])" + re.escape(token) + r"(?![\w])", text, re.I | re.ASCII) is not None

    lines = (ctx or "").splitlines()
    selected = {t.lower(): "\n".join(x for x in lines if word(t, x)) for t in tables}
    if not all(selected.values()):
        return False
    if not reference:
        return bool(tables)
    try:
        query = parse(reference)
        aliases = {t.alias_or_name.lower(): t.name.lower() for t in query.find_all(exp.Table)}
        for col in query.find_all(exp.Column):
            t = aliases.get(col.table.lower())
            if not word(col.name, selected.get(t, "") if t else "\n".join(selected.values())):
                return False
        return True
    except (ValueError, SqlglotError, RecursionError):
        return False


def strict_equal(a, b):
    """Compare tuples in projection order without aliases, ignore output row order."""
    from collections import Counter

    def rows(x):
        return Counter(tuple(row.get(k) for k in x["columns"]) for row in x["rows"])

    return len(a["columns"]) == len(b["columns"]) and rows(a) == rows(b)


def scope_literals(sql, table, column):
    """Narrow only a simple single-table query with an unconditional literal equality."""
    if not column:
        return []
    try:
        node = parse(sql)
        if not isinstance(node, exp.Select) or len(list(node.find_all(exp.Select))) != 1:
            return []
        src = _sources(node)
        if len(src) != 1 or not isinstance(src[0], exp.Table) or _table(src[0]) != table.lower():
            return []
        return [
            p.expression.this
            for p in _predicates(node)
            if isinstance(p, exp.EQ)
            and isinstance(p.this, exp.Column)
            and p.this.name.lower() == column.lower()
            and isinstance(p.expression, exp.Literal)
            and p.expression.is_string
        ]
    except (ValueError, SqlglotError, RecursionError):
        return []
