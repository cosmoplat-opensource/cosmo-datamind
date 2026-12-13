"""Read-only monthly measurements supported by the built-in manufacturing example."""
import re

from query_evidence import numeric_count


def columns(conn, table):
    if table not in ('fact_sales_order', 'fact_production_output'):
        raise ValueError('Unsupported monthly measurement table')
    return {row[1].lower() for row in conn.execute(f'PRAGMA table_info("{table}")')}


def sales_query(fields, months=()):
    if not {'order_date', 'amount'} <= fields:
        return ''
    if 'gross_profit_actual' in fields:
        profit = 'sum(gross_profit_actual)'
        required = 'gross_profit_actual'
    elif 'cost' in fields:
        profit = '(sum(amount) - sum(cost))'
        required = 'cost'
    else:
        return ''
    # A missing amount or cost leaves the group unevaluable, not a zero-profit order.
    profit = f'CASE WHEN {numeric_count("amount")}=count(*) AND {numeric_count(required)}=count(*) THEN {profit} END'
    where = ''
    if months:
        if (len(months) != 2 or
                not all(isinstance(m, str) and re.fullmatch(r'[0-9]{4}-(?:0[1-9]|1[0-2])', m) for m in months)
                or months[0] > months[1]):
            raise ValueError('无效的月份范围')
        where = f" WHERE substr(order_date,1,7) BETWEEN '{months[0]}' AND '{months[1]}'"
    return (f'SELECT substr(order_date,1,7) AS 月, CASE WHEN {numeric_count("amount")}=count(*) THEN round(sum(amount)/10000.0,2) END AS 收入_万, '
            f'round(({profit})/10000.0,2) AS 毛利_万, '
            f'round(100.0*({profit})/nullif(sum(amount),0),2) AS 毛利率_pct '
            f'FROM fact_sales_order{where} GROUP BY 1 ORDER BY 1')


def production_query(fields):
    for day, qty in [('output_date', 'quantity'), ('stat_date', 'qty_actual')]:
        if {day, qty} <= fields:
            return (f'SELECT substr({day},1,7) m, CASE WHEN {numeric_count(qty)}=count(*) THEN round(sum({qty}),0) END qty '
                    'FROM fact_production_output GROUP BY 1 ORDER BY 1')
    return ''


def requested_margin(question):
    return bool(re.search(r'毛利率|gross\s+margin', question, re.I))


def month_range(question):
    """Return () for all months, a closed month range, or None for unsupported filters."""
    date = r'(\d{4})\s*(?:年|-)\s*(1[0-2]|0?[1-9])(?:月)?'
    question = re.sub(r'\s+', '', question).strip('，。？！?!')
    period = re.search(date + r'(?:(?:至|到|~|～)' + date + r')?', question)
    months = ()
    if period:
        y1, m1, y2, m2 = period.groups()
        months = (f'{y1}-{int(m1):02d}', f'{y2 or y1}-{int(m2 or m1):02d}')
        if months[0] > months[1]:
            return None
        question = question[:period.start()] + question[period.end():]
    rest = re.sub(r'请问|请|统计|查询|分析|展示|计算|查看|按|各|每|订单|销售|月份|月度|月|的|毛利率|和|与|及|收入|营收|毛利|趋势|[，、,]', '', question)
    return None if rest else months


def answer_status(question, plan, results, definition=None):
    """A successful companion query never satisfies a missing primary measurement."""
    labels = [a.get('title') or '分析' for a in (plan.get('analyses') or [])]
    computed = [r.get('title', '分析') for r in results if r['data']['rows'] and not r.get('unverified')]
    if not requested_margin(question):
        missing = [label for label in labels if label not in computed]
        if not missing and computed:
            return {'state': 'answered', 'basis': 'plan', 'requested': labels, 'computed': computed, 'reason': ''}
        return {'state': 'partial' if computed else 'unanswered', 'basis': 'plan', 'requested': labels, 'computed': computed,
                'reason': plan.get('unavailable') or '未获得可确认的结果' + (' · ' + '、'.join(missing) if missing else '')}
    requested = []
    without_ratio = re.sub(r'毛利率', '', question)
    if re.search(r'收入|营收', without_ratio):
        requested.append('收入')
    if '毛利' in without_ratio:
        requested.append('毛利')
    requested.append('毛利率')
    for result in results:
        rows = result['data']['rows']
        if definition and result['sql'] == definition and rows and not result.get('unverified'):
            names = {'收入': '收入_万', '毛利': '毛利_万', '毛利率': '毛利率_pct'}
            counts = {name: sum(row.get(names[name]) is not None for row in rows) for name in requested}
            computed = [name if counts[name] == len(rows) else '部分月份' + name for name in requested if counts[name]]
            if all(value == len(rows) for value in counts.values()):
                state, reason = 'answered', ''
            else:
                state = 'partial' if computed else 'unanswered'
                reason = '部分月份的金额或毛利数据缺失、格式无效，或收入合计为零。'
            return {'state': state, 'requested': requested, 'computed': computed, 'reason': reason}
    if any(any(re.search(r'毛利率|margin', c, re.I) for c in r['data']['columns'])
           for r in results if r['data']['rows']):
        state, reason = 'unconfirmed', '查询返回了比率列，计算口径需结合 SQL 核对。'
    else:
        state = 'unanswered'
        reason = plan.get('unavailable') or '请检查毛利率所需字段、分母、空值和查询范围。'
    return {'state': state, 'requested': requested, 'computed': [], 'returned': computed, 'reason': reason}
