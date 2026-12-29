#!/usr/bin/env python3
"""Verify a semi-automatically built graph by asking deep-QA questions on it and scoring the answers.

Runs against an already deployed service. The graph is built and reviewed beforehand (in the UI or through
the build MCP server); this script only reads it, asks the questions and scores. Its writes are the QA
requests themselves (answer records, usage counters); it never edits graphs, metrics or reviews.

Stages
  1. Graph check     objects, relations by status, human-review edits, deterministic acceptance with the
                     question set as competency questions, and whether each question's tables are bound.
  2. Deep QA         every question through /api/chat/stream on each arm (the built graph and a reference
                     graph), cache bypassed, scoped to that one graph.
  3. Scoring         reference answers come from gold_sql run on a read-only copy of the database here,
                     not from the service. An answer is correct when the first row of its first result
                     matches (numbers within the stated relative tolerance; text by equality or containment).
                     Also recorded: anchoring stayed on the requested graph, SQL tables and join keys checked
                     against the graph (/api/ont/check), refusals, errors and latency.
  4. Report          report.json plus a self-contained report.html; per-arm accuracy by level and a paired
                     difference with a 95% bootstrap interval.

Usage
  .venv/bin/python scripts/verify_build_qa.py --url http://127.0.0.1:8092 --graph built_xxxx \
      --db examples/demo_metrics.db --out /tmp/verify
"""
from __future__ import annotations

import argparse
import html
import json
import sqlite3
import statistics
import sys
import time
from pathlib import Path
from urllib.parse import quote

import requests  # type: ignore[import-untyped, unused-ignore]

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import qa_eval_stats  # noqa: E402

LEVELS = {"L0": "库里没有数据、应当拒答", "L1": "单表汇总", "L2": "带过滤条件", "L3": "多表关联"}


# ── scoring helpers (pure, unit tested) ───────────────────────────────────────

def first_row_values(data):
    rows = (data or {}).get("rows") or []
    if not rows:
        return []
    row = rows[0]
    return list(row.values()) if isinstance(row, dict) else list(row)


def judge(item, gold, values):
    """gold is the reference value; values the first-row cells of the answer's primary result."""
    if gold is None or not values:
        return False
    if item.get("kind") == "text":
        g = str(gold).strip()
        return any(v is not None and (str(v).strip() == g or g in str(v)) for v in values)
    try:
        g = float(gold)
    except (TypeError, ValueError):
        return False
    tol = float(item.get("tol") or 0)
    targets = [g] + ([g * 10000] if item.get("unit") == "万元" else [])
    for v in values:
        if isinstance(v, bool):
            continue
        try:
            x = float(v)
        except (TypeError, ValueError):
            continue
        if any(abs(x - t) <= max(tol * abs(t), 1e-9) + (0.5 if tol == 0 else 0) for t in targets):
            return True
    return False


def primary_result(results):
    for r in results or []:
        if ((r.get("data") or {}).get("rows")):
            return r
    return None


def parse_sse(text):
    events = []
    for block in text.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data:"):
                try:
                    events.append(json.loads(line[5:].strip()))
                except json.JSONDecodeError:
                    pass
    return events


def classify(rec):
    if rec["error"]:
        return "error"
    if not rec["has_rows"] and rec.get("status") == "unanswered":
        return "right_refusal" if rec.get("refuse") else "refused"
    if rec.get("refuse"):
        return "answered_without_data" if rec["has_rows"] else "empty" if rec["sql"] else "no_sql"
    if not rec["anchored"]:
        return "off_graph"
    if rec["correct"]:
        return "correct"
    if not rec["sql"]:
        return "no_sql"
    if not rec["has_rows"]:
        return "empty"
    return "wrong_value"


OUTCOME_CN = {"correct": "答对", "wrong_value": "结果不对", "empty": "结果为空", "no_sql": "未生成查询",
              "refused": "拒答(能回答的题)", "right_refusal": "正确拒答", "answered_without_data": "缺少数据仍给出结果",
              "off_graph": "未锚定所选图谱", "error": "请求失败"}


def question_scores(records, arm):
    """Per-question share of correct runs (repeats are averaged within a question first)."""
    runs = {}
    for r in records:
        if r["arm"] == arm:
            runs.setdefault(r["id"], []).append(float(r["correct"]))
    return {qid: sum(v) / len(v) for qid, v in runs.items()}


def summarize(records, items, arms):
    by_id = {it["id"]: it for it in items}
    out = {}
    for arm in arms:
        recs = [r for r in records if r["arm"] == arm]
        score = question_scores(records, arm)
        n = len(score)
        levels = {}
        for lv in LEVELS:
            sub = [s for qid, s in score.items() if by_id[qid]["level"] == lv]
            if sub:
                levels[lv] = {"n": len(sub), "correct": round(sum(sub), 2)}
        outcomes = {}
        for r in recs:
            outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
        lat = [r["seconds"] for r in recs if r["seconds"] is not None]
        out[arm] = {"n": n, "runs": len(recs), "correct": round(sum(score.values()), 2),
                    "accuracy": round(sum(score.values()) / n, 3) if n else None, "levels": levels,
                    "stable": sum(1 for s in score.values() if s in (0.0, 1.0)),
                    "outcomes": outcomes, "anchored": sum(r["anchored"] for r in recs),
                    "joins_on_relations": sum(1 for r in recs if r["joins"] and all(j.get("relation") for j in r["joins"])),
                    "with_joins": sum(1 for r in recs if r["joins"]),
                    "median_seconds": round(statistics.median(lat), 1) if lat else None,
                    "max_seconds": round(max(lat), 1) if lat else None}
    if len(arms) == 2:
        a, b = arms
        sa, sb = question_scores(records, a), question_scores(records, b)
        pairs = [it["id"] for it in items if it["id"] in sa and it["id"] in sb]
        out["paired"] = {"arms": [a, b], **qa_eval_stats.paired_ci([sa[i] for i in pairs], [sb[i] for i in pairs])}
        out["paired"]["only_first"] = [i for i in pairs if sa[i] > sb[i]]
        out["paired"]["only_second"] = [i for i in pairs if sb[i] > sa[i]]
    return out


# ── service access ────────────────────────────────────────────────────────────

class Service:
    def __init__(self, url):
        self.url = url.rstrip("/")
        self.s = requests.Session()
        self.s.trust_env = False
        self.s.headers.update({"Origin": self.url})

    def get(self, path):
        r = self.s.get(self.url + path, timeout=60)
        r.raise_for_status()
        return r.json()

    def post(self, path, body, timeout=120):
        r = self.s.post(self.url + path, json=body, timeout=timeout)
        return r.status_code, r.json()

    def ask(self, question, graph, timeout):
        t0 = time.time()
        r = self.s.post(self.url + "/api/chat/stream", json={"q": question, "graphs": [graph], "cache_policy": "bypass"},
                        stream=True, timeout=timeout)
        r.raise_for_status()
        text = r.content.decode("utf-8")
        return parse_sse(text), round(time.time() - t0, 1)


def graph_profile(svc, key, items):
    graph = svc.get("/api/graph/" + quote(key))
    nodes, edges = graph.get("nodes", []), graph.get("edges", [])
    bound = {t for n in nodes for t in (n.get("tables") or ([n["table"]] if n.get("table") else []))}
    if not bound:
        bound = {n.get("id") for n in nodes}
    status = {}
    for e in edges:
        st = e.get("status") or "unknown"
        status[st] = status.get(st, 0) + 1
    _, quality = svc.post("/api/build/quality", {"graph": key, "cqs": [it["q"] for it in items]})
    review = svc.get("/api/ont/review?graph=" + quote(key))
    edits = svc.get("/api/ont/edits?graph=" + quote(key))
    ops = edits.get("ops") or []
    coverage = {it["id"]: all(t in bound for t in it["gold_tables"]) for it in items if not it.get("refuse")}
    cq = (quality or {}).get("cq") or {}
    verdicts = {c.get("question"): c.get("verdict") for c in cq.get("items") or []}
    return {"key": key, "objects": len(nodes), "relations": len(edges), "relation_status": status,
            "bound_tables": len(bound), "question_tables_bound": coverage,
            "acceptance": {"blocking_pass": quality.get("blocking_pass"),
                           "blocking_issues": len(quality.get("blocking_issues") or []),
                           "result": quality.get("result"), "review_queue": len(quality.get("review_queue") or []),
                           "cq_counts": cq.get("counts"), "cq_coverage": cq.get("coverage")},
            "review_counts": review.get("counts") or {},
            "cq_verdicts": {it["id"]: verdicts.get(it["q"]) for it in items},
            "human_edits": [{"op": o.get("op"), "target": o.get("target"), "reviewer": o.get("reviewer"),
                             "reason": o.get("reason")} for o in ops]}


def run_question(svc, item, gold, graph, arm, timeout):
    rec = {"arm": arm, "graph": graph, "id": item["id"], "q": item["q"], "gold": gold, "error": "", "sql": "",
           "value": None, "correct": False, "anchored": False, "has_rows": False, "joins": [], "tables": [],
           "check_ok": None, "status": None, "narrative": "", "seconds": None, "strict": None}
    rec["refuse"] = bool(item.get("refuse"))
    try:
        events, secs = svc.ask(item["q"], graph, timeout)
    except Exception as e:  # noqa: BLE001 — record and keep going
        rec["error"] = type(e).__name__
        rec["outcome"] = classify(rec)
        return rec
    rec["seconds"] = secs
    done = next((e for e in events if e.get("type") == "done"), None)
    err = next((e for e in events if e.get("type") == "error"), None)
    if not done:
        rec["error"] = str((err or {}).get("error") or "没有 done 事件")[:200]
        rec["outcome"] = classify(rec)
        return rec
    keys = ((done.get("anchor") or {}).get("ontology") or {}).get("keys") or []
    rec["anchored"] = keys == [graph] and not (done.get("anchor") or {}).get("fallback")
    rec["status"] = (done.get("answer_status") or {}).get("state")
    rec["narrative"] = str(done.get("narrative") or "")[:600]
    prim = primary_result(done.get("results"))
    if prim:
        rec["sql"] = prim.get("sql") or ""
        rec["has_rows"] = True
        values = first_row_values(prim.get("data"))
        rec["value"] = values[0] if len(values) == 1 else values[:4]
        rec["correct"] = not item.get("refuse") and judge(item, gold, values)
    elif done.get("results"):
        rec["sql"] = done["results"][0].get("sql") or ""
    if rec["sql"]:
        code, chk = svc.post("/api/ont/check", {"sql": rec["sql"], "graphs": [graph]})
        if code == 200:
            rec["check_ok"] = chk.get("ok")
            rec["tables"] = chk.get("tables") or []
            rec["joins"] = [{"left": j["left"], "right": j["right"],
                             "relation": (j.get("relation") or None) and str(j["relation"])} for j in chk.get("joins") or []]
    rec["outcome"] = classify(rec)
    if item.get("refuse"):
        rec["correct"] = rec["outcome"] == "right_refusal"
    return rec


def reference_answers(db, items):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        out = {}
        for it in items:
            if it.get("refuse"):
                out[it["id"]] = "应拒答"
                continue
            row = con.execute(it["gold_sql"]).fetchone()
            out[it["id"]] = row[0] if row else None
        return out
    finally:
        con.close()


# ── report ────────────────────────────────────────────────────────────────────

CQ_CN = {"answerable": "可回答", "partial": "部分支持", "unanswerable": "不可回答", None: "—"}
STEPS = [("半自动构建", "模型提议对象与关系，系统用真实数据裁决"), ("确定性验收", "结构、证据契约、定义质量、验收问题"),
         ("人工评审", "证据不足或有争议的关系由人通过或否决"), ("深度问数", "只用这张图谱回答，缓存旁路"),
         ("独立判分", "参考答案在只读库上当场计算")]


def render_html(report):
    e = html.escape
    arms = report["arms"]
    names = report["arm_names"]
    s = report["summary"]
    items = report["items"]
    runs = {}
    for r in report["records"]:
        runs.setdefault((r["arm"], r["id"]), []).append(r)
    g = report["graph"]
    rep = report.get("repeats", 1)

    def num(x):
        return f"{x:g}" if isinstance(x, (int, float)) else str(x)

    flow = "".join(f"<div class='step'><div class='no'>{i + 1}</div><div><b>{e(t)}</b><div class='sub'>{e(d)}</div></div></div>"
                   for i, (t, d) in enumerate(STEPS))
    cards = "".join(
        f"<div class='card'><div class='lab'>{e(names[a])}</div>"
        f"<div class='big'>{num(s[a]['correct'])}/{s[a]['n']}<span class='pc'>{s[a]['accuracy']:.0%}</span></div>"
        f"<div class='sub'>每题 {rep} 次，按题取平均 · 结论稳定的题 {s[a]['stable']}/{s[a]['n']}</div>"
        f"<div class='sub'>锚定所选图谱 {s[a]['anchored']}/{s[a]['runs']} 次 · 中位耗时 {s[a]['median_seconds']} 秒</div>"
        f"<div class='sub'>连接键都落在图谱关系上 {s[a]['joins_on_relations']}/{s[a]['with_joins']} 次（含连接的回答）</div>"
        + "".join(f"<div class='sub'>{e(LEVELS[lv])} {num(v['correct'])}/{v['n']}</div>" for lv, v in s[a]["levels"].items())
        + "<div class='sub'>" + e(" · ".join(f"{OUTCOME_CN[k]} {v}" for k, v in s[a]["outcomes"].items())) + "</div></div>"
        for a in arms)
    paired = ""
    if "paired" in s:
        p = s["paired"]
        paired = (f"<p class='note'>按题配对：{e(names[p['arms'][0]])} 减 {e(names[p['arms'][1]])} = {p['diff']:+.2f}，"
                  f"95% 区间 [{p['lo']:+.2f}, {p['hi']:+.2f}]（{p['n']} 题，按题有放回重抽样）。"
                  f"前者更好的题：{', '.join(p['only_first']) or '无'}；后者更好的题：{', '.join(p['only_second']) or '无'}。</p>")
    st = g["relation_status"]
    acc = g["acceptance"]
    rc = g["review_counts"]
    graph_rows = (f"<tr><td>对象 / 关系</td><td>{g['objects']} / {g['relations']}（绑定 {g['bound_tables']} 张表）</td></tr>"
                  f"<tr><td>关系状态</td><td>{e(' · '.join(f'{k} {v}' for k, v in sorted(st.items())))}"
                  "<span class='sub'>（verified 为数据核验，asserted 为人工确认，candidate 待审）</span></td></tr>"
                  f"<tr><td>确定性验收</td><td>{'无阻断问题' if acc['blocking_pass'] else '有阻断问题'}，结论 {e(str(acc['result']))}，"
                  f"待人工复核 {acc['review_queue']} 项</td></tr>"
                  f"<tr><td>评审队列</td><td>待审 {rc.get('pending', 0)} · 已通过 {rc.get('approved', 0)} · 已否决 {rc.get('rejected', 0)}"
                  f" · 语义存疑 {rc.get('disputed', 0)}</td></tr>"
                  f"<tr><td>人工评审动作</td><td>{len(g['human_edits'])} 条<ul>"
                  + "".join(f"<li>{'通过' if 'confirm' in str(x['op']) else '否决' if 'reject' in str(x['op']) else e(str(x['op']))} "
                            f"{e(str(x['target']).replace('rel:', ''))}：{e(str(x['reason']))}（{e(str(x['reviewer']))}）</li>"
                            for x in g["human_edits"])
                  + "</ul></td></tr>"
                  f"<tr><td>题目所需的表已绑定</td><td>{sum(g['question_tables_bound'].values())}/{len(g['question_tables_bound'])}</td></tr>"
                  f"<tr><td>题集作为验收问题的结构核验</td><td>"
                  + e(" · ".join(f"{CQ_CN.get(k, k)} {v}" for k, v in (acc['cq_counts'] or {}).items()))
                  + "</td></tr>")
    head = "".join(f"<th>{e(names[a])}</th>" for a in arms)
    body = ""
    for it in items:
        cells = ""
        for a in arms:
            rs = runs.get((a, it["id"])) or []
            if not rs:
                cells += "<td>—</td>"
                continue
            k = sum(r["correct"] for r in rs)
            r = next((x for x in rs if not x["correct"]), rs[0]) if k < len(rs) else rs[0]
            cls = "ok" if k == len(rs) else "bad" if k == 0 else "mid"
            val = r["value"] if not isinstance(r["value"], list) else " / ".join(map(str, r["value"]))
            joins = "；".join(f"{j['left']}={j['right']}" + (f"（{j['relation']}）" if j["relation"] else "（图谱中无此关系）")
                             for j in r["joins"])
            cells += (f"<td class='{cls}'><b>{k}/{len(rs)} 答对</b>" + ("" if k == len(rs) else f" · {e(OUTCOME_CN[r['outcome']])}")
                      + f"<br>得到：{e(str(val)) if r['has_rows'] else e(r['narrative'][:60] or '—')}"
                      f"<br><span class='sub'>{r['seconds']} 秒" + (f" · 连接：{e(joins)}" if joins else "")
                      + f"</span><details><summary>SQL</summary><pre>{e(r['sql'] or '（无）')}</pre></details></td>")
        body += (f"<tr><td>{e(it['id'])}<br><span class='tag'>{e(LEVELS[it['level']])}</span></td><td>{e(it['q'])}</td>"
                 f"<td>{e(num(report['gold'][it['id']]))}</td><td>{e(CQ_CN.get(g['cq_verdicts'].get(it['id']), '—'))}</td>{cells}</tr>")
    findings = "".join(f"<li>{e(x)}</li>" for x in report.get("findings") or [])
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>构建-问数-评测 验证报告</title>
<style>
body{{font-family:-apple-system,"PingFang SC","Helvetica Neue",sans-serif;background:#F7F8FC;color:#1f2329;margin:0;padding:28px 36px}}
h1{{font-size:24px;margin:0 0 4px}} h2{{font-size:18px;margin:28px 0 10px;color:#4A5FF3}}
.meta{{color:#646a73;font-size:13px}} .cards,.flow{{display:flex;gap:14px;flex-wrap:wrap}}
.card{{background:#fff;border-radius:8px;padding:16px 20px;min-width:300px;flex:1;box-shadow:0 1px 3px rgba(0,0,0,.06)}}
.step{{background:#fff;border-radius:8px;padding:12px 14px;flex:1;min-width:180px;display:flex;gap:10px;align-items:flex-start;box-shadow:0 1px 3px rgba(0,0,0,.06)}}
.no{{background:#4A5FF3;color:#fff;border-radius:50%;width:26px;height:26px;display:flex;align-items:center;justify-content:center;font-weight:600;flex:none}}
.lab{{font-size:14px;color:#646a73}} .big{{font-size:32px;font-weight:600;color:#4A5FF3;margin:6px 0}} .pc{{font-size:16px;margin-left:10px;color:#646a73}}
.sub{{font-size:12px;color:#8f959e;line-height:1.7}} table{{border-collapse:collapse;background:#fff;width:100%;font-size:13px}}
td,th{{border:1px solid #e5e6eb;padding:8px 10px;vertical-align:top;text-align:left}} th{{background:#f2f3f8}}
td.ok b{{color:#1a7f37}} td.bad b{{color:#c9302c}} td.mid b{{color:#b26a00}} pre{{white-space:pre-wrap;font-size:12px;margin:4px 0;color:#333}}
.tag{{display:inline-block;font-size:11px;background:#eef0fe;color:#4A5FF3;border-radius:4px;padding:1px 6px}}
.qt td:nth-child(4),.qt th:nth-child(4){{white-space:nowrap}} .qt td{{word-break:break-all}}
.note,li{{font-size:13px;color:#3d4148;line-height:1.8}} .kv td:first-child{{width:220px;color:#646a73}} ul{{margin:4px 0;padding-left:18px}}
</style></head><body>
<h1>半自动构建本体 → 深度问数 → 评测：验证报告</h1>
<div class="meta">{e(report['ts'])} · 服务 {e(report['url'])} · 题集 {e(report['set_version'])}（{len(items)} 题，未用于构建） · 运行时 {e(report.get('runtime') or '')}</div>
<h2>验证流程</h2><div class="flow">{flow}</div>
<h2>一、被验证的图谱</h2><table class="kv">{graph_rows}</table>
<h2>二、问数正确率</h2><div class="cards">{cards}</div>{paired}
<p class="note">判分：参考答案由题集中的 SQL 在只读库上当场计算，不取自被测服务；回答的首个结果首行与参考一致（数值按相对容差，文本按等值或包含）记为答对。能回答的题被拒答时单独计数，不算答错也不算答对。库里没有数据的题，拒答算答对，给出结果算答错。题目少，正确率只用于本次比较，不代表一般水平。</p>
{('<h2>三、发现</h2><ul>' + findings + '</ul>') if findings else ''}
<h2>{'四' if findings else '三'}、逐题结果</h2><table class="qt"><colgroup><col style="width:64px"><col style="width:220px"><col style="width:130px"><col style="width:86px"></colgroup><tr><th>题号</th><th>问题</th><th>参考答案</th><th>结构核验</th>{head}</tr>{body}</table>
</body></html>"""


def findings_of(report):
    """Plain observations derived from the numbers; no judgement beyond what the data shows."""
    out = []
    s, g, arms = report["summary"], report["graph"], report["arms"]
    built = arms[0]
    sc = question_scores(report["records"], built)
    cq = g["cq_verdicts"]
    partial = [q for q, v in cq.items() if v == "partial" and sc.get(q, 0) == 1]
    unans = [q for q, v in cq.items() if v == "unanswerable" and sc.get(q, 0) == 1]
    if partial:
        out.append(f"结构核验判为「部分支持」、深度问数每次都答对的题 {len(partial)} 道（{', '.join(partial)}）："
                   "这些题只识别出一个对象，结构核验在没有期望对象清单时不下结论，属于保守判断。")
    if unans:
        out.append(f"结构核验判为「不可回答」、深度问数每次都答对的题 {len(unans)} 道（{', '.join(unans)}）："
                   "结构核验按对象中文名和别名做字面匹配，问句里的说法（如「退货记录」「检验记录」）没有对上；"
                   "补充业务别名可以让验收结论与实际能力一致。")
    for a in arms:
        ref = s[a]["outcomes"].get("refused", 0)
        if ref:
            ids = sorted({r["id"] for r in report["records"] if r["arm"] == a and r["outcome"] == "refused"})
            out.append(f"{report['arm_names'][a]} 有 {ref} 次拒答（{', '.join(ids)}）：系统生成的查询未通过口径核对，"
                       "按设计不给出数值，而不是给出错误答案。")
        invented = sorted({r["id"] for r in report["records"] if r["arm"] == a and r["outcome"] == "answered_without_data"})
        if invented:
            out.append(f"{report['arm_names'][a]} 在库里没有数据的题上仍给出了结果（{', '.join(invented)}），需要检查用了哪些列代替。")
        wrong = s[a]["outcomes"].get("wrong_value", 0)
        if wrong:
            ids = sorted({r["id"] for r in report["records"] if r["arm"] == a and r["outcome"] == "wrong_value"})
            out.append(f"{report['arm_names'][a]} 有 {wrong} 次给出了与参考不一致的数值（{', '.join(ids)}），见逐题结果里的 SQL。")
    unstable = [q for q, v in sc.items() if 0 < v < 1]
    if unstable:
        out.append(f"新建图谱上有 {len(unstable)} 道题多次运行结论不一致（{', '.join(unstable)}）。")
    if s[built]["with_joins"]:
        out.append(f"新建图谱上需要连接的回答 {s[built]['with_joins']} 次，连接键全部落在图谱关系上的 "
                   f"{s[built]['joins_on_relations']} 次。")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True)
    ap.add_argument("--graph", required=True, help="the semi-automatically built graph to verify")
    ap.add_argument("--reference-graph", default="demo", help="comparison arm; empty string to skip")
    ap.add_argument("--set", type=Path, default=ROOT / "benchmark/build_qa_set.json")
    ap.add_argument("--db", type=Path, default=ROOT / "examples/demo_metrics.db")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--only", help="comma-separated question ids")
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--repeats", type=int, default=1, help="runs per question and arm (1-5)")
    ap.add_argument("--note", action="append", default=[], help="extra finding to print in the report (repeatable)")
    args = ap.parse_args(argv)

    data = json.loads(args.set.read_text(encoding="utf-8"))
    items = data["items"]
    if args.only:
        keep = set(args.only.split(","))
        items = [it for it in items if it["id"] in keep]
    args.out.mkdir(parents=True, exist_ok=True)
    svc = Service(args.url)
    gold = reference_answers(args.db, items)
    graphs = {g["id"]: g["name"] for g in svc.get("/api/graphs")}
    arms = [args.graph] + ([args.reference_graph] if args.reference_graph else [])
    for a in arms:
        if a not in graphs:
            raise SystemExit(f"图谱不存在:{a}")
    names = {args.graph: f"新建图谱 · {graphs[args.graph]}"}
    if args.reference_graph:
        names[args.reference_graph] = f"参考本体 · {graphs[args.reference_graph]}"
    print(f"[1/3] 图谱检查 {args.graph}", flush=True)
    profile = graph_profile(svc, args.graph, items)
    runtime = svc.get("/api/sysinfo").get("current_driver")
    print(f"      对象 {profile['objects']} · 关系 {profile['relations']} {profile['relation_status']} · "
          f"题目表已绑定 {sum(profile['question_tables_bound'].values())}/{len(profile['question_tables_bound'])}", flush=True)
    records = []
    repeats = max(1, min(args.repeats, 5))
    print(f"[2/3] 深度问数 {len(items)} 题 × {len(arms)} 组 × {repeats} 次", flush=True)
    for k in range(repeats):
        for it in items:
            for a in arms:
                rec = run_question(svc, it, gold[it["id"]], a, a, args.timeout)
                rec["rep"] = k + 1
                records.append(rec)
                print(f"      第{k + 1}轮 {it['id']:>4} {a:<14} {OUTCOME_CN[rec['outcome']]:<10} 参考={gold[it['id']]} "
                      f"得到={rec['value']} {rec['seconds']}s", flush=True)
                with (args.out / "records.jsonl").open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print("[3/3] 汇总", flush=True)
    summary = summarize(records, items, arms)
    report = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "url": args.url, "set_version": data.get("version"),
              "runtime": runtime, "arms": arms, "arm_names": names, "graph": profile, "gold": gold,
              "items": items, "records": records, "summary": summary, "repeats": repeats}
    report["findings"] = findings_of(report) + list(args.note)
    (args.out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    (args.out / "report.html").write_text(render_html(report), encoding="utf-8")
    for a in arms:
        print(f"      {names[a]}: {summary[a]['correct']}/{summary[a]['n']} · {summary[a]['outcomes']}", flush=True)
    for f in report["findings"]:
        print("      · " + f, flush=True)
    if "paired" in summary:
        p = summary["paired"]
        print(f"      配对差 {p['diff']:+.2f} [{p['lo']:+.2f}, {p['hi']:+.2f}]", flush=True)
    print(json.dumps({"report": str(args.out / "report.html")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
