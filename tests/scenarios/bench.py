# -*- coding: utf-8 -*-
"""场景回归基准(DR-067):两种数据形态,端到端走真实代码路径,与标准答案比对。

构建前检查 → 上传代码 → 构建(含交叉复核)→ 问数,全部经 HTTP 接口走生产代码;只把调用模型的四处
(意图解析、抽取、语义评审、生成说明)换成固定输出——抽取返回一份「录制」的提议,
其余返回不可用或固定文本。问数的 SQL 也由固定输出给出:一条会导致计数错误的,一条正确的。

此前修复过的缺陷(计数翻倍、本体约束校验误拦已验证关系、降级构建全库、上传代码未读、构建流中断)若再次出现,
对应检查项会失败。用法:pytest tests/scenarios,或 python3 scripts/scenario_bench.py 查看逐项结果。
"""
from __future__ import annotations
import bp_catalog
import srv_graph_edits
import srv_graph_store

import copy
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import concept_hints
from tests.patching import holders
from tests.scenarios import fixtures

SKILLS = ["ontology-semi-auto", "ontology-build-method", "ontology-cross-check"]


@dataclass
class Check:
    scenario: str
    id: str
    ok: bool
    detail: str = ""


@contextmanager
def _patched(obj, **attrs):
    old = [(m, k, getattr(m, k)) for k in attrs for m in ([obj] if obj.__name__ != "server" else holders(k))]
    for m, k, _ in old:
        setattr(m, k, attrs[k])
    try:
        yield
    finally:
        for m, k, v in old:
            setattr(m, k, v)


def _server():
    import server
    return server


def _register(server, work, db, name):
    (work / "build_connections.json").write_text(json.dumps(
        [{"id": "conn_bench", "name": name, "kind": "sqlite", "path": str(db)}], ensure_ascii=False), encoding="utf-8")
    bp_catalog._GRAPH_ROW_CACHE.clear()
    server._QA_CACHE.clear()
    return "conn_bench"


def _build(server, conn, proposal, tables=None, workload=None, cqs=None, base_graph=None):
    llm = (lambda *a, **k: copy.deepcopy(proposal)) if proposal is not None else (lambda *a, **k: None)
    body = {"q": "场景回归构建", "source": conn, "name": "场景回归", "skills": SKILLS}
    if tables:
        body["tables"] = tables
    if workload is not None:
        body['workload'] = workload
    if cqs is not None:
        body['cqs'] = cqs
    if base_graph:
        body['base_graph'] = base_graph
    try:
        with _patched(server, _llm_extract_ontology=llm):
            raw = server.app.test_client().post("/api/build/inquire", json=body).get_data(as_text=True)
    except Exception as exc:                    # 构建流中途抛异常:记为「构建没走完」,不让整个基准崩掉
        return {}, None, None, f"{type(exc).__name__}: {exc}"
    events = [json.loads(x[6:]) for x in raw.splitlines() if x.startswith("data: ")]
    steps = {e["step"]: e for e in events if e.get("type") == "step"}
    done = next((e for e in events if e.get("type") == "done"), None)
    error = next((e.get("error") for e in events if e.get("type") == "error"), None)
    ir = srv_graph_store.load_ir(done["graph_key"]) if done else None
    return steps, done, ir, error


def _ask(server, graph, sql):
    with _patched(server, agent_sql_plan=lambda *a, **k: {"analyses": [{"title": "基准", "sql": sql}]}):
        server._QA_CACHE.clear()
        return server.app.test_client().post("/api/chat", json={"q": "场景回归问数", "graphs": [graph],
                                                                "nocache": True}).get_json()


def _ask_with_repair(server, graph, first, fixed, q="场景回归问数"):
    """计划先给出有问题的 SQL;收到「修正要求」时给出修正后的 SQL(DR-069 本体约束、DR-073 答非所问)。"""
    revisions = []

    def plan(question, *a, **k):
        repair = "[修正要求]" in question
        if repair:
            revisions.append(question)
        return {"analyses": [{"title": "基准", "sql": fixed if repair else first}]}

    with _patched(server, agent_sql_plan=plan):
        server._QA_CACHE.clear()
        response = server.app.test_client().post("/api/chat", json={"q": q, "graphs": [graph], "nocache": True})
    return response.get_json(), len(revisions)


def _ask_capture(server, graph, q, sql):
    """问数时记下交给计划模型的上下文,返回 (上下文, 响应)。"""
    seen = []
    def plan(question, context, *a, **k):
        seen.append(context)
        return {"analyses": [{"title": "基准", "sql": sql}]}
    with _patched(server, agent_sql_plan=plan):
        server._QA_CACHE.clear()
        resp = server.app.test_client().post("/api/chat", json={"q": q, "graphs": [graph], "nocache": True}).get_json()
    return (seen[0] if seen else ""), resp


def _relation(ir, s, t):
    """关系列表里找;被候选分流驳回的在 rejected_relations 里,状态记为 rejected(DR-073)。"""
    r = next((r for r in ir["relations"] if r.get("source_concept") == s and r.get("target_concept") == t), None)
    if r is None:
        r = next((dict(x, status="rejected") for x in ir.get("rejected_relations") or []
                  if x.get("source_concept") == s and x.get("target_concept") == t), None)
    return r


def _relation_checks(scenario, ir, expect):
    out = []
    for (s, t), (status, rule) in expect.items():
        r = _relation(ir, s, t)
        got = (r or {}).get("status")
        vr = ((r or {}).get("evidence") or {}).get("valid_rows") or {}
        ok = r is not None and got == status and (rule is None or vr.get("rule") == rule)
        out.append(Check(scenario, f"关系 {s}→{t} 为 {status}" + (f"({rule})" if rule else ""), ok,
                         f"实际 {got} {vr.get('rule') or ''} · {(r or {}).get('note', '')[:80]}"))
    return out


def _gate_blocked(resp, word):
    return any(st["step"] == "ontology_gate" and not st["ok"] and word in st["info"] for st in resp.get("steps", []))


def _rows(resp):
    res = resp.get("results") or []
    return res[0]["data"]["rows"] if res else None


def run_lakehouse(tmp):
    server = _server()
    work = Path(tmp) / "work_lake"
    work.mkdir(parents=True, exist_ok=True)
    fx = fixtures.lakehouse(str(Path(tmp) / "lakehouse.db"))
    (work / "uploads_code.zip").write_bytes(fx["code_zip"])
    checks, name = [], "多厂多层湖仓"
    with _patched(server, WORK=str(work), _BUILD_CONN_F=str(work / "build_connections.json"),
                  _build_intent=lambda *a, **k: {}, _build_summary=lambda *a, **k: "摘要",
                  _llm_semantic_review=lambda *a, **k: None, _match_qa_skill=lambda _q: None,
                  narrative_llm=lambda *a, **k: "ok"):
        conn = _register(server, work, fx["db"], "湖仓回归库")
        prep = server.app.test_client().post("/api/build/prep", json={"source": conn}).get_json()
        checks.append(Check(name, "检查识别为多厂多层湖仓", "lakehouse" in [k["id"] for k in prep.get("scenario", [])],
                            str([k["name"] for k in prep.get("scenario", [])])))
        fams = {f["core"]: f for f in concept_hints.collect(fx["db"])["families"]}
        wo = fams.get("work_order", {})
        checks.append(Check(name, "工单的多厂副本归为一个表族,代表表为明细层",
                            wo.get("representative") == "dwd_work_order" and len(wo.get("members", [])) == 3, str(wo)[:120]))
        steps, done, ir, error = _build(server, conn, fx["proposal"])
        checks.append(Check(name, "带代码包的构建走完", done is not None, error or ""))
        if not ir:
            return checks
        cc = steps.get("code_contracts", {}).get("info", "")
        checks.append(Check(name, "上传的代码包被读取并对上库表", "对上库表" in cc and "对上库表 0" not in cc, cc[:100]))
        wip = next((o for o in ir["objects"] if o["name"] == "过站"), {})    # 对象缺失记为检查失败,不中断基准
        labels = {a["col"]: a.get("cn") for a in wip.get("attrs", [])}
        checks.append(Check(name, "代码注释补全字段中文名", labels.get("zone_sn") == "线别ID", str(labels)[:120]))
        checks += _relation_checks(name, ir, fx["expect"])
        graph = done["graph_key"]
        naive = ("SELECT z.zone_name AS 线别, COUNT(*) AS n FROM dwd_pass_record p "
                 "JOIN dim_line_zone z ON z.zone_id = p.zone_sn GROUP BY 1 ORDER BY 1")
        scoped = naive.replace("ON z.zone_id = p.zone_sn", "ON z.zone_id = p.zone_sn AND z.factory_code = p.factory_code")
        direct = sum(r["n"] for r in server.q(naive, db=fx["db"])["rows"])
        checks.append(Check(name, "问题场景成立:不带工厂关联时计数翻倍", direct == 2 * sum(fx["truth_pass_by_line"].values()),
                            f"直接执行得 {direct}"))
        r1 = _ask(server, graph, naive)
        checks.append(Check(name, "问数:不带工厂的关联被本体约束校验拦下", _gate_blocked(r1, "factory_code"),
                            str([s["info"][:60] for s in r1.get("steps", [])][-2:])))
        r2 = _ask(server, graph, scoped)
        got = {r["线别"]: r["n"] for r in (_rows(r2) or [])}
        checks.append(Check(name, "问数:带工厂关联的答案与标准答案一致", got == fx["truth_pass_by_line"], str(got)[:120]))
        checks.append(Check(name, "问数在本体的来源库上执行", "湖仓回归库" in (r2.get("steps") or [{}])[0].get("info", ""),
                            (r2.get("steps") or [{}])[0].get("info", "")[:80]))
    return checks


def run_business(tmp):
    server = _server()
    work = Path(tmp) / "work_biz"
    work.mkdir(parents=True, exist_ok=True)
    fx = fixtures.business(str(Path(tmp) / "business.db"))
    checks, name = [], "元数据驱动业务库"
    with _patched(server, WORK=str(work), _BUILD_CONN_F=str(work / "build_connections.json"),
                  _build_intent=lambda *a, **k: {}, _build_summary=lambda *a, **k: "摘要",
                  _llm_semantic_review=lambda *a, **k: None, _match_qa_skill=lambda _q: None,
                  narrative_llm=lambda *a, **k: "ok"):
        conn = _register(server, work, fx["db"], "业务回归库")
        prep = server.app.test_client().post("/api/build/prep", json={"source": conn}).get_json()
        checks.append(Check(name, "检查识别为元数据驱动业务库",
                            "metadata_driven" in [k["id"] for k in prep.get("scenario", [])],
                            str([k["name"] for k in prep.get("scenario", [])])))
        split = next((s for s in concept_hints.collect(fx["db"])["category_splits"] if s["table"] == "inst_device"), {})
        got = {c["name"]: c["rows"] for c in split.get("categories", [])}
        checks.append(Check(name, "设备表按类别拆出三种器具", got == fx["truth_devices_by_type"], str(got)))
        steps, done, ir, error = _build(server, conn, fx["proposal"])
        checks.append(Check(name, "构建走完", done is not None, error or ""))
        if not ir:
            return checks
        checks += _relation_checks(name, ir, fx["expect"])
        graph = done["graph_key"]
        naive = ("SELECT t.dev_type_name AS 类型, COUNT(*) AS n FROM inst_device d "
                 "JOIN meta_device_type t ON t.dev_type_code = d.mete_dev_type_code GROUP BY 1")
        live = naive.replace("GROUP BY 1", "AND t.is_del = 0 GROUP BY 1")
        direct = {r["类型"]: r["n"] for r in server.q(naive, db=fx["db"])["rows"]}
        checks.append(Check(name, "问题场景成立:不排除已删除行时计数翻倍",
                            direct.get("电能表") == 2 * fx["truth_devices_by_type"]["电能表"], str(direct)))
        r1 = _ask(server, graph, naive)
        checks.append(Check(name, "问数:未排除已删除行的关联被本体约束校验拦下", _gate_blocked(r1, "is_del"),
                            str([s["info"][:60] for s in r1.get("steps", [])][-2:])))
        r2 = _ask(server, graph, live)
        got = {r["类型"]: r["n"] for r in (_rows(r2) or [])}
        checks.append(Check(name, "问数:排除已删除行后的答案与标准答案一致", got == fx["truth_devices_by_type"], str(got)))
        # DR-073 答非所问:先查了企业表,按问句提到的「计量器具」重写后答对;重写后仍不对则不给答案、请使用者指明
        wrong = "SELECT ent_name AS 类型, COUNT(*) AS n FROM enterprise GROUP BY 1"
        r_ok, repairs = _ask_with_repair(server, graph, wrong, live, q="各类型的计量器具有多少台")
        got = {r["类型"]: r["n"] for r in (_rows(r_ok) or [])}
        checks.append(Check(name, "问数:答非所问时按问句提到的对象重写,答案正确",
                            repairs == 1 and got == fx["truth_devices_by_type"] and any(s["step"] == "intent_repair" and s["ok"]
                                                                      for s in r_ok.get("steps", [])), str(got)))
        r_cl, repairs = _ask_with_repair(server, graph, wrong, wrong.replace("ent_name", "ent_no"), q="各类型的计量器具有多少台")
        checks.append(Check(name, "问数:重写后仍答非所问则不给答案,列出候选表请使用者指明",
                            repairs == 1 and not r_cl.get("results") and "inst_device" in (r_cl.get("narrative") or ""),
                            (r_cl.get("narrative") or "")[:80]))
        r2b, repairs = _ask_with_repair(server, graph, naive, live)
        got = {r["类型"]: r["n"] for r in (_rows(r2b) or [])}
        checks.append(Check(name, "问数:被拦下的 SQL 按拦截原因修正一次后答案正确",
                            repairs == 1 and got == fx["truth_devices_by_type"]
                            and sum(s["step"] == "sql_repair" for s in r2b.get("steps", [])) == 1,
                            f"实际修正 {repairs} 次，查询结果 {got}"))
        # 删除标记写成 'N'/'Y':条件按复核观察到的取值生成,固定写 = 0 的 SQL 会被拦下
        naive_e = ("SELECT e.energy_name AS 能源, COUNT(*) AS n FROM measure_relation m "
                   "JOIN meta_energy_type e ON e.energy_type = m.energy_type GROUP BY 1")
        zero_e = naive_e.replace("GROUP BY 1", "AND e.del_flag = 0 GROUP BY 1")
        live_e = naive_e.replace("GROUP BY 1", "AND e.del_flag = 'N' GROUP BY 1")
        r3 = _ask(server, graph, zero_e)
        checks.append(Check(name, "问数:删除标记为 'N'/'Y' 时,按 = 0 过滤的关联被本体约束校验拦下", _gate_blocked(r3, "del_flag = 'N'"),
                            str([s["info"][:80] for s in r3.get("steps", [])][-2:])))
        r4 = _ask(server, graph, live_e)
        got = {r["能源"]: r["n"] for r in (_rows(r4) or [])}
        checks.append(Check(name, "问数:按 'N' 排除已删除行后的答案与标准答案一致", got == fx["truth_measures_by_energy"], str(got)))
        # DR-077 问数上下文:本体来自登记的数据源时,列取值从该库读;问句里的编号(D12)把所在的表带进上下文
        ctx_e, resp_e = _ask_capture(server, graph, "各能源类型的计量关系有多少条", live_e)
        line = next((x for x in ctx_e.splitlines() if x.startswith("表 meta_energy_type(")), "")
        checks.append(Check(name, "问数:列取值来自本体来源库(能源名称 水/电/蒸汽)",
                            "取值:" in line and all(v in line for v in ("水", "电", "蒸汽")), line[:120]))
        _ctx, resp_d = _ask_capture(server, graph, "D12 属于哪家企业?", live)
        hits = next((o.get("hits") or [] for o in (resp_d.get("anchor") or {}).get("objects", [])
                     if o.get("table") == "inst_device"), [])
        checks.append(Check(name, "问数:问句里的编号 D12 所在的器具表进入上下文,并记为命中证据", "D12" in hits, str(hits)))
        steps, done, ir, error = _build(server, conn, None, tables=["inst_device", "meta_device_type"])
        tabs = {t for o in (ir or {}).get("objects", []) for t in (o.get("tables") or [o.get("table")]) if t}
        checks.append(Check(name, "模型不可用时的降级构建只建本轮范围", bool(tabs) and tabs <= {"inst_device", "meta_device_type"},
                            str(sorted(tabs))))
    return checks


def run_all(tmp):
    return (run_lakehouse(tmp) + run_business(tmp) + run_semantic_catalog(tmp)
            + run_multi_database(tmp) + run_merge_contract(tmp) + run_shift_metrics(tmp)
            + run_governed_orders(tmp) + run_governance_cycle(tmp) + run_sampled_source(tmp))


def run_sampled_source(tmp):
    server, name = _server(), "外部库抽样"
    work = Path(tmp) / "work_sampled"
    work.mkdir(parents=True, exist_ok=True)
    fx = fixtures.sampled_source(str(Path(tmp) / "sampled.db"))
    checks = [Check(name, "问题场景成立:设备编号在全量数据上不唯一", not fx["device_no_unique"])]
    with _patched(server, WORK=str(work), _BUILD_CONN_F=str(work / "build_connections.json"),
                  _build_intent=lambda *a, **k: {}, _build_summary=lambda *a, **k: "摘要",
                  _llm_semantic_review=lambda *a, **k: None, _match_qa_skill=lambda _q: None,
                  narrative_llm=lambda *a, **k: "查询完成。"):
        _steps, done, ir, error = _build(server, _register(server, work, fx["db"], "抽样回归库"), fx["proposal"])
        checks.append(Check(name, "构建走完", done is not None, error or ""))
        if not ir:
            return checks
        checks += _relation_checks(name, ir, fx["expect"])
        orders = _ask(server, done["graph_key"], "SELECT COUNT(*) AS n FROM orders")
        local = (_rows(orders) or [{}])[0].get("n")
        checks.append(Check(name, "问数:局部计数与全量不同时,答案先说明基于部分数据",
                            local != fx["orders"] and orders["narrative"].startswith("【基于部分数据】")
                            and [t["table"] for t in orders.get("data_coverage", [])] == ["orders"], str(orders.get("narrative"))[:80]))
        joined = _ask(server, done["graph_key"], "SELECT COUNT(*) AS n FROM orders o JOIN customer c ON c.id = o.customer_id")
        checks.append(Check(name, "问数:沿源库声明的外键关联,两张表的范围都写明",
                            {t["table"] for t in joined.get("data_coverage", [])} == {"orders", "customer"}, str(joined.get("narrative"))[:80]))
        stores = _ask(server, done["graph_key"], "SELECT COUNT(*) AS n FROM store s JOIN region r ON r.id = s.region_id")
        checks.append(Check(name, "问数:取全的表答案等于全量标准答案,不加说明",
                            _rows(stores) == [{"n": fx["stores"]}] and stores["narrative"] == "查询完成。", str(stores.get("narrative"))[:80]))
        shipped = "SELECT SUM(s.amount) AS n FROM shipment s JOIN order_line l ON l.order_id = s.order_id"
        partial_key = _ask(server, done["graph_key"], shipped)
        checks.append(Check(name, "问数:组合外键只写一列会放大合计,拒绝作答", _gate_blocked(partial_key, "复合键") and not _rows(partial_key),
                            str(_rows(partial_key))))
        whole_key = _ask(server, done["graph_key"], shipped + " AND l.line_no = s.line_no")
        checks.append(Check(name, "问数:组合外键写全时答案等于全量标准答案", _rows(whole_key) == [{"n": fx["shipped"]}], str(_rows(whole_key))))
    return checks


def run_shift_metrics(tmp):
    server = _server()
    work = Path(tmp) / "work_shifts"
    work.mkdir(exist_ok=True)
    db = work / "shifts.db"
    ir, totals = fixtures.shift_metrics(db)
    checks = []
    with _patched(server, WORK=str(work), _BUILD_CONN_F=str(work / "build_connections.json")):
        source = _register(server, work, db, "班次库")
        ir["build_manifest"] = {"source": {"id": source}}
        (work / "built_shifts.json").write_text(json.dumps(ir), encoding="utf-8")
        client = server.app.test_client()
        for metric, total in totals.items():
            contract = client.get("/api/metric/contract", query_string={"name": metric},
                                  headers={"X-DataMind-Source": source}).get_json()
            data = client.post("/api/viz/run", json={"src": source, "sql": contract.get("compiled_sql", "")}).get_json()
            actual = [list(row.values()) for row in data.get("rows", [])]
            checks.append(Check("同名班次指标", metric, contract.get("metric", {}).get("id") == metric
                                and actual == [[total]], str(actual)))
    return checks


def run_multi_database(tmp):
    server = _server(); name = '多数据库切换'
    work = Path(tmp) / 'work_multidb'; work.mkdir(parents=True, exist_ok=True)
    fx = fixtures.multi_database(str(Path(tmp)/'multi_a.db'), str(Path(tmp)/'multi_b.db'))
    conns = [{'id': f['source'], 'name': 'Scenario '+str(i), 'kind':'sqlite', 'path':f['db']} for i,f in enumerate(fx)]
    (work/'build_connections.json').write_text(json.dumps(conns))
    checks=[]
    with _patched(server, WORK=str(work), _BUILD_CONN_F=str(work/'build_connections.json'), IR_SOURCES={},
                  _build_intent=lambda *a,**k:{}, _build_summary=lambda *a,**k:'Scenario',
                  _llm_semantic_review=lambda *a,**k:{}, _drv_order=lambda:[]):
        client = server.app.test_client(); keys=[]
        for f in fx:
            _,done,_,error = _build(server,f['source'],f['proposal'])
            checks.append(Check(name,'基于来源 '+f['source']+' 完成构建',bool(done),error or ''))
            if not done: return checks
            keys.append(done['graph_key'])
        with _patched(server, agent_sql_plan=lambda *a,**k:{'analyses':[{'title':'Count','sql':'SELECT COUNT(*) AS n FROM shared_fact'}]}):
            for i in [0,1,0]:
                f=fx[i]; headers={'X-DataMind-Source':f['source']}
                tables=client.get('/api/tables',headers=headers).get_json()
                answer=client.post('/api/chat',headers=headers,json={'q':'shared_fact 记录总数','cache_policy':'bypass'}).get_json()
                checks.append(Check(name,'切换 '+f['source']+' 的目录与问数一致（'+str(len(checks))+'）',
                                    {t['name'] for t in tables}=={'shared_fact',f['own_table']} and _rows(answer)==[{'n':f['count']}],str(answer.get('error') or _rows(answer))))
            response=client.get('/api/graph/'+keys[0],headers={'X-DataMind-Source':fx[1]['source']})
            checks.append(Check(name,'同名表不允许使用另一来源本体',response.status_code==409))
    return checks


def run_semantic_catalog(tmp):
    server = _server()
    work = Path(tmp) / 'work_semantic'
    work.mkdir(parents=True, exist_ok=True)
    fx = fixtures.semantic_catalog(str(Path(tmp) / 'semantic.db'))
    checks, name, prompts = [], '名称取值与业务概念', []
    def ask(prompt, deadline, cancel=None):
        prompts.append(prompt)
        return json.dumps(fx['semantic'])
    with _patched(server, WORK=str(work), _BUILD_CONN_F=str(work / 'build_connections.json'),
                  _build_intent=lambda *a, **k: {}, _build_summary=lambda *a, **k: '摘要',
                  _llm_semantic_review=lambda *a, **k: None, _match_qa_skill=lambda _q: None,
                  narrative_llm=lambda *a, **k: 'ok', _concept_ask=ask):
        conn = _register(server, work, fx['db'], name)
        steps, done, ir, error = _build(server, conn, fx['proposal'], workload=fx['questions'] + ['验收留出'],
                                       cqs=['验收留出'])
        checks.append(Check(name, '实际构建流水线完成', done is not None, error or ''))
        if not ir:
            return checks
        obj = next(o for o in ir['objects'] if o['table'] == 'facts')
        cat = obj.get('catalog') or {}
        entry = next((e for e in cat.get('entries', []) if e['value'] == 'Metric0'), {})
        checks.append(Check(name, '目录保留单位歧义和全量覆盖', cat.get('distinct') == 20 and
                            set(entry.get('units', [])) == {'USD', 'EUR'} and entry.get('unit') == ''))
        zero_entry = next((e for e in cat.get('entries', []) if e['value'] == 'Metric3'), {})
        checks.append(Check(name, '数值零单位代码不被转换为缺失值',
                            set(zero_entry.get('units', [])) == {'USD', '0'} and zero_entry.get('unit') == ''))
        checks.append(Check(name, '声明的两个角色外键通过独立核验且复核不误降级',
                            any(r['status'] == 'verified' and r['evidence'].get('role_keys') for r in ir['relations'])))
        checks.append(Check(name, '概念与派生公式保留待确认状态',
                            ir['concepts'][0]['status'] == 'candidate' and
                            ir['derived'][0]['evidence']['formula_verified'] is False))
        checks.append(Check(name, '验收留出问题未进入概念提议',
                            prompts and all('验收留出' not in p for p in prompts) and
                            ir['build_manifest']['workload']['cq_excluded'] == 1))
        ctx, resp = _ask_capture(server, done['graph_key'], '产量是多少', fx['sql'])
        rows = _rows(resp) or []
        checks.append(Check(name, '业务别名召回实际概念并获得标准答案', 'Output' in ctx and rows == [{'n': fx['truth']}], str(rows)))
        checks.append(Check(name, '未知代码未进入主题，待确认语义进入验收清单',
                            all(x['code'] != 'Missing' for x in ir['themes'][0]['codes']) and
                            any(x['type'] == 'semantic_proposals' for x in ir['build_quality']['review_queue'])))
        checks.append(Check(name, '两个新阶段都对外提供可见状态',
                            steps.get('data_catalog', {}).get('ok') and steps.get('workload_concepts', {}).get('ok')))
        with _patched(server, agent_sql_plan=lambda *a, **k: {
                'analyses': [{'title': '记录数量', 'sql': 'SELECT COUNT(*) AS n FROM facts'}]}):
            body = {'q': 'facts 有多少条记录', 'graphs': [done['graph_key']]}
            first = server.app.test_client().post('/api/chat', json=body).get_json()
            reused = server.app.test_client().post('/api/chat', json=body).get_json()
            with sqlite3.connect(fx['db']) as con:
                con.execute("DELETE FROM facts WHERE fact_name='Metric2'")
                expected = con.execute('SELECT COUNT(*) FROM facts').fetchone()[0]
            latest = server.app.test_client().post('/api/chat', json=body).get_json()
            checks.append(Check(name, '来源更新后同一问题重新查询而不复用旧答案',
                                reused.get('cached') is True and latest.get('cached') is not True and
                                _rows(latest) == [{'n': expected}] and _rows(first) != _rows(latest)))
        _, continued, revised, error = _build(server, conn, fx['proposal'], base_graph=done['graph_key'])
        checks.append(Check(name, '继续构建保留主题原有对应并标记失效', bool(continued and revised) and
                            revised['themes'][0].get('binding_status') == 'stale' and
                            {c['code'] for c in revised['themes'][0]['codes']} == {'Metric1', 'Metric2'}, error or ''))
        ctx, resp = _ask_capture(server, done['graph_key'], '能耗趋势', fx['sql'])
        checks.append(Check(name, '失效主题退出问数提示且现存数据仍可查询',
                            'Energy' not in ctx and _rows(resp) == [{'n': fx['truth']}]))
        rejected = server.app.test_client().post('/api/ont/apply', json={
            'graph': done['graph_key'], 'reviewer': 'Scenario reviewer',
            'op': {'op': 'reject_relation', 'target': 'rel:facts->entity', 'reason': 'Business relation rejected'}}).get_json()
        reviewed = srv_graph_edits.load_ir_edited(done['graph_key'])
        import declared_fk
        with sqlite3.connect(f"file:{fx['db']}?mode=ro", uri=True) as con:
            declared_fk.apply(con, reviewed)
        relation = next(r for r in reviewed['relations'] if r['source_concept'] == 'facts' and r['target_concept'] == 'entity')
        checks.append(Check(name, '人审否决后声明复核保留决定并追加数据检查',
                            rejected.get('ok') and relation['status'] == 'rejected' and
                            relation.get('human_review') == 'rejected' and bool(relation.get('declared_checks'))))
        with _patched(server, _concept_ask=lambda *a, **k: ''):
            failed_steps, failed_done, failed_ir, error = _build(
                server, conn, fx['proposal'], workload=fx['questions'] + ['验收留出', None], cqs=['验收留出'])
        report = (failed_ir or {}).get('semantic_report') or {}
        checks.append(Check(name, '输入整理提示不覆盖概念提议失败状态', bool(failed_done) and
                            failed_steps.get('workload_concepts', {}).get('ok') is False and
                            report.get('batches_failed', 0) > 0 and report.get('questions_processed') == 0,
                            error or str(failed_steps.get('workload_concepts', {}))))
    return checks


def run_merge_contract(tmp):
    import asset_lifecycle
    from ontology_assets.lifecycle import LifecycleService
    server = _server(); name = '合并后的问数与回收站'
    work = Path(tmp) / 'work_merge'; work.mkdir(parents=True, exist_ok=True)
    fx = fixtures.merge_contract(str(Path(tmp) / 'merge.db'))
    key = 'built_merge'
    (work / (key + '.json')).write_text(json.dumps(fx['ir']))
    checks = []
    with _patched(server, WORK=str(work), DB=fx['db'], IR_SOURCES={},
                  _BUILD_CONN_F=str(work/'build_connections.json'),
                  _match_qa_skill=lambda q: None, narrative_llm=lambda *a, **k: 'Scenario',
                  _repair_sql=lambda *a, **k: fx['invalid_sql']):
        client = server.app.test_client()
        asset_lifecycle.initialize(server)
        body = {'q': fx['question'], 'graphs': [key], 'answer_style': 'exact', 'nocache': True}
        with _patched(server, agent_sql_plan=lambda *a, **k: {'analyses': [{'sql': fx['invalid_sql']}]}):
            blocked = client.post('/api/chat', json=body).get_json()
            checks.append(Check(name, '精确作答仍拒绝越过本体范围', not blocked.get('results') and
                                blocked.get('application_check', {}).get('execution_status') == 'blocked', str(blocked)))
            with _patched(server, _repair_sql=lambda *a, **k: fx['sql']):
                repaired = client.post('/api/chat', json=body).get_json()
                checks.append(Check(name, '修正通过校验后与独立标准答案一致',
                                    _rows(repaired) == [{'n': fx['truth']}], str(_rows(repaired))))
        service = LifecycleService(work/'domain_assets')
        oid = service.resolve_legacy(key)['ontology_id']
        with _patched(server, agent_sql_plan=lambda *a, **k: {'analyses': [{'sql': fx['sql']}]}):
            for operation in ('delete', 'restore'):
                endpoint = 'deletion-preview' if operation == 'delete' else 'restoration-preview'
                preview = client.post(f'/api/ontology-assets/{oid}/{endpoint}', json={}).get_json()
                response = client.post(f'/api/ontology-assets/{oid}/{operation}', json={
                    'expected_revision': preview['revision'], 'impact_sha256': preview['impact_sha256'],
                    'confirmed': True, 'request_id': 'scenario-' + operation})
                answer = client.post('/api/chat', json=body).get_json()
                ok = answer.get('code') == 'ontology_deleted' if operation == 'delete' else _rows(answer) == [{'n': fx['truth']}]
                checks.append(Check(name, '删除后阻断查询' if operation == 'delete' else '恢复后从固定版本正常查询',
                                    response.status_code == 200 and ok, str(answer.get('error') or _rows(answer))))
    return checks


def run_governed_orders(tmp):
    server=_server()
    fx=fixtures.governed_orders(str(Path(tmp)/"contract_order.db"))
    ir={"objects":[{"id":t,"table":t,"name":t} for t in ("orders","work_orders")],
        "links":[],"metric_layers":{"atomic":[fx["contract"]]}}
    name="订单取数依据"
    with _patched(server,DB=fx["db"],WORK=str(tmp),_anchor_ir=lambda keys:(ir,["demo"],""),
                  _match_qa_skill=lambda q:None,_repair_sql=lambda *a,**k:None,
                  _verify_answer=lambda *a,**k:None,narrative_llm=lambda *a,**k:"结果"):
        client=server.app.test_client()
        def ask(q,*plans):
            with _patched(server,agent_sql_plan=lambda *a,**k:{"analyses":[{"title":str(i),"sql":s} for i,s in enumerate(plans)]}):
                return client.post("/api/chat",json={"q":q,"nocache":True}).get_json()
        all_sales="select sum(amount) as value from orders"
        correct=ask(fx["question"],all_sales+" where state='done'")
        wrong=ask("核对"+fx["question"],all_sales)
        trace=ask("逐笔追溯工单","select w.id from orders o join work_orders w on o.id=w.id")
        r=client.post("/api/governance",json=dict(op="draft",table="orders",column="margin",name="毛利",owner="审核",kind="required")).get_json()
        client.post("/api/governance",json=dict(op="publish",id=r["item"]["id"],reviewer="审核"))
        partial=ask("订单金额和毛利",all_sales,"select sum(margin) from orders")
        example = fixtures.product_line_orders(str(Path(tmp)/"lines.db"))
        with _patched(server,DB=example["db"],_anchor_ir=lambda keys:(example["ir"],["demo"],"")):
            missing_scope=ask("按产品线看销售额和实际毛利率")
            all_lines=ask("按产品线看全部订单销售额和实际毛利率")
            delivered_lines=ask("按产品线看已交付订单销售额和实际毛利率")
        total_row=(_rows(all_lines) or [{}])[0]
        rate_row=(_rows(delivered_lines) or [{}])[0]
        return [Check(name,"产品线范围有歧义时明确追问",not missing_scope["results"] and "全部订单" in missing_scope["narrative"]),
                Check(name,"分产品线保留金额、毛利缺失时毛利率留空",total_row.get("销售额_元")==example["all"] and
                      total_row.get("实际毛利率_pct") is None),
                Check(name,"已交付订单的加权实际毛利率",rate_row.get("销售额_元")==example["delivered"] and
                      rate_row.get("实际毛利率_pct")==example["margin_pct"]),
                Check(name,"已确认口径正确汇总",(_rows(correct) or [{}])[0].get(fx["contract"]["name"])==fx["delivered"]),
                Check(name,"漏交付状态时不出数",not wrong["results"] and "口径" in wrong["narrative"]),
                Check(name,"同名编号无证据不可追溯",not trace["results"]),
                Check(name,"毛利缺失保留订单金额",partial["answer_status"]["state"]=="partial" and
                      (_rows(partial) or [{}])[0].get("value")==fx["total"])]


def run_governance_cycle(tmp):
    import data_governance

    server = _server()
    name = "跨域术语与上游质量"
    fx = fixtures.governance_cycle(str(Path(tmp) / "gov_cycle.db"))
    ir = {"objects":[{"id":t,"table":t,"name":t} for t in ("raw_lines","summary","jobs")], "links":[]}
    reg = data_governance.Registry(tmp, fx["db"])
    with _patched(server, DB=fx["db"], WORK=str(tmp), _active_ir=lambda: ir, _anchor_ir=lambda keys:(ir,["demo"],""),
                  _match_qa_skill=lambda q:None, _repair_sql=lambda *a,**k:None, _verify_answer=lambda *a,**k:None,
                  narrative_llm=lambda *a,**k:"结果"):
        client = server.app.test_client()
        def publish(table, column, title, **opts):
            args = dict(table=table, column=column, name=title, owner="业务", kind="reference", domain="销售")
            draft = client.post("/api/governance", json={**args,**opts,"op":"draft"}).get_json()["item"]
            return client.post("/api/governance", json=dict(op="publish", id=draft["id"],reviewer="复核")).get_json()["item"]
        def ask(q, sql):
            with _patched(server, agent_sql_plan=lambda *a,**k:{"analyses":[{"title":q,"sql":sql}]}):
                return client.post("/api/chat",json={"q":q,"nocache":True}).get_json()
        publish("summary","id","销售订单编号",aliases=[fx["term"]])
        publish("jobs","id","生产工单编号",aliases=[fx["term"]],domain="生产")
        ambiguous = ask("查"+fx["term"],"SELECT id FROM summary")
        scoped = ask("生产域查"+fx["term"],"SELECT id AS result FROM jobs")
        publish("raw_lines","amt","明细金额",kind="required")
        publish("summary","total","已交付订单金额",sql=fx["mapping"],asset_type="指标",actions=["review"])
        def sales():
            return ask(fx["sales_question"],"SELECT sum(total) AS result FROM summary")
        blocked = sales()
        stop = reg.blocking(action="review")
        untouched = reg.blocking(sql="SELECT id FROM summary")
        # Simulate the source owner completing a missing value in the synthetic fixture.
        with sqlite3.connect(fx["db"]) as con:
            con.execute("UPDATE raw_lines SET amt=? WHERE amt IS NULL",(fx["recovered_amount"],))
        recovered = sales()
        alerts = client.get("/api/governance").get_json()["alerts"]
        return [
            Check(name,"无关字段保持可用",not untouched),
            Check(name,"同名术语先追问",not ambiguous["results"] and "业务域" in ambiguous["narrative"]),
            Check(name,"选定业务域再取数",(_rows(scoped) or [{}])[0].get("result")==fx["job_id"]),
            Check(name,"上游缺值阻止下游汇总和动作",not blocked["results"] and "raw_lines.amt" in blocked["narrative"]
                  and "raw_lines.amt" in stop),
            Check(name,"修复后自动关闭预警并恢复取数和动作",(_rows(recovered) or [{}])[0].get("result")==fx["after_repair"]
                  and not reg.blocking(action="review") and len(alerts)==1 and alerts[0]["state"]=="resolved"),
        ]
