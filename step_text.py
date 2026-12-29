"""英文提问时,把运行日志的固定说明换成英文(issue #110)。

流程内部仍用中文说明:拦截归类、失败查询的统计等按这些文字判断。只在把日志返回给使用者时换成英文,
步骤名、顺序、成功与否和数字都不变。表名、对象名、指标名和校验原因里的数据原样保留。没有对应译文的说明保持原文。
"""

from __future__ import annotations

import re

_ROUTES = {"查数(NL2SQL)": "look up data (NL2SQL)", "判定(规则求值)": "check a rule", "推演(调用动作)": "simulate an action",
           "解释(约束与规则)": "explain constraints and rules", "追踪(沿主线)": "trace along the main thread",
           "数据未接入": "data not connected", "异常汇总(规则本)": "summary of exceptions"}


def _names(text):
    return text.replace("、", ", ")


def _route(m):
    return "Question type: " + _ROUTES.get(m[1], m[1]) + (" (chosen with the model's help)" if m[2] else "")


# 一条说明按「 · 」分段,逐段整段匹配。替换值里的 {0}、{1} 是匹配到的内容。
_PARTS = [(re.compile(pattern, re.S), text) for pattern, text in (
    (r"数据源限定", "Data source limited"),
    (r"(\d+) 张表", "tables: {0}"),
    (r"加载本体上下文", "Loaded the ontology"),
    (r"在本体来源数据源「(.+)」上执行", 'queries run on the data source "{0}"'),
    (r"多轮指代", "Follow-up question"),
    (r"延续上文对象:(.+)", "still about {0}"),
    (r"术语扩展", "Related terms"),
    (r"词典命中 (\d+) 个同义/中英对照词:(.+)", "synonyms or translations in the glossary: {0} ({1})"),
    (r"带入清洗规则", "Cleaning rules in use"),
    (r"(\d+) 条\(码表 / 自动更正 / 孤儿记录提示\)", "{0} (code tables / automatic corrections / notes on orphan records)"),
    (r"清洗规则生效", "Cleaning rule applied"),
    (r"(.+) 按「(.*)」更正约 (\S+) 行\(临时视图,源库不改\)", 'about {2} rows of {0} corrected by "{1}" (temporary view, the source is not changed)'),
    (r"数据提示", "Data note"),
    (r"带入锚定对象上的约束 (\d+) 条、判定规则 (\d+) 条", "Constraints on the matched objects: {0}, rules: {1}"),
    (r"业务词解析", "Business terms resolved"),
    (r"规则 (.+)", "rule {0}"),
    (r"动作 (.+)", "action {0}"),
    (r"问题分类失败，已改为查询数据。", "The question type could not be decided. Looking up data instead."),
    (r"决策层出错,改按查数处理", "The question type could not be decided. Looking up data instead"),
    (r"问题分类失败", "classification failed"),
    (r"锚定本体", "Matched ontology"),
    (r"(.+)\((\d+) 对象 / (\d+) 关系\)", "{0} ({1} objects / {2} relations)"),
    (r"带入 (\d+) 条相似问题的已验证查询", "Verified queries added from similar questions: {0}"),
    (r"带入 (\d+) 轮上下文", "Earlier turns added: {0}"),
    (r"匹配相关表/指标", "Matched tables and metrics"),
    (r"命中 (\d+) 张表", "tables found: {0}"),
    (r"沿本体关系召回", "Followed relations in the ontology"),
    (r"提供 (\d+) 条候选 JOIN 依据\(是否采用以最终 SQL 为准\)", "candidate joins: {0} (the final SQL shows which are used)"),
    (r"选中表间暂无已验证关系,JOIN 由引擎按列名推断", "No verified relation between the selected tables. Joins are inferred from column names"),
    (r"组装库结构上下文", "Prepared the schema"),
    (r"(\d+) 字符", "{0} characters"),
    (r"(\d+)字符 schema", "Schema of {0} characters"),
    (r"([\d.]+)s (\d+)字符", "{0}s, {1} characters"),
    (r"(\d+)字符", "{0} characters"),
    (r"复用已保存的 (\d+) 条查询", "Saved queries reused: {0}"),
    (r"未取得引擎生成的查询计划，尝试匹配内置模板。", "No query plan from the model. Trying the built-in templates."),
    (r"查询计划包含 (\d+) 项分析。", "Queries in the plan: {0}"),
    (r"查询通过本体校验", "The query passed the ontology checks"),
    (r"问题写明的要求在查询里都有体现", "The query covers every requirement stated in the question"),
    (r"按问题要求保留 (\d+) 位小数", "Rounded to the number of decimal places in the question: {0}"),
    (r"意图一致", "The query matches the question"),
    (r"意图部分一致", "The query matches part of the question"),
    (r"意图不一致\(疑似答非所问\)", "The query may not answer the question"),
    (r"意图无法比对", "Not compared with the question"),
    (r"未识别出问题所指的本体对象，无法比对。", "no ontology object was recognised in the question."),
    (r"SQL 覆盖了从问题中识别的 (\d+) 个业务对象（(.+)）", "the SQL covers every object recognised in the question: {0} ({1})"),
    (r"SQL 未查询以下对象：(.+)", "the SQL does not query: {0}"),
    (r"请核对查询所含维度和统计范围。", "check the dimensions and the scope of the query."),
    (r"以下对象仅通过已核实的关联关系与查询表相连，SQL 未直接查询它们：(.+)", "linked only by verified relations and not queried directly: {0}"),
    (r"请核对外键能否反映所问对象的实际范围。", "check that the foreign key covers the objects you asked about."),
    (r"问题里的「(.+)」可能只是另一个名称的一部分，SQL 未查询对应的表。", '"{0}" may be part of another name. The SQL does not query its table.'),
    (r"请核对查询的表是否为所问对象。", "check that the queried table is what you asked about."),
    (r"SQL 未引用问题所指对象对应的表。", "the SQL does not use the table of the object in the question."),
    (r"请先澄清要统计的业务对象，再核对数据表。", "make clear which object to count, then check the table."),
    (r"问题同时问了多项指标，此查询负责其中的「(.+)」", "the question asks for several metrics. This query covers {0}"),
    (r"已按问题中的业务对象改写查询。", "The query was rewritten for the objects in the question."),
    (r"查询对象与问题仍不一致，已跳过该查询。", "The query still does not match the question, so it was skipped."),
    (r"执行查询 → (\d+) 行 × (\d+) 列", "Ran the query → rows: {0}, columns: {1}"),
    (r"(.*) → (\d+)行", "{0} → rows: {1}"),
    (r"(.*): 查询执行失败，请检查数据源、字段和计算表达式。", "{0}: the query failed. Check the data source, columns and expressions."),
    (r"字段质量", "Column checks"),
    (r"未检查", "no rule applies"),
    (r"(\d+) 条适用规则通过", "applicable rules passed: {0}"),
    (r"生成图表规范:(\w+) 图", "Prepared a {0} chart"),
    (r"已取得 (\d+) 项查询结果，共 (\d+) 项分析", "Queries with a result: {0} of {1}"),
    (r"未能核对所查的表是否取全", "Could not check whether the tables are complete"),
    (r"生成分析报告", "Wrote the answer"),
    (r"(\d+) 字", "{0} characters"),
    (r"需要使用者指明要统计的表", "Please say which table to use"),
    (r"按结果核对:无需改写", "Checked against the result: no change needed"),
    (r"(\d+) 条候选", "candidates: {0}"),
    (r"(\d+) 组结果", "different results: {0}"),
    (r"所选结果获 (\d+) 票", "votes for the chosen result: {0}"),
    (r"最高票数相同", "tied for the most votes"),
    (r"正在生成 SQL 查询计划…", "Planning the SQL query…"),
    (r"正在整理查询结果…", "Summarising the results…"),
    (r"正在准备查询，已用 (\d+) 秒", "Preparing the query, {0} seconds so far"),
    (r"正在生成并核对查询，已用 (\d+) 秒", "Writing and checking the query, {0} seconds so far"),
)]
_ROUTE = re.compile(r"问题类型 · (.+?)(\(模型辅助判断\))?(?= · |$)")
_INDEX = re.compile(r"\[\d+(?:/\d+)?\] ")
# 前半句固定、后半句是校验原因或数据:只换前半句
_LEADS = (("查询未通过本体校验，", "The query did not pass the ontology checks: "), ("请核对分析维度，", "Check the dimensions: "),
          ("已拒绝非只读查询 ", "Rejected a query that is not read-only: "))


def _part(text):
    for pattern, english_text in _PARTS:
        m = pattern.fullmatch(text)
        if m:
            return english_text.format(*map(_names, m.groups()))
    return text if re.search(r"[\u3400-\u9fff]", text) else _names(text)


def english(info):
    """一条运行说明的英文写法。"""
    text = str(info or "")
    index = _INDEX.match(text)
    head = index[0] if index else ""
    text = text[len(head):]
    for zh, en in _LEADS:
        if text.startswith(zh):
            return head + en + text[len(zh):]
    route = _ROUTE.match(text)
    if route:
        rest = text[route.end():]
        return head + _route(route) + "".join(" · " + _part(p) for p in rest.split(" · ")[1:])
    return head + " · ".join(_part(p) for p in text.split(" · "))


def localized(event):
    """流式事件或同步回答的副本,其中的运行说明换成英文。原对象不改:缓存和统计仍用中文说明。"""
    out = dict(event)
    if out.get("type") == "status":
        out["text"] = english(out.get("text"))
    elif out.get("type") == "step":
        out["info"] = english(out.get("info"))
    if isinstance(out.get("steps"), list):
        out["steps"] = [{**s, "info": english(s.get("info"))} if isinstance(s, dict) else s for s in out["steps"]]
    return out
