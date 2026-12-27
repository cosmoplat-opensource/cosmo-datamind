# -*- coding: utf-8 -*-
"""问数提交前后的几项确定性核对(DR-214)。不调模型,只读;探查查询由调用方提供的执行函数完成。

对照 NVIDIA/auto-ontology 的 ReAct 提交检查补上的几项:

- **问题写明的要求**:问题里写了年份、年月、「前 N 名」、「多少种」、「占比」,查询却没体现。
  要求只从问题原文按固定写法识别,识别不到就不要求,不会凭空加条件;核对是宽松的,
  只看查询里有没有对应的写法(年份出现、LIMIT N、DISTINCT 或 GROUP BY、除法),误报的代价是多改一次。
- **不读任何表的答案**:`SELECT NULL AS total`、`SELECT 0` 这类查询不随数据变化,不能当作从数据算出的结果。
- **空结果逐个核对过滤条件**:过滤值的写法和库里存的不一致(`'1'` 对整数 1、大小写不同)时,
  查询返回 0 行,看起来像「没有数据」。逐个单独执行等值、IN、LIKE 条件,
  对查不到的条件给出该列实际存的值,交给模型改写,也写进步骤记录给人看。
- **名称不存在时给出最接近的真实名称**。
"""
from __future__ import annotations

import difflib
import re
from typing import Callable, Optional

import sqlglot
from sqlglot import exp

__all__ = ["requirements", "unmet", "reads_no_table", "aggregate_found_nothing", "probe_empty_filters", "closest"]

Rows = Optional[list]
Runner = Callable[[str], Rows]

_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_TIME_UNITS = "月天日周年季小时分钟期"


def _number(text: str) -> Optional[int]:
    if text.isdigit():
        return int(text)
    if text in _CN_DIGITS:
        return _CN_DIGITS[text]
    if len(text) == 2 and text[0] == "十" and text[1] in _CN_DIGITS:      # 十二
        return 10 + _CN_DIGITS[text[1]]
    if len(text) == 2 and text[1] == "十" and text[0] in _CN_DIGITS:      # 二十
        return _CN_DIGITS[text[0]] * 10
    return None


_YM = re.compile(r"(20\d{2})\s*年\s*(\d{1,2})\s*月|(20\d{2})[-/.](\d{1,2})(?![\d])")
_YEAR = re.compile(r"(20\d{2})\s*年")
_TOP = re.compile(r"(?:前|[Tt][Oo][Pp]\s*|最[高低多少大小]的\s*|排名前)\s*(\d{1,3}|[一二两三四五六七八九十]{1,2})\s*(.?)")
_DISTINCT = re.compile(r"多少种|几种|多少个不同|不同的|去重|distinct", re.I)
_SHARE = re.compile(r"占比|比例|百分比|份额|percentage|share of", re.I)


def requirements(question: str) -> list:
    """问题原文里写明的要求 → [{kind, phrase, value}]。只认固定写法,识别不到就不要求。"""
    q = question or ""
    out: list = []
    months = set()
    for m in _YM.finditer(q):
        year, month = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        if 1 <= int(month) <= 12:
            months.add(year)
            out.append({"kind": "month", "phrase": m.group(0).strip(), "value": (int(year), int(month))})
    for m in _YEAR.finditer(q):
        if m.group(1) not in months:
            out.append({"kind": "year", "phrase": m.group(0).strip(), "value": int(m.group(1))})
    for m in _TOP.finditer(q):
        n = _number(m.group(1))
        unit = m.group(2)
        if n and unit not in _TIME_UNITS:                 # 「前 3 个月」是时间范围,不是前 N 名
            if unit == "个" and q[m.end():m.end() + 1] in _TIME_UNITS:
                continue
            out.append({"kind": "top_n", "phrase": m.group(0).strip(), "value": n})
    d = _DISTINCT.search(q)
    if d:
        out.append({"kind": "distinct", "phrase": d.group(0), "value": None})
    s = _SHARE.search(q)
    if s:
        out.append({"kind": "share", "phrase": s.group(0), "value": None})
    return out


def _met(req: dict, sql: str) -> bool:
    text = sql or ""
    upper = text.upper()
    kind, value = req["kind"], req["value"]
    if kind == "year":
        return str(value) in text
    if kind == "month":
        year, month = value
        return (f"{year}-{month:02d}" in text or f"{year}{month:02d}" in text or f"{year}/{month:02d}" in text
                or (str(year) in text and re.search(rf"(?<![\d.]){month:02d}(?![\d])|(?<![\d.]){month}(?![\d.])",
                                                    text.replace(str(year), "")) is not None))
    if kind == "top_n":
        return (re.search(rf"\bLIMIT\s+{value}\b", upper) is not None
                or re.search(rf"<=\s*{value}\b|<\s*{value + 1}\b", text) is not None)
    if kind == "distinct":
        return "DISTINCT" in upper or "GROUP BY" in upper
    # DR-219 列本身就是占比(「市场份额」「全年占比」)时直接取用即可,不必再做一次除法
    tree = None if "/" in text else _parse(text)
    return "/" in text or (tree is not None and any(req["phrase"].lower() in c.name.lower() for c in tree.find_all(exp.Column)))


_HINTS = {"year": "查询里没有这个年份", "month": "查询里没有这个年月",
          "top_n": "查询没有限定条数(LIMIT {value} 或按名次筛选)", "distinct": "查询没有去重或分组",
          "share": "查询没有做除法求比例"}


def unmet(reqs: list, sql: str) -> list:
    """查询没有体现的要求 → 说明文字列表(写给模型的改写要求,也可给人看)。"""
    return [f"问题要求「{r['phrase']}」,{_HINTS[r['kind']].format(value=r['value'])}" for r in reqs if not _met(r, sql)]


def _parse(sql: str) -> Optional[exp.Expression]:
    try:
        return sqlglot.parse_one(sql, read="sqlite")
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError, ValueError):
        return None


def _cte_names(tree: exp.Expression) -> set:
    return {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}


def reads_no_table(sql: str) -> bool:
    """查询没有读取任何数据表(只有常量):结果不随数据变化,不能当作从数据算出的答案。解析不了时不下结论。"""
    tree = _parse(sql)
    if tree is None or not isinstance(tree, (exp.Select, exp.Union, exp.With)) and tree.find(exp.Select) is None:
        return False
    ctes = _cte_names(tree)
    return not any(t.name and t.name.lower() not in ctes for t in tree.find_all(exp.Table))


def aggregate_found_nothing(rows: list, sql: str) -> bool:
    """没有分组的汇总查询只返回一行,且各列都是空值或 0(SUM / COUNT 在没有命中的行时就是这样)。"""
    if len(rows) != 1 or not isinstance(rows[0], dict) or re.search(r"\bGROUP\s+BY\b", sql or "", re.I):
        return False
    return all(v is None or v == 0 for v in rows[0].values())


def _ident(name: str) -> str:
    return exp.to_identifier(name, quoted=True).sql(dialect="sqlite")


def _table_sql(table: exp.Table) -> str:
    return (_ident(table.db) + "." if table.db else "") + _ident(table.name)


def _only_table(select, tables):
    """没写表名的列:它所在的那层查询只用到一张表时就是那张表;带关联或子查询来源时不下结论。"""
    origin = select.args.get("from_") if select is not None else None
    if origin is None or select.args.get("joins"):
        return None
    return next((t for t in tables if t is origin.this), None)


def _filters(tree: exp.Expression) -> list:
    """WHERE / HAVING 里「列 与 常量」比较的条件 → [(表, 列名, 条件)]。表按别名或唯一的那张表认定。"""
    ctes = _cte_names(tree)
    tables = [t for t in tree.find_all(exp.Table) if t.name and t.name.lower() not in ctes]
    by_alias = {t.alias_or_name.lower(): t for t in tables}
    out, seen = [], set()
    for clause in list(tree.find_all(exp.Where)) + list(tree.find_all(exp.Having)):
        for pred in clause.find_all(exp.EQ, exp.In, exp.Like, exp.ILike):
            if id(pred) in seen:                         # 子查询里的条件会从外层和内层各遍历到一次
                continue
            seen.add(id(pred))
            col = pred.this if isinstance(pred.this, exp.Column) else None
            if col is None:
                continue
            if isinstance(pred, exp.In):
                values = pred.expressions
            else:
                values = [pred.expression]
            if not values or not all(isinstance(v, exp.Literal) for v in values):
                continue
            table = by_alias.get(col.table.lower()) if col.table else _only_table(col.find_ancestor(exp.Select), tables)
            if table is not None:
                out.append((table, col.name, pred))
    return out


def missing_column(sql: str, ref: str, columns: dict, primary=lambda table: ()) -> str:
    """「别名.字段」里的别名对应哪张表、那张表有哪些字段、所用的哪些表有这个字段。认不出别名时返回空串。
    primary(表) → 主键列(小写):拥有该字段的表的主键在本表里也有时,写明怎样关联过去取(DR-221)。"""
    alias, _, name = ref.replace('"', "").rpartition(".")
    tree = _parse(sql)
    if tree is None:
        return ""
    tables = {t.name.lower(): t.name for t in tree.find_all(exp.Table) if t.alias_or_name.lower() == alias.lower()}
    if not alias or len(tables) != 1 or not columns.get(next(iter(tables))):
        return ""                                   # 没有别名、别名重复或指向子查询:由调用方给一般提示
    key, table = next(iter(tables.items()))
    owners = [t for t, cols in columns.items() if t != key and name.lower() in {c.lower() for c in cols}]
    note = f"“{alias}.{name}”引用错误:表 {table} 没有字段“{name}”,它的字段是:{'、'.join(columns[key][:30])}。"
    if owners:
        here = {c.lower(): c for c in columns[key]}
        route = next(((t, here[pk[0]]) for t in owners for pk in [primary(t)] if len(pk) == 1 and pk[0] in here), None)
        how = (f"{table} 的 {route[1]} 就是 {route[0]} 的主键:每处要取 {table} 这类记录的 {name},都单独关联一次 {route[0]}"
               f"(按 {route[1]} 相等),用那次关联的别名取 {name}。") if route else ""
        return note + f"所用的表里,{'、'.join(owners[:5])} 有这个字段。{how}不要原样重复这个引用。"
    near = closest(name, sorted({c for cols in columns.values() for c in cols}))
    return note + (f"所用的表里最接近的字段是:{'、'.join(near)}。" if near else "") + "不要原样重复这个引用。"


def _wanted_text(pred: exp.Expression) -> str:
    """条件里要找的文本;数字、单字和只有通配符的模式不足以据此去别的列里找。"""
    lit = pred.expression if isinstance(pred, (exp.EQ, exp.Like, exp.ILike)) else None
    text = str(lit.this).strip("%_ ") if isinstance(lit, exp.Literal) and lit.is_string else ""
    return text if len(text) >= 2 and "%" not in text else ""


def locate_value(text: str, columns, run: Runner, limit: int = 3, budget: int = 80) -> list:
    """这个文本实际存在哪些列里(整值相等,不区分大小写)→ ["表.列"]。columns 按优先顺序给出,最多查 budget 列。"""
    lit = exp.Literal.string(text).sql(dialect="sqlite")
    wanted = list(columns)[:budget]

    def hits(part):
        # 各列合成一条查询:逐列执行时,每次都要重新核对图谱版本,几十列要等几十秒(DR-224)
        return run(" UNION ALL ".join(
            f"SELECT {i} AS i WHERE EXISTS (SELECT 1 FROM {_ident(t)} WHERE lower({_ident(c)}) = lower({lit}))" for i, (t, c) in part))
    numbered = list(enumerate(wanted))
    rows = hits(numbered) if numbered else []
    if rows is None:                                    # 有的表不在允许范围内:按表分开查,查不了的表跳过
        tables = list(dict.fromkeys(t for t, _c in wanted))
        rows = [r for t in tables for r in hits([x for x in numbered if x[1][0] == t]) or []]
    return [".".join(wanted[i]) for i in sorted(r["i"] for r in rows)][:limit]


def shortened_texts(before: str, after: str) -> list:
    """改写时把条件里的文本改短了 → [(原文, 改短后的)]。查不到「天弘恒祥」就改查「恒祥」,得到的可能是别的对象,要告诉提问者。"""
    old, new = (dict.fromkeys(_wanted_text(p) for _t, _c, p in _filters(tree)) if (tree := _parse(s)) is not None else {} for s in (before, after))
    return [(o, n) for n in new if n and n not in old for o in old if n.casefold() in o.casefold() and n.casefold() != o.casefold()]


def replaced_texts(question: str, before: str, after: str) -> list:
    """改写时把问题里写明的文本换成了另一个取值 → [(原文, 换成的取值)]。

    「计算机」换成 computer 是翻译,「罗超的简历」换成 'Robbin CV' 是猜测;从数据里分不出来,一律告诉提问者(DR-229)。
    只差大小写、空格和标点,一方包含另一方,或日期换了写法(数字相同)的不算;改短的由 shortened_texts 处理。"""
    def texts(sql):
        out: dict = {}
        for _table, column, pred in _filters(tree) if (tree := _parse(sql)) is not None else []:
            if text := _wanted_text(pred):
                out.setdefault(column.lower(), {})[text] = None
        return out

    def plain(text):
        return re.sub(r"[\W_]+", "", text).casefold()

    def number(text):
        return "".join(str(int(n)) for n in re.findall(r"\d+", text))
    old, new, said = texts(before), texts(after), plain(question)
    kept = {plain(n) for values in new.values() for n in values}
    out = []
    for column, values in old.items():
        now = [n for n in new.get(column, {}) if n not in values]
        for value in values:
            text = plain(value)
            if not now or not text or text not in said or any(text in k or k in text for k in kept if k):
                continue
            if number(value) and all(number(n) == number(value) for n in now):
                continue
            out.append((value, "、".join(now)))
    return out


def other_names(pairs: list, sql: str, run: Runner) -> list:
    """改短后的名称在库里是不是一个完整的取值;只是别的名称里的一段时,查到的是别的对象 → [(原文, 改短后的, [库里的名称])]。

    「上海机场」改成库里就有的「上海」可以采用;「天弘恒祥」改成「恒祥」命中的是另一只基金,不能当作答案(DR-229)。"""
    tree = _parse(sql)
    out: list = []
    if tree is None:
        return out
    for old, new in pairs:
        found: list = []
        for table, column, pred in _filters(tree):
            if _wanted_text(pred) != new:
                continue
            c_sql, lit = _ident(column), exp.Literal.string(new).sql(dialect="sqlite")
            rows = run(f"SELECT {c_sql} AS v, lower(CAST({c_sql} AS TEXT)) = lower({lit}) AS whole FROM {_table_sql(table)} "
                       f"WHERE instr(lower(CAST({c_sql} AS TEXT)), lower({lit})) > 0 GROUP BY {c_sql} ORDER BY whole DESC, v LIMIT 6")
            if rows is None or any(x["whole"] for x in rows):     # 查不了就不下结论,仍按原来的方式说明
                found = []
                break
            found += [str(x["v"]) for x in rows if str(x["v"]) not in found]
        if found:
            out.append((old, new, found[:6]))
    return out


_SCALES = {"十": 10, "百": 100, "千": 1e3, "万": 1e4, "百万": 1e6, "千万": 1e7, "亿": 1e8, "万亿": 1e12,
           "k": 1e3, "m": 1e6, "b": 1e9, "thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}


def _rescaled(question: str, value: str, texts: list) -> bool:
    """value 变成 texts 里的数,是不是有依据的换算(两者有效数字相同,只差十的整数次幂)。

    换算后数值相等(80000 → '8万'),或问题里这个数后面带着单位(20% → 0.2、5km → 5000)才算;
    问的是光秃秃的 5,库里的「0.05千克」不是它。中文没有空格,紧跟的汉字只认数量级。"""
    for text in texts:
        for number, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([^\W\d_]*)", text.replace(",", "")):
            if float(number) * _SCALES.get(unit.lower(), 1) == float(value) or float(number) == float(value) or (len(value) >= 4 and number.startswith(value)):
                return True
    words = "|".join(w for w in _SCALES if len(w) > 2)
    return any(float(n) == float(value) for n in re.findall(rf"(\d+(?:\.\d+)?)(?=[a-z十百千万亿%％‰]|\s+(?:{words}|percent)\b)", question.replace(",", ""), re.I))


def changed_numbers(question: str, before: str, after: str) -> list:
    """改写时把问题里写明的数换成了另一个数 → [(列, 原来的数, 换成的数)]。问人口 80000 的国家,不能改查 78000 再当作答案(DR-229)。

    只换写法不算:新取值里仍含这个数(2023 → '2023-05%'),或是有依据的单位换算(见 _rescaled)。问题里没有的数是模型选的编码,可以改。
    单位没变、只有数变了(200万 → 2000万)不是换写法;两位年份补成四位(12年 → 2012年)是。"""
    def numbers(sql):
        out: dict = {}
        for _table, column, pred in _filters(tree) if (tree := _parse(sql)) is not None else []:
            out.setdefault(column.lower(), []).extend(str(x.this) for x in (pred.expressions if isinstance(pred, exp.In) else [pred.expression]))
        return out

    def digits(value):
        return value.replace(".", "").strip("0")
    def found(text):
        return {digits(n) for n in re.findall(r"\d+(?:\.\d+)?", text.replace(",", ""))}

    def amount(text):
        m = re.fullmatch(r"%?(\d+(?:\.\d+)?)([^\d%]+)%?", text.replace(",", ""))
        return (m[1], m[2]) if m else None
    old, new, said = numbers(before), numbers(after), found(question)
    changed = []
    for column, values in old.items():
        now = set().union(*map(found, new.get(column, [])))
        for value in values:
            if now and re.fullmatch(r"\d+(?:\.\d+)?", value) and digits(value) in said and (
                    digits(value) not in now or not _rescaled(question, value, new[column])):
                changed.append((column, value, new[column][0]))
            elif (asked := amount(value)) and digits(asked[0]) in said:
                same_unit = [n for x in new.get(column, []) if (a := amount(x)) and a[1] == asked[1] for n in (a[0],)]
                if same_unit and all(float(n) != float(asked[0]) and not (len(n) == 4 and len(asked[0]) == 2 and n.endswith(asked[0])) for n in same_unit):
                    changed.append((column, value, same_unit[0] + asked[1]))
    return changed


def partial_numbers(question: str, sql: str, run: Runner, before: str = "") -> list:
    """用 LIKE 找问题里的数,命中的却都是更长的数里的一段 → [(列, 问题里的数, 命中的取值)]。

    找 5 时 '%5千克%' 会命中「0.05千克」和「15千克」,它们都不是 5(DR-229)。四位以上的数允许作前缀,如 2023 → 20230501。
    before 是改写前的查询:它已经按「以…开头」或「以…结尾」查找、改写只换了列的,问的就是编码的一段,不在此列。"""
    tree, first = _parse(sql), _parse(before) if before else None
    ends = {p for _t, _c, pred in (_filters(first) if first is not None else []) if isinstance(pred, (exp.Like, exp.ILike))
            and (p := str(pred.expression.this)).startswith("%") != p.endswith("%")}
    said = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", question.replace(",", ""))]
    hits: dict = {}
    for table, column, pred in _filters(tree) if tree is not None else []:
        pattern = str(pred.expression.this) if isinstance(pred, (exp.Like, exp.ILike)) else ""
        for number in re.findall(r"\d+(?:\.\d+)?", pattern):
            if pattern in ends or float(number) not in said:
                continue
            c_sql = _ident(column)
            rows = run(f"SELECT DISTINCT {c_sql} AS v FROM {_table_sql(table)} WHERE {c_sql} LIKE {exp.Literal.string(pattern).sql(dialect='sqlite')} LIMIT 50")
            for v in (str(r["v"]) for r in rows or []):
                tokens = re.findall(r"\d+(?:\.\d+)?", v.replace(",", ""))
                whole = any(float(t) == float(number) or (len(number) >= 4 and t.startswith(number)) for t in tokens)
                hits.setdefault((column.lower(), number), []).append((whole, v))
    return [(column, number, found[0][1]) for (column, number), found in hits.items() if not any(whole for whole, _v in found)]


def _starts_a_word(part: str, whole: str) -> bool:
    """part 在 whole 里是否从一个词的开头出现。字母或数字中间截出的一段不算:Pennsylvania 里的 va 与 VA 无关。"""
    def inside(i):
        a, b = whole[i - 1], whole[i]
        return i > 0 and a.isascii() and a.isalnum() and b.isascii() and b.isalnum() and not (a.islower() and b.isupper())
    return any(not inside(m.start()) for m in re.finditer(re.escape(part), whole, re.I))


def _similar_values(text: str, table_sql: str, column_sql: str, run: Runner) -> list:
    """同一列里包含这个文本、或被它包含的取值,最多 8 个。只在词的中间碰巧相同的不算(DR-229)。"""
    lit = f"lower({exp.Literal.string(text).sql(dialect='sqlite')})"
    stored = f"lower(CAST({column_sql} AS TEXT))"
    rows = run(f"SELECT {column_sql} AS v, COUNT(*) AS n FROM {table_sql} WHERE instr({stored}, {lit}) > 0 "
               f"OR (length({column_sql}) >= 3 AND instr({lit}, {stored}) > 0) GROUP BY {column_sql} ORDER BY n DESC LIMIT 60") or []
    return [r for r in rows if _starts_a_word(text, str(r["v"])) or _starts_a_word(str(r["v"]), text)][:8]


def probe_empty_filters(sql: str, run: Runner, limit: int = 4, columns=()) -> list:
    """查询没有结果时,逐个单独执行过滤条件;查不到的条件给出该列实际存的值 → 说明列表。

    run(sql) 返回行(dict 列表),被拒绝或出错时返回 None。最多核对 limit 个条件。
    columns 是可供查找的 (表, 文本列):条件写错列时,指出这个值实际存在哪一列(DR-219)。"""
    tree = _parse(sql)
    if tree is None:
        return []
    findings = []
    for table, column, pred in _filters(tree)[:limit]:
        alone = pred.copy()
        for c in alone.find_all(exp.Column):
            c.set("table", None)
        t_sql, c_sql = _table_sql(table), _ident(column)
        shown = alone.sql(dialect="sqlite")
        counted = run(f"SELECT COUNT(*) AS n FROM {t_sql} WHERE {shown}")
        if not counted or not isinstance(counted[0], dict) or counted[0].get("n") != 0:
            continue
        note = f"条件 {shown} 在表 {table.name} 上单独执行也没有命中任何行。"
        literal = pred.expression if isinstance(pred, exp.EQ) else None
        same = None
        if isinstance(literal, exp.Literal):
            same = run(f"SELECT DISTINCT {c_sql} AS v FROM {t_sql} "
                       f"WHERE lower(CAST({c_sql} AS TEXT)) = lower({literal.sql(dialect='sqlite')}) LIMIT 5")
        if same:
            stored = "、".join(repr(r.get("v")) for r in same)
            note += f"按文本不区分大小写比对能找到:{stored},请按库里的类型和写法改写条件。"
        else:
            wanted = _wanted_text(pred)
            near = _similar_values(wanted, t_sql, c_sql, run) if wanted else []
            usual = run(f"SELECT {c_sql} AS v, COUNT(*) AS n FROM {t_sql} WHERE {c_sql} IS NOT NULL "
                        f"GROUP BY {c_sql} ORDER BY n DESC LIMIT 8")
            common = near or usual
            used = table.name.lower()
            elsewhere = locate_value(wanted, sorted(
                ((t, c) for t, c in columns if (t.lower(), c.lower()) != (used, column.lower())),
                key=lambda tc: tc[0].lower() != used), run) if wanted else []
            if elsewhere:
                note += (f"「{wanted}」这个取值存在于 {'、'.join(elsewhere)}:如果问题指的就是它,把条件改成 "
                         f"{elsewhere[0]} = {exp.Literal.string(wanted).sql(dialect='sqlite')},不在同一张表时按已核实的关系关联过去。")
            # 逐处写明是哪张表的哪一列:只说「该列」时,模型会把这些取值用到上面建议的另一列上(DR-224)
            here = f"{table.name}.{column}"
            if common:
                note += (f"{here} 里{'与它相近的' if near else '常见的'}取值:" + "、".join(repr(r.get("v")) for r in common)
                         + (f"(只适用于 {here},不能用在别的列上)。" if elsewhere else "。"))
                # 字面相近的不一定就是所问的对象(缩写、译名从字面上看不出来),常见取值也一并给出
                others = [r for r in usual or [] if r.get("v") not in [x.get("v") for x in common]]
                if near and others and not elsewhere:
                    note += f"{here} 里其他常见的取值:" + "、".join(repr(r.get("v")) for r in others) + "。"
            elif common is not None:
                note += f"{here} 没有非空值。"
        findings.append(note)
    return findings


def closest(name: str, candidates, n: int = 3) -> list:
    """与 name 最接近的真实名称(不区分大小写),最多 n 个。"""
    pool = {str(c).lower(): str(c) for c in candidates if c}
    return [pool[m] for m in difflib.get_close_matches(str(name).lower(), list(pool), n=n, cutoff=0.6)]
