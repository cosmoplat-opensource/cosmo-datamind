"""精确作答时去掉问题没有要求的输出列(DR-221)。

写查询时同时要求「怎么算」和「返回哪些列」,后者会干扰前者。这里在查询写好之后单独判断返回哪些列,
只删输出列,不改动计算、筛选、分组与排序;判断不了时原样返回。
"""
from __future__ import annotations

import sqlglot
from sqlglot import exp

import sql_stats


def outputs(sql: str) -> list:
    """最外层输出的列 → [(名称, 表达式文本)];有 SELECT *、重名列、集合运算或解析失败时返回空列表。"""
    try:
        tree = sqlglot.parse_one(sql, read="sqlite")
    except sqlglot.errors.SqlglotError:
        return []
    if not isinstance(tree, exp.Select) or tree.is_star:
        return []
    cols = [(e.alias_or_name, (e.this if isinstance(e, exp.Alias) else e).sql(dialect="sqlite")) for e in tree.expressions]
    names = [n.lower() for n, _ in cols]
    return cols if all(names) and len(set(names)) == len(names) else []


def prompt(question: str, cols: list) -> str:
    listed = "\n".join(f"{i}. {name} = {text[:160]}" for i, (name, text) in enumerate(cols, 1))
    return ("一条查询已经写好,下面是它返回的列。判断提问者要看到其中哪几列。\n"
            f"问题: {question}\n返回的列:\n{listed}\n"
            "问题指明了要哪些属性或计算结果,就保留对应的列;只说要某类对象、没有指明属性时,只保留最能唯一标识它的一列。"
            "结果有多行时,说明每一行属于谁、属于哪一组的列也要保留。其余只是用来排序、筛选或补充说明的列不保留。拿不准某一列是不是所要的,就保留它。\n"
            '只输出 JSON: {"keep": [要保留的序号]}')


def _rows_need(tree, left: list) -> bool:
    """删列后看不出每一行是谁:分组键一个都不剩而还留着汇总值,或删掉了按多个取值筛选的列。"""
    names = {e.alias_or_name.lower() for e in left}
    texts = {(e.this if isinstance(e, exp.Alias) else e).sql(dialect="sqlite").lower() for e in left}
    group = tree.args.get("group")
    keys = {g.sql(dialect="sqlite").lower() for g in group.expressions} if group is not None else set()
    shown = [e for e in tree.expressions if e not in left]
    if any(e.find(exp.AggFunc) for e in left) and not keys & (texts | names):
        if any((e.this if isinstance(e, exp.Alias) else e).sql(dialect="sqlite").lower() in keys or e.alias_or_name.lower() in keys for e in shown):
            return True
    where = tree.args.get("where")
    several = {c.this.name.lower() for c in where.find_all(exp.In) if isinstance(c.this, exp.Column) and len(c.expressions) > 1} if where is not None else set()
    return any(isinstance(c, exp.Column) and c.name.lower() in several for e in shown for c in [e.this if isinstance(e, exp.Alias) else e])


def keep(sql: str, cols: list, wanted) -> str:
    """只留下 wanted(从 1 开始的序号)指定的列;序号无效或没有列可删时返回原查询。"""
    if not isinstance(wanted, list) or not all(type(i) is int and 1 <= i <= len(cols) for i in wanted):
        return sql
    left = sorted(set(wanted))
    if not left or len(left) == len(cols):
        return sql
    tree = sqlglot.parse_one(sql, read="sqlite")
    if _rows_need(tree, [tree.expressions[i - 1] for i in left]):
        return sql
    gone = {e.alias.lower() for i, e in enumerate(tree.expressions, 1) if i not in left and e.alias}      # 只有起了别名的列,别处才可能依赖它
    later = [tree.args.get(k) for k in ("order", "having", "group", "where", "qualify")]
    named = any(isinstance(c, exp.Column) and not c.table and c.name.lower() in gone
                for part in later if part is not None for c in part.find_all(exp.Column))
    numbered = any(isinstance(x, exp.Literal) for k in ("order", "group") if tree.args.get(k) is not None
                   for e in tree.args[k].expressions for x in [e.this if isinstance(e, exp.Ordered) else e])
    # 样本方差经解析再写出会变成不带后缀的 VARIANCE,口径可能随之改变,同样保留原文
    if tree.args.get("distinct") or named or numbered or sql_stats.used(sql) & {"VAR_SAMP", "VARIANCE_SAMP"}:      # 删列会改变去重范围或让排序、分组失去依据:在外面再取一次
        names = ", ".join(exp.to_identifier(cols[i - 1][0], quoted=True).sql(dialect="sqlite") for i in left)
        return f"SELECT {names} FROM ({sql.strip().rstrip(';')})"
    tree.set("expressions", [tree.expressions[i - 1] for i in left])
    return tree.sql(dialect="sqlite")
