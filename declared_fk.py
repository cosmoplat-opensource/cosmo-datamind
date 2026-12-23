"""Shared SQLite declared-FK evidence for LLM and offline builds (DR-093)."""
from __future__ import annotations

import dao_core
import ext_sample
from data_catalog import key_enforced, qi


def _check_on_data(con, child, child_columns, parent, parent_columns):
    """约束检查跑不起来时(父列没有主键或唯一约束),直接在数据上核对(DR-218):父键唯一、引用行全部命中。
    → (是否通过, 孤儿行数)。标准与 foreign_key_check 相同,不因为缺约束而放宽。"""
    match = " AND ".join(f"p.{qi(p)} = c.{qi(c)}" for c, p in zip(child_columns, parent_columns))
    present = " AND ".join(f"c.{qi(c)} IS NOT NULL" for c in child_columns)
    cols = ", ".join(qi(p) for p in parent_columns)
    filled = " AND ".join(f"{qi(p)} IS NOT NULL" for p in parent_columns)
    duplicated = con.execute(f"SELECT 1 FROM {qi(parent)} WHERE {filled} GROUP BY {cols} HAVING COUNT(*) > 1 LIMIT 1").fetchone()
    if duplicated:
        return False, None
    # LEFT JOIN 让 SQLite 自建临时索引;逐行 NOT EXISTS 在没有索引的大表上是逐行扫描
    orphans = con.execute(f"SELECT COUNT(*) FROM {qi(child)} c LEFT JOIN {qi(parent)} p ON {match} "
                          f"WHERE {present} AND p.{qi(parent_columns[0])} IS NULL").fetchone()[0]
    return orphans == 0, orphans


def collect(con, table, cols_of, primary_keys, record_error=None):
    """Group PRAGMA rows by FK id and check actual constraints/rows, including NULL semantics."""
    def report(op, table, column, exc):
        if record_error:
            record_error(op, table, column, exc)

    groups = {}
    try:
        for row in con.execute(f"PRAGMA foreign_key_list({qi(table)})"):
            groups.setdefault(row[0], []).append(row)
    except Exception as exc:
        report("foreign_key_list", table, "", exc)
        return []
    if not groups:
        return []
    orphans, schema_validated, schema_error, unsettled = {}, True, None, False
    try:
        # Streaming counts avoid retaining arbitrarily many violation rows.
        for row in con.execute(f"PRAGMA foreign_key_check({qi(table)})"):
            orphans[row[3]] = orphans.get(row[3], 0) + 1
    except Exception as exc:
        schema_error, schema_validated = exc, False      # 下面逐条核对;有哪条核对不了才报告
    links = []
    table_names = {name.casefold(): name for name in cols_of}
    for fk_id, rows in groups.items():
        rows.sort(key=lambda row: row[1])
        parent = table_names.get(rows[0][2].casefold(), rows[0][2])
        child_columns = [row[3] for row in rows]
        parent_columns = [row[4] for row in rows]
        if all(c is None for c in parent_columns):
            parent_columns = primary_keys.get(parent, [])
        ck, pk = ",".join(child_columns), ",".join(c or "" for c in parent_columns)
        valid_keys = (dao_core.key_columns(ck) and dao_core.key_columns(pk)
                      and len(child_columns) == len(parent_columns)
                      # 某列引用自己表里的同一列恒成立,不表达任何关联(DR-218)
                      and not (parent == table and child_columns == parent_columns)
                      and parent in cols_of)
        count = orphans.get(fk_id, 0)
        # 零孤儿行只有在确有引用值时才构成证据:空表或外键列全为 NULL 时,
        # foreign_key_check 必然返回空,此时的「零孤儿」不能作为 verified 的依据。
        referencing = None
        if valid_keys:
            try:
                cond = " AND ".join(f"{qi(c)} IS NOT NULL" for c in child_columns)
                referencing = con.execute(f"SELECT COUNT(*) FROM {qi(table)} WHERE {cond}").fetchone()[0]
            except Exception as exc:
                report("referencing_rows", table, ck, exc)
        data_validated = None
        if not schema_validated:
            data_validated, count = False, None
            if valid_keys and referencing:
                try:
                    data_validated, count = _check_on_data(con, table, child_columns, parent, parent_columns)
                except Exception as exc:
                    report("declared_fk_data", table, ck, exc)
            unsettled = unsettled or not valid_keys or bool(referencing and count is None)
        # DR-224 父表在抽样库里没有取全:本地找不到的引用行不能算孤儿,约束由源库保证。
        # 仍要求至少有一行在本地对得上,并且父键有主键或唯一约束(缺行的父表证明不了键唯一);否则留待人工核对。
        # 整表检查会因为同表另一条外键的父键没有约束而报错,所以逐条看自己的父键,不受另一条影响。
        matched, partial = None, bool(valid_keys and referencing and (count or not schema_validated)
                                      and ext_sample.incomplete_tables(con, [parent]))
        if partial:
            matched, count = referencing - count if count is not None else None, None
            data_validated = None if schema_validated else bool(matched and key_enforced(con, parent, parent_columns))
        verified = bool((schema_validated or data_validated) and valid_keys and not count and referencing
                        and (matched or not partial))
        status = "verified" if verified else "candidate"
        decision = ("declared_fk_parent_incomplete" if partial else
                    "declared_fk_checked_on_data" if verified and not schema_validated else
                    "schema_declared_foreign_key" if verified else
                    "declared_fk_no_referencing_rows" if referencing == 0 else "declared_fk_requires_review")
        evidence = {"child_key": ck, "parent_key": pk, "source": "declared_fk", "declared": True,
                    "schema_validated": schema_validated, "orphan_count": count,
                    **({} if data_validated is None else {"data_validated": data_validated}),
                    **({"risk": "unwitnessed"} if referencing == 0 else {"risk": "parent_incomplete"} if partial and not verified else {}),
                    **({"parent_incomplete": True, "matched_rows": matched} if partial else {}),
                    "referencing_rows": referencing,
                    "direction": "self" if table == parent else "child_to_parent",
                    "decision": decision}
        link = {"source_concept": table, "target_concept": parent, "verb": "关联",
                "status": status, "evidence_status": status,
                "semantic": "not_reviewed", "semantic_status": "not_reviewed",
                "overlap": None, "note": f"声明FK ({ck})→{parent}.({pk})" +
                (f"；父表本地没有取全,{referencing} 行引用中 {matched} 行在本地对得上,其余不计为孤儿" if verified and partial else
                 "" if verified else
                 "；父表本地没有取全,现有数据不足以证实,送审" if partial else
                 "；子表无非空引用值,外键未被任何数据见证,送审" if referencing == 0 else
                 "；约束或引用数据未通过核验，送审"), "evidence": evidence,
                "founded_relation": "", "grounding_iri": "", "grounding_status": "unmapped",
                "grounding_reason": "声明引用仅证实数据连接；业务含义仍待审", "temporal": ""}
        if table == parent:
            link["self_ref"] = True
            evidence["self_ref"] = True
        links.append(link)
    if unsettled:
        report("foreign_key_check", table, "", schema_error)
    return links


def apply(con, ir, record_error=None):
    """Attach grouped declared checks to bound endpoints, preserving human decisions.

    Extra verified keys retain their own evidence; failed alternatives never
    inherit the primary relationship's verified state.
    """
    from data_catalog import schema
    tables = schema(con)
    primary_keys = {t: [r[1] for r in sorted(con.execute(f'PRAGMA table_info({qi(t)})'), key=lambda r: r[5]) if r[5]]
                    for t in tables}
    names = {t.casefold(): t for t in tables}
    t2o = {}
    for o in ir.get('objects') or []:
        t = names.get(str(o.get('table') or '').casefold())
        if t and o.get('name'):
            t2o.setdefault(t, o['name'])
    groups = {}
    for t in t2o:
        for link in collect(con, t, tables, primary_keys, record_error):
            parent = link['target_concept']
            if parent not in t2o:
                continue
            link['source_concept'], link['target_concept'] = t2o[t], t2o[parent]
            groups.setdefault((t2o[t], t2o[parent]), []).append(link)
    relations = ir.setdefault('relations', [])
    existing = {(r.get('source_concept'), r.get('target_concept')): r for r in relations}
    for pair, checks in groups.items():
        checks.sort(key=lambda r: r['status'] != 'verified')
        primary, rest = checks[0], checks[1:]
        valid = [r['evidence'] for r in rest if r['status'] == 'verified']
        pending = [r['evidence'] for r in rest if r['status'] != 'verified']
        if valid:
            primary['evidence']['role_keys'] = valid
        if pending:
            primary['evidence']['role_candidates'] = pending
        cur = existing.get(pair)
        if cur and (cur.get('status') in ('asserted', 'rejected')
                    or cur.get('status') == 'verified' and primary['status'] != 'verified'):
            # A schema reference checks connectivity, not a reviewer's business judgment;
            # an unproven declaration does not erase another key already proved on the data (DR-218).
            cur['declared_checks'] = [r['evidence'] for r in checks]
        elif cur:
            for k in ('status', 'evidence_status', 'evidence', 'note', 'overlap'):
                cur[k] = primary[k]
        else:
            relations.append(primary)
    return len(groups)

