"""本轮建模的物理表清单与表、列字典。仅按实际存在的标识符绑定。"""

import csv
import difflib
import io
import re

import build_prep
import ir_shape

_LIMIT = re.compile(
    r"(?:仅|只)(?:能|允许|限于|限)?(?:使用|选用|选择|包含|保留|基于|从|用|对|建模|建|取|涉及|考虑)"
    r"|(?:仅限|只限|范围限定|范围限制|范围限)(?:于|在|为)?|(?:限定|限于)(?:在|为)?(?:以下|下列|这些)?"
    r"|(?:使用|基于|选择|选用|从|对)(?:以下|下列|这|下面)(?=(?:[0-9一二两三四五六七八九十]{1,4}张)?表)"
    r"|\b(?:only\s+(?:use|include)|use\s+only|limited\s+to)\b", re.I
)
_COUNT = re.compile(r"([0-9]{1,4}|[一二两三四五六七八九十]{1,4}) ?张表")
_TOKEN = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
_NUMBERS = dict(zip("一二三四五六七八九十两", [*range(1, 11), 2]))


def _count(text):
    if text.isdecimal():
        return int(text)
    if "十" in text:
        tens, units = text.split("十", 1)
        return _NUMBERS.get(tens, 1) * 10 + _NUMBERS.get(units, 0)
    return _NUMBERS.get(text)


class ScopeError(ValueError):
    """输入清单校验错误，只向调用方提供可公开的修正提示。"""

    def __init__(self, message):
        self.public_message = message
        super().__init__(message)


def validate_tables(supplied):
    if not isinstance(supplied, list) or len(supplied) > 300 or not all(
        isinstance(t, str) and 0 < len(t.strip()) <= 128 for t in supplied
    ):
        raise ScopeError("建模清单须包含有效表名，每次最多选择 300 张表。")


# 清单内的分隔写法；表头形如“以下 3 张表：”。字段语境里的标识符是列名，不是表名。
_SEP = r"\s*(?:[,，、]|以及|和|及|与)\s*"
_HEADER = re.compile(r"(?:以下|下列|下面|这些|这)?的?\s*(?:(?:[0-9]{1,4}|[一二两三四五六七八九十]{1,4}) ?张)?(表)?(?:清单|名)?\s*[:：]?\s*")
_TABLE_WORD = r"\s*(?:(?:[0-9]{1,4}|[一二两三四五六七八九十]{1,4}) ?张)?表(?![示达明现征])"
_FIELD_WORD = r"(?:字段|列(?![出表举])|\b(?:fields?|columns?)\b)"


# 带冒号的表头之后是清单本身：其中的分号是清单分隔，而不是分句。
_COLON_HEAD = re.compile(
    r"^(?:(?:the )?(?:following )?tables?|(?:以下|下列|下面|这些|这)?的?\s*"
    r"(?:(?:[0-9]{1,4}|[一二两三四五六七八九十]{1,4}) ?张)?表(?:清单|名)?)\s*[:：]", re.I)


def _fragment(question, marker, names=()):
    """限定词之后、下一个分句之前的文字；返回（片段，英文句式是否写明了 tables）。"""
    fragment, titled = question[marker.end():].strip(), False
    if _COLON_HEAD.match(fragment):
        # “以下表: sales; orders；请构建…”：分号后紧跟一个表名样的条目才算清单分隔
        item = "|".join([*(re.escape(n) for n in sorted((n for n in names if not _TOKEN.fullmatch(n)),
                                                       key=len, reverse=True)), _TOKEN.pattern])
        fragment = re.sub(rf"\s*[;；]\s*(?=(?:{item})\s*(?:[;；,，、。！？]|表|$))", "、", fragment)
    if marker[0].isascii():
        fragment, titled = re.subn(r"^(?:the )?(?:following )?tables?\b ?:?", "", fragment, flags=re.I)
        fragment = re.sub(r" and ", ",", fragment, flags=re.I)
    fragment = re.split(r"[。；;！？]| (?:to|for|where) |不要|不得|不含|排除", fragment, maxsplit=1, flags=re.I)[0]
    # 避免将后续条件中的字段名、DDL 或示例解析为表名。
    fragment = re.split(r"[，,] ?(?:请|构建|识别|建立|生成|分析|只|仅|不|且|并|按|要求|关系|字段"
                        r"|统计|计算|查询|查看|汇总|求|列出|输出|展示|给出|找出|对比|比较|看)", fragment, maxsplit=1)[0]
    return fragment, bool(titled)


def _infer(fragment, titled, names):
    """从限定语句中识别表名。只有确实存在的表才算表；写成清单却对不上的名称按笔误报错。"""
    non_ascii = [name for name in names.values() if not _TOKEN.fullmatch(name) and name in fragment]
    item = "|".join([*(re.escape(n) for n in sorted(non_ascii, key=len, reverse=True)), _TOKEN.pattern])
    items = f"(?:{item})(?:{_SEP}(?:{item}))*"
    # “sales 表的 qty 字段”“字段 qty、price”中的标识符是列名，即使与别的表同名也不扩大范围。
    text = re.sub(rf"表的\s*(?:{items})?", "表", fragment)
    text = re.sub(rf"(?:{items})\s*{_FIELD_WORD}|{_FIELD_WORD}\s*[:：]?\s*(?:{items})?", " ", text, flags=re.I)
    token = re.compile(item)
    pos, listed = 0, []
    first = token.match(text)
    if not first:
        header = _HEADER.match(text)
        titled, pos = titled or bool(header[1]), header.end()
        first = token.match(text, pos)
    while first:
        listed.append(first[0].casefold())
        pos = first.end()
        gap = re.compile(_SEP).match(text, pos)
        first = token.match(text, gap.end()) if gap else None
    found = [m[0].casefold() for m in token.finditer(text)]
    # 明确的表清单：写了“以下表”一类表头，或紧跟限定词的并列清单里至少有一张真实的表。
    strict = set(listed) if titled or (len(listed) > 1 and any(n in names for n in listed)) else set()
    strict.update(m[1].casefold() for m in re.finditer(rf"({item}){_TABLE_WORD}", text))
    inferred = list(dict.fromkeys(n for n in found if n in names or n in strict))
    # 紧跟限定词的名称与某张真实表只差几个字母时多半是笔误：报错并提示，不悄悄按全库构建。
    near = {n: m[0] for n in listed if n not in names
            for m in [difflib.get_close_matches(n, list(names), n=1, cutoff=0.8)] if m}
    return inferred, titled, near


def resolve(question, tables, supplied=None):
    """返回本轮表清单；空列表表示不限定范围。

    表单里选了表时以表单为准，诉求里的字段名、英文词不参与判断；
    只从诉求推断时，只认数据源里确实存在的表，认不出表就按不限定处理。"""
    if supplied is None:
        supplied = []
    validate_tables(supplied)
    names = {name.casefold(): name for name in tables}
    supplied = list(dict.fromkeys(v.strip().casefold() for v in supplied))
    question = " ".join(question.split())
    marker = _LIMIT.search(question)
    fragment, titled = _fragment(question, marker, tables) if marker else ("", False)
    count = _COUNT.search(fragment)
    inferred = []
    if marker and not supplied:
        inferred, titled, near = _infer(fragment, titled, names)
        if near and not set(inferred) - set(near):
            raise ScopeError("当前数据源未找到以下表，请核对名称：" + "、".join(
                f"{k}（是否为 {names[v]}？）" for k, v in near.items())[:400])
        if not inferred and titled:
            raise ScopeError("无法确定本轮表名，请填写建模表清单。")
    requested = supplied or inferred
    if requested and count and _count(count[1]) != len(requested):
        raise ScopeError("诉求中的表数与识别结果不一致，请核对建模表清单。")
    unknown = [n for n in requested if n not in names]
    if unknown:
        raise ScopeError("当前数据源未找到以下表，请核对名称：" + "、".join(dict.fromkeys(unknown))[:400])
    if len(requested) > 300:
        raise ScopeError("本轮最多选择 300 张表，请分轮构建。")
    return [names[k] for k in requested]


def restrict(proposal, scope, base):
    """只接收本轮表绑定，保留指向既有本体的关系。"""
    allowed = {t.casefold(): t for t in scope}
    objects = []
    for obj in proposal.get("objects") or []:
        if not isinstance(obj, dict) or obj.get("kind") == "action":
            continue
        # 对象可同时绑定多张表：只要有一张在本轮范围内就保留，范围外的绑定去掉。
        bound = ir_shape.table_bindings(obj) or [str(obj.get("name"))]
        bound = list(dict.fromkeys(allowed[t.casefold()] for t in bound if t.casefold() in allowed))
        if bound:
            objects.append(dict(obj, table=bound[0], tables=bound))
    proposal["objects"] = objects
    # 关系端点可能写对象标识，也可能写名称；重名而无法确定指向的端点不保留。
    keys = ir_shape.object_aliases(objects + [o for o in (base or {}).get("objects") or [] if isinstance(o, dict)])
    proposal["relations"] = [
        r for r in proposal.get("relations") or []
        if isinstance(r, dict) and all(isinstance(e, str) and keys.get(e) for e in ir_shape.rel_id(r)[:2])
    ]


def dictionary(tables, table_notes, column_notes, texts):
    """以库内注释为准，仅用结构化字典补缺，不接纳相互矛盾的上传定义。"""
    notes = {}
    actual = {t.casefold(): t for t in tables}
    columns = {t: {col.casefold(): col for col, _ in attrs} for t, attrs in tables.items()}

    def record(table, col, label, definition, origin):
        label, definition = (str(s or "").strip() for s in (label, definition))
        if not (label or definition) or "�" in label + definition:
            return
        key = (table, col)
        value = (label[:120], definition[:600], origin)
        old = notes.setdefault(key, value)
        if not old or old[2] == "库表注释":
            return
        # 字典常只在首行写表说明，后续行留空：空值不算矛盾，只有两处都填且不同才作废。
        if any(a and b and a != b for a, b in zip(old[:2], value[:2])):
            notes[key] = None
        else:
            notes[key] = (old[0] or value[0], old[1] or value[1], old[2])

    for t, text in table_notes.items():
        name = actual.get(str(t).casefold())
        if name and text:
            label, _, desc = str(text).partition(";")
            record(name, "", label, desc or text, "库表注释")
    for t, rows in column_notes.items():
        name = actual.get(str(t).casefold())
        for c, _, text in rows:
            if name and text and str(c).casefold() in columns[name]:
                label, _, desc = str(text).partition(";")
                record(name, columns[name][str(c).casefold()], label, desc, "库表注释")
    for filename, text in texts:
        if not filename.lower().endswith((".csv", ".tsv")):
            continue
        rows = csv.DictReader(io.StringIO(text.lstrip("﻿")), delimiter="\t" if filename.lower().endswith(".tsv") else ",")
        try:
            headers = {k.strip().lower() for k in rows.fieldnames or []}
            if not headers.intersection({"table_name", "表名", "物理表名"}):
                continue
            for row in rows:
                cells = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
                t = actual.get((cells.get("table_name") or cells.get("物理表名") or cells.get("表名") or "").casefold())
                if not t:
                    continue
                c = cells.get("column_name") or cells.get("字段名") or cells.get("列名")
                if c and c.casefold() not in columns[t]:
                    continue
                record(t, "", cells.get("table_name_cn") or cells.get("表中文名"),
                       cells.get("table_desc") or cells.get("表说明"), filename)
                if c:
                    record(t, columns[t][c.casefold()], cells.get("column_name_cn") or cells.get("字段中文名"),
                           cells.get("column_desc") or cells.get("字段说明"), filename)
        except csv.Error:
            continue
    return {k: v for k, v in notes.items() if v}


def apply_dictionary(ir, notes):
    for obj in ir.get("objects", []):
        table = obj.get("table")
        if not table:
            continue
        for target, col in [(obj, "")] + [(a, a.get("col")) for a in obj.get("attrs") or []]:
            row = notes.get((table, col))
            if not row:
                continue
            label, desc, origin = row
            if label and (not target.get("cn") or target["cn"] in (table, col, target.get("name"))):
                target.update(cn=label, cn_source=origin)
            if desc and not target.get("definition"):
                target.update(definition=desc, definition_source=origin)


class ScopeVerifyError(ScopeError):
    """写盘前核查未通过：图谱与本轮表清单或基础本体不一致。"""


def is_metadata_table(table):
    """抽样时写入的库表注释表不建对象（与覆盖补齐的跳过规则一致），核查时也不要求它出现在图谱里。"""
    return table in build_prep.META_TABLES or table.split("__")[-1].startswith("_dm_")


def verify(ir, scope, base=None, include_actions=False, kin=()):
    """写盘前核查新增绑定，迭代构建不得删除上一轮的对象。kin 是随代表表挂上的同族成员表,不在清单里也允许。"""
    previous = (base or {}).get("objects", [])
    old_keys = ir_shape.object_aliases(previous)
    allowed = {t.casefold() for t in scope}
    allowed.update(t.casefold() for o in previous for t in ir_shape.table_bindings(o))
    allowed.update(t.casefold() for t in kin)
    seen = set()
    for obj in ir["objects"]:
        bindings = ir_shape.table_bindings(obj)
        seen.update(t.casefold() for t in bindings)
        if (obj.get("id") or obj.get("name")) in old_keys:
            continue
        if obj.get("kind") == "action":
            if include_actions and (obj.get("action_spec") or {}).get("target_objects"):
                continue
            raise ScopeVerifyError("发现本轮未选择或未绑定的动作，未保存结果。")
        if not bindings:
            raise ScopeVerifyError("存在未绑定到本轮表清单的对象，未保存结果。")
    if seen - allowed or any(t.casefold() not in seen for t in scope if not is_metadata_table(t)):
        raise ScopeVerifyError("图谱中的表与指定清单不一致，未保存结果。")
    keys = ir_shape.object_aliases(ir["objects"])
    if any(not keys.get(o.get("id") or o.get("name")) for o in previous):
        raise ScopeVerifyError("迭代构建未保留基础本体中的对象，未保存结果。")
    for relation in ir_shape.rels(ir)[0]:
        source, target, _ = ir_shape.rel_id(relation)
        if not keys.get(source) or not keys.get(target):
            raise ScopeVerifyError("发现指向范围外对象的关系，未保存结果。")
