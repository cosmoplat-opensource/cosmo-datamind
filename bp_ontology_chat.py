#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本体对话接口(DR-259):会话记录、智能体选择和流式回答。"""
import json
import logging
import os
import re
import time
import uuid
from types import SimpleNamespace
from typing import Any

from flask import Blueprint, jsonify, request

import agent_data
import build_cleaning
import database_scope
import ir_shape
import llm_json
import metric_options
import question_text
from srv_context import _WRITE_LOCK, UPLOAD_DB, WORK, _atomic_bytes, confine
from srv_engine import _apply_engine_cfg, _drv_order, runtime_cached
from srv_graph_edits import _rels, load_ir_edited
from graph_view import _safe_fname
from srv_graph_store import _bad_gkey
from srv_state import _for_write, _load_json, _public_error

bp_ontology_chat = Blueprint("ontology_chat", __name__)
_LOG = logging.getLogger("datamind")
_host: Any = SimpleNamespace()          # 主应用传入的函数,见 configure_ontology_chat


def configure_ontology_chat(**deps):
    """由主应用注入;各函数在调用时才按名字取,启动后被替换的也取到新的。"""
    vars(_host).update(deps)


@bp_ontology_chat.get("/api/ont/runtimes")
def ont_runtimes():
    try:
        from agent_runtime import available
        av = available()
        # 没设 CLAW_DRIVER、只配了 OpenAI 兼容端点的部署实际用的是 openai:显示实际会被调用的引擎,
        # 而不是默认值 hermes 加一句「未就绪」
        import srv_engine
        cur = srv_engine.effective_driver(av)
        # current 只是回显 CLAW_DRIVER,不代表它真的注册了。配错时(如把 CLAW_DRIVER 设成
        # openai 却漏配端点)界面会显示「当前:openai」而实际不工作 —— 必须如实标注。
        # 显式配置的引擎没注册而回退到了别的引擎时,同样要提示:否则配错会被回退悄悄掩盖。
        configured = (os.environ.get("CLAW_DRIVER") or "").strip()
        wrong = cur if cur not in av else (configured if configured and configured not in av else "")
        return jsonify({"runtimes": av, "current": cur, "current_ready": cur in av, "configured": configured,
                        "hint": ("" if not wrong else
                                 "CLAW_DRIVER=%s 未注册;当前可用:%s。"
                                 "接 OpenAI 兼容端点需同时配 DATAMIND_LLM_BASE 与 DATAMIND_LLM_KEY。"
                                 % (wrong, "、".join(av) or "无"))})
    except Exception as e: return jsonify({"error": _public_error(e, "无法读取问数引擎状态")}), 500


# _atomic_json / _atomic_text 已收敛到 srv_context(见文件头 import)
CHATS_F = os.path.join(WORK, "ont_chats.json")


def _chats():
    v = _load_json(CHATS_F)
    return v if isinstance(v, dict) else {}


def _chats_for_write():
    return _for_write(CHATS_F, "本体对话记录", dict, _chats)


def _chats_w(d):
    _host.atomic_json(CHATS_F, d)


@bp_ontology_chat.get("/api/ont/chats")
def ont_chats():
    key = (request.args.get("graph") or "").strip()
    if key and _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    rows = [{"id": k, "title": v.get("title", ""), "n": len(v.get("messages", [])),
             "graph": v.get("graph") or "demo"} for k, v in _chats().items()]
    if _host.active_source():
        rows = [row for row in rows if database_scope.same_path(
            _host.source_graph_path(load_ir_edited(row['graph']) or {}), _host.active_db())]
    return jsonify([row for row in rows if not key or row["graph"] == key])


@bp_ontology_chat.post("/api/ont/chats/new")
def ont_chats_new():
    key = str((request.json or {}).get("graph") or _host.active_graph_key()).strip()
    if _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    cid = "c" + uuid.uuid4().hex[:10]
    with _WRITE_LOCK:
        d = _chats_for_write(); d[cid] = {"title": "", "messages": [], "graph": key}; _chats_w(d)
    return jsonify({"id": cid, "graph": key})


@bp_ontology_chat.post("/api/ont/chat")
def ont_chat():
    """原生对话式本体完善:agent_runtime(hermes/claude-code)+ 本体上下文;编辑建议以 op JSON 返回由前端确认执行"""
    body = request.json or {}
    cid, msg, key = body.get("id", ""), (body.get("message") or "").strip(), body.get("graph") or _host.active_graph_key()
    return _ontology_reply(cid, msg, key)


_CHAT_OBJECTS = 60
_CHAT_QUERY_SECS = 120                 # 用时超过它就不再查询,直接作答
_CHAT_SECS = 270


def _chat_mentions(ir, text):
    """文字里提到的对象,按图谱中的顺序。"""
    said, names = question_text.squeeze(question_text.canonical(text)), metric_options.Names(ir, question_text.is_english(text))
    def _mentioned(o):
        table = ir_shape.single_table(o)
        words = [*ir_shape.name_variants(o), o.get("id"), *(names.table_words(table) if table else [])]
        return any(question_text.term(question_text.squeeze(str(w))).search(said) for w in words if w and len(str(w)) >= 2)
    return [o for o in ir.get("objects", []) if isinstance(o, dict) and _mentioned(o)]


def _chat_scope(ir, text):
    """本体对话给模型看的对象和关系。对话里提到的对象排在最前,并附上它们的关系;放不下时写明总数,
    否则模型会把没列出的对象当成不存在。"""
    objects = [o for o in ir.get("objects", []) if isinstance(o, dict)]
    hit = _chat_mentions(ir, text)
    keys = {str(o.get("id") or o.get("name")) for o in hit}
    label = {str(o.get("id") or o.get("name")): o.get("cn") or o.get("name") or o.get("id") for o in objects}
    rels, a, b = _rels(ir)
    lines = [f'{label.get(str(r.get(a)), r.get(a))} --{r.get("verb") or "关联"}({r.get("status") or "candidate"})--> {label.get(str(r.get(b)), r.get(b))}'
             for r in rels if {str(r.get(a)), str(r.get(b))} & keys]
    def _line(o):
        al = "、".join(o.get("aliases") or [])
        return f'{o.get("cn") or o.get("name")}({o.get("id")}{"|别称:" + al if al else ""})'
    shown = [*hit, *(o for o in objects if o not in hit)][:_CHAT_OBJECTS]
    rest = len(objects) - len(shown)
    note = f"\n(共 {len(objects)} 个对象,另有 {rest} 个没有列出。问到没有列出的对象时说明清单不完整,不要说它不存在。)" if rest else ""
    return "; ".join(map(_line, shown)) + note, lines[:40]


def _agent_schema(ir, tables):
    """给模型写查询用的表、列和关联键。"""
    by_table = {ir_shape.single_table(o): o for o in ir.get("objects", []) if isinstance(o, dict)}
    lines = []
    for table in tables:
        o = by_table.get(table)
        cols = ", ".join(a["col"] + (f"({a['cn']})" if a.get("cn") and a["cn"] != a["col"] else "")
                         for a in ((o or {}).get("attrs") or [])[:30] if isinstance(a, dict) and a.get("col"))
        if cols:
            lines.append(f"表 {table}({o.get('cn') or o.get('name') or table}): {cols}")  # type: ignore[union-attr]
    return "\n".join(lines + _host.join_hints(ir, tables)) if lines else ""


def _agent_runner(ir):
    """本体对话和诊断的查询执行器:只读,限于本体内的表,连接与重复计数按问数的规则核对,数据质量阻断同样生效。"""
    def allowed(sql):
        ok, why = _host.qa_validate_sql(sql, ir, strict=True)
        if ok:
            why = _host.governance().blocking(sql=sql, checks=[], upload=UPLOAD_DB, required=[])
        return ok and not why, why or ""
    return _host.probe_runner(build_cleaning.rules_by_table(ir), scope=allowed)


def _ontology_reply(cid, msg, key):
    if not msg: return jsonify({"error": "empty"}), 400
    if _bad_gkey(key): return jsonify({"error": "非法图谱键"}), 400
    ir = load_ir_edited(key)
    if not ir: return jsonify({"error": "图谱不存在"}), 404
    d = _chats()
    sid = cid or "c_default"
    if sid in d and (d[sid].get("graph") or "demo") != key:
        return jsonify({"error": "会话所属图谱与当前图谱不一致，请新建会话"}), 409
    existed = sid in d                     # 本轮开始时会话已存在:期间被删除就不再写回
    sess = d.setdefault(sid, {"title": "", "messages": [], "graph": key})
    sess["graph"] = key
    about = " ".join([msg, *(str(m.get("text") or "")[:400] for m in sess["messages"][-2:])])
    objs, rels = _chat_scope(ir, about)
    # 图谱属于另一个数据源时不提供取数:同名表的内容可能不同
    same = database_scope.same_path(_host.source_graph_path(ir), _host.active_db())
    schema = _agent_schema(ir, [t for t in map(ir_shape.single_table, _chat_mentions(ir, about)[:6]) if t]) if same else ""
    ask = (f"\n\n可查询的表:\n{schema}\n回答需要实际数据时(如数量、金额、取值、日期范围),先只输出一个 JSON,不要其他文字:{agent_data.ASK_RULE}"
           "\n只问定义、关系或要求修改本体时不用查询。") if schema else ""
    prompt = f"""你是本体治理助手。当前图谱[{key}]对象: {objs}
相关关系(括号内为状态): {"; ".join(rels) or "无"}
历史: {json.dumps(sess["messages"][-4:], ensure_ascii=False)[-800:]}
用户: {msg}

可用编辑算子(仅这些,不得杜撰):
  rename        改中文名          params: {{"cn": "新名"}}
  set_alias     设业务别名(重要)   params: {{"aliases": "别名1,别名2"}}
  confirm       确认候选对象       params: {{}}
  verb          改关系动词         target: "rel:<源>-><目标>", params: {{"verb": "动词"}}
  add_relation  新增关系          target: "rel:<源>-><目标>", params: {{"verb": "动词"}}
  remove_object / remove_relation  删除(不可逆,需谨慎)

规范:人工确认只产生 asserted,**永不指定 verified**(verified 只能由数据裁决产生)。
若业务用语与对象中文名不同(如业务说「产量」而对象叫「生产日汇总」),优先建议 set_alias。

若用户要求修改本体,回答末尾附一行 EDIT_OP:{{"op":"...","target":"obj:<id>","params":{{...}},"reason":"改动依据"}} 供人确认后执行;
否则直接用提问的语言回答(只依据给出的对象、关系和查询结果,不编造)。引用数据时写明统计范围。{ask}"""
    reply, t0 = None, time.monotonic()
    found: list = []
    runner = _agent_runner(ir)
    try:
        from agent_runtime import available
        for drv in _drv_order():
            if drv not in available(): continue
            for rnd in range(agent_data.MAX_ROUNDS + 1):
                last = rnd == agent_data.MAX_ROUNDS or time.monotonic() - t0 > _CHAT_QUERY_SECS
                ok, r = runtime_cached(drv).run_turn(cid or "c_default", prompt + agent_data.render(found, last), timeout=120)   # 缓存实例→多轮续接
                wanted = agent_data.requested(llm_json.extract(r)) if ok and r else []
                if not wanted or not schema:
                    break
                r = "(没有得到结论,请换个问法或缩小范围再试)"
                if last:
                    break
                agent_data.run(wanted, runner, found)
            if ok and r: reply = r.strip(); break
    except Exception as e:
        _LOG.warning("本体对话引擎调用失败:%s", type(e).__name__)
        reply = "(引擎异常,请稍后重试)"           # 异常详情只记日志,不回给前端
    reply = reply or "(引擎离线)"
    op = None
    m = re.search(r"EDIT_OP:(\{.*\})", reply, re.S)
    if m:
        try: op = json.loads(m.group(1))
        except Exception: pass
    # 模型作答期间同一会话可能已追加了别的轮次或被删除:写回时重读最新状态,只追加本轮的两条消息;
    # 已删除的会话不复活。整体覆盖会丢掉并发轮次的问答。
    with _WRITE_LOCK:
        cur = _chats_for_write()
        if existed and sid not in cur:
            return jsonify({"reply": reply, "suggested_op": op, "queries": found, "discarded": "会话已删除,本轮未保存"})
        latest = cur.setdefault(sid, {"title": "", "messages": [], "graph": key})
        latest["graph"] = key
        latest["messages"] = list(latest.get("messages") or []) + [{"role": "user", "text": msg}, {"role": "ai", "text": reply}]
        latest["title"] = latest.get("title") or msg[:24]
        _chats_w(cur)
    return jsonify({"reply": reply, "suggested_op": op, "queries": found})


@bp_ontology_chat.post("/api/ont/chat/stream")
def ont_chat_stream():
    """SSE 流式对话:阶段事件 + 最终回复(引擎仍阻塞,流式透出状态)"""
    body = request.json or {}
    cid, msg, key = body.get("id", ""), (body.get("message") or "").strip(), body.get("graph") or _host.active_graph_key()
    atts = body.get("attachments") or []
    from flask import Response, stream_with_context
    def gen():
        yield 'data: {"type":"status","text":"加载本体上下文…"}\n\n'
        att_note = ""
        updir = os.path.join(WORK, "chat_uploads"); os.makedirs(updir, exist_ok=True)
        for a in atts[:5]:
            try:
                import base64
                # 先按字符白名单洗一遍(去掉分隔符),再 _safe_fname 挡住 ".."/隐藏文件这类
                # 白名单洗不掉的形态,最后 _confined 保证落点仍在 chat_uploads 内。
                fn = _safe_fname(re.sub(r"[^\w.\-一-鿿]", "_", a.get("name", "f"))[:60])
                raw = base64.b64decode(a.get("b64", ""))
                _atomic_bytes(confine(updir, fn), raw)
                txt = ""
                if fn.lower().endswith((".txt", ".md", ".csv", ".json", ".sql")):
                    txt = raw.decode("utf-8", "replace")[:2000]
                att_note += f"\n[附件 {fn}]{(':' + txt) if txt else '(二进制已存档)'}"
            except Exception: pass
        if att_note: yield 'data: {"type":"status","text":"附件已解析入上下文"}\n\n'
        yield 'data: {"type":"status","text":"智能引擎分析中…"}\n\n'
        def run(_emit):
            response = _host.app.make_response(_ontology_reply(cid, msg + att_note, key))
            return response.get_json()

        for event in _host.worker_events(run, _CHAT_SECS, 8):
            if event[0] == "tick":
                yield _host.sse_event({"type": "status", "text": f"引擎运行中 {int(event[1])}s…"})
                continue
            _, result, error, timed_out = event
            if error or timed_out:
                result = {"error": "本体对话超时，请稍后重试" if timed_out else "本体对话失败，请稍后重试"}
            yield _host.sse_event({"type": "done", **result})
    return Response(stream_with_context(gen()), mimetype="text/event-stream")


@bp_ontology_chat.post("/api/ont/runtime")
def ont_runtime_set():
    name = (request.json or {}).get("name", "")
    try:
        from agent_runtime import available
        if name not in available(): return jsonify({"error": "无此运行时", "available": available()}), 400
    except Exception as e: return jsonify({"error": _public_error(e, "无法读取问数引擎状态")}), 500
    # 与「引擎设置」走同一份配置:写入配置文件、再由它设环境变量并清运行时实例缓存。
    # 原先只改本进程的环境变量:重启即丢,其余工作进程不知道,已缓存的旧运行时实例也照用。
    import srv_engine
    try:
        # 读-改-写在配置文件锁内完成,与「引擎设置」并发保存时不丢更新
        cfg = srv_engine._ENGINE_STORE.update(lambda current: {**(current or {}), "driver": name})
    except Exception as e:                                      # noqa: BLE001
        return jsonify({"error": _public_error(e, "引擎配置无法保存，运行时未切换")}), 503
    _apply_engine_cfg(cfg)
    return jsonify({"ok": True, "current": name})


@bp_ontology_chat.get("/api/ont/chats/<cid>")
def ont_chat_get(cid):
    d = _chats().get(cid)
    return jsonify(d) if d else (jsonify({"error": "无此会话"}), 404)


@bp_ontology_chat.post("/api/ont/chats/delete")
def ont_chat_del():
    cid = (request.json or {}).get("id", "")
    with _WRITE_LOCK:
        d = _chats_for_write()
        if cid in d:
            d.pop(cid); _chats_w(d); return jsonify({"ok": True})
    return jsonify({"error": "无此会话"}), 404
