"""Read-only views of reviewed governance evidence. No business joins are inferred."""

from collections import defaultdict, deque
import re
import workload_concepts

DATA_TYPES = ("金额", "数值", "枚举", "日期", "文本")
# The keys are stable interchange values. They never imply verified joins.
LAYERS = {"business": "业务逻辑", "annotation": "治理标注", "lineage": "加工血缘", "constraint": "规则约束"}


class GovernanceInputError(ValueError):
    """A field validation hint, independent of the underlying exception text."""

    def __init__(self, hint: str):
        self.hint = hint
        super().__init__(hint)


def field(item):
    return (item["table"] + "." + item["column"]).lower()


def metric_fields(m):
    table = str(m.get("table") or "").lower()
    measure = m.get("measure") if isinstance(m.get("measure"), dict) else {}
    time = m.get("time") if isinstance(m.get("time"), dict) else {}
    cols = [
        measure.get("col"),
        measure.get("denominator"),
        *(measure.get("keys") or []),
        m.get("value_col"),
        time.get("col"),
        *(f.get("col") for f in m.get("filters") or [] if isinstance(f, dict)),
        *(m.get("dimensions") or []),
    ]
    return {table + "." + str(c).lower() for c in cols if isinstance(c, str) and c and table}


def bindings(ir):
    return {str(t).lower() for o in ir.get("objects", []) for t in (o.get("tables") or [o.get("table")]) if t}


def _metrics(ir):
    layers = ir.get("metric_layers") or {}
    return [
        m
        for arr in (layers.values() if isinstance(layers, dict) else [])
        if isinstance(arr, list)
        for m in arr
        if isinstance(m, dict) and m.get("name")
    ]


def _inputs(item):
    deps = set(item.get("inputs") or [])
    if item.get("scope_column"):
        deps.add((item["table"] + "." + item["scope_column"]).lower())
    deps.discard(field(item))
    return deps


def _metric_inputs(m):
    for entry in m.get("inputs") or []:
        key = (entry.get("id") or entry.get("name")) if isinstance(entry, dict) else entry
        if key:
            yield str(key).casefold()


def _metric_index(ir):
    index = defaultdict(list)
    for m in _metrics(ir):
        for key in {str(m.get("id") or "").casefold(), m["name"].casefold()}:
            if key:
                index[key].append(m)
    return index


def _metric_key(m):
    return "metric:" + str(m.get("id") or m["name"]).casefold()


def _logical(item):
    # A measure can read its own bound column. Its other inputs do not create that column.
    return field(item) in (item.get("inputs") or [])


def upstream(items, fields, bound_actions=None):
    """Return physical field paths only. Terms and governance labels never establish data flow."""
    edges = defaultdict(set)
    for i in items:
        if i["state"] != "published":
            continue
        if bound_actions is not None and i["id"] in bound_actions:
            edges[field(i)].update(_inputs(i))
        elif not _logical(i):
            edges[field(i)].update(i.get("inputs") or [])
    paths = {f: [f] for f in sorted(fields)}
    queue = deque(sorted(paths))
    while queue:
        src = queue.popleft()
        for target in sorted(edges[src]):
            if target not in paths:
                paths[target] = paths[src] + [target]
                queue.append(target)
    return paths


def metric_upstream(ir, hit, items):
    """Keep metric attribution even if a derived metric has no table of its own."""
    index = _metric_index(ir)
    tables = bindings(ir)
    direct = {}
    queue = deque([(hit, [hit["name"]])])
    seen = set()
    ambiguous = set()
    while queue:
        m, chain = queue.popleft()
        if _metric_key(m) in seen:
            continue
        seen.add(_metric_key(m))
        for key in sorted(metric_fields(m)):
            direct.setdefault(key, chain)
        for key in _metric_inputs(m):
            if len(index[key]) == 1:
                parent = index[key][0]
                if parent["name"] in chain:
                    ambiguous.add(parent["name"])
                else:
                    queue.append((parent, chain + [parent["name"]]))
            elif not index[key] and key.rpartition(".")[0] in tables:
                direct.setdefault(key, chain)
            else:
                ambiguous.add(key)
    paths = upstream(items, direct)
    return {
        "upstream_fields": sorted(paths),
        "paths": list(paths.values()),
        "metric_paths": [direct[path[0]] + path for path in paths.values()],
        "unresolved_inputs": sorted(ambiguous),
    }


def impacts(items, source_field, ir):
    """Track one shortest path per dependent, even on cyclical or duplicated mappings."""
    adjacency = defaultdict(list)
    for item in items:
        if item["state"] == "retired":
            continue
        key = field(item)
        row = {k: item.get(k) for k in ("name", "id", "owner", "actions", "state", "domain", "version", "cde_code")}
        row.update(field=key, type=item["asset_type"])
        for dep in sorted({key, *_inputs(item)}):
            # A scope column controls a check. It is not an ETL write into the checked column.
            logical = dep != key and (_logical(item) or dep not in (item.get("inputs") or []))
            adjacency[dep].append(("card:" + item["id"] if logical else key, row))
    index = _metric_index(ir)
    for n, m in enumerate(_metrics(ir)):
        row = {"name": m["name"], "type": "指标", "state": m.get("status", "candidate"), "id": "metric:" + str(n)}
        deps = metric_fields(m)
        for key in _metric_inputs(m):
            if len(index[key]) == 1:
                deps.add(_metric_key(index[key][0]))
            elif not index[key] and "." in key:
                deps.add(key)
        for dep in sorted(deps):
            adjacency[dep].append((_metric_key(m), row))
    source = source_field.lower()
    queue = deque([(source, [source])])
    seen = {source}
    emitted = set()
    result = []
    while queue:
        dep, path = queue.popleft()
        for key, row in adjacency.get(dep, ()):
            if row["id"] in emitted:
                continue
            emitted.add(row["id"])
            label = row["name"] if key.startswith("card:") else row.get("field") or row["name"]
            chain = path if key == dep else path + [label]
            result.append({**row, "path": chain})
            if key not in seen and row["state"] != "draft":
                queue.append((key, chain))
                seen.add(key)
    return result


def concept_candidates(ir, table, column):
    """Only propose live concepts already bound to the exact source field."""
    result = []
    for c in ir.get("concepts", []):
        if not isinstance(c, dict) or workload_concepts.unavailable(c):
            continue
        if (c.get("table"), c.get("column")) == (table, column):
            result.extend([c.get("name"), *(c.get("aliases") or [])])
    for obj in ir.get("objects", []):
        if table not in (obj.get("tables") or [obj.get("table")]):
            continue
        for a in obj.get("attrs", []):
            if isinstance(a, dict) and a.get("col") == column:
                result.extend([a.get("cn"), *(a.get("aliases") or [])])
    return list(dict.fromkeys(w.strip() for w in result if isinstance(w, str) and 1 < len(w.strip()) <= 120))[:20]


def cde_candidate(stats, ir):
    """Admission signals are explanations, never a generated standard or a business approval."""
    table, col = stats["table"], stats["column"]
    key = field(stats)
    reasons = []
    if stats.get("primary_key"):
        reasons.append("来源表主键" if stats.get("single_key") else "复合主键的一部分")
    units = set()
    for m in _metrics(ir):
        if m.get("status") != "certified" or not m.get("certified_by") or key not in metric_fields(m):
            continue
        reasons.append("已确认指标用到此列 · " + m["name"])
        measure = m.get("measure") if isinstance(m.get("measure"), dict) else {}
        if (
            (measure.get("col") or m.get("value_col")) == col
            and m.get("unit")
            and str(measure.get("agg", "")).lower() in ("sum", "avg", "min", "max")
        ):
            units.add(str(m["unit"]))
    terms = concept_candidates({"concepts": ir.get("concepts", [])}, table, col)
    if terms:
        reasons.append("已绑定词条 · " + "、".join(terms[:3]))
    if not reasons:
        return None
    declared = (stats.get("type") or "").upper()
    unit = next(iter(units)) if len(units) == 1 else ""
    dtype = ""
    if "DATE" in declared:
        dtype = "日期"
    elif any(k in declared for k in ("INTEGER", "INT", "DECIMAL", "REAL", "DOUBLE", "FLOAT", "NUMERIC")):
        dtype = "金额" if unit in ("元", "人民币元", "CNY", "USD", "美元") else "数值"
    elif "CHAR" in declared or "TEXT" in declared:
        dtype = "文本"
    return {
        "table": table,
        "column": col,
        "data_type": dtype,
        "unit": unit,
        "reasons": reasons[:8],
        "kind": "unique" if stats.get("single_key") else "required",
    }


def glossary(items):
    group = defaultdict(set)
    rows = []
    for i in items:
        for word in [i["name"], *i["aliases"]]:
            if not word:
                continue
            group[word.casefold()].add(
                (field(i), i.get("domain", ""), i.get("scope_column", ""), i.get("scope_value", ""))
            )
            rows.append(
                {
                    "en": field(i),
                    "cn": word,
                    "type": "业务术语",
                    **{k: i.get(k, "") for k in ("domain", "cde_code", "owner", "version", "source", "reviewer")},
                }
            )
    for row in rows:
        row["ambiguous"] = len(group[row["cn"].casefold()]) > 1
    return rows


def _matches(labels, question):
    """Select longest occurrences at each position. A separate mention still counts."""
    hits = []
    for label in set(labels):
        if not label:
            continue
        pattern = re.escape(label)
        if label.isascii():
            pattern = r"(?<![A-Za-z0-9_])" + pattern + r"(?![A-Za-z0-9_])"
        hits.extend((m.start(), -m.end(), label) for m in re.finditer(pattern, question, re.I))
    result = set()
    right = 0
    for _start, neg_end, label in sorted(hits):
        if -neg_end > right:
            result.add(label.casefold())
            right = -neg_end
    return result


def resolve(items, question, tables, focus=None):
    """Do not pick the first homonym. Explicit table scope or a unique domain can decide."""
    available = {s.lower() for s in tables if s}
    chosen_tables = {s.lower() for s in focus} if focus else available
    terms = defaultdict(dict)
    for i in items:
        if i["table"].lower() in available:
            for word in [i["name"], *i["aliases"]]:
                if len(word) >= 2:
                    terms[word.casefold()][i["id"]] = i
    words = _matches(terms, question)
    hits = {w: rows for w, rows in terms.items() if w in words}
    selected = {}
    required = []
    for word, entries in hits.items():
        all_entries = list(entries.values())
        candidates = [i for i in all_entries if i["table"].lower() in chosen_tables]
        if not candidates:
            continue
        domains = _matches([i.get("domain") for i in all_entries], question)
        if domains and not any((i.get("domain") or "").casefold() in domains for i in candidates):
            return {
                "items": [],
                "required": [],
                "choices": [],
                "issue": "业务域“" + "、".join(sorted(domains)) + "”与选定来源表不一致，请核实取数范围。",
            }
        keys = {(field(i), i.get("scope_column"), i.get("scope_value"), i.get("domain")) for i in candidates}
        if len(keys) > 1:
            qualifiers = _matches([label for i in candidates for label in (i["table"], i.get("domain"))], question)
            chosen = [
                i
                for i in candidates
                if i["table"].casefold() in qualifiers or (i.get("domain") or "").casefold() in qualifiers
            ]
            if not chosen:
                chosen = candidates
            if len(chosen) > 1:
                scopes = _matches([i.get("scope_value") for i in chosen], question)
                chosen = [i for i in chosen if (i.get("scope_value") or "").casefold() in scopes] or chosen
            if len({(field(i), i.get("domain"), i.get("scope_column"), i.get("scope_value")) for i in chosen}) != 1:
                options = list(
                    dict.fromkeys(
                        (i.get("domain") or "未分域")
                        + "（"
                        + field(i)
                        + (" · " + i["scope_column"] + "=" + i["scope_value"] if i.get("scope_column") else "")
                        + "）"
                        for i in candidates
                    )
                )
                return {
                    "items": [],
                    "required": [],
                    "issue": "“" + word + "”有多种含义，请选择业务域或限定来源表。" + "、".join(options[:10]),
                    "choices": sorted(
                        {s for i in candidates for s in [i.get("domain"), i["table"], i.get("scope_value")] if s}
                    ),
                }
            candidates = chosen
        entry = candidates[0]
        if len(keys) > 1 or len(all_entries) > len(candidates) or entry.get("cde_code") or (
            entry.get("asset_type") == "指标" and entry.get("scope_column")
        ) or word != entry["name"].casefold():
            condition = re.search(re.escape(word) + r"\s*(?:超过|高于|低于|大于|小于|等于|不少于|不超过|[<>＝=])",
                                  question, re.I)
            target = "kV" if entry.get("unit") == "V" and re.search(r"(?<![A-Za-z])(?:kV|千伏)(?![A-Za-z])", question) else ""
            required.append({**entry, "use": "condition" if condition else "output", "target_unit": target})
        selected.update({i["id"]: i for i in candidates})
    return {"items": list(selected.values()), "required": required, "issue": "", "choices": []}


def evidence(items, columns):
    """Only valid bindings in the selected scope can enter a new build."""
    scope = {table.lower(): {str(c).lower() for c in cols} for table, cols in columns.items()}
    result = []
    for i in items:
        if i["state"] != "published" or i["column"].lower() not in scope.get(i["table"].lower(), set()):
            continue
        if i.get("check", {}).get("state") == "error":
            continue
        if i.get("scope_column") and i["scope_column"].lower() not in scope[i["table"].lower()]:
            continue
        known = set(i.get("inputs") or []) | set(i.get("input_types") or {})
        if any(t not in scope or (c != "*" and c not in scope[t]) for t, _, c in (k.rpartition(".") for k in known)):
            continue
        result.append(
            {
                k: i.get(k)
                for k in (
                    "id",
                    "name",
                    "asset_type",
                    "cde_code",
                    "data_type",
                    "domain",
                    "aliases",
                    "table",
                    "column",
                    "unit",
                    "definition",
                    "technical",
                    "source",
                    "version",
                    "effective",
                    "scope_column",
                    "scope_value",
                    "kind",
                    "value",
                    "owner",
                    "output",
                    "expression",
                    "conditions_sql",
                    "inputs",
                    "value_fields",
                    "condition_fields",
                    "actions",
                    "reviewer",
                    "technical_reviewer",
                    "published_at",
                    "check",
                    "state",
                )
            }
        )
    return result


def node_quality(items, tables):
    """Compute direct and inherited issues from the same stored checks as the graph."""

    def failed(card):
        state = card.get("check", {}).get("state")
        return state in ("failed", "error") or (state == "unchecked" and card["kind"] != "reference")

    def summary(card):
        return {
            k: card.get(k)
            for k in ("id", "name", "table", "column", "owner", "domain", "version", "cde_code", "check", "kind")
        }

    local = [i for i in items if i["table"].lower() in tables]
    fields = {field(i) for i in local}
    paths = upstream(items, fields) if fields else {}
    indirect = [
        {**summary(i), "path": paths[field(i)]}
        for i in items
        if failed(i) and field(i) in paths and field(i) not in fields
    ]
    return {
        "standards": [summary(i) for i in local],
        "upstream_alerts": indirect,
        "quality_alerts": sum(failed(i) for i in local) + len(indirect),
    }


def layers(items, tables):
    """Presentation-only graph. All nodes use existing kinds and separate typed labels."""
    nodes = {}
    edges = []

    def node(label, name, kind="ice", **props):
        key = "gov:" + label
        nodes.setdefault(key, dict(id=key, name=name, kind=kind, tables=[], governance=True, **props))
        return key

    def edge(s, t, category, verb):
        edges.append({"s": s, "t": t, "verb": verb, "relation_kind": category, "status": "published"})

    def column(key):
        return node("field:" + key, key, "asset", category="物理字段", field=key)

    for i in items:
        if i["table"].lower() not in tables or i.get("state") != "published":
            continue
        key = field(i)
        f = column(key)
        cid = node(
            "card:" + i["id"],
            i["name"],
            "asset" if i["asset_type"] in ("物理表", "数据产品") else "ice",
            category=i["asset_type"],
            card={
                k: v
                for k, v in i.items()
                if k
                not in ("history", "suggested_aliases", "input_types", "sql", "document", "alias_sources", "alerts")
            },
        )
        edge(cid, f, "annotation", "定义")
        for word in i["aliases"]:
            term = node("term:" + i["id"] + ":" + word, word, category="业务术语", domain=i.get("domain"))
            edge(term, cid, "annotation", "别名")
        inputs = set(i.get("inputs") or [])
        conditions = set(i.get("condition_fields") or [])
        values = set(i.get("value_fields") or inputs - conditions)
        if i.get("scope_column"):
            conditions.add((i["table"] + "." + i["scope_column"]).lower())
        for src in sorted(inputs | conditions):
            if src.rpartition(".")[0] in tables:
                role = (
                    "计算与条件" if src in conditions and src in values else "条件" if src in conditions else "计算输入"
                )
                edge(column(src), cid, "lineage", role)
        if i.get("expression"):
            # An aggregate defined on its own raw measure produces a logical result, not a write to the raw column.
            target = (
                node("result:" + i["id"], i.get("output") or i["name"] + "结果", category="计算结果")
                if key in inputs
                else f
            )
            edge(cid, target, "lineage", "计算输出")
        if i["kind"] != "reference":
            rid = node(
                "rule:" + i["id"],
                i["name"] + " · 检查",
                category="质量规则",
                rule=i["kind"],
                check=i.get("check"),
                **{
                    k: i.get(k)
                    for k in ("owner", "value", "scope_column", "scope_value", "unit", "domain", "source", "reviewer")
                },
            )
            edge(rid, f, "constraint", "检查")
        for action in i["actions"]:
            aid = node("action:" + action, action, "action", category="动作")
            edge(cid, aid, "constraint", "执行前检查")
    return {"nodes": list(nodes.values()), "edges": edges, "layers": LAYERS}


def standard_history(ir, fields, current):
    """用数据元编码匹配修订，字段重绑、停用与口径变化均需重新确认。"""
    snapshots, changes = [], []
    active = {r["cde_code"]: r for r in current if r.get("cde_code")}
    keys = ("table", "column", "unit", "scope_column", "scope_value", "technical",
            "definition", "data_type", "kind", "value", "expression", "inputs", "conditions_sql")
    for obj in ir.get("objects") or []:
        for old in (obj.get("evidence") or {}).get("field_standards") or []:
            if field(old) not in fields or old in snapshots:
                continue
            snapshots.append(old)
            if not old.get("cde_code"):
                continue
            now = active.get(old["cde_code"])
            diff = [k for k in keys if old.get(k) != now.get(k)] if now else ["retired"]
            if diff:
                changes.append({"cde_code": old["cde_code"], "before": old.get("version"),
                                "after": (now or {}).get("version"), "fields": diff})
    return {"build_standards": snapshots, "standard_changes": changes}


def attach(ir, items):
    """Freeze evidence in the actual build. Never mutate the verified relation collection."""
    if not items:
        return
    for obj in ir.get("objects", []):
        tables = {str(t).lower() for t in (obj.get("tables") or [obj.get("table")]) if t}
        refs = [dict(i) for i in items if i["table"].lower() in tables]
        if refs:
            obj.setdefault("evidence", {})["field_standards"] = refs
    ir["governance"] = layers(items, bindings(ir))
