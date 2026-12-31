# -*- coding: utf-8 -*-
"""查询给出的是不是问题所问的事实(DR-221)。

规划模型会出两种相反的错:库里没有所问的数据时,用另一个相关的列顶替;或者抠字眼,用词与列名略有出入就说缺少数据。
两种情况归结为同一个问题:手上最贴近的这条查询,提问者会不会认为答的就是他问的。这里从三个角度各自独立判断,互不知道
对方的结论,也不知道规划模型说过什么;三方都认为不是,才算没有数据。不把一方的批评交给另一方复核:看到批评后再判断,
几乎总会附和,独立的意见就只剩一个。
"""
import re

import sqlglot
from sqlglot import exp

_TABLE_LINE = re.compile(r"^(?:表 )?([\w.$]+)(?:\(.*?\))?\s*[::(]")


def used_tables(sqls):
    out = set()
    for sql in sqls:
        try:
            tree = sqlglot.parse_one(sql, read="sqlite")
        except (sqlglot.errors.SqlglotError, RecursionError):
            continue
        out |= {(f"{t.db}." if t.db and t.db != "main" else "").lower() + t.name.lower() for t in tree.find_all(exp.Table)}
    return out


def table_notes(context, tables):
    """上下文里这些表的说明行;核对只需要看查询用到的表。"""
    out = []
    for line in str(context).splitlines():
        m = _TABLE_LINE.match(line)
        if m and m.group(1).lower() in tables:
            out.append(line)
    return "\n".join(out)


def unlisted_columns(sqls, notes, columns):
    """查询用到、确实存在、但说明行里没有写出的列。不告诉判断方,会被当成编造的列。"""
    listed = set(re.findall(r"\w+", notes.lower()))
    out = []
    for sql in sqls:
        try:
            tree = sqlglot.parse_one(sql, read="sqlite")
        except (sqlglot.errors.SqlglotError, RecursionError):
            continue
        known = {str(c).lower() for t in tree.find_all(exp.Table) for c in columns(t.name)}
        out += [c.name for c in tree.find_all(exp.Column) if c.name.lower() in known - listed]
    return list(dict.fromkeys(out))


NOT_ASKED = 25              # 三种问法里,这一档都表示「相关,但不是所问的」;50 是分不清
_VIEWS = (
    # 先找数据,再看贴不贴切
    "先判断这个问题在问哪些内容,再从这些表里找每项内容最贴近的数据,最后判断用它回答是否说得通。\n"
    "评分,0 到 100 的整数:100 = 查询给出的就是所问的;75 = 用词与列名不同或列说明不全,但指的多半就是它;"
    "50 = 分不清;25 = 相关但属于另一个量或另一类对象;0 = 库里没有记录这类事实。",
    # 把查询还原成问题,看是不是同一个问题
    "先把查询给出的内容写成一个问题,与原问题比较:提问者会不会认为两句问的是同一件事,只是说法不同。\n"
    "评分,0 到 100 的整数:100 = 同一件事;75 = 说法有出入,但他多半就是这个意思;"
    "50 = 分不清;25 = 多半是另一件事;0 = 毫不相干或库里没有记录。",
    # 熟悉这个库的人会怎么回应
    "设想熟悉这个库的人看到这个问题会怎么做:直接用这个查询回答;或者回答并说明「我按某列理解」;或者告诉对方库里没有这项数据。\n"
    "评分,0 到 100 的整数:100 = 直接回答;75 = 回答并说明理解;50 = 拿不准;"
    "25 = 多半会说没有这项数据,因为现有的列是另一个量或另一类对象;0 = 肯定说没有。",
)


def _whole(text, limit):
    """过长时在最后一个分句处截断,不留半个词或半个字段名。"""
    if len(text) <= limit:
        return text
    cut = max(text.rfind(mark, 0, limit) for mark in "；;。，,")
    return text[:cut] if cut > 0 else text[:limit]


def judge(question, context, sqls, columns, ask_all, shared=None):
    """→ (是否就是所问的, 不是时各方的理由, 用词有出入时按什么理解)。
    shared:{表名小写: 与上位表共用主键的说明}。ask_all([提示词]) → [解析后的 JSON 或 None],各条互相独立。没有得到结论的一方不算反对。"""
    used = used_tables(sqls)
    notes = table_notes(context, used)
    if not notes:
        return True, [], ""
    rest = [x for x in str(context).splitlines() if x.startswith("表 ") and x not in notes]
    extra = unlisted_columns(sqls, notes, columns)
    head = ("有人不看库表结构,用自己的话向一个数据库提问。\n"
            f"问题: {question}\n数据库里相关的表和列(括号内是含义与实际取值):\n{notes}\n"
            + "\n".join(x[:500] for x in rest)[:9000]
            + (f"\n查询用到、确实存在、上面没有写出说明的列: {'、'.join(extra[:20])}" if extra else "")
            + "".join("\n" + shared[t] for t in sorted(used & set(shared or {})))
            + "\n系统准备的查询: " + "\n;\n".join(sqls) + "\n")
    tail = ("\n问题里的假设前提(假如、如果)由提问者给出,不需要在库里有记录。阈值、时间、单位没有说清楚,列没有写明含义,都不算没有数据。"
            "只看查询用到的列记录的是不是所问的那类事实。条件写的是哪个取值、与列出的取值是否一致、会不会查到结果,都不在判断范围内:查不到就是空或 0,也是答案。\n"
            '只输出 JSON: {"score": 数字, "why": "一句话", "reading": "用词与列有出入时,写明把哪个说法按哪一列理解;没有出入则为空"}')
    got = [r for r in ask_all([head + v + tail for v in _VIEWS])
           if isinstance(r, dict) and isinstance(r.get("score"), (int, float))]
    if got and all(r["score"] <= NOT_ASKED for r in got) and len(got) > len(_VIEWS) // 2:
        return False, [str(r["why"])[:160] for r in got if r.get("why")], ""
    unsure = [_whole(str(r["reading"]), 240) for r in got if r["score"] < 90 and r.get("reading")]
    return True, [], unsure[0] if unsure else ""
