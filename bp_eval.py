#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""问数评测 blueprint(DR-134、DR-232、DR-254、DR-259)。

路由(5):GET /api/eval/set 题集、GET /api/eval/coverage 参考表列是否进入检索结果、POST /api/eval/run 启动评测、
GET /api/eval/status 进度、GET /api/eval/results 成绩。添加题目和历次成绩的接口在 bp_eval_set。"""
import contextvars
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from flask import Blueprint, g, jsonify, request

import bp_eval_set as _eval_set
import database_scope
import sample_locale
import llm_json
import metric_contract
import qa_eval_stats
import query_evidence
import scope_data_check
import store
from srv_context import DB, HERE, WORK, ro_connect, sql_is_readonly
from srv_state import _SQL_IDENT, _public_error, _read_record, _ReadProblem, _strip_paths
from srv_engine import _drv_order

bp_eval = Blueprint("eval", __name__)
_deps: dict = {}


def configure_eval(**deps):
    """由主应用注入:当前数据源与图谱、查询执行、上下文构建、模型调用和问数入口。"""
    _deps.update(deps)


# ── C9 问数评测(P20):参考问题集 × 三组对照(A朴素 / B图谱 / C本体全量),自动判分 ──
_EVAL_SET_F = os.path.join(HERE, "benchmark", "qa_set.json")


def _eval_custom_set():
    """DATAMIND_EVAL_SET 指定的自有题集,用于当前数据源;未设置时为空。"""
    return (os.environ.get("DATAMIND_EVAL_SET") or "").strip()


def _eval_generated():
    """自己的库又没有自有题集时,题目按表自动生成。"""
    return bool(not _eval_custom_set() and _deps["active_source"]() and not database_scope.same_path(_deps["active_db"](), DB))


_EVAL_RES_F = os.path.join(WORK, "eval_results.json")
EVAL_SCORING_VERSION = 5          # 2:未运行的题不进分母、容许少量未运行仍出分;3:题集含应当拒答的题,拒答单独计数(DR-241);4:可评测实际问数、多行答案按行比对(DR-254);5:写法不同时用数据判断取数范围(DR-270);结果文件据此区分不可直接比较的旧成绩
EVAL_NOT_RUN_TOLERANCE = qa_eval_stats.NOT_RUN_LIMIT     # 未拿到 SQL 的运行次数占比不超过此值时照常出分
MAX_EVAL_ITEMS = 300
EVAL_JOB: dict = {"running": False, "progress": "", "done": 0, "total": 0, "started": ""}
_EVAL_START_LOCK = threading.Lock()
_EVAL_ANSWERED: set = set()       # 当前一组里实际作答过的模型标识(DR-232);同一时间只有一轮评测


def _eval_drivers(model=None):
    """只使用已注册且与指定模型兼容的评测引擎。"""
    try:
        from agent_runtime import available
        ready = set(available())
    except (ImportError, OSError, ValueError, RuntimeError, TypeError):
        return ()
    return tuple(d for d in _drv_order() if d in ready and (not model or _deps["model_fits"](d, model)))


def _eval_result_file():
    if not _deps["active_source"]() or database_scope.same_path(_deps["active_db"](), DB): return _EVAL_RES_F
    return os.path.join(WORK, "eval_" + _deps["source_record_fields"]()["source_path_fp"][:16] + ".json")


def _eval_store(kind):
    """当前数据源自己添加的题(set)或历次成绩(history)。"""
    return store.JsonStore(os.path.join(WORK, f"eval_{kind}_{_deps['source_record_fields']()['source_path_fp'][:16]}.json"), default=[], mode=0o600)


def _eval_items():
    """题集自带的题,加上当前数据源自己添加的题。自己的库添加了题目后,不再用按表自动生成的计数题。"""
    own = [it for it in _eval_store("set").load() if isinstance(it, dict) and isinstance(it.get("q"), str) and it.get("id")]
    if own and _eval_generated():
        return own
    return _eval_base_items() + own


def _eval_check_sql(sql):
    """参考 SQL 须为当前数据源上能执行的只读查询。→ (使用的表, 列名, 行)"""
    if not sql_is_readonly(sql):
        raise ValueError("参考 SQL 只能是一条只读查询")
    try:
        data = _deps["q"](sql, attach_uploads=True)
    except Exception as exc:                                    # noqa: BLE001 —— 错误原因返回给填写的人
        raise ValueError("参考 SQL 无法执行：" + _strip_paths(exc)[:160]) from exc
    names = {t["name"].lower(): t["name"] for t in _deps["table_list"]()}
    used = [names[t] for t in dict.fromkeys(re.findall(r"[^\W\d]\w*", sql.lower())) if t in names]
    return used, data["columns"], data["rows"]


def _eval_base_items():
    if _eval_generated():
        # Source-specific smoke questions, not a replacement for a business benchmark.
        rows = [t for t in _deps["table_list"]() if t['name'].lower() in _deps["qa_table_inventory"]()[0]][:5]
        return [{'id': f'count_{i}', 'q': f'表 {t["name"]} 共有多少条记录？',
                 'gold': t['rows'], 'gold_tables': [t['name']], 'tol': 0, 'exact': True,
                 'dataset_type': 'source_count_smoke'} for i,t in enumerate(rows,1)]
    custom = _eval_custom_set()
    if custom and not os.path.isfile(custom):
        raise _ReadProblem("找不到 DATAMIND_EVAL_SET 指定的评测题集", 422)
    data = _read_record(custom or _EVAL_SET_F, "评测题集")
    if data is None:
        return []
    if not isinstance(data, dict) or not isinstance(data.get("items"), list) or any(
        not isinstance(it, dict) or not isinstance(it.get("q"), str) or not isinstance(it.get("id", ""), (str, int))
        or not isinstance(it.get("gold_tables", []), list)
        or not all(isinstance(t, str) for t in it.get("gold_tables", []))
        or not isinstance(it.get("gold_sql", ""), str) or not isinstance(it.get("refuse", False), bool) for it in data["items"]
    ):
        raise _ReadProblem("评测题集格式错误，请检查题号、题目、参考表和参考 SQL", 422)
    # 旧版题集只有问题文本，按原始题序补充标识，避免重复题号复用参考答案。
    items = data["items"]
    for index, it in enumerate(items, 1):
        it.setdefault("id", f"item_{index}")
    if len({it["id"] for it in items}) != len(items):
        raise _ReadProblem("评测题号重复，请核对题集", 422)
    if custom:
        return items
    # 自带题集带英文题目:英文示例库里的取值也是英文,参考 SQL 要一起换(DR-263)
    english = sample_locale.language() == "en" and sample_locale.is_sample(DB)
    return [{**{k: v for k, v in it.items() if k != "en"}, **(it.get("en") or {} if english else {})} for it in items]


def _eval_set_sha256():
    """题集文件的 SHA-256(DR-232)。题目按当前数据源的表生成、没有题集文件时为 None。"""
    own = _eval_store("set").load()
    if _eval_generated():
        return hashlib.sha256(json.dumps(own, ensure_ascii=False, sort_keys=True).encode()).hexdigest() if own else None
    try:
        digest = hashlib.sha256(Path(_eval_custom_set() or _EVAL_SET_F).read_bytes())
    except OSError:
        return None
    if own:
        digest.update(json.dumps(own, ensure_ascii=False, sort_keys=True).encode())
    return digest.hexdigest()


def _ctx_naive():
    """评测基线仅包含物理表名和字段名。"""
    try:
        return "\n".join(_deps["schema_lines"](_deps["active_db"](), 10))[:4000]
    except (sqlite3.Error, OSError):
        return ""


def _ctx_graph(question):
    """B 组:GraphRAG 式 —— 相关表+中文列注+本体关系 JOIN 提示,无指标层/无术语扩展。"""
    ir = _deps["active_ir"]()
    tabs = [(query_evidence.table_score(question,o),o) for o in ir.get("objects",[]) if o.get("table")]
    tabs.sort(key=lambda x: -x[0])
    picked = [o for s, o in tabs[:8] if s > 0]
    lines = [f'表 {o["table"]}: ' + ", ".join(f'{a["col"]}({a.get("cn","")})' for a in o.get("attrs", [])[:18]) for o in picked]
    jh = _deps["join_hints"](ir, [o.get("table") for o in picked])
    if jh: lines.append("表间关系(JOIN 用这些键):\n" + "\n".join(jh))
    return "\n".join(lines)


def _eval_model_id(rt, asked):
    """一次作答所用的模型标识(DR-232):指定的模型适用于该引擎时取指定值,否则取引擎自身的设置。"""
    name = getattr(rt, "name", "")
    if asked and _deps["model_fits"](name, asked):
        return asked
    env = {"claude-code": "CLAUDE_MODEL", "hermes": "HERMES_MODEL", "openclaw": "OPENCLAW_MODEL"}.get(name, "")
    return str(getattr(rt, "model", "") or os.environ.get(env, "") or "(引擎缺省)")[:80]


def _eval_sql_gen(question, ctx, model=None):
    """单题出 SQL(单分析,只要一个 JSON {\"sql\":...});→ (sql, err)。
    sql 为空串表示模型说明缺少数据、没有作答,err 是它给出的理由;为 None 表示没有拿到回复。"""
    try:
        from agent_runtime import get_runtime
    except Exception as e:
        return None, f"评测引擎不可用（{type(e).__name__}）"
    prompt = (f"你是数据分析引擎。基于 SQLite 库(日期是 TEXT 'YYYY-MM-DD')写一条 SQL 回答问题。\n"
              f"问题: {question}\n可用表结构:\n{ctx}\n"
              f'只输出一个 JSON(不要其它文字): {{"sql": "SELECT ..."}}\n'
              f'表里没有回答所需的数据时不要用含义相近的列代替,改为输出 {{"refuse": "缺少什么数据"}}\n'
              f"要求: 只用上面列出的表列;单条 SELECT;若问「万元」记得除以 10000;「⋈/⋈⋈」是可信 JOIN 键(⋈⋈ 沿链经中间表),不要自造 JOIN;『月均』分母用 count(DISTINCT 月),不得除以固定常数;『最…的』问题:聚合排序 LIMIT 1。")
    reason = "没有可用的评测引擎"
    for drv in _eval_drivers(model):
        sid = f"ev_{uuid.uuid4().hex[:6]}"
        try:
            rt = get_runtime(drv)
            asked = model or _deps["task_model"]("plan")
            if model:
                # 旧版运行时的 run_turn 不认 model 参数:退回不带模型的调用,而不是把整题记成失败
                try: ok, reply = rt.run_turn(sid, prompt, timeout=75, model=model)
                except TypeError:
                    asked = None
                    ok, reply = rt.run_turn(sid, prompt, timeout=75)
            else:
                ok, reply = _deps["llm_turn"](rt, sid, prompt, 75, task="plan")
        except Exception as exc:
            reason = f"评测引擎调用失败（{type(exc).__name__}）"
            continue
        reason = "引擎未返回有效 SQL" if ok else "评测引擎未完成本次请求"
        if ok and reply:
            result = llm_json.extract(reply)
            sql = result.get("sql") if isinstance(result, dict) else None
            if isinstance(sql, str) and sql.strip():
                _EVAL_ANSWERED.add(_eval_model_id(rt, asked))
                return sql.strip(), ""
            refusal = result.get("refuse") if isinstance(result, dict) else None
            if isinstance(refusal, str) and refusal.strip():
                _EVAL_ANSWERED.add(_eval_model_id(rt, asked))
                return "", refusal.strip()[:200]
    return None, reason


def _eval_ask(question):
    """按使用者提问的同一流程作答(DR-254),不读缓存,不计入问数质量的统计。→ (sql, err),含义同 _eval_sql_gen。
    需要先确认口径的提问没有给出答案,按没有作答处理,err 写明。"""
    scope, body = _deps["active_source"](), {"q": question, "cache_policy": "bypass"}
    try:
        with _deps["app"].test_request_context("/api/chat", method="POST", json=body):
            if scope:
                g.data_scope = scope
            token = _deps["with_qa_source"](_deps["qa_scope"](body)[1])
            try:
                resp = _deps["requested_chat"](body)
            finally:
                _deps["reset_qa_source"](token)
            data = resp.get_json(silent=True) or {}
    except Exception as exc:                                    # noqa: BLE001 —— 一题失败不影响其余题目
        return None, f"问数未完成（{type(exc).__name__}）"
    if resp.status_code >= 500 or any(s.get("step") == "plan_timeout" for s in data.get("steps") or []):
        return None, "问数没有取得模型的回复"
    _EVAL_ANSWERED.update(_eval_model_id(rt, _deps["task_model"]("plan")) for rt in _eval_runtime())
    results = data.get("results") or []
    if results and results[0].get("sql"):
        return results[0]["sql"], ""
    state = (data.get("answer_status") or {}).get("state")
    return "", ("需要先确认口径：" if state == "awaiting_choice" else "") + str(data.get("narrative") or data.get("error") or "未给出查询")[:200]


def _eval_runtime():
    from agent_runtime import get_runtime
    return [get_runtime(d) for d in _eval_drivers()[:1]]


def _eval_value(data, text=None):
    """结果 → 单值:首行第一个数值列;无数值取第一格字符串。text 是名称类题目的参考答案。"""
    rows = data.get("rows") or []
    if not rows: return None
    row = rows[0]
    if text:                                    # 参考答案是名称时,结果里附带的数值不参与比较
        cells = [v for v in row.values() if isinstance(v, str)]
        return next((v for v in cells if v.strip() == text), cells[0] if cells else next(iter(row.values()), None))
    for v in row.values():
        if isinstance(v, (int, float)) and not isinstance(v, bool): return v
    for v in row.values():
        if v is not None: return str(v)
    return None


def _eval_judge(item, val):
    """判分:数值容差(万元题同时接受以元为单位、相差 10000 倍的数值);字符串等值/包含。"""
    if val is None or not ({"gold", "gold_str"} & set(item)): return False
    if "gold_str" in item:
        return str(val).strip() == item["gold_str"] or item["gold_str"] in str(val)
    try: v = float(val)
    except Exception: return False
    gold, tol = float(item["gold"]), float(item.get("tol") or 0.0)
    if item.get("exact"): return abs(v-gold) <= 1e-9
    def near(g): return abs(v - g) <= max(tol * abs(g), 1e-9) + (0.5 if tol == 0 else 0)
    return near(gold) or (item.get("unit") == "万元" and near(gold * 10000))


def _run_eval_thread(model=None, limit=None, repeats=1, groups=None):
    """评测线程入口。任何异常都要把任务标回未运行(DR-098):此前一次异常就让 running 一直为 True,
    之后每次启动都返回 409,只能重启服务。"""
    try:
        _run_eval(model, limit, repeats, groups)
    except Exception as e:                                      # noqa: BLE001
        EVAL_JOB.update(running=False, progress=_public_error(e, "评测中断，已完成的题目保存在未完成记录中"))


def _eval_reference(item, cache):
    """参考答案的结果集与所需的列(DR-134):执行题目自带的参考 SQL;没有或执行失败时返回 None。"""
    if item["id"] in cache:
        return cache[item["id"]]
    ref = None
    sql = item.get("gold_sql")
    if sql and sql_is_readonly(sql):
        try:
            data = _deps["q"](sql, attach_uploads=True)
            tables = item.get("gold_tables") or []
            cols = {}
            con = ro_connect(_deps["active_db"]())
            try:
                for t in tables:
                    if re.fullmatch(_SQL_IDENT, t):
                        cols[t] = [r[1] for r in con.execute(f'PRAGMA table_info("{t}")')]
            finally:
                con.close()
            ref = {"columns": data["columns"], "rows": data["rows"],
                   "needs": qa_eval_stats.reference_columns(sql, cols)}
        except Exception:                                       # noqa: BLE001 —— 参考 SQL 跑不了时只用数值判定
            ref = None
    cache[item["id"]] = ref
    return ref


def _eval_groups():
    return [("A", "基线 Text2SQL(仅英文表列)", lambda it: _ctx_naive(), False),
            ("B", "图谱增强(中文语义+关系)", lambda it: _ctx_graph(it["q"]), False),
            ("C", "本体全量(语义+关系+指标+术语+本体约束校验)", lambda it: _deps["build_context"](it["q"]), True)]


# D 组走使用者提问的同一流程;上下文只用于核对参考表列是否齐全,查询已由该流程校验过,不再重复校验
EVAL_PRODUCT = ("D", "实际问数", lambda it: _deps["build_context"](it["q"]), False)


# L 组是没有接入模型时的回答(DR-270):按规则和登记的指标编译查询,不调用模型,不产生费用
LOCAL_MODEL = "local-rules"
EVAL_LOCAL = ("L", "本地规则(不用模型)", lambda it: None, True)


def _eval_local(question, ir):
    """没有模型时的回答 → (sql, err),含义同 _eval_sql_gen。规则没有覆盖时按没有作答处理。"""
    plan = _deps["fallback_plan"](question, ir=ir)
    analyses = plan.get("analyses") or []
    return (analyses[0]["sql"], "") if analyses else ("", str(plan.get("unavailable") or "未给出查询")[:200])


def _eval_arms(keys=None):
    groups = [*_eval_groups(), EVAL_PRODUCT, EVAL_LOCAL]
    return [g for g in groups if g[0] in keys] if keys else groups[:3]


def _eval_covered(item, context):
    return query_evidence.in_context(str(context), item.get("gold_sql") or "", item.get("gold_tables") or [])


@bp_eval.get("/api/eval/coverage")
def eval_coverage():
    """核对每题的参考表列是否出现在检索结果中，无需调用模型或执行参考 SQL。"""
    groups = _eval_groups()
    items = [item for item in _eval_items() if not item.get("refuse")]
    naive = _ctx_naive()                 # A 组只列表名和字段名,与题目无关,整页只取一次
    rows = [
        {"id": item["id"], "q": item["q"],
         "covered": {key: _eval_covered(item, naive if key == "A" else context(item)) for key, _, context, _ in groups}}
        for item in items
    ]
    counts = {key: sum(row["covered"][key] for row in rows) for key, *_ in groups}
    return jsonify(items=rows, n=len(rows), counts=counts)


def _run_eval(model=None, limit=None, repeats=1, groups=None):
    """同题对照(DR-134 起),groups 缺省为 A、B、C 三组:各组用同一套比对规则;可重复多次;报告候选上限与按题配对的组间差。
    correct 沿用题集声明的判定(数值容差 / 字符串);另按参考 SQL 的结果集给出严格一致与列容忍两种口径。"""
    items = _eval_items()[: (limit or MAX_EVAL_ITEMS)]
    repeats = max(1, min(int(repeats or 1), 5))
    ir = _deps["active_ir"]()
    arms = _eval_arms(groups)
    EVAL_JOB.update(running=True, done=0, incomplete=False, total=len(items) * len(arms) * repeats,
                    started=time.strftime("%Y-%m-%d %H:%M:%S"), progress="启动", **_deps["source_record_fields"]())
    out = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "model": model or (_deps["task_model"]("plan") or "(引擎缺省)"),
           "repeats": repeats, "items": [], "scoring_version": EVAL_SCORING_VERSION,
           "rules": {"correct": "题集声明的判定:数值按容差,字符串按等值或包含",
                     "strict": "按参考 SQL 的结果:行作为集合相等,列序有意义",
                     "columns": "列容忍:可多带列、列序可不同,参考的每一列都能对上",
                     "ceiling": "参考答案所需的表和列都出现在给模型的上下文里",
                     "refuse": "标为 refuse 的题库里没有所需数据,拒答算答对,给出结果算答错"},
           "dataset_type": "source_count_smoke" if _eval_generated() else "business_reference",
           **_deps["source_record_fields"](),
           "arms": {k: {"name": nm, "exec": 0, "correct": 0, "cite": 0, "gate_block": 0} for k, nm, _f, _g in arms}}
    # 输入台账(DR-232):只记标识和摘要,不记密钥、问题原文或 SQL
    answered: dict = {k: set() for k, *_r in arms}
    ledger = out["ledger"] = {
        "started_at": out["ts"], "finished_at": None, "models": {k: LOCAL_MODEL if k == "L" else out["model"] for k in answered},
        "graph": {"key": _deps["active_graph_key"]() or None, "model_version": metric_contract.model_version(ir) if ir else None},
        "question_set_sha256": _eval_set_sha256(), "repeats": repeats}
    refs: dict = {}
    missing = 0
    path = _eval_result_file()
    for it in items:
        ref = _eval_reference(it, refs)
        by_rows = bool(it.get("rows") and ref and ref["rows"])
        if ref and ref["rows"] and not by_rows:                  # 参考值以参考 SQL 当场的结果为准:演示库重建后题集里的数值曾长期过时
            v = _eval_value({"rows": ref["rows"]})
            if v is not None:
                it = {**{k: x for k, x in it.items() if k not in ("gold", "gold_str")}, **({"gold_str": v} if isinstance(v, str) else {"gold": v})}
        row = {"id": it["id"], "q": it["q"], **({"type": it["type"]} if it.get("type") else {}), "gold": it.get("gold", it.get("gold_str")), "arms": {},
               **({"gold_rows": {"columns": ref["columns"], "rows": ref["rows"][:20], "total": len(ref["rows"])}} if by_rows and ref else {}),
               **({"refuse": True, "why": str(it.get("why") or "")} if it.get("refuse") else {})}
        for key, _nm, ctx_fn, gated in arms:
            ctx = ctx_fn(it)
            arm: dict = {"ceiling": None if it.get("refuse") or ctx is None else _eval_covered(it, ctx), "runs": []}
            _EVAL_ANSWERED.clear()
            for rep in range(repeats):
                EVAL_JOB["progress"] = " · ".join([str(it["id"]), *([key] if len(arms) > 1 else []), *([f"{rep + 1}/{repeats}"] if repeats > 1 else [])])
                ask: Callable = ((lambda q=it["q"]: _eval_ask(q)) if key == "D"
                                 else (lambda q=it["q"]: _eval_local(q, ir)) if key == "L"
                                 else (lambda q=it["q"], c=ctx: _eval_sql_gen(q, c, model=model)))  # type: ignore[misc]
                sql, err = ask()
                if sql is None:             # 超时或回复里没有 SQL 多为偶发:重试一次再记为未运行
                    sql, err = ask()
                rec = {"sql": sql or "", "err": err, "exec": False, "value": None, "correct": False, "cite": False,
                       "gate_block": False, "strict": None, "columns": None, "refused": sql == ""}
                gold_sql = it.get("gold_sql") or ""
                rec["coverage"] = arm["ceiling"]
                rec["scope_match"] = bool(sql) and query_evidence.score_scope(sql, gold_sql) if ref and gold_sql else None
                if sql and sql_is_readonly(sql):
                    if gated:
                        okv, why = _deps["validate_sql_ontology"](sql, ir)
                        if okv:
                            why = _deps["measure_problem"](it["q"], sql, ir)
                            okv = not why
                        if not okv:
                            rec["gate_block"] = True; rec["err"] = "本体约束拦截:" + why
                    if not rec["gate_block"]:
                        try:
                            data = _deps["q"](sql, attach_uploads=True)
                            rec["exec"] = True; rec["value"] = _eval_value(data, it.get("gold_str"))
                            if ref and gold_sql:
                                rec["scope_match"] = query_evidence.score_scope(sql, gold_sql, len(data["rows"]))
                            rec["correct"] = not it.get("refuse") and _eval_judge(it, rec["value"])
                            if ref:
                                rec.update(qa_eval_stats.compare((ref["columns"], ref["rows"]), (data["columns"], data["rows"])))
                            if by_rows and ref:
                                rec["correct"] = qa_eval_stats.rows_match((ref["columns"], ref["rows"]), (data["columns"], data["rows"]),
                                                                          float(it.get("tol") or 0))
                                rec["rows"] = {"columns": data["columns"][:12], "rows": data["rows"][:20], "total": len(data["rows"])}
                            if rec["correct"] and rec["scope_match"] is not True and ref and gold_sql:     # 写法不同:用数据判断是不是同一批记录
                                found = scope_data_check.same_rows(_deps["active_db"](), sql, gold_sql, float(it.get("tol") or 0))
                                if found:
                                    rec["scope_match"], rec["scope_by"] = True, "data"
                        except Exception as e:
                            rec["err"] = _strip_paths(e)[:120]
                    sql_l = (sql or "").lower()
                    rec["cite"] = not it.get("refuse") and all(t.lower() in sql_l for t in it.get("gold_tables") or [])
                if it.get("refuse") and sql is not None:
                    rec["correct"] = rec["refused"] or rec["gate_block"]
                if sql is None:
                    missing += 1
                    rec.update(correct=None, state="not_run", scope_match=None, err=err or "未生成 SQL")
                elif ref and rec["strict"] is None:
                    rec["strict"] = rec["columns"] = False
                rec["accepted"] = None if sql is None else bool(rec["correct"] and (it.get("refuse") or rec["scope_match"] is True))
                rec["reference"] = rec["scope_match"] is not None
                arm["runs"].append(rec)
                EVAL_JOB["done"] += 1
            answered[key] |= _EVAL_ANSWERED
            ledger["models"][key] = LOCAL_MODEL if key == "L" else "、".join(sorted(answered[key])) or out["model"]     # 多于一个:中途换过引擎
            first = arm["runs"][0]
            row["arms"][key] = {**first, **arm}            # 首次运行的字段保留在原位置,界面与旧结果照旧可读
        out["items"].append(row)
        # 每做完一题就把进度原子写入未完成记录:评测要跑几十分钟,服务重启不应丢掉已经做完的题
        _deps["atomic_json"](path + ".incomplete", {**out, "incomplete": True, "n": len(out["items"]), "unexecuted": missing,
                                            "checkpoint": {"done": len(out["items"]), "total": len(items)}})
    total_runs = len(items) * len(arms) * repeats
    allowed = int(total_runs * EVAL_NOT_RUN_TOLERANCE)
    out.update(n=len(items), unexecuted=missing, not_run_allowed=allowed)
    ledger["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if missing > allowed or not items:
        # 未生成查询不等同于答案错误。缺得太多时组间得分不可比:保留逐题诊断,不覆盖上次完整结果。
        out["incomplete"] = True
        out["health"] = qa_eval_stats.run_health(out["items"], list(answered))
        _deps["atomic_json"](path + ".incomplete", out)
        EVAL_JOB.update(running=False, incomplete=True,
                        progress=f"评测未完成，{missing} 次未生成 SQL（最多允许 {allowed} 次）。上次完整结果已保留。")
        return
    # 少量未运行在容许范围内:照常出分,未运行的那几次单独标注、不进分母
    _eval_summarize(out, [k for k, *_r in arms])
    _deps["atomic_json"](path, out)
    _eval_set.remember(out)
    Path(path + ".incomplete").unlink(missing_ok=True)      # 进度文件已被完整结果取代
    EVAL_JOB.update(running=False, progress=("完成" if not missing else f"完成（{missing} 次未生成 SQL，已标为未运行，不计入得分）")
                    + ("" if out["summary"]["healthy"] else "。本次结果不可引用"))


def _eval_summarize(out, keys):
    """按题先对重复取平均,再汇总各组;组间差按题配对给出区间。旧的计数字段按平均正确率取整,便于沿用。
    未运行(没拿到 SQL)的那几次不是答错:从各项分母里去掉,并按组报出次数。
    任一组未运行过多时照常给出各组数字,标为不可引用,不给出组间比较(DR-232)。"""
    ran = lambda arm: [r for r in (arm or {}).get("runs") or [] if r.get("state") != "not_run"]      # noqa: E731
    rows = [{**row, "arms": {k: {**arm, "runs": ran(arm)} for k, arm in row["arms"].items()}} for row in out["items"]]
    summary: dict = {**qa_eval_stats.run_health(out["items"], keys), "arms": {}}
    per_q: dict = {}
    for k in keys:
        s = qa_eval_stats.arm_summary(rows, k)
        runs = [r for row in rows for r in ((row["arms"].get(k) or {}).get("runs") or [])]
        for field in ("strict", "columns"):
            judged = [r for r in runs if r.get(field) is not None]
            s[field] = (sum(1 for r in judged if r[field]) / len(judged)) if judged else None
        s.update(qa_eval_stats.refusal_summary(rows, k))
        summary["arms"][k] = s
        per_q[k] = qa_eval_stats.question_means({row["id"]: [r.get("correct") for r in (row["arms"].get(k) or {}).get("runs") or []]
                                                 for row in rows})
        a = out["arms"][k]
        mean = lambda f, k=k: sum(sum(1 for r in (row["arms"].get(k) or {}).get("runs") or [] if r.get(f))      # noqa: E731
                                  / max(1, len((row["arms"].get(k) or {}).get("runs") or [])) for row in rows)
        a["not_run"] = sum(len((row["arms"].get(k) or {}).get("runs") or []) for row in out["items"]) - len(runs)
        a.update(exec=round(mean("exec")), correct=round(mean("correct")), cite=round(mean("cite")),
                 gate_block=round(mean("gate_block")), strict=round(mean("strict")),
                 scope_match=round(mean("scope_match")), coverage=round(mean("coverage")),
                 references=round(mean("reference")), accepted=round(mean("accepted")))
    if summary["healthy"]:
        summary["pairs"] = {}
        for x, y in (("C", "A"), ("C", "B"), ("B", "A"), ("D", "C"), ("D", "A")):
            if x in per_q and y in per_q:
                # 配对只取两组都实际运行过的题,一组未运行的题没有可比的差值
                ids = [row["id"] for row in rows if all((row["arms"].get(k) or {}).get("runs") for k in (x, y))]
                summary["pairs"][f"{x}-{y}"] = {**qa_eval_stats.paired_ci([per_q[x][i] for i in ids], [per_q[y][i] for i in ids]),
                                                **qa_eval_stats.question_changes(per_q[x], per_q[y], ids)}
    out["summary"] = summary


@bp_eval.get("/api/eval/set")
def eval_set():
    items = _eval_items()
    return jsonify({"items": items, "n": len(items), "own": sum(bool(it.get("own")) for it in items),
                    "origin": "file" if _eval_custom_set() else "tables" if items and items[0].get("dataset_type") else "own" if _eval_generated() else "sample"})


@bp_eval.post("/api/eval/run")
def eval_run():
    """后台执行三组评测。只发布完整成绩，未完成记录单独保存。"""
    if EVAL_JOB["running"]: return jsonify({"error": "评测已在运行", "job": EVAL_JOB}), 409
    items = _eval_items()
    if not items: return jsonify({"error": "题集缺失(benchmark/qa_set.json)"}), 500
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    model = (str(body.get("model") or "")).strip()[:80] or None
    limit = body.get("limit")
    if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit < 1):
        return jsonify({"error": "limit 须为正整数", "field": "limit"}), 400
    repeats = body.get("repeats", 1)
    if not isinstance(repeats, int) or isinstance(repeats, bool) or not 1 <= repeats <= 5:
        return jsonify({"error": "repeats 须为 1 到 5 的整数", "field": "repeats"}), 400
    groups = body.get("groups")
    if groups is not None and (not isinstance(groups, list) or not groups or not set(map(str, groups)) <= set("ABCDL")):
        return jsonify({"error": "groups 须为 A、B、C、D、L 中的一项或几项", "field": "groups"}), 400
    if groups != ["L"] and not _eval_drivers(model):
        return jsonify(error="没有可用的评测模型。请检查引擎设置和模型标识，原有成绩已保留。",
                       code="evaluation_unavailable"), 503
    total = len(items[: (limit or MAX_EVAL_ITEMS)]) * len(_eval_arms(groups)) * repeats
    ctx = contextvars.copy_context()
    with _EVAL_START_LOCK:
        if EVAL_JOB["running"]:
            return jsonify(error="评测已在运行", job=EVAL_JOB), 409
        EVAL_JOB.update(running=True, progress="准备评测", incomplete=False, done=0, total=total,
                        **_deps["source_record_fields"]())
        try:
            threading.Thread(target=lambda: ctx.run(_run_eval_thread, model=model, limit=limit, repeats=repeats, groups=groups),
                             daemon=True).start()
        except RuntimeError:
            EVAL_JOB.update(running=False, progress="评测线程启动失败")
            return jsonify(error=EVAL_JOB["progress"]), 503
    return jsonify(ok=True, total=total, repeats=repeats), 202


@bp_eval.get("/api/eval/status")
def eval_status():
    ready = bool(_eval_drivers())
    if EVAL_JOB.get('source_path_fp') and not _deps["source_record_matches"](EVAL_JOB):
        return jsonify(running=False, ready=ready, notice="当前显示所选数据源的评测结果")
    return jsonify(dict(EVAL_JOB, ready=ready))


def _eval_set_now(doc):
    """成绩对应的题集与现在的题集是否相同(DR-267)。→ {"n": 现有题数, "changed": 是否已变};读不到题集时为 None。"""
    try:
        now = _eval_items()
        digest = _eval_set_sha256()
    except (_ReadProblem, OSError, ValueError, sqlite3.Error):
        return None
    used = (doc.get("ledger") or {}).get("question_set_sha256")
    same = used == digest if used else [i.get("id") for i in doc.get("items") or []] == [i["id"] for i in now]
    return {"n": len(now), "changed": not same}


@bp_eval.get("/api/eval/results")
def eval_results():
    path = _eval_result_file()
    if request.args.get("attempt") == "incomplete":
        path += ".incomplete"
    doc = _read_record(path, "评测记录")
    if doc is None:
        return jsonify({"empty": True, "note": "暂无评测记录"})
    return jsonify({**doc, "set_now": _eval_set_now(doc)})
