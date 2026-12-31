#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""引擎设置 blueprint(DR-017 路由)—— IR-011 首个拆出的路由簇。

前置已就绪:引擎配置层与运行时缓存在 [[srv_engine]]、基础路径/原语在 [[srv_context]],
故本模块只含**路由**,不含跨簇共享状态——server 与本 blueprint 都从共享层 import,无循环依赖。

路由(5):GET/POST /api/engine/config、POST /api/engine/llm/test、
        POST /api/engine/llm/models、POST /api/engine/test
"""
import importlib
import json
import logging
import os
import time
import urllib.error
import urllib.request
import uuid

from flask import Blueprint, jsonify, request

import openai_runtime
from srv_engine import (ENGINE_HERMES_PROVIDERS, ENGINE_KEY_VARS, ENGINE_MODEL_OPTS,
                        ENGINE_TASKS, LLM_ENV, LLM_PRESETS, _ENV_LOCKED_AT_BOOT,
                        _apply_engine_cfg, _load_engine_cfg, _looks_like_error,
                        _mask_in_text, _mask_key, _save_engine_cfg, effective_driver,
                        same_endpoint, unused_key_reason)
from store import StoreCorruptError

_LOG = logging.getLogger(__name__)

bp_engine = Blueprint("engine", __name__)

@bp_engine.get("/api/engine/config")
def engine_config_get():
    # 副作用导入:serve_claw 在 import 时把 openclaw 注册进运行时表。用 import_module 表达
    # "只为副作用",既不留未使用绑定(静态检查干净),也让意图对读者显式。
    try: importlib.import_module("serve_claw")
    except Exception: pass
    import agent_runtime
    from agent_runtime import available
    cfg = _load_engine_cfg()
    keys = cfg.get("keys") or {}
    return jsonify({
        "driver": os.environ.get("CLAW_DRIVER") or "hermes",
        # 实际会被调用的引擎:没设 CLAW_DRIVER、只配了兼容端点时是 openai,而不是默认回显的 hermes
        "effective_driver": effective_driver(available()),
        "runtimes": available(),
        "models": {"claude-code": os.environ.get("CLAUDE_MODEL") or getattr(agent_runtime, "CLAUDE_MODEL", ""),
                   "hermes": os.environ.get("HERMES_MODEL", ""),
                   "openclaw": os.environ.get("OPENCLAW_MODEL", "")},
        "hermes_provider": os.environ.get("HERMES_PROVIDER", ""),
        "model_options": ENGINE_MODEL_OPTS, "hermes_providers": ENGINE_HERMES_PROVIDERS,
        "task_models": {t: (cfg.get("task_models") or {}).get(t, "") for t in ENGINE_TASKS},
        "keys": {v: _mask_key(os.environ.get(v) or keys.get(v, "")) for v in ENGINE_KEY_VARS},
        "locked_keys": [v for v in ENGINE_KEY_VARS if v in _ENV_LOCKED_AT_BOOT],
        "llm": {
            "base": os.environ.get(LLM_ENV["base"], ""),
            "key": _mask_key(os.environ.get(LLM_ENV["key"], "")),
            "key_set": bool(os.environ.get(LLM_ENV["key"])),
            "model": os.environ.get(LLM_ENV["model"], ""),
            "timeout": os.environ.get(LLM_ENV["timeout"], ""),
            "max_tokens": os.environ.get(LLM_ENV["max_tokens"], ""),
            "ready": "openai" in available(),
            # 保存过 Key 却没在用(端点对不上等)时的原因,界面据此提示;正常为空串
            "key_unused_reason": unused_key_reason(cfg),
            "env_locked": [f for f, v in LLM_ENV.items() if v in _ENV_LOCKED_AT_BOOT],
        },
        "llm_presets": LLM_PRESETS})

@bp_engine.post("/api/engine/config")
def engine_config_set():
    """部分更新:driver / 各运行时模型 / hermes provider / API keys(空串=清除)。持久化+即时生效。"""
    from agent_runtime import available
    body = request.json
    if not isinstance(body, dict):
        return jsonify({"error": "配置必须为 JSON 对象"}), 400
    cfg = _load_engine_cfg()
    changed_keys = []
    if "driver" in body:
        if body["driver"] not in available():
            return jsonify({"error": f"无此运行时: {body['driver']}", "available": available()}), 400
        cfg["driver"] = body["driver"]
    for k in ("claude_model", "hermes_model", "hermes_provider"):
        if k in body: cfg[k] = str(body[k]).strip()[:80]
    if isinstance(body.get("task_models"), dict):        # B4 按任务选模(空串=清除该任务覆盖)
        tm = cfg.setdefault("task_models", {})
        for t, v in body["task_models"].items():
            if t not in ENGINE_TASKS: return jsonify({"error": f"未知任务: {t}", "tasks": ENGINE_TASKS}), 400
            v = str(v or "").strip()[:80]
            if v: tm[t] = v
            else: tm.pop(t, None)
    if isinstance(body.get("llm"), dict):                # OpenAI 兼容端点
        lm = cfg.setdefault("llm", {})
        patch = body["llm"]
        previous = str(lm.get("base") or "").strip()
        active = os.environ.get(LLM_ENV["base"], "").strip()
        for fld, var in LLM_ENV.items():
            if fld not in patch: continue
            raw = patch[fld]
            if fld in ("base", "key", "model") and raw is not None and not isinstance(raw, str):
                return jsonify({"error": f"{fld} 须为字符串"}), 400
            v = "" if raw is None else str(raw).strip()
            if fld in ("timeout", "max_tokens") and v:
                if len(v) > 400 or not v.isascii() or not v.isdecimal() or int(v) <= 0:
                    return jsonify({"error": f"{fld} 需为正整数"}), 400
            if fld == "base" and v and not v.lower().startswith(("http://", "https://")):
                return jsonify({"error": "端点地址须以 http:// 或 https:// 开头"}), 400
            if len(v) > 400:
                return jsonify({"error": f"{fld} 不能超过 400 个字符"}), 400
            if v and var in _ENV_LOCKED_AT_BOOT and v != os.environ.get(var):
                return jsonify({"error": f"{fld} 已由部署环境指定，无法在此修改"}), 400
            if v: lm[fld] = v
            else:
                lm.pop(fld, None)
        # 地址和密钥属于同一配置。切换服务时不得沿用旧地址的密钥。
        locked = LLM_ENV["base"] in _ENV_LOCKED_AT_BOOT
        base = active if locked else lm.get("base", "")
        if base and LLM_ENV["key"] in _ENV_LOCKED_AT_BOOT and not same_endpoint(base, active):
            return jsonify({"error": "请在部署环境中同时设置端点地址和 API Key"}), 400
        if locked and lm.get("key") and not lm.get("base"):
            # 端点由部署环境指定而文件里没有端点:旧版本只存了 Key(它属于部署环境的端点),
            # 或界面把端点留空了。把端点一并写进文件;但原先绑定在别的端点上的 Key 不能转给这个端点
            if "key" in patch or not previous or same_endpoint(previous, active):
                lm["base"], previous = active, previous or active
            else:
                lm.pop("key", None)
        if "base" not in patch and "key" not in patch:
            pass                                  # 只改模型、超时等:已保存的 Key 原样保留
        elif not base:
            if lm.get("key") and "key" in patch:  # 没有端点的 Key 不会被使用,不能回一个「保存成功」
                return jsonify({"error": "请先填写端点地址"}), 400
            lm.pop("key", None)                   # 端点清空:它的 Key 一并清除
        elif lm.get("key"):
            if "key" not in patch and not same_endpoint(lm.get("base"), previous):
                return jsonify({"error": "更换端点地址时须同时提供对应的 API Key"}), 400
            if "key" in patch:
                lm["base"] = base
    # 保存完整配置时切换到兼容驱动。
    _switched = ""
    if isinstance(body.get("llm"), dict) and "driver" not in body:
        _cur = cfg.get("driver") or os.environ.get("CLAW_DRIVER", "")
        _lm = cfg.get("llm") or {}
        if _lm.get("base") and _lm.get("key") and _cur != "openai":
            cfg["driver"] = "openai"; _switched = _cur or "(未设置)"
    if isinstance(body.get("keys"), dict):
        ks = cfg.setdefault("keys", {})
        for var, val in body["keys"].items():
            if var not in ENGINE_KEY_VARS: return jsonify({"error": f"不支持的 Key 变量: {var}"}), 400
            if var in _ENV_LOCKED_AT_BOOT:
                return jsonify({"error": f"{var} 已由部署环境指定，无法在此修改"}), 400
            val = str(val or "").strip()
            if len(val) > 200:
                return jsonify({"error": f"{var} 不能超过 200 个字符"}), 400
            changed_keys.append(var)
            if val: ks[var] = val
            else:
                ks.pop(var, None)
    try:
        _save_engine_cfg(cfg)
    except StoreCorruptError:
        return jsonify({"error": "引擎配置文件已损坏，为避免覆盖原有内容未保存；请联系管理员检查该文件"}), 503
    for var in changed_keys:
        os.environ.pop(var, None)
    _apply_engine_cfg(cfg)
    resp = engine_config_get()
    if _switched:
        d = resp.get_json(); d["switched_from"] = _switched
        return jsonify(d)
    return resp

def _endpoint_and_key(b):
    """解析待用的端点与 Key。

    请求未带 Key 时才沿用已保存的 Key,且只在端点就是已保存的那个时沿用(DR-096):
    已保存的 Key 属于已保存的服务商,跟着请求里的地址发往别处等于把它交给对方。
    返回 (base, key, error);error 非空时不得发起请求。"""
    saved_base = (os.environ.get(LLM_ENV["base"]) or "").strip().rstrip("/")
    base = str(b.get("base") or saved_base).strip().rstrip("/")
    key = str(b.get("key") or "").strip()
    same = bool(base) and same_endpoint(base, saved_base)
    if not key and same:
        key = os.environ.get(LLM_ENV["key"], "")
    if not base or not key:
        if base and not same and os.environ.get(LLM_ENV["key"]):
            return base, "", "该端点不是已保存的端点,请填写它的 API Key(已保存的 Key 只用于已保存的端点)"
        return base, key, "端点地址与 API Key 缺一不可"
    if not base.lower().startswith(("http://", "https://")):
        return base, key, "端点地址须以 http:// 或 https:// 开头"
    return base, key, ""


MODEL_ID_MAX = 128


def _failure(exc, what):
    """把访问端点的失败归成几类说给用户;对方返回的内容和异常原文只进服务端日志
    (可能带出内网地址、对方的报错页,甚至回显的请求头)。"""
    status = exc.code if isinstance(exc, urllib.error.HTTPError) else None
    reason = getattr(exc, "reason", None)
    if status in (401, 403):
        error = f"认证失败(HTTP {status})：请核对 API Key"
    elif status is not None and 300 <= status < 400:
        error = f"端点返回了跳转(HTTP {status})，为保护 API Key 没有跟随；请填写最终的端点地址"
    elif status is not None:
        error = f"端点返回了错误(HTTP {status})：请核对端点地址、模型名和服务状态"
    elif isinstance(exc, TimeoutError) or isinstance(reason, TimeoutError):
        error = "超时：端点在限定时间内没有答复"
    elif isinstance(exc, ValueError):          # 含 JSON 解析失败、内容超过读取上限
        error = "返回格式不符：端点返回的不是预期的 JSON，请核对端点地址"
    elif isinstance(exc, OSError):             # URLError、连接被拒、域名解析失败
        error = "地址不可达：无法连接到该端点，请核对地址和网络"
    else:
        error = "请求失败，详情见服务端日志"
    _LOG.warning("%s失败:%s(%s)", what, error, type(exc).__name__)
    _LOG.debug("%s失败详情", what, exc_info=exc)
    return {"error": error, **({} if status is None else {"status": status})}


def _bounded_timeout(value, default=60, ceiling=300):
    try:
        return max(1, min(ceiling, int(value)))
    except (TypeError, ValueError):
        return default


@bp_engine.post("/api/engine/llm/test")
def engine_llm_test():
    """用**给定的**(可未保存)端点配置跑一次最小请求,回真实延迟与真实报错。

    参考通行做法:配置面板里「测试连接」应当测的是你正在填的那份配置,
    而不是已保存的那份 —— 否则先存后测,存错了还得回滚。
    Key 留空时沿用已保存的,便于只改模型名时复测;仅限端点就是已保存的那个(DR-096)。"""
    b = request.json or {}
    base, key, _err = _endpoint_and_key(b)
    model = str(b.get("model") or os.environ.get(LLM_ENV["model"], "")).strip()
    if _err:
        return jsonify({"ok": False, "error": _err}), 400
    if not model:
        return jsonify({"ok": False, "error": "未指定模型名"}), 400
    # 额度取用户填的值(缺省 1024):写死小额度会把推理型模型卡在 finish_reason=length,
    # 正文为空,看着像「模型不可用」——实际只是测试请求自己给少了。
    _mt = b.get("max_tokens") or os.environ.get(LLM_ENV["max_tokens"]) or 1024
    try: _mt = max(64, int(_mt))
    except (TypeError, ValueError): _mt = 1024
    payload = json.dumps({"model": model, "temperature": 0, "max_tokens": _mt,
                          "messages": [{"role": "user", "content": "只回复两个字:在线"}]}).encode()
    req = urllib.request.Request(base + "/chat/completions", data=payload,
                                 headers={"Authorization": "Bearer " + key,
                                          "Content-Type": "application/json"})
    t0 = time.time()
    try:
        with openai_runtime.open_endpoint(req, timeout=_bounded_timeout(b.get("timeout") or 60)) as r:
            d = json.loads(openai_runtime.read_limited(r, openai_runtime.MAX_CHAT_BYTES))
    except Exception as e:
        return jsonify({"ok": False, "ms": int((time.time() - t0) * 1000), **_failure(e, "连接测试")})
    choices = d.get("choices") if isinstance(d, dict) else None
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    msg = choice.get("message")
    if not isinstance(msg, dict) or not isinstance(msg.get("content"), (str, type(None))):
        return jsonify({"ok": False, "error": "服务未返回预期的消息格式，请核对端点和模型。"})
    txt = (msg.get("content") or "").strip()
    finish = choice.get("finish_reason")
    reasoning = msg.get("reasoning_content")
    think = len(reasoning) if isinstance(reasoning, str) else 0
    usage = d.get("usage") if isinstance(d.get("usage"), dict) else {}
    warn = ""
    if finish == "length":
        warn = f"回复被额度截断（finish_reason=length）。本次回复上限为 {_mt} tokens，请核对服务限制后调整。"
    elif not txt:
        warn = "模型未返回正文，请检查模型配置和回复上限。"
    return jsonify({"ok": bool(txt), "ms": int((time.time() - t0) * 1000),
                    "reply": _mask_in_text(txt, key)[:80], "reasoning_chars": think,
                    "usage": {k: usage.get(k) for k in ("prompt_tokens", "completion_tokens")},
                    "finish_reason": finish, "warn": warn, **({} if txt else {"error": warn})})


@bp_engine.post("/api/engine/llm/models")
def engine_llm_models():
    """拉取端点的可用模型列表(GET {base}/models)。部分服务不提供该接口,失败即如实返回。"""
    b = request.json or {}
    base, key, _err = _endpoint_and_key(b)
    if _err:
        return jsonify({"models": [], "error": _err}), 400
    req = urllib.request.Request(base + "/models", headers={"Authorization": "Bearer " + key})
    try:
        with openai_runtime.open_endpoint(req, timeout=20) as r:
            d = json.loads(openai_runtime.read_limited(r, openai_runtime.MAX_MODELS_BYTES))
    except Exception as e:
        return jsonify({"models": [], **_failure(e, "模型列表")})
    models = d.get("data") if isinstance(d, dict) else None
    if not isinstance(models, list):
        return jsonify({"models": [], "error": "服务返回的模型列表格式无效，请手动填写模型名。"})
    # 模型名来自对方服务:只收长度合理、全是可见字符的,免得把任意长的内容原样转给页面
    ids = sorted({name for m in models if isinstance(m, dict) and isinstance(m.get("id"), str)
                  and (name := m["id"].strip()) and len(name) <= MODEL_ID_MAX and name.isprintable()})
    if models and not ids:
        return jsonify({"models": [], "error": "列表中没有有效的模型名，请手动填写。"})
    return jsonify({"models": ids[:200], "count": len(ids)})


@bp_engine.post("/api/engine/test")
def engine_test():
    """连通性测试:对指定运行时跑一条最小指令,回真实延迟或真实报错(切换前先测,best practice)。"""
    drv = (request.json or {}).get("driver", "")
    from agent_runtime import get_runtime, available
    if drv not in available(): return jsonify({"error": "无此运行时"}), 400
    t0 = time.time()
    try:
        ok, reply = get_runtime(drv).run_turn(f"tst_{uuid.uuid4().hex[:6]}", "只回复两个字:在线", timeout=60)
    except Exception as e:
        ok, reply = False, str(e)
    if ok and _looks_like_error(str(reply or "")):
        ok = False
    return jsonify({"ok": bool(ok), "seconds": round(time.time() - t0, 1),
                    "reply": str(reply or "")[:200]})

