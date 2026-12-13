"""Data-source-scoped governance endpoints. No raw ETL script is executed."""

import json
import sqlite3
import time

from flask import jsonify, request

import data_governance as gov
import governance_model as model
import governance_reports as reports
import query_evidence as evidence
from sqlglot.errors import SqlglotError


def governance(registry, active_ir, ask):
    try:
        reg = registry()
        if request.method == "GET":
            view = request.args.get("view")
            if view == "register":
                return jsonify(reports.register(reg.items(), request.args))
            if view == "review":
                return jsonify(reports.review(reg.items(), request.args.get("id"), active_ir() or {}))
            if view:
                raise model.GovernanceInputError("请指定台账或版本复核视图")
            if request.args.get("table"):
                with gov._source(reg.db) as con:
                    return jsonify(columns=list(gov._columns(con, request.args["table"])))
            items = reg.items()
            field = request.args.get("field", "").strip()
            ir = (active_ir() or {}) if items or field else {}
            impact = gov.impacts(items, field, ir) if field else []
            return jsonify(
                items=items,
                snapshot=reports.snapshot(items),
                impact=impact,
                kinds=gov.KINDS,
                assets=gov.ASSETS,
                data_types=model.DATA_TYPES,
                alerts=reg.alerts(items, ir),
                monitor=reg.monitor(),
            )
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise model.GovernanceInputError("请提交 JSON 对象")
        op = body.get("op")
        if op == "impact":
            return jsonify(reports.batch_impact(reg.items(True), body.get("fields"), active_ir() or {}))
        if op == "lineage":
            return jsonify(evidence.lineage(body.get("sql"), suggest=True))
        if op == "profile":
            stats = gov.profile(reg.db, gov._text(body.get("table")), gov._text(body.get("column")))
            candidates = gov.suggestions(stats)
            if body.get("model") is True:
                # Send aggregate characteristics only. The model can nominate a rule, never approve it.
                public = {k: stats[k] for k in ("rows", "distinct", "missing", "complete_pct")}
                prompt = (
                    "根据汇总统计从 " + ", ".join(gov.KINDS) + " 中选一个待人工审核的质量规则。"
                    '仅返回 JSON 对象 {"kind":"required","reason":"原因"}。统计 ' + json.dumps(public)
                )
                try:
                    pick = json.loads(ask(prompt, time.monotonic() + 30))
                    if isinstance(pick, dict) and pick.get("kind") in gov.KINDS:
                        candidates.insert(
                            0, dict(kind=pick["kind"], reason=gov._text(pick.get("reason"), 200), model=True)
                        )
                except (TypeError, ValueError):
                    pass
            return jsonify(
                profile=stats,
                candidates=candidates,
                cde_candidate=model.cde_candidate(stats, active_ir() or {}),
            )
        return jsonify(reg.update(op, body, active_ir() if op == "draft" else None))
    except model.GovernanceInputError as exc:
        return jsonify(error=exc.hint), 400
    except (SqlglotError, RecursionError):
        return jsonify(error="无法识别该查询结构"), 400
    except ValueError:
        return jsonify(error="无法处理治理请求，请核对输入和数据源配置"), 400
    except (sqlite3.Error, OSError):
        return jsonify(error="治理记录或数据源读取失败，请检查连接或缩小扫描范围"), 503
