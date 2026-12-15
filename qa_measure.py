"""制造业示例库的明细口径。约束原始查询、改写和复用的 SQL，不依赖表别名权重。"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import build_scope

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
_MONTH = re.compile(r"本(?:自然)?月|这个月|当前(?:自然)?月(?:份)?|当月|上(?:一?个|一自然)?月")
_ABSOLUTE = re.compile(r"(?<!\d)(\d{4})年(1[0-2]|0?[1-9])月(?!\d)")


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


def month(question, ir, connect):
    """只对单月要求限定整月。保留多月对比、日期区间等独立语义。"""
    q = re.sub(r"\s+", "", question)
    words = _MONTH.findall(q)
    absolute = _ABSOLUTE.findall(q)
    if words:
        today = qa_decision._clock(ir, connect)[0]
        periods = {qa_decision._month_range(today, -1 if word.startswith("上") else 0)[0] for word in words}
        if len(periods) != 1 or absolute or re.search(r"环比|同比|去年同期", q):
            return None
        return periods.pop()
    if len(absolute) == 1 and not re.search(r"至|到\d|[~～]|同比|环比|月[-—、及和与]\d", q):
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


def _matches_month(node, alias, src, first, single):
    """日期条件必须是同一查询块中对明细日期的必要条件，不能靠 SQL 文本命中。"""
    last = qa_decision._month_range(first, 0)[1]
    after = last + dt.timedelta(days=1)
    lower = upper = False
    for pred in evidence._predicates(node):
        left, right = pred.this, pred.expression
        if isinstance(pred, exp.Between) and _bound(left, alias, src.date, single):
            if pred.args["low"] == exp.Literal.string(first.isoformat()) and pred.args["high"] == exp.Literal.string(
                last.isoformat()
            ):
                return True
        if not isinstance(right, exp.Literal) or not right.is_string:
            continue
        if _bound(left, alias, src.date, single):
            lower |= isinstance(pred, exp.GTE) and right.this == first.isoformat()
            upper |= (isinstance(pred, exp.LT) and right.this == after.isoformat()) or (
                isinstance(pred, exp.LTE) and right.this == last.isoformat()
            )
            if isinstance(pred, exp.Like) and right.this == first.strftime("%Y-%m-%%"):
                return True
        if isinstance(pred, exp.EQ) and right.this == first.strftime("%Y-%m"):
            if _bound(_month_column(left), alias, src.date, single):
                return True
    return lower and upper


def _aliases(sources, src):
    return [
        key.lower()
        for key, (_, table) in sources.items()
        if isinstance(table, exp.Table) and evidence._table(table) == src.table
    ]


def _sums(block, src):
    """每层聚合按各自的表别名验证，包括限定排名范围的子查询。"""
    for scope in block.traverse():
        sources = scope.selected_sources
        for total in scope.find_all(exp.Sum):
            aliases = _aliases(sources, src)
            if len(aliases) != 1 or not _bound(total.this, aliases[0], src.value, len(sources) == 1):
                return False
    return any(block.find_all(exp.Sum))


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
    match = _UNIT.search(question)
    return match[1] if match else ""


def unit_summary(results, unit):
    """只解释已经核对过的原始产量，避免模型将提问中的量词当成数据单位。"""
    row = results[0]["data"]["rows"]
    if len(row) == 1 and len(row[0]) == 1:
        value = next(iter(row[0].values()))
        if isinstance(value, (int, float)):
            amount = f"{value:,}".removesuffix(".0")
            return f"按产出明细汇总，产量为 {amount}{' ' + unit if unit else ''}。"
    return f"产出明细的计量单位为{unit}，各项产量见查询结果。" if unit else "产出明细的原始统计值见查询结果。"


def analysis_problem(sql, title, results, question, ir, columns=None, unit=None):
    """校验子分析的粒度。改写不能把分组结果替换成总计或第一名。"""
    if any(item["sql"].strip().rstrip(";") == sql.strip().rstrip(";") for item in results):
        return "该查询与已有结果重复，请保留子分析要求的分组和筛选条件。"
    src = source(question, ir, columns)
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
    if (
        not results
        and re.search(r"全厂|一共|总产量|全部生产产出", question)
        and not re.search(r"按|各|分别|分组|每|排名|最高|最低|最多|最少|趋势|对比", question)
    ):
        if evidence.parse(sql).args.get("group"):
            return "请先按全部产出明细给出合计，分组结果不能替代总产量。"
    if re.search(r"月度|按月|各月|每月|逐月", title):
        if not _grouped_by_month(evidence.parse(sql), src.date):
            return f"按月统计产量须按产出日期 {src.date} 的年月分组。"
    return ""


def problem(question, sql, src, first):
    """以主查询的物理来源和实际聚合字段为准，防止 CTE、注释或空关联冒充明细。"""
    reason = f"请直接使用{src.label}明细表 {src.table}，核对统计口径。"
    try:
        tree = evidence.parse(sql)
        block = build_scope(tree)
        if not isinstance(tree, exp.Select) or not block:
            return reason
        sources = block.selected_sources
        matches = _aliases(sources, src)
        if len(matches) != 1:
            return reason
        alias, single = matches[0], len(sources) == 1
        if first and not _matches_month(tree, alias, src, first, single):
            return f"请按 {src.table}.{src.date} 限定 {first:%Y年%m月}，不得改用其他月份。"
        if src in (OUTPUT, SAMPLE_OUTPUT) and re.search(
            r"产量|累计|总产出|产出最多|合计|生产了?(?:多少|几)|数量", question
        ):
            if not _sums(block, src):
                return f"产量应按 {src.table}.{src.value} 对产出记录求和。"
    except (SqlglotError, ValueError, RecursionError):
        return reason
    return ""
