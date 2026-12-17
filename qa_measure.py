"""制造业示例库的明细口径。约束原始查询、改写和复用的 SQL，不依赖表别名权重。"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, build_scope

import qa_decision
import query_evidence as evidence


@dataclass(frozen=True)
class Source:
    table: str
    date: str
    value: str
    label: str


SALES = Source("fact_sales_order", "order_date", "amount", "销售订单")
OUTPUT = Source("fact_production_output", "output_date", "quantity", "生产产出记录")
SAMPLE_OUTPUT = Source(OUTPUT.table, "stat_date", "qty_actual", OUTPUT.label)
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
_OUTPUT_TOTAL = re.compile(r"产量|累计|总产出|产出最多|合计|生产了?(?:多少|几)|数量")
# 差值、占比由多个合计再运算得到，合计不一定直接出现在结果列。
_RATIO = re.compile(r"占比|比例|比重|同比|环比|对比|相比|比较|增长|增速|增幅|差")
# 同一问题还问了别的指标时，该指标可以单独成一条查询。
_MAIN_ALIAS = re.compile(r"销售|金额|收入|营收|amount|sales|revenue", re.I)
_COUNT_MEASURE = re.compile(r"订单数|订单量|笔数|单数|客户数|数量|多少[笔单条个]")
_OTHER_MEASURE = re.compile(r"毛利|利润|成本|订单数|订单量|笔数|单数|数量|销量|客户数|折扣")


def source(question, ir, columns=None):
    """只在具备相应业务表的本体中识别明细口径。工单、计划和报工分开处理。"""
    q = re.sub(r"\s+", "", question)
    tables = {(o.get("table") or "").lower() for o in (ir or {}).get("objects", [])}
    if OUTPUT.table in tables:
        detail = re.search(r"(?:生产产出|报工|产出|生产实绩)(?:的)?(?:明细|记录)|fact_production_output", q, re.I)
        plant = re.search(r"全厂|工厂|产线|生产线", q)
        production = re.search(
            r"生产产出|生产产量|实际产量|总产量|生产了?(?:多少|几)(?:件|吨|台|个|套|批|千克|公斤)", q
        ) or (plant and "产量" in q[plant.end() :])
        if detail or (production and not re.search(r"计划|工单|生产订单|日汇总|预测|目标|产能", q)):
            if columns:
                fields = {c.lower() for c in columns(OUTPUT.table)}
                if {SAMPLE_OUTPUT.date, SAMPLE_OUTPUT.value} <= fields and OUTPUT.value not in fields:
                    return SAMPLE_OUTPUT
            return OUTPUT
    if SALES.table in tables:
        if re.search(r"(?:销售(?:订单|单)?|销单)的?(?:明细|记录)|fact_sales_order", q, re.I):
            return SALES
        if (_MONTH.search(q) or _ABSOLUTE.search(q)) and re.search(
            r"销售(?:额|收入|订单|金额|单)|销单|营收|销售总额|销售总收入|订单总金额", q
        ):
            return SALES
    return None


_SALES_MEASURE = re.compile(r"销售(?:总?额|总?收入|金额)|营收|订单(?:总)?金额")


def companion(question, src, ir, columns=None):
    """同一问题里同时问到的另一种明细口径(如「总产量和销售额分别是多少」)。没有时返回 None。
    主口径只有一个;问到的另一个指标由各自的明细表计算,按那张表的口径核对,不能拿主口径去拒绝它。"""
    tables = {(o.get("table") or "").lower() for o in (ir or {}).get("objects", [])}
    if src in (OUTPUT, SAMPLE_OUTPUT):
        return SALES if SALES.table in tables and _SALES_MEASURE.search(question) else None
    if src == SALES:
        other = source(_SALES_MEASURE.sub("", question), ir, columns)
        return other if other in (OUTPUT, SAMPLE_OUTPUT) else None
    return None


def reads(sql, src):
    """查询的结果是否取自该明细表(解析不了按未读取处理)。"""
    try:
        block = build_scope(evidence.parse(sql))
        return bool(block) and _reads(block, src)
    except (SqlglotError, ValueError, RecursionError):
        return False


def checked_source(question, sql, src, ir, columns=None):
    """这条查询应按哪个明细口径核对:不读主口径明细、而读同时问到的另一口径明细时,按后者核对。"""
    other = companion(question, src, ir, columns) if src else None
    if other and not reads(sql, src) and reads(sql, other):
        return other
    return src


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


def guidance(src, first):
    msg = f"按{src.label}明细计算，直接查询 {src.table}，数值字段为 {src.value}。不得用日汇总代替。"
    if src == SAMPLE_OUTPUT:
        msg += "产量按 qty_actual 求和，按产线统计使用产出记录的 line_id。"
    elif src == OUTPUT:
        msg += (
            "产量按 quantity 求和。按产线分析时，从产出记录经 order_id 关联生产工单，再经 line_id 关联产线。"
            "全厂合计无需关联厂区。不得按地点、仓库或名称推测归属。若查询最高产线的月度趋势，按 output_date 的年月分组，并用子查询筛选产线。"
        )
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
        if (
            isinstance(pred, exp.EQ)
            and right == exp.Literal.string(first.strftime("%Y-%m"))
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
        # SELECT * 的派生表按原列名继续回溯。
        target = exp.column(name) if field.is_star else field if field.alias_or_name.lower() == name else None
        inner = _trace(target, origin, src) if target is not None else None
        if inner:
            return inner[0], inner[1] * factor
    return None


def _total_column(field, scope, src, divisor=None):
    """结果列是明细数值字段的合计，且换算系数与问题要求的金额单位一致。"""
    found = _trace(field, scope, src)
    return bool(found and found[0] and abs(found[1] * (divisor or 1) - 1) < 1e-9)


def _sums(block, src, divisor=None, *, rank_only=False, anywhere=False, other=""):
    """主指标字段须在结果中求和。同一明细上的其他聚合（毛利、订单数）不受限制。"""
    node = block.expression
    if isinstance(node, exp.SetOperation):
        return all(
            _sums(part, src, divisor, rank_only=rank_only, anywhere=anywhere, other=other)
            for part in block.union_scopes
        )
    if any(_total_column(field, block, src, divisor) for field in node.expressions):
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
    if other:
        # 多指标问题里这条 SQL 只算另一个指标(毛利、订单数)。结果列不得冒用主指标的名称，
        # 只有计数时问题须确实问到了计数类指标。
        fields = [field for field in node.expressions if field.find(exp.AggFunc)]
        totals = [total for field in fields for total in field.find_all(exp.AggFunc)]
        return bool(totals) and not any(
            column.name.lower() == src.value for total in totals for column in total.find_all(exp.Column)
        ) and not any(_MAIN_ALIAS.search(field.alias_or_name or "") for field in fields) and (
            not all(isinstance(total, exp.Count) for total in totals) or bool(_COUNT_MEASURE.search(other))
        )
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


# 从实际报工记录核对单位。保留未关联到工单或产品的行，避免仅凭部分产品推断全厂单位。
UNIT_SQL = """SELECT DISTINCT TRIM(p.unit) AS unit
    FROM fact_production_output o
    LEFT JOIN fact_production_order po ON po.order_id=o.order_id
    LEFT JOIN dim_product p ON p.prod_id=po.prod_id LIMIT 2"""
_UNIT = re.compile(r"(?:多少|几|单位[为是]?|以|按)\s*(千克|公斤|吨|件|台|套|个|批)")


def requested_unit(question):
    if _UNIT_ASKED.search(question):
        return ""
    match = _UNIT.search(question)
    return match[1] if match else ""


def unit_summary(results, unit):
    """只解释已经核对过的原始产量，避免模型将提问中的量词当成数据单位。"""
    row = results[0]["data"]["rows"]
    # 没有行，或空集上的合计为空值，都是该范围没有产出记录，不能只说“见查询结果”。
    if not row or (len(row) == 1 and len(row[0]) == 1 and next(iter(row[0].values())) is None):
        return "所查范围内没有产出记录，无法给出产量。"
    if len(row) == 1 and len(row[0]) == 1:
        value = next(iter(row[0].values()))
        if isinstance(value, (int, float)):
            amount = f"{value:,}".removesuffix(".0")
            return f"按产出明细汇总，产量为 {amount}{' ' + unit if unit else ''}。"
    return f"产出明细的计量单位为{unit}，各项产量见查询结果。" if unit else "产出明细的原始统计值见查询结果。"


def plant_total(question):
    return bool(
        re.search(r"全厂|一共|总产量|全部生产产出", question)
        and not re.search(r"按|各|分别|分组|每|排名|最高|最低|最多|最少|趋势|对比", question)
    )


def analysis_problem(sql, title, results, question, ir, columns=None, unit=None):
    """校验子分析的粒度。改写不能把分组结果替换成总计或第一名。"""
    if any(item["sql"].strip().rstrip(";") == sql.strip().rstrip(";") for item in results):
        return "该查询与已有结果重复，请保留子分析要求的分组和筛选条件。"
    src = source(question, ir, columns)
    if src in (OUTPUT, SAMPLE_OUTPUT):
        src = checked_source(question, sql, src, ir, columns)
    if src not in (OUTPUT, SAMPLE_OUTPUT):
        return ""
    if requested_unit(question):
        # 型号、包装和件重均未给出时，不允许模型自行缩放产量，或给结果列标注推测的单位。
        tree = evidence.parse(sql)
        if not any(isinstance(evidence._main_measure(x), exp.Sum) for x in tree.expressions):
            return "请直接汇总产出数量，不得自行换算单位。"
        labels = re.findall(r"[件吨](?=数)|(?<=[（(])(?:件|吨|千克|台|个|批|套|公斤)(?=[)）])", title + sql)
        if any(label != unit for label in labels):
            return "请去掉未经核实的计量单位。"
    if not results and plant_total(question) and evidence.parse(sql).args.get("group"):
        return "请先按全部产出明细给出合计，分组结果不能替代总产量。"
    if re.search(r"月度|按月|各月|每月|逐月", title):
        if not _grouped_by_month(evidence.parse(sql), src.date):
            return f"按月统计产量须按产出日期 {src.date} 的年月分组。"
    return ""


def problem(question, sql, src, first, *, date_only=True):
    """以结果的物理来源和实际聚合字段为准，防止 CTE、注释或空关联冒充明细。
    date_only=False 表示日期字段带时间部分，此时“<= 月末日”会漏掉月末当天，不予接受。"""
    reason = f"请直接使用{src.label}明细表 {src.table}，核对统计口径。"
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
            if (
                src == SALES
                and re.search(r"销售(?:总?额|总?收入|金额)|营收|订单(?:总)?金额", question)
                and not re.search(r"平均|均价|每笔|单笔|占比|增速|增长率|毛利率", question)
            ):
                # “超过100万元”是筛选条件，不是要求的金额单位。
                unit = re.search(r"(?<![\d.一二三四五六七八九十百千两几])([万亿])元", question)
                divisor = {"亿": 100000000, "万": 10000}[unit[1]] if unit else None
                if not _sums(block, src, divisor, other=question if _OTHER_MEASURE.search(question) else ""):
                    return "请按销售订单的 amount 字段求和，并核对金额单位。"
        if src in (OUTPUT, SAMPLE_OUTPUT) and _OUTPUT_TOTAL.search(_RECORD_COUNT.sub("", question)):
            if not _sums(
                block,
                src,
                rank_only=bool(re.search(r"最高|最多|最大", question)),
                anywhere=bool(_RATIO.search(question)),
            ):
                return f"产量应按 {src.table}.{src.value} 对产出记录求和。"
    except (SqlglotError, ValueError, RecursionError):
        return reason
    return ""
