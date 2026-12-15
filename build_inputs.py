"""本轮建模的物理表清单与表、列字典。仅按实际存在的标识符绑定。"""

import csv
import io
import re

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


def resolve(question, tables, supplied=None):
    """明确限制时只解析表名清单。无法完整确认的范围不得回退为全库。"""
    if supplied is None:
        supplied = []
    validate_tables(supplied)
    names = {name.casefold(): name for name in tables}
    supplied = list(dict.fromkeys(v.strip().casefold() for v in supplied))
    question = " ".join(question.split())
    marker = _LIMIT.search(question)
    inferred = []
    if marker:
        fragment = question[marker.end():].strip()
        if marker[0].isascii():
            fragment = re.sub(r"^(?:the )?(?:following )?tables?\b ?:?", "", fragment, flags=re.I)
            fragment = re.sub(r" and ", ",", fragment, flags=re.I)
        fragment = re.split(r"[。；;！？]| (?:to|for|where) |不要|不得|不含|排除", fragment, maxsplit=1, flags=re.I)[0]
        # 排除“仅使用外键判断关系”等非范围限定。
        non_ascii = [name for name in tables if not _TOKEN.fullmatch(name) and name in fragment]
        if _TOKEN.search(fragment) or non_ascii or "表" in fragment or not fragment:
            # 避免将后续条件中的字段名、DDL 或示例解析为表名。
            fragment = re.split(r"[，,] ?(?:请|构建|识别|建立|生成|分析|只|仅|不|且|并|按|要求|关系|字段)", fragment, maxsplit=1)[0]
            identifiers = _TOKEN
            if non_ascii:
                others = "|".join(re.escape(name) for name in sorted(non_ascii, key=len, reverse=True))
                identifiers = re.compile(others + "|" + _TOKEN.pattern)
            inferred = list(dict.fromkeys(t.casefold() for t in identifiers.findall(fragment)))
            count = _COUNT.search(fragment)
            if not inferred and not supplied:
                raise ScopeError("无法确定本轮表名，请填写建模表清单。")
            if count and _count(count[1]) != len(inferred or supplied):
                raise ScopeError("诉求中的表数与识别结果不一致，请核对建模表清单。")
    requested = inferred or supplied
    unknown = [n for n in requested + supplied if n not in names]
    if unknown:
        raise ScopeError("当前数据源未找到以下表，请核对名称：" + "、".join(dict.fromkeys(unknown))[:400])
    if supplied and inferred and set(supplied) != set(inferred):
        raise ScopeError("建模表清单和诉求限定的范围不一致，请核对后再构建。")
    if len(requested) > 300:
        raise ScopeError("本轮最多选择 300 张表，请分轮构建。")
    return [names[k] for k in requested]


def restrict(proposal, scope, base):
    """只接收本轮表绑定，保留指向既有本体的关系。"""
    allowed = {t.casefold(): t for t in scope}
    objects = []
    for obj in proposal.get("objects") or []:
        if not isinstance(obj, dict):
            continue
        table = allowed.get(str(obj.get("table") or obj.get("name")).casefold())
        if table and obj.get("kind") != "action":
            objects.append(dict(obj, table=table, tables=[table]))
    proposal["objects"] = objects
    keys = {o.get("name") for o in objects + list((base or {}).get("objects") or [])}
    proposal["relations"] = [
        r for r in proposal.get("relations") or []
        if isinstance(r, dict) and r.get("source") in keys and r.get("target") in keys
    ]


def dictionary(tables, table_notes, column_notes, texts):
    """以库内注释为准，仅用结构化字典补缺，不接纳相互矛盾的上传定义。"""
    notes = {}
    actual = {t.casefold(): t for t in tables}
    columns = {t: {col.casefold(): col for col, _ in attrs} for t, attrs in tables.items()}

    def record(table, col, label, definition, origin):
        label, definition = (str(s or "").strip() for s in (label, definition))
        if not (label or definition) or "\ufffd" in label + definition:
            return
        key = (table, col)
        value = (label[:120], definition[:600], origin)
        if key not in notes:
            notes[key] = value
        elif notes[key] and notes[key][2] != "库表注释" and notes[key][:2] != value[:2]:
            notes[key] = None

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
        rows = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), delimiter="\t" if filename.lower().endswith(".tsv") else ",")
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


def verify(ir, scope, base=None, include_actions=False):
    """写盘前核查新增绑定，迭代构建不得删除上一轮的对象。"""
    previous = (base or {}).get("objects", [])
    old_keys = ir_shape.object_aliases(previous)
    allowed = {t.casefold() for t in scope}
    allowed.update(t.casefold() for o in previous for t in ir_shape.table_bindings(o))
    seen = set()
    for obj in ir["objects"]:
        bindings = ir_shape.table_bindings(obj)
        seen.update(t.casefold() for t in bindings)
        if (obj.get("id") or obj.get("name")) in old_keys:
            continue
        if obj.get("kind") == "action":
            if include_actions and (obj.get("action_spec") or {}).get("target_objects"):
                continue
            raise ValueError("发现本轮未选择或未绑定的动作，未保存结果。")
        if not bindings:
            raise ValueError("存在未绑定到本轮表清单的对象，未保存结果。")
    if seen - allowed or any(t.casefold() not in seen for t in scope):
        raise ValueError("图谱中的表与指定清单不一致，未保存结果。")
    keys = ir_shape.object_aliases(ir["objects"])
    if any(not keys.get(o.get("id") or o.get("name")) for o in previous):
        raise ValueError("迭代构建未保留基础本体中的对象，未保存结果。")
    for relation in ir_shape.rels(ir)[0]:
        source, target, _ = ir_shape.rel_id(relation)
        if not keys.get(source) or not keys.get(target):
            raise ValueError("发现指向范围外对象的关系，未保存结果。")
