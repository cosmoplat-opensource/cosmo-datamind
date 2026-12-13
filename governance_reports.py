"""Read-only register, version comparison and field impact for one source."""

from collections import Counter
import csv
import io
import hashlib
import json

from data_governance import KINDS, ASSETS, _text, _words
import governance_model as model
from governance_model import GovernanceInputError

STATES = {"draft": "待复核", "published": "已发布", "retired": "已停用"}
OUTCOMES = {
    "passed": "通过",
    "failed": "异常",
    "error": "执行失败",
    "unchecked": "未检查",
    "reference": "仅登记定义",
}
REASONS = {
    "missing": "缺失",
    "type": "类型不符",
    "below": "低于下限",
    "above": "高于上限",
    "date": "无效日期",
    "enum": "超出允许值",
    "duplicate": "重复",
}
FIELDS = {
    "name": "业务名称",
    "domain": "业务域",
    "asset_type": "资产类型",
    "owner": "责任方",
    "cde_code": "关键数据元",
    "data_type": "数据元类型",
    "unit": "单位",
    "table": "来源表",
    "column": "来源字段",
    "dtype": "字段类型",
    "definition": "业务定义",
    "technical": "技术口径",
    "source": "标准依据",
    "effective": "适用期间说明",
    "kind": "规则",
    "value": "阈值或允许值",
    "scope_column": "限定范围列",
    "scope_value": "适用取值",
    "aliases": "业务别名",
    "expression": "计算表达式",
    "output": "输出列",
    "value_fields": "计算输入",
    "condition_fields": "条件列",
    "conditions_sql": "计算条件",
    "actions": "关联动作",
}
SET_FIELDS = {"aliases", "actions", "value_fields", "condition_fields", "value"}


def outcome(card):
    check = card.get("check", {}).get("state", "unchecked")
    return "reference" if card["kind"] == "reference" and check == "unchecked" else check


def _csv_value(value):
    if isinstance(value, list):
        value = "、".join(value)
    if not isinstance(value, str):
        return value
    # Spreadsheet readers may interpret formula prefixes even after leading spaces.
    if value.lstrip("\ufeff \t\r\n\u3000").startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + value
    return value


def _display(card, key):
    val = card.get(key)
    return KINDS.get(val, val) if key == "kind" else val


def _export(cards):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL)
    writer.writerow(
        [
            *FIELDS.values(),
            "版本",
            "状态",
            "技术复核人",
            "业务复核人",
            "发布时间",
            "检查结果",
            "检查行数",
            "异常数",
            "异常分类",
            "检查时间",
        ]
    )
    for c in cards:
        ck = c.get("check") or {}
        details = "、".join(f"{REASONS[k]} {n}" for k, n in ck.get("reasons", {}).items())
        values = [
            *(_display(c, k) for k in FIELDS),
            c.get("version"),
            STATES[c["state"]],
            c.get("technical_reviewer"),
            c.get("reviewer"),
            c.get("published_at"),
            OUTCOMES[outcome(c)],
            ck.get("rows"),
            ck.get("invalid"),
            details,
            ck.get("checked_at"),
        ]
        writer.writerow([_csv_value(val) for val in values])
    return "\ufeff" + buffer.getvalue()


def snapshot(items):
    """Detect concurrent reviews and checks even when record counts are unchanged."""
    digest = hashlib.sha256()
    for item in items:
        digest.update(json.dumps(item, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    return digest.hexdigest()


def register(items, params):
    """The visible IDs, summary and optional CSV always come from the same snapshot."""
    filters = {
        k: _text(params.get(k))
        for k in ("state", "outcome", "domain", "asset_type", "owner", "q", "download")
    }
    for k, allowed in [
        ("state", STATES),
        ("outcome", OUTCOMES),
        ("asset_type", ASSETS),
        ("download", ("csv",)),
    ]:
        if filters[k] and filters[k] not in allowed:
            raise GovernanceInputError("请核对台账筛选条件和导出格式")
    matches = []
    for card in items:
        if any(filters[k] and filters[k] != card.get(k) for k in ("state", "domain", "asset_type", "owner")):
            continue
        if filters["outcome"] and outcome(card) != filters["outcome"]:
            continue
        labels = [
            card["name"],
            model.field(card),
            card["owner"],
            card.get("domain", ""),
            card.get("cde_code", ""),
            *card.get("aliases", []),
        ]
        if filters["q"] and not any(filters["q"].casefold() in word.casefold() for word in labels):
            continue
        matches.append(card)
    result = {
        "snapshot": snapshot(items),
        "ids": [c["id"] for c in matches],
        "count": len(matches),
        "total": len(items),
        "domains": sorted({c["domain"] for c in items if c.get("domain")}),
        "owners": sorted({c["owner"] for c in items}),
        "summary": dict(Counter(outcome(c) for c in matches)),
    }
    if filters["download"] == "csv":
        result["csv"] = _export(matches)
    return result


def compare(current, previous):
    changes = []
    for key, label in FIELDS.items():
        before, after = _display(previous, key), _display(current, key)
        if (
            key in SET_FIELDS
            and isinstance(before, list)
            and isinstance(after, list)
            and set(before) == set(after)
        ):
            continue
        if before != after:
            changes.append({"label": label, "before": before, "after": after})
    return changes


def _binding(card):
    return (
        model.field(card),
        card.get("domain", "").casefold(),
        card.get("scope_column", ""),
        card.get("scope_value", ""),
    )


def conflicts(current, live):
    """Only accepted terms are active. Draft suggestions are marked for review separately."""
    words = {w.casefold(): w for w in [current["name"], *current.get("aliases", [])]}
    candidates = (
        {w.casefold(): w for w in current.get("suggested_aliases", [])} if current["state"] == "draft" else {}
    )
    hits = []
    for c in live:
        if _binding(c) == _binding(current):
            continue
        other = {w.casefold() for w in [c["name"], *c["aliases"]]}
        for word in sorted(other & (words.keys() | candidates.keys())):
            hits.append(
                {
                    "term": words.get(word) or candidates[word],
                    "pending": word not in words,
                    "name": c["name"],
                    "field": model.field(c),
                    "domain": c.get("domain", ""),
                    "scope_column": c.get("scope_column", ""),
                    "scope_value": c.get("scope_value", ""),
                }
            )
    return hits


def batch_impact(items, fields, ir):
    sources = list(dict.fromkeys(f.lower() for f in _words(fields)))
    if not sources or any("." not in f or any(not part.strip() for part in f.split(".")) for f in sources):
        raise GovernanceInputError("请按“表名.字段名”填写 1 至 50 个来源字段")
    live = [c for c in items if c["state"] == "published"]
    rows = {}
    actions = set()
    affected = []
    unknown = []
    for key in sources:
        hits = model.impacts(live, key, ir)
        (affected if hits else unknown).append(key)
        for hit in hits:
            path = hit.pop("path")
            row = rows.setdefault(hit["id"], {**hit, "paths": []})
            row["paths"].append(path)
            actions.update(hit.get("actions") or [])
    return {
        "affected_fields": affected,
        "unknown": unknown,
        "dependents": list(rows.values()),
        "actions": sorted(actions),
    }


def review(items, selected, ir):
    index = {c["id"]: c for c in items}
    current = index.get(_text(selected))
    if not current:
        raise GovernanceInputError("治理记录不存在，请刷新台账")
    versions = []
    seen = set()
    node = current
    while True:
        if node["id"] in seen:
            raise GovernanceInputError("版本引用形成循环，请核对修订记录")
        seen.add(node["id"])
        versions.append(
            {
                k: node.get(k)
                for k in (
                    "id",
                    "version",
                    "name",
                    "owner",
                    "state",
                    "technical_reviewer",
                    "technical_at",
                    "reviewer",
                    "published_at",
                    "retired_by",
                    "retired_at",
                )
            }
        )
        if not node.get("replaces"):
            break
        node = index.get(node["replaces"])
        if not node:
            raise GovernanceInputError("缺少被修订的版本，请核对修订记录")
    previous = index.get(current.get("replaces"))
    omit = {current["id"], current.get("replaces")}
    live = [c for c in items if c["state"] == "published" and c["id"] not in omit]
    sources = [model.field(current)]
    if previous:
        sources.append(model.field(previous))
    impact = batch_impact(live, sources, ir)
    prior_actions = set((previous or {}).get("actions", []))
    actions = set(current["actions"])
    return {
        "snapshot": snapshot(items),
        "versions": versions,
        "changes": compare(current, previous) if previous else [],
        "stale": bool(previous and current["state"] == "draft" and previous["state"] != "published"),
        "actions_added": sorted(actions - prior_actions),
        "actions_removed": sorted(prior_actions - actions),
        "conflicts": conflicts(current, live),
        "impact": impact["dependents"],
    }
