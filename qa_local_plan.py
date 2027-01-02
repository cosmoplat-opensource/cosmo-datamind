#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""不用模型的查询计划(DR-272):按本体登记的指标、术语和关系,把问题直接编译成查询。

``_direct_plan`` 处理能唯一确定口径的问题,``_picked_plan`` 处理点选的内容,``fallback_plan`` 在没有模型或模型没有给出查询时使用。
有一个词对不上就不给查询。这里只生成查询,校验和执行仍由问数流程完成。"""
import datetime
import json
import re
import sqlite3
from types import SimpleNamespace
from typing import Any

import ir_shape
import metric_choice
import metric_contract
import metric_options
import observability
import period_change
import qa_measure
import query_evidence
import question_text
from srv_state import _quote_ident

_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_local_plan


def configure_local_plan(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


def _direct_plan(question,ir,focus_tables=None):
    """Use explicit certified scalar definitions before cached skills and engine plans."""
    resolution=_host.domain_terms(question,ir,focus_tables)
    if resolution["issue"]:
        observability.count("governance.clarification")
        return {"analyses":[],"unavailable":resolution["issue"],"choices":resolution["choices"]}
    # 本体登记了可选口径或统计范围、问题又没说清时先请用户选择,不替用户选(DR-204)
    pending = metric_choice.needs(question, ir)
    if pending:
        observability.count("governance.clarification")
        return {"analyses": [], "unavailable": metric_choice.prompt(pending, question),
                "choices": [o for item in pending for o in item["options"]], "ask_options": True}
    # 问题能完全由登记的指标与本体关系编译(按关联对象分组或排名)时直接作答,不交给引擎重写口径(DR-203/204)
    grouped = _grouped_plan(_plan_text(question), ir,
                            {t.lower() for t in (focus_tables or [])})
    if grouped and grouped.get("analyses"):
        return {**grouped, "note": _say(question, "按登记指标与本体关系编译", "Compiled from registered metrics and ontology relationships")}
    matched = query_evidence.contracts(question,ir or {})
    if matched:
        problem = query_evidence.metric_problem(matched) or _host.standard_problem(ir, matched)
        if problem:
            return {"analyses": [], "unavailable": problem}
        words = [word for m in matched for word in [m["name"], m.get("id"), *(m.get("synonyms") or [])] if word]
        if not any(re.fullmatch(r"(?:请问|查询|查看|统计)?"+re.escape(w)+r"(?:合计|总计)?(?:是多少|多少|是几|是多少元)?[?？。]?",
                                question.strip(),re.I) for w in words):
            return None
        if len(matched)==1:
            m=matched[0]
            try:
                return {"analyses":[{"title":m["name"],"sql":metric_contract.compile_sql(m)}],
                        "note":"按已确认指标口径编译"}
            except ValueError:
                pass
        return {"analyses":[],"unavailable":"请确认指标口径及来源，当前无法唯一确定计算方式。"}
    src = qa_measure.source(question, ir, _host.table_cols)
    if src:
        if focus_tables and src.table not in {t.lower() for t in focus_tables}:
            return {"analyses": [], "unavailable": f"所选范围未包含{src.label}登记的来源表 {src.table}。"}
        first = _host.requested_month(question, ir)
        if first:
            # 空月份不能由模型改成最新月份，也不能把空集上的 COALESCE(SUM(...), 0) 当作实际金额。
            try:
                end = qa_measure.next_month(first)
                rows = _host.q(f"SELECT 1 FROM {_quote_ident(src.table)} WHERE {_quote_ident(src.date)} >= '{first}' "
                         f"AND {_quote_ident(src.date)} < '{end}' LIMIT 1")
            except (OSError, sqlite3.Error):
                return {"analyses": [], "unavailable": f"无法核对{src.label}的日期范围，请检查数据源。"}
            if not rows["rows"]:
                return {"analyses": [], "unavailable": f"{src.label}数据未覆盖{first:%Y年%m月}，无法计算该月的结果。"}
    return None


def _term_listing(question, resolution):
    """仅为明确的单字段查询展示已发布术语的去重取值，不把指标计算简化成明细。"""
    items = resolution.get("items") or []
    if len(items) != 1:
        return None
    item = items[0]
    if item.get("asset_type") == "指标" or item.get("expression"):
        return None
    table, column = item["table"], item["column"]
    domain = item.get("domain") or ""
    # 这类问句都很短;长文本不可能是「列出某字段取值」,直接不走这条规则
    if len(question) > 500:
        return None
    # 先把问句和词表里的空白都去掉再匹配。原先在模式里放多个相邻的 \s*,遇到大段空白时
    # 回溯次数按平方增长(两万个空格要算四秒多),会把单个工作进程占住。
    squeeze = lambda text: re.sub(r"\s+", "", str(text))
    words = [item["name"], *item.get("aliases", [])]
    names = "|".join(re.escape(squeeze(word)) for word in words if word and squeeze(word))
    qualifiers = "|".join(re.escape(squeeze(s)) for s in (table, domain, domain + "域" if domain else "") if s)
    prefix = rf"(?:{qualifiers})?"
    if not names or not re.fullmatch(rf"请?{prefix}(?:查询|查|查看|列出|显示)?{prefix}(?:{names})(?:有哪些|列表)?[？?。]?",
                                     squeeze(question), re.I):
        return None
    col = "t." + _quote_ident(column)
    sql = f"SELECT DISTINCT {col} AS {_quote_ident(item['name'])} FROM {_quote_ident(table)} AS t WHERE {col} IS NOT NULL"
    if item.get("scope_column"):
        sql += " AND t." + _quote_ident(item["scope_column"]) + " = " + _host.sql_literal(item["scope_value"])
    title = f"{domain} · " if domain else ""
    title += f"{item['name']}（{table}.{column}，去重后最多显示 50 项）"
    return {"analyses": [{"title": title, "sql": sql + f" ORDER BY {col} LIMIT 50"}],
            "note": "按已发布的业务术语查询字段取值"}


def _picked_plan(pick, ir, english=False):
    """点选的指标、分组、期间和范围 → 一项分析。口径和关系都取自本体,后面照常过本体校验(DR-249)。"""
    if not isinstance(pick, dict):
        return {"analyses": [], "unavailable": "选择的内容格式不对，请重新选择。"}
    try:
        made = metric_options.query(_host.qa_db(), ir or {}, pick, english)
    except metric_options.Refused as exc:
        return {"analyses": [], "unavailable": exc.message}
    raw = [made["contract"]]
    problem = "" if raw[0]["id"].startswith("count:") else query_evidence.metric_problem(raw) or _host.standard_problem(ir, raw)
    if problem:
        return {"analyses": [], "unavailable": problem}
    if made["needs_scope"]:
        scopes = made["scopes"]
        return {"analyses": [], "clarify": {"why": "scope", "pick": made["pick"], "scopes": scopes},
                "unavailable": ("Please choose a scope: " + ", ".join(scopes)) if english else "请选择统计范围：" + "、".join(scopes)}
    return {"analyses": [made["analysis"]], "note": "Compiled from registered metrics and ontology relationships" if english
            else "按登记指标与本体关系编译"}


def _change_plan(question, ir, english):
    """同比、环比和两期比较(DR-269):两个期间各编译一条查询,比较由程序算。有一处对不上就返回 None,按普通问题处理。"""
    asked = period_change.parse(question, datetime.date.today())
    if not asked:
        return None
    found = metric_options.understand(_host.qa_db(), ir or {}, asked["rest"], english)
    if not found["metric"] or found["unknown"] or found["by"] or found["rank"] or not found["period"]:
        return None
    spans = [found["period"], period_change.other_period(asked, found["period"])]
    if not spans[1]:
        return None
    made = [_picked_plan({**found, "period": span}, ir, english) for span in spans]
    for one in made:
        if not one["analyses"]:
            return one
    now, before = (one["analyses"][0] for one in made)
    name, column = next(iter(now["measures"].items()))
    unit = column[len(name):].strip("（）() _") if column.startswith(name) else ""
    sql, columns = period_change.combine([now["sql"], before["sql"]], column, unit, english)
    title = " · ".join([*now["title"].split(" · ")[:-1], now["title"].split(" · ")[-1] + (" vs " if english else " 比 ") + before["title"].split(" · ")[-1]])
    return {"analyses": [{**now, "title": title, "sql": sql, "chart": {}}], "note": made[0]["note"],
            "change": {"spans": spans, "columns": columns, "name": " · ".join(now["title"].split(" · ")[:-1]) or name, "unit": unit}}


def _change_text(plan, results, question):
    change = plan.get("change")
    return "\n" + period_change.text(change, results, question_text.is_english(question)) if change and results else ""


def _option_plan(question, ir, plan):
    """内置查询没有覆盖的问题:每个词都能对上本体或数据时直接计算;否则写明哪些词没有对上,并给出可以点选的内容。"""
    english = question_text.is_english(question)
    changed = _change_plan(question, ir, english)
    if changed:
        return changed
    found = metric_options.understand(_host.qa_db(), ir or {}, question, english)
    if not (found["metric"] or found["choices"] or found["by"]):
        return {**plan, "clarify": {"why": "metric", "pick": found}}
    if found["metric"] and not found["unknown"] and found["period"] is not False and (found["by"] or not found["rank"]):
        made = _picked_plan(found, ir, english)
        if made.get("clarify"):
            return made
        if not made["analyses"]:
            return {**plan, "unavailable": plan["unavailable"] + (" " if english else "") + made["unavailable"]}
        held, asked = made["analyses"][0]["explain"]["range"], found["period"]
        if held and asked and (asked[0] > held[1][:len(asked[0])] or asked[1] < held[0][:len(asked[1])]):
            when = asked[0] if asked[0] == asked[1] else (" to " if english else "至").join(asked)
            return {"analyses": [], "clarify": {"why": "range", "range": held, "pick": found},
                    "unavailable": f"The data does not cover {when}. It runs from {held[0]} to {held[1]}." if english
                    else f"数据未覆盖 {when}，现有数据从 {held[0]} 到 {held[1]}。"}
        return made
    why = "period" if found["period"] is False else "metric" if not found["metric"] else "words" if found["unknown"] else "by"
    missing = question_text.joined([f"“{w}”" for w in found["unknown"]], english)
    said = (f" Not found in this ontology or its data: {missing}." if english else f"本体和数据里没有对上：{missing}。") if missing else ""
    return {**plan, "unavailable": plan["unavailable"] + said, "clarify": {"why": why, "pick": {**found, "period": found["period"] or None}}}


def fallback_plan(question, ir=None, focus_tables=None):
    """Offline plans use actual ontology bindings; uncovered questions stay unanswered."""
    plan = _builtin_plan(question, ir, focus_tables)
    return _option_plan(question, ir, plan) if plan.pop("uncovered", False) and not focus_tables else plan


def _builtin_plan(question, ir=None, focus_tables=None):
    """内置模板。没有覆盖所问条件时带 ``uncovered``,由 ``_option_plan`` 再对一遍可选项。"""
    p = []
    note = "内置模板(问数引擎离线降级)"
    direct = _direct_plan(question, ir, focus_tables)
    if direct:
        return direct
    if query_evidence.contracts(question, ir or {}):
        return {"analyses": [], "unavailable": "请确认指标口径、筛选条件或时间范围，当前无法可靠计算。", "note": note}
    listing = _term_listing(question, _host.domain_terms(question, ir, focus_tables))
    if listing:
        return listing
    objects = [o for o in (ir or {}).get("objects", []) if o.get("table")]
    focused = {t.lower() for t in (focus_tables or [])}
    available = [o for o in objects if not focused or o["table"].lower() in focused]
    count_question = re.search(
        r"(?:多少|几)\s*(?:条|行)?\s*(?:记录|数据)|(?:记录|数据|行)(?:总数|数|数量)|"
        r"\b(?:row|record)\s*count\b|\bhow many (?:rows|records)\b", question, re.I)
    # A total count must not silently discard filters, grouping or a time window.
    qualified_count = re.search(
        r"最近|过去|本月|上月|今年|去年|今天|昨天|其中|满足|大于|小于|超过|等于|不等于|"
        r"(?:按|每|各|分别)|[><=]|\d{4}|\b(?:where|group|last|since|after|before|per)\b", question, re.I)
    if count_question and not qualified_count:
        matched = [o for o in available if any(
            len(n) >= 2 and n.lower() in question.lower() for n in ir_shape.name_variants(o))]
        literal_tables = _host.qa_literal_tables(question, available)
        targets = ([o for o in available if o['table'] in literal_tables]
                   if literal_tables else matched or (available if focused else []))
        by_table = {o["table"]: o for o in targets}
        if len(by_table) == 1:
            table, obj = next(iter(by_table.items()))
            names = ir_shape.name_variants(obj)
            # Quick-built IR may retain only English names. Use the existing
            # deterministic table dictionary, never infer a business filter.
            import translate_cn
            translated = translate_cn.tr_table(table.split(".")[-1])
            if translated:
                names += [translated + suffix for suffix in ("", *ir_shape.CN_TABLE_SUFFIXES)]
            remaining = question.strip(" ?？。.!！")
            for name in sorted(set(names), key=len, reverse=True):
                if len(name) >= 2 and name.lower() in remaining.lower():
                    remaining = re.sub(re.escape(name), "", remaining, count=1, flags=re.I)
                    break
            remaining = re.sub(r"^(?:请问|请统计|统计)?\s*(?:这个表|这张表|该表|当前表|所选数据表|所选表|选中的表)?", "", remaining)
            simple_count = re.fullmatch(
                r"(?:的)?(?:(?:一共|总共|共有|共|有)?(?:多少|几)(?:条|行)?(?:记录|数据)|"
                r"(?:记录|数据|行)(?:总数|数|数量)(?:是|有)?(?:多少|几)?(?:条|行)?)(?:吗)?|"
                r"how many (?:rows|records)(?: (?:are (?:there )?)?in)?(?: the)?\s*(?:table)?|"
                r"(?:row|record) count(?: (?:of|for))?\s*", remaining, re.I)
            # 表名来自本体对象绑定的物理表,不来自问句;按 SQL 标准引用(双引号加倍),中文等非 ASCII 表名同样可计数
            schema, _, bare = table.rpartition(".") if table.lower().startswith("up.") else ("", "", table)
            if simple_count and bare and "\x00" not in bare:
                quoted = ".".join('"' + part.replace('"', '""') + '"' for part in ([schema] if schema else []) + [bare])
                counted = _say(question, "记录数", "Records")
                shown = obj.get("cn") or obj.get("name") or table
                return {"analyses": [{"title": _say(question, shown + counted, f"{counted} in {shown}"),
                                      "sql": f'SELECT COUNT(*) AS "{counted}" FROM {quoted}', "chart": {}}],
                        "note": note}
    if count_question:
        return {"analyses": [], "note": note, "uncovered": True,
                "unavailable": _say(question, "当前内置查询未覆盖该计数条件，或无法唯一确定目标表；请明确表和统计条件后重试。",
                                    "The built-in queries do not cover this count, or the table is not clear. Please name one table and try again.")}
    compact, english = _plan_text(question), question_text.is_english(question)
    # 按维度分组或排名(「各客户的销售额排名」):维度经已验证的多对一关系取自关联对象(DR-203)
    grouped = _grouped_plan(compact, ir, focused)
    if grouped is not None:
        return {**grouped, "note": note}
    # 下列模板按本体登记的指标契约逐月汇总全表。问题可以写明年月或年月区间;
    # 若还有其他时间范围、业务筛选或分组，不得用全期数据作答。
    named, remaining, gaps = _monthly_contracts(compact, ir, focused)
    if gaps:
        return {"analyses": [], "note": note, "unavailable": "；".join(gaps) + "。请核对数据源或本体中的指标登记。"}
    named, scope_words, bad = _scoped_contracts(compact, named, ir)
    if bad:
        return {"analyses": [], "note": note, "unavailable": _bad_scope_text(bad)}
    for word in scope_words:
        remaining = question_text.term(word).sub("", remaining)
    span, remaining = _period_span(remaining, years=True)
    # 「按订单月份」:月份前面可以带指标来源对象或其日期列的名称(取自本体与通用表/列词典)
    owners = sorted({w for c in named for w in _time_owners(c, ir)}, key=len, reverse=True)
    owner = ("(?:" + "|".join(map(re.escape, owners)) + ")?的?") if owners else ""
    monthly_en = question_text.monthly_en(owners)
    # 只写年份、没提逐月或趋势时给年度合计;提到了就按其中的十二个月展开
    whole = bool(span) and len(span[0]) == 4 and not re.search(rf"趋势|走势|变化|月|{monthly_en}|\btrends?\b", remaining, re.I)
    if span and len(span[0]) == 4 and not whole:
        span = (span[0] + "-01", span[1] + "-12")
    # 分支按「长词在前」排列:正则的多选一取第一个能匹配的分支,「按月」排在「月份」前面时
    # 「按月份」只吃掉「按月」,剩下一个「份」被当成没覆盖的条件,整句被误拒。月相关的写法合并成一个分支。
    remaining = re.sub(rf"趋势|走势|变化|(?:按|各|每)?个?{owner}月(?:份|度)?|{_FILLER}|{monthly_en}", "", remaining, flags=re.I)
    remaining = re.sub(rf"{question_text.FILLER_EN}|\s", "", remaining, flags=re.I)
    if span is False:
        return {"analyses": [], "note": note, "unavailable": _say(question, *_SPAN_REVERSED)}
    if remaining or not named:
        return {"analyses": [], "note": note, "uncovered": True,
                "unavailable": _say(question, "当前内置查询未覆盖所问指标、时间范围或分组条件。没有接入模型时，可以按时间、关联对象或取值查询已登记的指标；其他问题请在引擎设置里接入模型。",
                                    "The built-in queries do not cover this metric, period or grouping. "
                                    "Without a model you can ask for registered metrics by time, by a related object or for one value. For other questions, connect a model under Engine settings.")}
    # 同时问到组合指标和它的输入(「收入和毛利率」):输入随组合指标一并列出,不另起一条查询
    folded = {n for c in named if c["measure"]["agg"] == "formula" for n in c["measure"]["parts"]}
    for c in named:
        composite = c["measure"]["agg"] == "formula"
        if not composite and c["name"] in folded:
            continue
        column = metric_contract.labelled(c["name"], c.get("unit"))
        measures = {o["name"]: metric_contract.labelled(o["name"], c["measure"]["parts"][o["name"]].get("unit"))
                    for o in named if composite and o["name"] in c["measure"]["parts"]}
        measures[c["name"]] = column
        scope, default_note, used_scope = metric_choice.scope_texts([c], english)
        if whole:
            title = " · ".join(x for x in (c["name"], _span_name(span, english), scope) if x) if english else (
                _span_name(span, english) + scope + c["name"])
        else:
            title = f"{c['name']} by month" + (f" ({scope})" if scope else "") if english else scope + "月度" + c["name"]
        p.append({"title": title + default_note,
                  "sql": metric_contract.compile_sql(c, grain=None if whole else "month", between=span or None, inputs=composite, units=True,
                                                     period=question_text.period_name(english)),
                  "chart": {} if whole else {"type": "line" if c["measure"]["agg"] in ("ratio", "formula") else "bar",
                                             "x": question_text.period_name(english), "y": [column]},
                  "measures": measures, "contracts": [c.get("id") or c["name"]], "scope": used_scope})
    return {"analyses": p, "note": note, "unavailable": ""}


_period_span = question_text.period_span


def _metric_terms(question, contracts):
    """问题里点到的指标(名称或同义词,长词优先、同一处文字只算一次)与去掉这些词后剩下的文字。"""
    terms = sorted(((w, i) for i, c in enumerate(contracts) for w in [c["name"], *c.get("synonyms", [])]
                    if isinstance(w, str) and len(w) >= 2), key=lambda t: -len(t[0]))
    at: dict = {}
    rest, hits = question, []
    for word, i in terms:
        # 名称里的空白不参与比较;英文按整词匹配,「sales」不能从「salesperson」里拆出来
        found = question_text.term(word).search(rest)
        if found:
            at.setdefault(i, found.start())
            rest = re.sub(found.re, "\0", rest)
            if i not in hits:
                hits.append(i)
    return sorted(hits, key=lambda i: at[i]), rest.replace("\0", "")              # 按问题里的先后


def _named_contracts(question, ir):
    """问题点到的登记指标(不论当前库能否计算)。"""
    contracts = [c for _raw, c in metric_contract.registered(ir or {})]
    hits, _ = _metric_terms(_plan_text(question), contracts)
    return [contracts[i] for i in hits]


def _time_owners(c, ir):
    """指标时间列的业务叫法:来源对象的各种名称、时间列的登记名称和列名,去掉「日期/时间」字样。"""
    import translate_cn
    table, tcol = c["table"].lower(), (c.get("time") or {}).get("col")
    words = {translate_cn.tr_table(table) or "", translate_cn.tr_col(tcol) or "" if tcol else "", str(tcol or "").replace("_", " ")}
    for o in (ir or {}).get("objects", []):
        if table not in {str(t).lower() for t in [o.get("table"), *ir_shape.table_bindings(o)] if t}:
            continue
        words.update(ir_shape.name_variants(o))
        words.update(a.get("cn") or "" for a in (o.get("attrs") or []) if a.get("col") == tcol)
    stems = {re.sub(r"(?:日期|时间|日|\s+(?:date|time|day))$", "", str(w).strip(), flags=re.I) for w in words}
    return {w for w in stems if len(w) >= 2}


_FILLER = (r"请问|请|帮我|查询|查看|查一下|看一下|看看|看|统计|汇总|合计|展示|列出|分析|计算|对比|比较|"
           r"如何|怎么样|是多少|有多少|多少|情况|数据|分别|一下|的|与|和|及|[，、,]")
_RANK_ASKED = re.compile(r"排名|排行榜|排行|名次|(?:前|top)\s*(\d{1,4})(?:名|位|个)?|最(?:高|多|大)的?|" + question_text.RANK_EN, re.I)
_SPAN_REVERSED = ("所问期间的起点晚于终点，请核对年月。", "The period starts after it ends. Please check the dates.")


def _span_name(span, english):
    """标题和范围说明里的年月:「2025年」「2026-01至2026-03」「2026-01 to 2026-03」。"""
    if not span:
        return ""
    if span[0] != span[1]:
        return f"{span[0]}{' to ' if english else '至'}{span[1]}"
    return span[0] + ("年" if len(span[0]) == 4 and not english else "")


def _say(question, zh, en):
    """固定用语跟随问题的语言。指标名、对象名和数值保持登记的写法。"""
    return en if question_text.is_english(question) else zh


def _plan_text(question):
    """内置模板匹配用的问句:英文先改写成统一语序,再去掉多余空白。"""
    return question_text.squeeze(question_text.canonical(question or "")).strip("。？！?!")


def _dimension_label(obj, table):
    """维度对象在结果里显示哪一列、列名叫什么。
    展示列优先取本体标为名称的属性,其次是列名或中文译名表明是名称的列;都没有时显示连接键本身。"""
    import translate_cn
    cols = _host.table_cols(table)
    attrs = [a for a in (obj.get("attrs") or []) if a.get("col") in cols]
    named = [a["col"] for a in attrs if str(a.get("role") or "").lower() in ("name", "label")]
    named += [a["col"] for a in attrs if str(a.get("cn") or "").endswith("名称")]
    named += [c for c in cols if re.search(r"(?:^|_)(?:name|title|nm)$|name$", c, re.I)
              or (translate_cn.tr_col(c) or "").endswith("名称")]
    title = ir_shape.strip_cn_suffix(obj.get("cn") or "") or translate_cn.tr_table(table) or obj.get("name") or table
    return (named[0] if named else ""), str(title)


def _grouped_plan(question, ir, focused):
    """问题点到登记指标并要求按关联对象分组或排名时,由契约编译带跨表维度的查询。
    问题没有分组对象时返回 None,交给后面的按月模板。"""
    import translate_cn
    named, rest, gaps = _monthly_contracts(question, ir, focused, timed=False)
    if not named:
        return None
    objects = {(o.get("id") or o.get("name") or f"o{i}"): o for i, o in enumerate((ir or {}).get("objects") or [])}
    english = question_text.is_english(question.replace("年", "").replace("至", ""))
    ranked = _RANK_ASKED.search(rest)
    candidates = []
    for c in named:
        for key, entry in metric_contract.dimension_paths(c, ir).items():
            obj = objects.get(key) or {}
            if focused and entry["table"].lower() not in focused:
                continue
            for name in {*ir_shape.name_variants(obj), translate_cn.tr_table(entry["table"]) or ""}:
                if len(name) >= 2:
                    candidates.append((name, key, entry, obj))
    candidates.sort(key=lambda t: -len(t[0]))                           # 长名优先:「产品线」先于「产品」
    picks: dict = {}
    # 第一轮只认带「按/各/每/分」或排名语境的对象;已有分组维度时,用「和/与/及/、」并列的对象也算。
    # 被选中的文字换成占位符,较短的名称不能再从中匹配。
    for cue_words in (question_text.GROUP_CUE, question_text.ALSO_CUE):
        also = cue_words is question_text.ALSO_CUE
        if also and not picks:
            break
        for name, key, entry, obj in candidates:
            if key in picks:
                continue
            named_as = question_text.term(name).pattern
            cue = re.search(rf"{cue_words}{named_as}(?:的|别)?", rest, re.I) or (
                ranked and not also and re.search(rf"{named_as}(?:的)?", rest, re.I))
            if cue:
                picks[key] = (entry, obj, cue.start())
                rest = rest[:cue.start()] + "\0" * (cue.end() - cue.start()) + rest[cue.end():]
    if not picks:
        return None
    picks = dict(sorted(picks.items(), key=lambda kv: kv[1][2]))        # 按问题里的先后排列维度
    if gaps:
        return {"analyses": [], "unavailable": "；".join(gaps) + "。请核对数据源或本体中的指标登记。"}
    rest = rest.replace("\0", "")
    named, scope_words, bad = _scoped_contracts(question, named, ir)
    if bad:
        return {"analyses": [], "unavailable": _bad_scope_text(bad)}
    for word in scope_words:
        rest = question_text.term(word).sub("", rest)
    span, rest = _period_span(rest, years=True)
    if span is False:
        return {"analyses": [], "unavailable": _SPAN_REVERSED[english]}
    # 「最高的前5个」有两处排名说法,数字可能在后一处
    limit = next((int(m.group(1)) for m in _RANK_ASKED.finditer(rest) if m.group(1)), 50) if ranked else None
    rest = re.sub(rf"{_FILLER}|{question_text.FILLER_EN}|\s", "", _RANK_ASKED.sub("", rest), flags=re.I)
    if ranked:                                        # 「top 5 customers by sales」:by 后面是已经识别的指标
        rest = re.sub("by", "", rest, count=1, flags=re.I)
    if rest or (limit is not None and not 1 <= limit <= 1000):
        return {"analyses": [], "uncovered": True, "unavailable": (
            "The built-in queries do not cover this filter. When you group or rank by a related object, you can only limit the year, "
            "the month and the registered scope." if english else
            "当前内置查询未覆盖所问的筛选条件：按关联对象汇总或排名时，只能限定年份、年月和登记的统计范围。")}
    untimed = [c["name"] for c in named if span and not (c.get("time") or {}).get("col")]
    if untimed:
        return {"analyses": [], "unavailable": f"「{'、'.join(untimed)}」未登记时间列，无法限定期间。"}
    folded = {n for c in named if c["measure"]["agg"] == "formula" for n in c["measure"]["parts"]}
    # 同表、同过滤条件、同时间列的指标并进一条查询,结果放在同一张图里对照
    groups: dict = {}
    for c in named:
        if c["measure"]["agg"] != "formula" and c["name"] in folded:
            continue
        key = (c["table"].lower(), json.dumps(c.get("filters") or [], sort_keys=True), (c.get("time") or {}).get("col"))
        groups.setdefault(key, []).append(c)
    period = _span_name(span, english)
    plans, blocked = [], []
    for members in groups.values():
        c = members[0]
        dims = []
        for key, (_e, obj, _at) in picks.items():
            entry = metric_contract.dimension_paths(c, ir).get(key) or {}
            col, title = _dimension_label(obj, entry.get("table") or "")
            if not col and entry.get("path"):
                col = entry["path"][-1]["parent_key"]
            try:
                dims.append(metric_contract.joined_dimension(entry, col, title))
            except ValueError as exc:
                return {"analyses": [], "unavailable": f"「{c['name']}」不能按此分组：{exc}"}
        problems = metric_contract.dimension_problems(_host.qa_db(), c, dims)
        if problems:
            return {"analyses": [], "unavailable": f"「{c['name']}」不能按此分组：" + "；".join(problems[:2])}
        # 已发布的数据质量规则拦住某个指标时,只算其余指标,并说明原因
        kept = []
        for m in members:
            reason = _host.governance().blocking(sql=metric_contract.compile_sql(m, dimensions=dims, between=span or None))
            if reason:
                blocked.append(reason)
            else:
                kept.append(m)
        if not kept:
            continue
        members, c = kept, kept[0]
        composite = any(m["measure"]["agg"] == "formula" for m in members)
        measures = {}
        for m in members:
            parts = m["measure"].get("parts") or {}
            measures.update({o["name"]: metric_contract.labelled(o["name"], parts[o["name"]].get("unit"))
                             for o in named if o["name"] in parts})
            measures[m["name"]] = metric_contract.labelled(m["name"], m.get("unit"))
        label = question_text.joined((d["as"] for d in dims), english)
        scope, default_note, used_scope = metric_choice.scope_texts(members, english)
        names = question_text.joined((m["name"] for m in members), english)
        if english:
            title = f"{names} by {label}" + "".join(f" · {x}" for x in (period, scope, "ranked" if ranked else "") if x)
        else:
            title = (f"{period}{scope} · " if period or scope else "") + f"{label}{names}" + ("排名" if ranked else "")
        plans.append({"title": title + default_note,
                      "sql": metric_contract.compile_sql(c, dimensions=dims, inputs=composite, units=True,
                                                         rank="desc" if ranked else None, limit=limit,
                                                         between=span or None, also=members[1:]),
                      "chart": {"type": "bar", "x": dims[0]["as"],
                                "y": [measures[m["name"]] for m in members]},
                      "measures": measures, "rows_are": label,
                      "contracts": [m.get("id") or m["name"] for m in members],
                      "scope": question_text.joined((x for x in (period, used_scope) if x), english)})
    reason = "；".join(dict.fromkeys(blocked))
    return {"analyses": plans, "unavailable": reason or ("" if plans else "所问指标均未通过数据质量规则。")}


def _bad_scope_text(bad):
    return "统计范围的登记不合法：" + "、".join(bad) + "的过滤条件无法通过校验。请在本体中核对该范围登记的列、算子和取值。"


def _scoped_contracts(question, named, ir):
    """按问题写明或默认的统计范围,给登记了范围选项的指标加上过滤条件(DR-204)。"""
    raws = {c["name"]: raw for raw, c in metric_contract.registered(ir or {})}
    return metric_choice.scoped(question, [(raws.get(c["name"], c), c) for c in named], ir)


def _monthly_contracts(question, ir, focused=(), timed=True):
    """问题里点到的、可按月计算的登记指标,去掉这些词后剩下的文字,以及无法计算的原因。
    来源表不在所选范围内的指标不参与;登记的列在当前库里不存在时说明是哪个指标缺了哪一列。
    timed=False 时不要求登记时间列(按维度汇总全期)。"""
    db = _host.qa_db()
    contracts = [c for _raw, c in metric_contract.registered(ir or {})
                 if (not timed or (c.get("time") or {}).get("col")) and c["measure"]["agg"] != "period_end"
                 and (not focused or c["table"].lower() in focused)]
    hits, rest = _metric_terms(question, contracts)
    gaps = []
    for i in hits:
        missing = metric_contract.schema_missing(db, contracts[i])
        if missing:
            gaps.append(f"「{contracts[i]['name']}」无法计算：" + "、".join(missing[:3]))
    return ([] if gaps else [contracts[i] for i in hits]), rest, gaps
