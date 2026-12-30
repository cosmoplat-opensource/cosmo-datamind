"""按本体登记的指标口径核对问数查询:来源明细表、度量列、聚合方式与时间列都取自指标契约,
不写死任何库的表名或字段名。约束原始查询、改写和复用的 SQL,不依赖表别名权重。

参与核对的是声明了聚合方式的指标(metric_layers 中带 measure.agg 的契约,已停用或复算未通过的除外)。
问题里出现指标名或同义词即按该指标核对;同名时取更长的指标名(「计划产量」不会被当作「产量」)。
指标可选登记:unit(计量单位)、unit_query(核对单位的只读查询,返回 unit 列)、guidance(给模型的补充说明)。
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field as _field

from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, build_scope

import metric_contract
import qa_decision
import query_evidence as evidence


@dataclass(frozen=True)
class Source:
    table: str
    date: str
    value: str
    label: str
    agg: str = "sum"
    unit: str = ""
    unit_query: str = ""
    guidance: str = ""
    words: tuple = _field(default=(), compare=False)


# “100万元以上月份”里的“上月”不是上个月，前面是“以”“之”时不算。
_MONTH = re.compile(r"本(?:自然)?月|这个月|当前(?:自然)?月(?:份)?|当月|(?<![以之])上(?:一?个|一自然)?月")
_ABSOLUTE = re.compile(r"(?<!\d)(\d{4})年(1[0-2]|0?[1-9])月")
_NOT_WHOLE_MONTH = re.compile(
    r"同比|环比|同期|截至|截止|至(?!少|多)|到(?:今|昨|上|本|\d)|[~～]|月[-—、及和与]\d"
    r"|月份?(?:初|底|末|[上中下]旬|(?:前|后|最后|第)?[一二三四五六七八九十两\d]+[日号天周](?![线机楼仓库厂车炉窑产]))"
    # 只有确定是一个完整自然月时才限定月份。半月、前几天、某几日出现在句中任何位置都不算整月。
    r"|[上下]半个?月|半个月|[上中下]旬|(?:前|后|头|近|最近|最后|第)[一二三四五六七八九十两\d]+(?:天|日|周|个?星期)"
    r"|\d{1,2}[-—–]\d{1,2}[日号]|\d{1,2}[日号](?![线机楼仓库厂车炉窑产])|[上本这]周|[今昨][天日]"
    # 占比和跨期比较需要月份以外的数据，不能按单月限定。“本月累计”是月内累计，“占比最高的产线”是月内排名，
    # “比较高”是程度副词，这三种仍按单月限定。
    r"|占比(?!最)|比例|比重|全年|对比|相比|比较(?![高低多少大小好差快慢])|增长|增速|增幅"
)
_UNIT_WORD = r"(?:千克|公斤|吨|件|台|套|个|批)"
# 询问单位本身（“单位是吨还是件”“单位是吨吗”）不是对单位的要求。
_UNIT_ASKED = re.compile(rf"单位[为是]?\s*{_UNIT_WORD}\s*(?:吗|么|[?？])|{_UNIT_WORD}\s*(?:还是|或者?是?)\s*{_UNIT_WORD}")
# 问记录条数时用计数回答，不要求对数量字段求和。
_RECORD_COUNT = re.compile(r"记录的?(?:总数|条数|数量|数)|条数|笔数|次数|多少[条笔次]|几[条笔次]")
# 差值、占比由多个合计再运算得到，合计不一定直接出现在结果列。
_RATIO = re.compile(r"占比|比例|比重|同比|环比|对比|相比|比较|增长|增速|增幅|差")
# 问的是同一指标两期(两组)之间的变化:可以只给出差额。
_CHANGE = re.compile(r"变化|下降|下滑|上升|增长|增加|减少|增减|涨|跌|降幅|增幅|差|(?:比|较|相比).{0,12}(?:多|少|高|低|大|小)"
                     r"|\b(?:change|grow|grew|growth|declin|drop|decreas|increas|differen)", re.I)
# 问的是条数、笔数这类计数时，可以用计数回答，不要求对度量列求和(与具体业务无关的通用问法)。
_COUNT_ASKED = re.compile(r"多少[笔单条个件次人]|几[笔单条个件次人]|[单户人笔条次]数")
# 问题由几个并列部分组成(「销售额和毛利分别是多少」):其中一条查询可以只回答另一部分
_MULTI_PART = re.compile(r"[和与及、]|以及|分别|并且|同时")
# 明确要列明细、清单的问题:不聚合的查询如实列出记录,不要求求和
_DETAIL_ASKED = re.compile(r"明细|清单|列表|列出|逐笔|逐条")
_TOTAL_ASKED = re.compile(r"合计|总|一共|共计|累计|多少|几|最[高低多少大小]|排名|前\s*\d|top", re.I)
# 平均、比率、增速等由合计再运算得到的问法，不要求结果列直接是合计。
_DERIVED = re.compile(r"平均|均价|均值|[年季月周日天人户台次笔]均|每笔|单笔|每[个件单次]|占比|比例|比重|增速|增长率|[^\s]率")


def _metric_source(m, ir):
    """指标契约 → 口径;缺来源表、度量列或时间列,或聚合方式不是可核对的合计/计数类时返回 None。"""
    if not metric_contract.is_contract(m) or metric_contract.suspension(m):
        return None
    try:
        c = metric_contract.normalize(m, ir)
    except ValueError:
        return None
    agg, value, table, date = c["measure"]["agg"], c["measure"]["col"], c["table"], c["time"]["col"]
    if agg not in ("sum", "count", "count_distinct", "avg", "min", "max") or not table or not date or (agg != "count" and not value):
        return None
    words = tuple(w for w in [c["name"], *c["synonyms"]] if isinstance(w, str) and len(w.strip()) >= 2)
    return Source(table.lower(), date.lower(), (value or "").lower(), c["name"], agg, c["unit"],
                  str(m.get("unit_query") or "").strip(), str(m.get("guidance") or "").strip()[:400], words)


def _metric_words(ir):
    """本体里全部指标的名称与同义词(含尚无计算规则的指标),用于最长匹配:「计划产量」不会被当作「产量」。"""
    out = []
    for arr in ((ir or {}).get("metric_layers") or {}).values():
        for m in arr if isinstance(arr, list) else []:
            if isinstance(m, dict):
                for w in [m.get("name"), *(m.get("synonyms") or m.get("aliases") or [])]:
                    if isinstance(w, str) and len(w.strip()) >= 2:
                        out.append((w.strip(), m))
    return out


def _usable(src, columns):
    """登记的列在当前库里都存在。columns 未给出时不核对。"""
    if src is None or not columns:
        return src is not None
    try:
        fields = {c.lower() for c in columns(src.table)}
    except Exception:                                           # noqa: BLE001 —— 读不到列时不据此核对
        return False
    return bool(fields) and {src.date, *([src.value] if src.value else [])} <= fields


def sources(question, ir, columns=None):
    """问题提到的、可按登记口径核对的指标,按在问题中出现的先后排列。
    同一处文字只归属匹配最长的指标名;一样长时,可在当前库核对的契约优先于只有名称的指标。
    columns(table) 给出时,登记的列在库里不存在的指标不参与核对。"""
    q = re.sub(r"\s+", "", question or "")
    hits: list[tuple[int, int, int, Source | None]] = []
    named = _object_spans(q, ir)
    for word, m in _metric_words(ir):
        pattern = (r"(?<![A-Za-z0-9_])" + re.escape(word) + r"(?![A-Za-z0-9_])") if word.isascii() else re.escape(word)
        src = _metric_source(m, ir)
        usable = _usable(src, columns)
        for h in re.finditer(pattern, q, re.I):
            # 「采购订单总金额」里的「订单总金额」:命中从另一张表的对象名中间开始,说的是那个对象的金额,不是本指标
            if src is not None and any(x < h.start() < y and t != src.table for x, y, t in named):
                continue
            hits.append((h.start(), h.end(), 0 if usable else 1, src if usable else None))
    hits.sort(key=lambda h: (-(h[1] - h[0]), h[2], h[0]))
    taken: list[tuple[int, int]] = []
    chosen: list[tuple[int, Source | None]] = []
    for a, b, _rank, src in hits:
        if any(a < y and x < b for x, y in taken):
            continue
        taken.append((a, b))
        chosen.append((a, src))
    out = []
    elsewhere = _named_other_sources(q, ir)
    for _, src in sorted(chosen, key=lambda h: h[0]):
        if src is not None and src not in out and not (elsewhere - {src.table}):
            out.append(src)
    return out


def _object_spans(q, ir):
    """问题里出现的对象中文名及其位置 → [(起, 止, 表)]。只取至少两个字的非 ASCII 名称,避免英文缩写误配。"""
    out: list[tuple[int, int, str]] = []
    for o in (ir or {}).get("objects", []):
        table = str(o.get("table") or "").lower()
        name = str(o.get("cn") or "").strip()
        if table and len(name) >= 2 and not name.isascii():
            out.extend((h.start(), h.end(), table) for h in re.finditer(re.escape(name), q))
    return out


def _named_other_sources(q, ir):
    """问题直接点名的、自身登记了指标的表(「查询生产日汇总表产量」):用户已选定来源,不按别处登记的口径改写。"""
    homes = {str(m.get("table") or m.get("bound_table") or "").lower()
             for arr in ((ir or {}).get("metric_layers") or {}).values() for m in (arr if isinstance(arr, list) else [])
             if isinstance(m, dict)} - {""}
    q = q.lower()
    named = set()
    for o in (ir or {}).get("objects", []):
        table = str(o.get("table") or "").lower()
        if table and table in homes and any(len(str(n)) >= 2 and str(n).lower() in q
                                  for n in (o.get("cn"), o.get("name"), o.get("table")) if n):
            named.add(table)
    return named


def source(question, ir, columns=None):
    """问题的主口径:最先提到的可核对指标。没有时返回 None。"""
    found = sources(question, ir, columns)
    return found[0] if found else None


def reads(sql, src):
    """查询的结果是否取自该明细表(解析不了按未读取处理)。"""
    try:
        block = build_scope(evidence.parse(sql))
        return bool(block) and _reads(block, src)
    except (SqlglotError, ValueError, RecursionError):
        return False


def checked_source(question, sql, src, ir, columns=None):
    """这条查询应按哪个口径核对:不读主口径的来源表、而读同时问到的另一指标的来源表时,按后者核对。"""
    if not src or reads(sql, src):
        return src
    return next((other for other in sources(question, ir, columns) if other.table != src.table and reads(sql, other)), src)


def month(question, ir, connect, today=None):
    """只对单月要求限定整月。保留多月对比、日期区间等独立语义。today 供测试和回放指定日期。"""
    q = re.sub(r"\s+", "", question)
    words = _MONTH.findall(q)
    absolute = _ABSOLUTE.findall(q)
    if _NOT_WHOLE_MONTH.search(q):
        return None
    if words:
        if absolute or re.search(r"\d月", q):
            return None
        today = today or qa_decision._clock(ir, connect)[0]
        periods = {qa_decision._month_range(today, -1 if word.startswith("上") else 0)[0] for word in words}
        if len(periods) != 1:
            return None
        return periods.pop()
    if len(absolute) == 1 and len(re.findall(r"\d月", q)) == 1:
        year, number = map(int, absolute[0])
        if 0 < year < 9999:
            return dt.date(year, number, 1)
    return None


def next_month(first):
    return qa_decision._month_range(first, 0)[1] + dt.timedelta(days=1)


_AGG_TEXT = {"sum": "求和", "count": "计数", "count_distinct": "去重计数", "avg": "取平均", "min": "取最小值", "max": "取最大值"}


def guidance(src, first):
    """写给模型的口径说明,全部来自指标登记:来源表、度量列、聚合方式、时间列和登记的补充说明。"""
    measure = f"按 {src.value} {_AGG_TEXT[src.agg]}" if src.value else _AGG_TEXT[src.agg]
    msg = f"「{src.label}」按本体登记的口径计算：直接查询 {src.table}，{measure}，不得改用其他表或汇总表代替。"
    if src.guidance:
        msg += src.guidance
    if first:
        after = next_month(first)
        msg += f"每项查询的日期范围均为 {src.date} >= '{first}' AND {src.date} < '{after}'。无记录时说明缺数。"
    return msg


def _bound(column, alias, name, single):
    return (
        isinstance(column, exp.Column)
        and column.name.lower() == name
        and (column.table.lower() == alias or (single and not column.table))
    )


def _month_column(expr):
    if isinstance(expr, exp.Substring):
        if expr.args.get("start") == exp.Literal.number(1) and expr.args.get("length") == exp.Literal.number(7):
            return expr.this
    if isinstance(expr, exp.TimeToStr) and expr.args.get("format") == exp.Literal.string("%Y-%m"):
        if isinstance(expr.this, exp.TsOrDsToTimestamp):
            return expr.this.this
    return None


def _day(node):
    """日期字面量，允许写成 date('2025-03-01')。带偏移参数的 date() 不算。"""
    if isinstance(node, exp.Date) and {k for k, v in node.args.items() if v} == {"this"}:
        node = node.this
    return node.this if isinstance(node, exp.Literal) and node.is_string else None


def _matches_month(node, alias, src, first, single, date_only=True):
    """日期条件必须是同一查询块中对明细日期的必要条件，不能靠 SQL 文本命中。"""
    last = qa_decision._month_range(first, 0)[1]
    after = last + dt.timedelta(days=1)
    lower = upper = False
    flipped = {exp.GT: exp.LT, exp.GTE: exp.LTE, exp.LT: exp.GT, exp.LTE: exp.GTE}
    for pred in evidence._predicates(node):
        # 「日期 IS NOT NULL」不改变范围(范围条件本身已排除空值)
        if isinstance(pred, exp.Not) and isinstance(pred.this, exp.Is) and isinstance(pred.this.expression, exp.Null):
            continue
        # 不能在第一个正确条件处停止。后续约束可能将范围缩短为几天，甚至排除整月。
        if not any(
            _bound(col, alias, src.date, single) and col.find_ancestor(exp.Select) is node
            for col in pred.find_all(exp.Column)
        ):
            continue
        # 「'2026-12-01' <= 日期」与「日期 >= '2026-12-01'」等价:统一成列在左边(已确认条件属于本查询块之后再改写)
        if type(pred) in flipped and not pred.this.find(exp.Column) and pred.expression.find(exp.Column):
            pred = flipped[type(pred)](this=pred.expression.copy(), expression=pred.this.copy())
        left, right = pred.this, pred.expression
        # date(列) 去掉了时间部分。字段带时间时，“<= 月末日”只有这种写法才包含月末当天。
        whole = isinstance(left, exp.Date) and {k for k, v in left.args.items() if v} == {"this"}
        if _bound(left.this if whole else left, alias, src.date, single):
            closed = whole or date_only
            if isinstance(pred, exp.Between) and (
                closed and _day(pred.args["low"]) == first.isoformat() and _day(pred.args["high"]) == last.isoformat()
            ):
                lower = upper = True
                continue
            if isinstance(pred, exp.GTE) and _day(right) == first.isoformat():
                lower = True
                continue
            if (isinstance(pred, exp.LT) and _day(right) == after.isoformat()) or (
                isinstance(pred, exp.LTE)
                and (_day(right) == f"{last} 23:59:59" or (closed and _day(right) == last.isoformat()))
            ):
                upper = True
                continue
            if isinstance(pred, exp.Like) and _day(right) in (first.strftime("%Y-%m-%%"), first.strftime("%Y-%m%%")):
                lower = upper = True
                continue
        month = exp.Literal.string(first.strftime("%Y-%m"))
        if (
            isinstance(pred, exp.EQ)
            and right == month
            and _bound(_month_column(left), alias, src.date, single)
        ):
            lower = upper = True
            continue
        # 年月 BETWEEN '2026-05' AND '2026-05':上下界同为所问月份,等同于等号
        if (
            isinstance(pred, exp.Between)
            and pred.args["low"] == month and pred.args["high"] == month
            and _bound(_month_column(left), alias, src.date, single)
        ):
            lower = upper = True
            continue
        return False
    return lower and upper


def _aliases(sources, src):
    return [
        key.lower()
        for key, (_, table) in sources.items()
        if isinstance(table, exp.Table) and evidence._table(table) == src.table
    ]


def _number(node):
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Literal) and re.fullmatch(r"(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?", node.this, re.I):
        return float(node.this)
    return 0.0


_EXACT_CAST = {exp.DataType.Type.DOUBLE, exp.DataType.Type.FLOAT, exp.DataType.Type.DECIMAL}


def _trace(node, scope, src, summed=False):
    """沿派生表、公用表表达式和标量子查询回溯到明细数值列。
    返回 (是否已求和, 换算系数)，不能确认来源时返回 None。summed 表示已在 SUM 之内。"""
    factor = 1.0
    while True:
        # 允许展示时四舍五入、类型转换、对空值填零，以及乘除常数的单位换算。
        node = evidence._main_measure(node)
        if isinstance(node, exp.Cast):
            # 求和之前先转成整数会截掉小数，金额偏低；求和之前只允许转成浮点或定点数。
            if summed and node.to.this not in _EXACT_CAST:
                return None
            node = node.this
        elif isinstance(node, exp.Coalesce) and node.expressions == [exp.Literal.number(0)]:
            node = node.this
        elif isinstance(node, exp.Div) and _number(node.expression):
            factor /= _number(node.expression)
            node = node.this
        elif isinstance(node, exp.Mul) and _number(node.expression):
            factor *= _number(node.expression)
            node = node.this
        elif isinstance(node, exp.Mul) and _number(node.this):
            factor *= _number(node.this)
            node = node.expression
        else:
            break
    if summed and isinstance(node, exp.Case):
        return _trace_case(node, scope, src, factor)
    if isinstance(node, exp.Sum):
        inner = _trace(node.this, scope, src, True)
        return (True, inner[1] * factor) if inner else None
    if isinstance(node, exp.Subquery):
        child = next((s for s in scope.subquery_scopes if s.expression is node.this), None)
        if not child or not isinstance(child.expression, exp.Select) or len(child.expression.expressions) != 1:
            return None
        inner = _trace(child.expression.expressions[0], child, src)
        return (inner[0], inner[1] * factor) if inner else None
    if not isinstance(node, exp.Column):
        return None
    sources = {key.lower(): origin for key, (_, origin) in scope.selected_sources.items()}
    key = node.table.lower() or (next(iter(sources)) if len(sources) == 1 else "")
    origin = sources.get(key)
    name = node.name.lower()
    if isinstance(origin, exp.Table):
        return (False, factor) if evidence._table(origin) == src.table and name == src.value else None
    if not isinstance(origin, Scope) or not isinstance(origin.expression, exp.Select):
        return None
    for field in origin.expression.expressions:
        # SELECT * 的派生表按原列名继续回溯;「t0.*」只展开 t0 的列,回溯时保留这个表限定。
        target: exp.Expression | None
        if field.is_star:
            qualifier = field.table if isinstance(field, exp.Column) else ""
            target = exp.column(name, table=qualifier) if qualifier else exp.column(name)
        else:
            target = field if field.alias_or_name.lower() == name else None
        inner = _trace(target, origin, src) if target is not None else None
        if inner:
            return inner[0], inner[1] * factor
    return None


def _trace_case(node, scope, src, factor):
    """SUM 里的条件取数(CASE WHEN 某一期 THEN 度量列 ELSE 0 END)与写在 WHERE 里的筛选等价(DR-252):
    每个分支要么是登记的度量列,要么是 0 或空值,且各分支的换算系数相同。"""
    branches = [branch.args.get("true") for branch in node.args.get("ifs") or []] + [node.args.get("default")]
    found = [_trace(b, scope, src, True) for b in branches
             if not (b is None or isinstance(b, exp.Null) or (isinstance(b, exp.Literal) and b.is_number and float(b.this) == 0))]
    if not found or any(f is None for f in found) or len({f[1] for f in found if f}) != 1:
        return None
    first = found[0]
    return (first[0], first[1] * factor) if first else None


def _difference(field, scope, src, divisor=None):
    """结果列是同一指标两个合计的差(本期减上期)。"""
    node = evidence._main_measure(field)
    while isinstance(node, exp.Paren):
        node = node.this
    return isinstance(node, exp.Sub) and all(_total_column(side, scope, src, divisor) for side in (node.this, node.expression))


def _total_column(field, scope, src, divisor=None):
    """结果列是明细数值字段的合计，且换算系数与问题要求的金额单位一致。"""
    found = _trace(field, scope, src)
    return bool(found and found[0] and abs(found[1] * (divisor or 1) - 1) < 1e-9)


def _sums(block, src, divisor=None, *, rank_only=False, anywhere=False, change=False):
    """登记的度量列须在结果中求和。change:问的是两期变化,结果列也可以是两个合计的差。"""
    node = block.expression
    if isinstance(node, exp.SetOperation):
        parts = (_sums(part, src, divisor, rank_only=rank_only, anywhere=anywhere, change=change)
                 for part in block.union_scopes)
        return any(parts) if anywhere else all(parts)
    if any(_total_column(field, block, src, divisor) or (change and _difference(field, block, src, divisor))
           for field in node.expressions):
        return True
    # 只问排名第一的产线名称时，求和可以只出现在排序条件中。
    if rank_only and node.args.get("group") and not any(field.find(exp.AggFunc) for field in node.expressions):
        order = node.args.get("order")
        if order and order.expressions:
            key = order.expressions[0]
            return bool(key.args.get("desc")) and _total_column(key.this, block, src, divisor)
    if anywhere and any(
        _total_column(total, scope, src, divisor) for scope in block.traverse() for total in scope.find_all(exp.Sum)
    ):
        return True
    return False


def _reads(scope, src):
    """结果确实取自明细表：直接查询，或经实际引用的派生表、公用表表达式、结果列中的标量子查询。"""
    node = scope.expression
    if isinstance(node, exp.SetOperation):
        return any(_reads(part, src) for part in scope.union_scopes)
    if _aliases(scope.selected_sources, src):
        return True
    if any(isinstance(origin, Scope) and _reads(origin, src) for _, origin in scope.selected_sources.values()):
        return True
    return any(
        isinstance(child.expression.parent, exp.Subquery)
        and child.expression.parent.find_ancestor(exp.Where, exp.Having, exp.Join, exp.Select) is node
        and _reads(child, src)
        for child in scope.subquery_scopes
    )


def _grouped_by_month(node, date_column):
    group = node.args.get("group")
    if not group:
        return False
    fields = {field.alias.lower(): field.unalias() for field in node.expressions if field.alias}
    for key in group.expressions:
        if isinstance(key, exp.Column) and not key.table:
            key = fields.get(key.name.lower(), key)
        elif isinstance(key, exp.Literal) and key.is_int and 1 <= int(key.this) <= len(node.expressions):
            key = node.expressions[int(key.this) - 1].unalias()
        column = _month_column(key)
        if isinstance(column, exp.Column) and column.name.lower() == date_column:
            return True
    return False


_UNIT = re.compile(r"(?:多少|几|单位[为是]?|以|按)\s*(千克|公斤|吨|件|台|套|个|批)")


def requested_unit(question):
    if _UNIT_ASKED.search(question):
        return ""
    match = _UNIT.search(question)
    return match[1] if match else ""


def unit_summary(results, unit, src=None):
    """只解释已经核对过的原始合计，避免模型将提问中的量词当成数据单位。"""
    label = src.label if src else "该指标"
    row = results[0]["data"]["rows"]
    # 没有行，或空集上的合计为空值，都是该范围没有明细记录，不能只说“见查询结果”。
    if not row or (len(row) == 1 and len(row[0]) == 1 and next(iter(row[0].values())) is None):
        return f"所查范围内没有{label}的明细记录，无法给出结果。"
    if len(row) == 1 and len(row[0]) == 1:
        value = next(iter(row[0].values()))
        if isinstance(value, (int, float)):
            amount = f"{value:,}".removesuffix(".0")
            return f"按明细汇总，{label}为 {amount}{' ' + unit if unit else ''}。"
    return f"{label}的计量单位为{unit}，各项结果见查询结果。" if unit else f"{label}的原始统计值见查询结果。"


def plant_total(question):
    """问的是不分组的总计(「全厂一共」「合计」),不是分组、排名或趋势。只认通用问法。"""
    return bool(
        re.search(r"全厂|全公司|全部|一共|总计|合计|总[^\s体]{0,4}(?:是多少|多少)", question)
        and not re.search(r"按|各|分别|分组|每|排名|最高|最低|最多|最少|趋势|对比", question)
    )


def analysis_problem(sql, title, results, question, ir, columns=None, unit=None):
    """校验子分析的粒度。改写不能把分组结果替换成总计或第一名。"""
    if any(item["sql"].strip().rstrip(";") == sql.strip().rstrip(";") for item in results):
        return "该查询与已有结果重复，请保留子分析要求的分组和筛选条件。"
    src = checked_source(question, sql, source(question, ir, columns), ir, columns)
    if src is None:
        return ""
    if requested_unit(question) and src.agg == "sum":
        # 未登记换算依据时，不允许模型自行缩放合计，或给结果列标注推测的单位。
        tree = evidence.parse(sql)
        if not any(isinstance(evidence._main_measure(x), exp.Sum) for x in tree.expressions):
            return f"请直接汇总{src.label}，不得自行换算单位。"
        labels = re.findall(r"[件吨](?=数)|(?<=[（(])(?:件|吨|千克|台|个|批|套|公斤)(?=[)）])", title + sql)
        if any(label != unit for label in labels):
            return "请去掉未经核实的计量单位。"
    if not results and plant_total(question) and evidence.parse(sql).args.get("group"):
        return f"请先按全部{src.label}明细给出合计，分组结果不能替代总计。"
    if re.search(r"月度|按月|各月|每月|逐月", title):
        if not _grouped_by_month(evidence.parse(sql), src.date):
            return f"按月统计{src.label}须按 {src.date} 的年月分组。"
    return ""


_AGG_NODE = {"count": exp.Count, "count_distinct": exp.Count, "avg": exp.Avg, "min": exp.Min, "max": exp.Max}


def _aggregates(block, src):
    """非求和类指标:结果里有与登记聚合方式相同、且作用在登记度量列上的聚合。"""
    kind = _AGG_NODE[src.agg]
    for scope in block.traverse():
        for node in scope.expression.find_all(kind):
            if node.find_ancestor(exp.Select) is not scope.expression or node.find_ancestor(exp.Where, exp.Having):
                continue                    # 别的查询块里的,或只是筛选条件里的聚合,不是结果
            inner = node.this
            distinct = isinstance(inner, exp.Distinct)
            if src.agg == "count_distinct" and not distinct:
                continue
            if distinct:
                inner = inner.expressions[0] if inner.expressions else None
            if src.agg == "count" and (inner is None or isinstance(inner, exp.Star)) and _reads(scope, src):
                return True
            if inner is not None and _trace(inner, scope, src):
                return True
    return False


def _claims(block, src):
    """结果列以该指标的名称或同义词命名(冒用指标名):这一列必须确实按登记口径计算。"""
    node = block.expression
    if not isinstance(node, exp.Select):
        return []
    names = {w.lower() for w in src.words}
    return [f for f in node.expressions if (f.alias or "").lower() in names]


def problem(question, sql, src, first, *, date_only=True, siblings=()):
    """以结果的物理来源和实际聚合字段为准，防止 CTE、注释或空关联冒充明细。
    date_only=False 表示日期字段带时间部分，此时“<= 月末日”会漏掉月末当天，不予接受。
    siblings 是同一问题里问到的、同一来源表上的其他指标:这条查询算的是其中任一个即可。"""
    reason = f"请直接使用{src.label}登记的来源表 {src.table}，核对统计口径。"
    try:
        block = build_scope(evidence.parse(sql))
        if not block or not _reads(block, src):
            return reason
        scopes = list(block.traverse())
        if any(len(_aliases(scope.selected_sources, src)) > 1 for scope in scopes):
            return reason
        if first:
            for scope in scopes:
                inputs = scope.selected_sources
                for alias in _aliases(inputs, src):
                    if not _matches_month(scope.expression, alias, src, first, len(inputs) == 1, date_only):
                        return f"请按 {src.table}.{src.date} 限定 {first:%Y年%m月}，不得改用其他月份。"
        q = _RECORD_COUNT.sub("", question)
        if _DERIVED.search(q):
            return ""                       # 平均、占比、增速:由合计再运算,不要求结果列直接是合计
        # “超过100万元”是筛选条件，不是要求的金额单位。
        unit = re.search(r"(?<![\d.一二三四五六七八九十百千两几])([万亿])元", question)
        divisor = {"亿": 100000000, "万": 10000}[unit[1]] if unit else None
        # 问题没有指定单位时,合计按万、亿换算显示也算同一口径;指定了单位就必须按该单位
        scales = (divisor,) if divisor else (None, 10000, 100000000)
        rank_only = bool(re.search(r"最高|最多|最大", question))
        anywhere = bool(_RATIO.search(question))
        change = bool(_CHANGE.search(question))

        def computed(target):
            if target.agg == "sum":
                return any(_sums(block, target, d, rank_only=rank_only, anywhere=anywhere, change=change)
                           for d in scales)
            return _aggregates(block, target)
        # 求和类指标:以指标名命名的结果列须确实是登记度量列的合计(不能把别的量冒充成「销售额」)
        claimed = [f for f in _claims(block, src)
                   if src.agg == "sum" and not any(_total_column(f, block, src, d) for d in scales)]
        if claimed:
            return f"结果列「{claimed[0].alias}」须按登记口径计算{src.label}。"
        if computed(src) or any(computed(other) for other in siblings):
            return ""
        if (not src.agg.startswith("count") and (_COUNT_ASKED.search(question) or _RECORD_COUNT.search(question))
                and _counts(block) and not _claims(block, src)):
            return ""                       # 问的是笔数、条数:计数回答,不必求和
        if _MULTI_PART.search(q) and _answers_another_part(block, src, question):
            return ""
        if (_DETAIL_ASKED.search(q) and not _TOTAL_ASKED.search(q)
                and not any(scope.expression.find(exp.AggFunc) for scope in scopes)):
            return ""                       # 列明细(「报工明细」):没有问合计,也没有聚合
        if src.agg == "sum":
            return f"{src.label}应按 {src.table}.{src.value} 字段求和{'，并核对金额单位' if divisor else ''}。"
        return f"{src.label}应按 {src.table}.{src.value or '记录'} {_AGG_TEXT[src.agg]}。"
    except (SqlglotError, ValueError, RecursionError):
        return reason


def _answers_another_part(block, src, question):
    """多部分问题里,这条查询只算另一部分:有聚合结果,且既不碰登记的度量列,也不以本指标命名;
    只有计数时,问题须确实问了条数、笔数一类计数。"""
    node = block.expression
    if not isinstance(node, exp.Select) or _claims(block, src):
        return False
    fields = [f for f in node.expressions if f.find(exp.AggFunc)]
    if not fields:
        return False
    for scope in block.traverse():
        for column in scope.expression.find_all(exp.Column):
            if column.name.lower() == src.value and _trace(column, scope, src) is not None:
                return False
    aggregates = [a for f in fields for a in f.find_all(exp.AggFunc)]
    if all(isinstance(a, exp.Count) for a in aggregates):
        return bool(_COUNT_ASKED.search(question) or _RECORD_COUNT.search(question))
    return True


def _counts(block):
    node = block.expression
    return isinstance(node, exp.Select) and any(f.find(exp.Count) for f in node.expressions)
