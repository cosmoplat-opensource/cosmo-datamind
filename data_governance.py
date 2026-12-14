"""Field standards, bounded read-only checks and review history, scoped to a source file.

Only the local sidecar stores governance decisions. No generated SQL is accepted
as a quality rule. Evidence never grants certification or changes business edges.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import time
from datetime import date
import uuid
from contextlib import closing, contextmanager

from srv_context import ro_connect
import query_evidence
import observability
import governance_model as model
from governance_model import (
    GovernanceInputError,
    field as field,
    impacts as impacts,
    metric_fields as metric_fields,
)

KINDS = {
    "required": "完整性",
    "unique": "唯一性",
    "minimum": "最小值",
    "maximum": "最大值",
    "enum": "枚举范围",
    "date": "日期格式",
    "text": "文本类型",
    "numeric": "数值类型",
    "reference": "仅登记定义",
}
ASSETS = ("物理表", "指标", "数据产品", "知识文档")


def _quoted(x):
    return '"' + x.replace('"', '""') + '"'


def _time():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _text(x, size=120):
    if x is None:
        return ""
    if not isinstance(x, str) or len(x) > size or "\x00" in x:
        raise GovernanceInputError("字段类型或长度不符合要求")
    return x.strip()


def _words(words):
    if not isinstance(words, list) or len(words) > 50:
        raise GovernanceInputError("请传入不超过 50 项的列表")
    return list(dict.fromkeys(s for x in words if (s := _text(x))))


def _columns(con, table):
    if (
        not table
        or table.lower().startswith("sqlite_")
        or not con.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name=?", (table,)
        ).fetchone()
    ):
        raise GovernanceInputError("数据表不在当前数据库")
    return {r[1]: r[2] for r in con.execute("SELECT * FROM pragma_table_info(?)", (table,))}


@contextmanager
def _source(path):
    deadline = time.monotonic() + 4
    with closing(ro_connect(path)) as con:
        con.set_progress_handler(lambda: int(time.monotonic() > deadline), 5000)
        con.execute("PRAGMA busy_timeout=1500")
        con.execute("BEGIN")
        yield con


def _check_col(con, table, column):
    cols = _columns(con, table)
    if column not in cols:
        raise GovernanceInputError("字段不在当前数据表")
    return cols[column]


def _safe_scalar(value):
    if isinstance(value, bytes):
        return "[二进制]"
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value[:100] if isinstance(value, str) else value


def _missing(col):
    return f"({col} IS NULL OR (typeof({col})='text' AND trim({col},char(9,10,13,32))=''))"


def profile(db, table, column):
    with _source(db) as con:
        dtype = _check_col(con, table, column)
        col = _quoted(column)
        present = f"NOT {_missing(col)}"
        row = con.execute(
            f"SELECT count(*),count(DISTINCT {col}) FILTER (WHERE {present}),"
            f"count(*) FILTER (WHERE {_missing(col)}),min({col}) FILTER (WHERE {present}),"
            f"max({col}) FILTER (WHERE {present}) FROM {_quoted(table)}"
        ).fetchone()
        n, distinct, missing, lo, hi = row
        keys = [r[1] for r in con.execute("SELECT * FROM pragma_table_info(?) WHERE pk>0", (table,))]
        return {
            "table": table,
            "column": column,
            "type": dtype,
            "primary_key": column in keys,
            "single_key": keys == [column],
            "rows": n,
            "distinct": distinct,
            "missing": missing,
            "complete_pct": round(100 * (1 - missing / n), 2) if n else None,
            "minimum": _safe_scalar(lo),
            "maximum": _safe_scalar(hi),
            "checked_at": _time(),
        }


def suggestions(stats):
    result = [{"kind": "required", "reason": "核对缺失值是否允许"}]
    if stats["rows"] and stats["distinct"] == stats["rows"]:
        result.append({"kind": "unique", "reason": "本次扫描取值唯一，需确认业务范围"})
    if "DATE" in stats["type"].upper():
        result.append({"kind": "date", "reason": "核对日期格式"})
    return result


def _draft(db, body, ir=None):
    item = {
        k: _text(body.get(k), 500 if k in ("definition", "source", "technical") else 120)
        for k in (
            "table",
            "column",
            "name",
            "kind",
            "owner",
            "definition",
            "technical",
            "source",
            "unit",
            "version",
            "effective",
            "asset_type",
            "scope_column",
            "scope_value",
            "output",
            "technical_reviewer",
            "domain",
            "cde_code",
            "data_type",
            "replaces",
        )
    }
    if not item["name"] or not item["owner"] or item["kind"] not in KINDS:
        raise GovernanceInputError("请填写名称、责任方并选择质量规则")
    item["asset_type"] = item["asset_type"] or "物理表"
    if item["asset_type"] not in ASSETS:
        raise GovernanceInputError("不支持的资产类型")
    if item["data_type"] and item["data_type"] not in model.DATA_TYPES:
        raise GovernanceInputError("未知数据元类型")
    if item["cde_code"]:
        item["cde_code"] = item["cde_code"].upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9_.-]{0,63}", item["cde_code"]):
            raise GovernanceInputError("数据元编码应以字母开头，可使用字母、数字、点、横线和下划线")
        if not all(item[k] for k in ("domain", "version", "definition", "source", "data_type")):
            raise GovernanceInputError("关键数据元缺少业务域、版本、业务定义、标准依据或数据元类型")
        if item["data_type"] == "金额" and not item["unit"]:
            raise GovernanceInputError("金额数据元需要单位")
        if item["kind"] == "reference":
            raise GovernanceInputError("请为关键数据元指定可回放的字段约束")
        if item["data_type"] == "枚举" and item["kind"] != "enum":
            raise GovernanceInputError("枚举数据元需列明允许值")
        if item["kind"] in ("minimum", "maximum", "numeric") and item["data_type"] not in ("金额", "数值"):
            raise GovernanceInputError("数值约束需匹配金额或数值类型")
        if (
            item["kind"] in ("date", "text", "enum")
            and item["data_type"] != {"date": "日期", "text": "文本", "enum": "枚举"}[item["kind"]]
        ):
            raise GovernanceInputError("字段约束与数据元类型不匹配")
        item["technical_reviewer"] = ""
    with _source(db) as con:
        item["dtype"] = _check_col(con, item["table"], item["column"])
        if item["scope_value"] and not item["scope_column"]:
            raise GovernanceInputError("指定适用取值时需要选择范围列")
        if item["scope_column"]:
            item["scope_dtype"] = _check_col(con, item["table"], item["scope_column"])
            if not item["scope_value"]:
                raise GovernanceInputError("请指定范围列取值")
    item.update(
        id=uuid.uuid4().hex,
        state="draft",
        created_at=_time(),
        actions=_words(body.get("actions", [])),
        aliases=_words(body.get("aliases", [])),
        history=[],
    )
    if item["kind"] in ("minimum", "maximum"):
        try:
            v = float(body["value"])
            if isinstance(body["value"], bool) or not math.isfinite(v):
                raise ValueError
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise GovernanceInputError("阈值须为有效数值") from exc
        item["value"] = v
    if item["kind"] == "enum":
        item["value"] = _words(body.get("value"))
        if not item["value"]:
            raise GovernanceInputError("枚举值不可为空")
    document = _text(body.get("document"), 12000)
    proposed = []
    if document:
        # “含税金额”和“不含税金额”可出现在同一段。标记必须紧随完整的字段名。
        pattern = re.compile(
            r"(?:^|[。；;，,：:\s])" + re.escape(item["name"]) +
            r"[ \t，,]*(?P<opening>[（(])?[ \t]*(?:别名|又名|又称|简称|同义词)[ \t：:]*"
            r"(?P<aliases>(?(opening)[^。；;）)\r\n]{1,100}|[^，,。；;）)\r\n]{1,100}))"
            r"(?=[，,。；;）)\r\n]|$)"
        )
        for match in pattern.finditer(document):
            proposed.extend(re.split(r"[,，、/]", match["aliases"]))
    aliases = model.concept_candidates(ir or {}, item["table"], item["column"])
    item["alias_sources"] = {w: "已有概念或字段别名" for w in aliases}
    item["alias_sources"].update({w: "文档节选" for w in _words(proposed[:20])})
    item["suggested_aliases"] = [
        w for w in item["alias_sources"] if w not in [item["name"], *item["aliases"]]
    ]
    if body.get("sql"):
        line = query_evidence.lineage(body["sql"])
        out = item["output"].lower()
        if not out and len(line["outputs"]) == 1:
            out = next(iter(line["outputs"]))
        if out not in line["outputs"]:
            raise GovernanceInputError("请选择加工脚本中的输出字段")
        item["output"] = out
        item["value_fields"] = line["outputs"][out]
        item["inputs"] = sorted(set(line["outputs"][out] + line["conditions"]))
        item["expression"] = line["expressions"][out]
        item["condition_fields"] = line["conditions"]
        item["conditions_sql"] = line["conditions_sql"]
        # Track resolvable local inputs. External script sources remain descriptive only.
        with _source(db) as con:
            item["input_types"] = _local_inputs(con, item["inputs"])
    return item


def _local_inputs(con, inputs):
    local = {}
    if inputs:
        tables = {
            row[0].lower(): row[0]
            for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%'"
            )
        }
        columns = {}
        for key in inputs:
            table, _, name = key.rpartition(".")
            if table not in tables:
                continue
            if name == "*":
                local[key] = "table"
                continue
            if table not in columns:
                columns[table] = {k.lower(): v for k, v in _columns(con, tables[table]).items()}
            if name not in columns[table]:
                raise GovernanceInputError("当前数据库缺少加工输入字段，请核对来源表和列名")
            local[key] = columns[table][name]
    return local


def check(db, item, sql=None):
    result = {"id": item["id"], "field": field(item), "checked_at": _time(), "state": "unchecked"}
    kind = item["kind"]
    try:
        with _source(db) as con:
            table = item["table"]
            if _check_col(con, table, item["column"]) != item["dtype"]:
                raise GovernanceInputError("源字段类型已变化")
            if _local_inputs(con, item.get("inputs", [])) != item.get("input_types", {}):
                raise GovernanceInputError("加工输入已变化")
            if item["scope_column"]:
                scope_type = _check_col(con, table, item["scope_column"])
                if scope_type != item.get("scope_dtype", scope_type):
                    raise GovernanceInputError("适用范围字段已变化")
            if kind == "reference":
                return result
            col = _quoted(item["column"])
            params = []
            where = ""
            if item["scope_column"]:
                where = " WHERE " + _quoted(item["scope_column"]) + "=?"
                params.append(item["scope_value"])
                if sql:
                    for value in query_evidence.scope_literals(sql, table, item["scope_column"]):
                        if value == item["scope_value"]:
                            continue
                        # Ask SQLite about overlap to retain declared collation and affinity.
                        if not con.execute(
                            f"SELECT 1 FROM {_quoted(table)}{where} AND {_quoted(item['scope_column'])}=? LIMIT 1",
                            (*params, value),
                        ).fetchone():
                            return {**result, "state": "outside"}
            # Classify each row once. For uniqueness, count values repeated after
            # their first occurrence only among nonmissing, correctly typed rows.
            clauses = [f"WHEN {_missing(col)} THEN 'missing'"]
            date_cond = f"date({col}) IS NULL OR date({col},'+0 days')<>substr({col},1,10)"
            numeric_cond = f"NOT {query_evidence.numeric_sql(col)}"
            expected = item.get("data_type") if item.get("cde_code") else ""
            if kind in ("minimum", "maximum", "numeric") or expected in ("金额", "数值"):
                clauses.append(f"WHEN {numeric_cond} THEN 'type'")
            elif kind == "date" or expected == "日期":
                clauses.append(f"WHEN {date_cond} THEN 'date'")
            elif kind == "text" or expected == "文本":
                clauses.append(f"WHEN typeof({col})<>'text' THEN 'type'")
            if kind in ("minimum", "maximum"):
                op, reason = ("<", "below") if kind == "minimum" else (">", "above")
                clauses.append(f"WHEN {col}{op}? THEN '{reason}'")
                params.insert(0, item["value"])
            elif kind == "enum":
                slots = ",".join("?" for _ in item["value"])
                clauses.append(f"WHEN CAST({col} AS TEXT) NOT IN ({slots}) THEN 'enum'")
                params[:0] = item["value"]
            elif kind not in KINDS:
                raise GovernanceInputError("未知规则")
            distinct = f"count(DISTINCT {col})" if kind == "unique" else "0"
            query = f"SELECT CASE {' '.join(clauses)} ELSE 'valid' END, count(*), {distinct} FROM {_quoted(table)}{where} GROUP BY 1"
            rows = 0
            reasons = {}
            for reason, count, unique in con.execute(query, params):
                rows += count
                if reason != "valid":
                    reasons[reason] = count
                elif kind == "unique" and count > unique:
                    reasons["duplicate"] = count - unique
            bad = sum(reasons.values())
            result.update(
                rows=rows,
                invalid=bad,
                reasons=reasons,
                state=("failed" if bad else "passed") if rows else "unchecked",
            )
    except GovernanceInputError as exc:
        result.update(state="error", reason=exc.hint)
    except (OSError, sqlite3.Error, ValueError):
        result.update(state="error", reason="数据源读取失败或检查超时")
    observability.count("governance.check", state=result["state"])
    return result


def _review_digest(item):
    """复核对象仅包括标准正文和数据绑定。运行检查结果随数据变化。"""
    keys = ("id", "cde_code", "version", "replaces", "domain", "name", "definition", "technical",
            "source", "effective", "owner", "table", "column", "data_type", "unit", "aliases", "actions",
            "kind", "value", "scope_column", "scope_value", "expression", "inputs", "conditions_sql")
    payload = json.dumps({k: item.get(k) for k in keys}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def _effective_today(item):
    start = item.get("effective")
    if not start:
        return
    try:
        day = date.fromisoformat(start)
    except ValueError as exc:
        raise GovernanceInputError("生效日期请填写为年-月-日，如 2026-01-01") from exc
    if day > date.today():
        raise GovernanceInputError("尚未到生效日期，请在生效日确认发布。原版本继续有效。")


class Registry:
    def __init__(self, work, db):
        self.db = db
        key = hashlib.sha256(os.path.realpath(db).encode()).hexdigest()
        self.path = os.path.join(work, "governance_" + key + ".sqlite")

    def items(self, active=False):
        if not os.path.exists(self.path):
            return []
        with closing(ro_connect(self.path)) as con:
            records = [
                json.loads(row[0]) for row in con.execute("SELECT payload FROM cards ORDER BY rowid DESC")
            ]
        return [r for r in records if not active or r["state"] == "published"]

    @contextmanager
    def _write(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as con, con:
            con.execute("BEGIN IMMEDIATE")
            con.execute("CREATE TABLE IF NOT EXISTS cards(id TEXT PRIMARY KEY,payload TEXT NOT NULL)")
            con.execute(
                "CREATE TABLE IF NOT EXISTS alerts(id TEXT PRIMARY KEY,rule_id TEXT,payload TEXT NOT NULL)"
            )
            con.execute(
                "CREATE TABLE IF NOT EXISTS monitor(singleton INTEGER PRIMARY KEY,interval INTEGER,next_run INTEGER,last_run INTEGER)"
            )
            yield con

    @staticmethod
    def _save(con, item):
        con.execute(
            "INSERT OR REPLACE INTO cards VALUES(?,?)", (item["id"], json.dumps(item, ensure_ascii=False))
        )

    @staticmethod
    def _read(con, key):
        row = con.execute("SELECT payload FROM cards WHERE id=?", (_text(key),)).fetchone()
        if not row:
            raise GovernanceInputError("治理记录不存在")
        return json.loads(row[0])

    @staticmethod
    def _alert(con, item):
        check = item["check"]
        row = con.execute(
            "SELECT payload FROM alerts WHERE rule_id=? ORDER BY rowid DESC LIMIT 1", (item["id"],)
        ).fetchone()
        alert = json.loads(row[0]) if row else {}
        active = bool(alert) and alert["state"] != "resolved"
        failed = item["state"] == "published" and (
            check["state"] in ("error", "failed")
            or (check["state"] == "unchecked" and item["kind"] != "reference")
        )
        if failed:
            if not active:
                alert = {
                    "id": uuid.uuid4().hex,
                    "rule_id": item["id"],
                    "field": field(item),
                    "name": item["name"],
                    "owner": item["owner"],
                    "state": "open",
                    "opened_at": _time(),
                    "actions": item["actions"],
                }
            alert.update(check=check)
        elif active:
            alert.update(
                state="resolved",
                closed_at=_time(),
                resolution="已停用" if item["state"] == "retired" else "重新检查通过",
            )
        else:
            return
        con.execute(
            "INSERT INTO alerts VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
            (alert["id"], item["id"], json.dumps(alert, ensure_ascii=False)),
        )

    def alerts(self, items, ir=None):
        if not os.path.exists(self.path):
            return []
        with closing(ro_connect(self.path)) as con:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE name='alerts'").fetchone():
                return []
            events = [json.loads(r[0]) for r in con.execute("SELECT payload FROM alerts ORDER BY rowid DESC")]
        active = [a for a in events if a["state"] != "resolved"]
        for a in active:
            a["impact"] = impacts(items, a["field"], ir or {})
        return active + [a for a in events if a["state"] == "resolved"][:30]

    def monitor(self):
        default = {"interval": 0, "last_run": 0, "next_run": 0}
        if not os.path.exists(self.path):
            return default
        with closing(ro_connect(self.path)) as con:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE name='monitor'").fetchone():
                return default
            row = con.execute("SELECT interval,last_run,next_run FROM monitor WHERE singleton=1").fetchone()
            return dict(zip(default, row, strict=True)) if row else default

    def run_due(self, now=None):
        now = int(time.time() if now is None else now)
        settings = self.monitor()
        if not settings["interval"] or settings["next_run"] > now:
            return False
        with self._write() as con:
            if not con.execute(
                "UPDATE monitor SET next_run=?+interval*60 WHERE singleton=1 AND interval>0 AND next_run<=?",
                (now, now),
            ).rowcount:
                return False
        self.update("scan", {})
        with self._write() as con:
            con.execute("UPDATE monitor SET last_run=? WHERE singleton=1", (now,))
        observability.count("governance.scheduled_scan")
        return True

    def refresh(self):
        """Reconcile changed verdicts on dashboard scans without duplicating unchanged history."""
        return self._check_and_store(self.items(True), live=True)

    def _check_and_store(self, items, sql=None, live=False):
        # Read the source before opening the registry write transaction. Ignore retired versions.
        results = []
        for item in items:
            verdict = check(self.db, item, sql)
            if verdict["state"] == "outside":
                continue
            results.append((item, verdict))
        changes = [
            (i, v)
            for i, v in results
            if not live
            or any(
                i.get("check", {}).get(k) != v.get(k)
                for k in ("state", "rows", "invalid", "reason", "reasons")
            )
        ]
        if changes:
            with self._write() as con:
                for item, verdict in changes:
                    current = self._read(con, item["id"])
                    if current["state"] != "published":
                        continue
                    current["check"] = verdict
                    current["history"] = (current["history"] + [verdict])[-30:]
                    self._save(con, current)
                    self._alert(con, current)
        return results

    def _review(self, con, op, body):
        item = self._read(con, body.get("id"))
        reviewer = _text(body.get("reviewer"))
        if not reviewer:
            raise GovernanceInputError("请填写复核人")
        if op == "retire":
            if item["state"] == "retired":
                raise GovernanceInputError("已经停用")
            item.update(state="retired", retired_by=reviewer, retired_at=_time())
            return item
        if item["state"] != "draft":
            raise GovernanceInputError("只可复核和发布草稿")
        suggested = item.get("suggested_aliases", [])
        approved = (
            suggested if body.get("accept_aliases") is True else _words(body.get("accepted_aliases", []))
        )
        if not set(approved).issubset(suggested):
            raise GovernanceInputError("请从候选别名中选择")
        item["aliases"] = _words(item["aliases"] + approved)
        if body.get("definition") is not None:
            item["definition"] = _text(body["definition"], 500)
        if op == "technical":
            text = _text(body.get("technical", item["technical"]), 500)
            if not text:
                raise GovernanceInputError("请核实并填写技术口径")
            item.update(technical=text, technical_reviewer=reviewer, technical_at=_time())
            item["technical_digest"] = _review_digest(item)
            return item
        code = item.get("cde_code")
        if code:
            if not item.get("technical_at") or not item["definition"]:
                raise GovernanceInputError("关键数据元需先完成技术复核及业务定义")
            if item.get("technical_digest") != _review_digest(item):
                raise GovernanceInputError("数据元内容与技术复核记录不一致，请重新复核。")
            _effective_today(item)
            if item["technical_reviewer"].casefold() == reviewer.casefold():
                raise GovernanceInputError("请由业务复核人单独确认关键数据元")
            for row in con.execute("SELECT payload FROM cards"):
                prior = json.loads(row[0])
                if prior.get("cde_code") != code or not prior.get("published_at"):
                    continue
                if prior["version"] == item["version"]:
                    raise GovernanceInputError("数据元该版本已发布过，请使用新版本号")
                if prior["state"] == "published" and prior["id"] != item.get("replaces"):
                    raise GovernanceInputError("该数据元已有生效版本，请从该记录创建修订")
        if item.get("replaces"):
            previous = self._read(con, item["replaces"])
            if (
                previous["state"] != "published"
                or previous.get("cde_code", "") != (code or "")
                or previous.get("version") == item["version"]
                or not item["version"]
            ):
                raise GovernanceInputError("原版本已变更或版本号无效，请重新核对")
            previous.update(state="retired", retired_by=reviewer, retired_at=_time(), replaced_by=item["id"])
            self._save(con, previous)
            self._alert(con, previous)
        item.update(state="published", reviewer=reviewer, published_at=_time())
        return item

    def update(self, op, body, ir=None):
        if op == "scan":
            checks = [v for _, v in self._check_and_store(self.items(True))]
            observability.count("governance.update", operation=op)
            return {"checks": checks}
        if op not in ("draft", "technical", "publish", "retire", "ack", "monitor"):
            raise GovernanceInputError("不支持的治理操作")
        new = _draft(self.db, body, ir) if op == "draft" else None
        with self._write() as con:
            if op == "monitor":
                interval = body.get("interval")
                if type(interval) is not int or interval not in (0, 5, 15, 60, 1440):
                    raise GovernanceInputError("检查间隔无效")
                first = int(time.time()) + interval * 60 if interval else 0
                con.execute(
                    "INSERT INTO monitor VALUES(1,?,?,0) ON CONFLICT(singleton) DO UPDATE SET interval=excluded.interval,next_run=excluded.next_run",
                    (interval, first),
                )
                result = {"interval": interval, "next_run": first}
            elif op == "ack":
                row = con.execute(
                    "SELECT payload FROM alerts WHERE id=?", (_text(body.get("id")),)
                ).fetchone()
                reviewer = _text(body.get("reviewer"))
                if not row or not reviewer:
                    raise GovernanceInputError("需要有效预警和处理人")
                alert = json.loads(row[0])
                if alert["state"] != "open":
                    raise GovernanceInputError("预警已经处理")
                alert.update(
                    state="acknowledged", ack_by=reviewer, ack_at=_time(), note=_text(body.get("note"), 500)
                )
                con.execute(
                    "UPDATE alerts SET payload=? WHERE id=?",
                    (json.dumps(alert, ensure_ascii=False), alert["id"]),
                )
                result = {"alert": alert}
            else:
                if new and new.get("replaces"):
                    prior = self._read(con, new["replaces"])
                    if (
                        prior["state"] != "published"
                        or prior.get("cde_code", "") != new["cde_code"]
                        or prior.get("version") == new["version"]
                        or not new["version"]
                    ):
                        raise GovernanceInputError("修订须选择已发布的同一标准并填写新版本号")
                    if not body.get("sql"):
                        if field(prior) != field(new) or (
                            new.get("output") and new["output"] != prior.get("output")
                        ):
                            raise GovernanceInputError("更换绑定字段或输出列时请重新提供加工脚本")
                        for k in (
                            "inputs",
                            "value_fields",
                            "expression",
                            "conditions_sql",
                            "condition_fields",
                            "output",
                            "input_types",
                        ):
                            if k in prior:
                                new[k] = prior[k]
                item = new or self._review(con, op, body)
                if op != "retire":
                    item["check"] = check(self.db, item)
                    if item["check"]["state"] == "error" and op in ("technical", "publish"):
                        raise GovernanceInputError("复核执行失败，请检查字段后再发布")
                    item["history"] = (item["history"] + [item["check"]])[-30:]
                self._save(con, item)
                if item["state"] != "draft":
                    self._alert(con, item)
                result = {"item": item}
        observability.count("governance.update", operation=op)
        return result

    def terms(self, question, tables, focus=None):
        return model.resolve(self.items(True), question, tables, focus)["items"]

    def read_fields(self, sql, upload=None):
        reads = set()

        def capture(op, table, column, db, trigger):
            if op == sqlite3.SQLITE_READ and db != "up" and table and column:
                reads.add((table + "." + column).lower())
            return sqlite3.SQLITE_OK

        with _source(self.db) as con:
            if upload and os.path.isfile(upload):
                from pathlib import Path

                con.execute("ATTACH DATABASE ? AS up", (Path(upload).absolute().as_uri() + "?mode=ro",))
            con.set_authorizer(capture)
            con.execute("EXPLAIN " + sql).fetchone()
        return reads

    def blocking(self, sql=None, action=None, checks=None, upload=None, required=None):
        try:
            items = self.items(True)
            if not items:
                return ""
            bound = None
            if sql:
                fields = self.read_fields(sql, upload)
                problem = query_evidence.projection_problem(sql, required or [])
                if problem:
                    return problem
                for entry in required or []:
                    if field(entry) not in fields:
                        return f"业务域“{entry.get('domain') or entry['table']}”对应 {field(entry)}，请核实查询来源"
                    if entry.get("scope_column"):
                        values = query_evidence.scope_literals(sql, entry["table"], entry["scope_column"])
                        if set(values) != {entry["scope_value"]}:
                            return f"术语“{entry['name']}”对应 {entry['scope_column']}={entry['scope_value']}，请核实查询范围"
            else:
                bound = {i["id"] for i in items if action in i["actions"]}
                fields = {field(i) for i in items if i["id"] in bound}
            upstream = model.upstream(items, fields, bound)
            rules = [
                i
                for i in items
                if field(i) in upstream
                and (bound is None or i["id"] in bound or field(i) not in fields or not i.get("scope_column"))
            ]
            for item, result in self._check_and_store(rules, sql, live=True):
                if item["kind"] == "reference" and result["state"] != "error":
                    continue
                path = upstream[field(item)]
                if checks is not None:
                    checks.append(
                        {
                            **result,
                            "name": item["name"],
                            "version": item["version"],
                            "kind": item["kind"],
                            "path": path,
                        }
                    )
                if result["state"] != "passed":
                    msg = {
                        "unchecked": "范围内没有数据",
                        "failed": f"{result.get('invalid')} 行不符合规则",
                        "error": "检查未能完成",
                    }
                    return (
                        f"数据质量受限，{' ← '.join(path)} {msg[result['state']]}，请联系{item['owner']}复核"
                    )
        except (OSError, sqlite3.Error, ValueError, KeyError):
            return "数据质量检查未能完成，请先复核治理记录和源表"
        return ""
