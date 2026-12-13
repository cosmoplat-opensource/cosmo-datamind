"""A bounded example for product-line sales. Do not silently discard extra filters."""

import re
from dataclasses import dataclass

from query_evidence import numeric_count

TABLES = {"fact_sales_order", "dim_product", "dim_product_line"}


@dataclass(frozen=True)
class Request:
    year: str
    orders: str
    basis: str

    @property
    def margin(self):
        return "gross_profit_standard" if self.basis == "标准" else "gross_profit_actual"

    @property
    def label(self):
        return self.year + self.orders

    @property
    def ratio(self):
        return self.basis + "毛利率"


def scope(question):
    matched = re.fullmatch(
        r"(?:请问|请)?([0-9]{4}年)?(?:按产品线(?:看|统计|查看|分析)?|各产品线)的?"
        r"(全部订单|已交付订单|全部|已交付)?的?销售额(?:和|及|与|、)(实际|标准)?毛利率(?:是多少|多少)?[。？?]?",
        re.sub(r"\s+", "", question),
    )
    if not matched:
        return None
    orders = matched[2] or ""
    if orders and not orders.endswith("订单"):
        orders += "订单"
    return Request(matched[1] or "", orders, matched[3] or "")


def followup(previous, reply):
    target = scope(previous)
    if not target or (target.orders and target.basis):
        return ""
    choice = re.fullmatch(
        r"(?:按|只看|看)?(全部订单|已交付订单|全部|已交付)?[、，,和]?(实际|标准)?(?:毛利率)?[。？?]?",
        re.sub(r"\s+", "", reply),
    )
    if not choice or not (choice[1] or choice[2]):
        return ""
    return f"{target.year}各产品线{choice[1] or target.orders}销售额和{choice[2] or target.basis}毛利率"


def sql_for(target, with_margin):
    amounts = numeric_count("s.amount")
    fields = f"CASE WHEN {amounts}=COUNT(*) THEN ROUND(SUM(s.amount),2) END AS 销售额_元"
    if with_margin:
        profits = numeric_count(f"s.{target.margin}")
        fields += (
            f", COUNT(*)-{profits} AS 缺毛利笔数, "
            f"CASE WHEN {amounts}=COUNT(*) AND {profits}=COUNT(*) "
            f"THEN ROUND(100.0*SUM(s.{target.margin})/NULLIF(SUM(s.amount),0),2) END AS {target.ratio}_pct"
        )
    predicates = []
    if target.orders == "已交付订单":
        predicates.append("s.status='delivered'")
    if target.year:
        year = int(target.year[:-1])
        predicates.append(f"substr(s.order_date,1,4)='{year:04d}'")
    where = " WHERE " + " AND ".join(predicates) if predicates else ""
    return (
        "SELECT l.prod_line_id AS 产品线编号, COALESCE(l.prod_line_name,'未归属') AS 产品线, "
        + fields
        + " FROM fact_sales_order s LEFT JOIN dim_product p ON s.prod_id=p.prod_id"
        " LEFT JOIN dim_product_line l ON p.prod_line_id=l.prod_line_id"
        + where
        + " GROUP BY l.prod_line_id,l.prod_line_name ORDER BY l.prod_line_id"
    )


def plan(conn, target, blocking):
    """Check dimension grain before aggregating facts, even with stale ontology evidence."""
    fields = {row[1].lower() for row in conn.execute("PRAGMA table_info(fact_sales_order)")}
    for table, key in (("dim_product", "prod_id"), ("dim_product_line", "prod_line_id")):
        cols = list(conn.execute(f"PRAGMA table_info({table})"))
        if [r[1].lower() for r in cols if r[5]] != [key]:
            return {"analyses": [], "unavailable": "无法确认产品和产品线的唯一键，请先核实关联粒度。"}
        required = {"prod_line_id"} if table == "dim_product" else {"prod_line_name"}
        if not required.issubset({r[1].lower() for r in cols}):
            return {"analyses": [], "unavailable": "缺少产品线编号或名称，请核实维表字段。"}
    if not target.orders or not target.basis:
        options = []
        if not target.orders:
            options.append("全部订单或已交付订单")
        if not target.basis:
            options.append("实际毛利率或标准毛利率")
        example = (target.orders or "已交付订单") + "，" + (target.basis or "实际") + "毛利率"
        return {
            "analyses": [],
            "unavailable": f"请确认{target.year}产品线统计范围，选择"
            + "、".join(options)
            + f"。可直接回复“{example}”。",
        }
    if target.year and "order_date" not in fields:
        return {"analyses": [], "unavailable": f"缺少订单日期，无法限定{target.year}的范围。"}
    if not {"amount", "prod_id"}.issubset(fields) or (target.orders == "已交付订单" and "status" not in fields):
        return {"analyses": [], "unavailable": "缺少订单金额、产品或交付状态，无法确认统计范围。"}
    full = sql_for(target, True)
    reason = blocking(sql=full) if target.margin in fields else f"缺少{target.basis}毛利字段。"
    name = target.label
    metrics = ["销售额_元"] if reason else ["销售额_元", target.ratio + "_pct"]
    return {
        "analyses": [
            {
                "title": name + " · 分产品线" + ("销售额" if reason else "销售额和" + target.ratio),
                "sql": sql_for(target, False) if reason else full,
                "chart": {"type": "bar", "x": "产品线", "y": metrics},
            }
        ],
        "note": name + f"，按产品线汇总。{target.ratio}按{target.basis}毛利合计除以销售额合计计算。",
        "unavailable": reason,
    }


def verified_status(question, results, plan):
    target = scope(question)
    if not target or not target.orders or not target.basis or len(results) != 1 or results[0].get("unverified"):
        return None
    rows = results[0]["data"]["rows"]
    if not rows or results[0]["sql"] not in (sql_for(target, True), sql_for(target, False)):
        return None
    computed = []
    requested = ["销售额", target.ratio]
    for name, col in zip(requested, ("销售额_元", target.ratio + "_pct"), strict=True):
        valid = sum(row.get(col) is not None for row in rows)
        if valid:
            computed.append(name if valid == len(rows) else "部分产品线" + name)
    state = "answered" if requested == computed else ("partial" if computed else "unanswered")
    reason = ""
    if state != "answered":
        reason = (
            plan.get("unavailable")
            or f"部分产品线的金额或{target.basis}毛利缺失、格式无效，或销售额合计为零。无法计算的位置保留为空。"
        )
    return {"state": state, "requested": requested, "computed": computed, "reason": reason}


def rule_cards(question, results):
    """Show the two actual formulas, without attributing them to unrelated catalog entries."""
    target = scope(question)
    if not target or not target.orders or not target.basis or len(results) != 1 or results[0].get("unverified"):
        return None
    sql = results[0]["sql"]
    if sql not in (sql_for(target, True), sql_for(target, False)):
        return None
    basis = target.label

    def card(name, unit, col, formula):
        return {
            "name": name,
            "table": "fact_sales_order",
            "col": col,
            "unit": unit,
            "layer": "本次计算",
            "caliber": basis + "，按产品线计算。" + formula,
            "runtime": True,
        }

    cards = [card("销售额", "元", "amount", "销售额为订单金额合计。")]
    if sql == sql_for(target, True):
        cards.append(
            card(
                target.ratio,
                "%",
                target.margin,
                f"{target.basis}毛利合计 ÷ 销售额合计 × 100。金额或毛利缺失、格式无效或分母为零时留空。",
            )
        )
    return cards
