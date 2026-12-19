#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""引擎运行时与配置共享层 —— DR-043 蓝图化前置(IR-011)。

engine 簇的**配置层是跨簇共享的**,不能直接搬进 blueprint:
`_load_engine_cfg` 既被 `/api/engine/*` 路由用,也被 deepqa 的「按任务选模」(`_task_model`)
与启动自举调用;`LLM_ENV`/`_mask_key`/`ENGINE_TASKS` 同样跨簇。若把它们塞进 bp_engine,
deepqa 就得反向 import blueprint —— 循环导入。故先抽为共享层,各方(server / 未来各 blueprint)
统一从此 import,之后 engine **路由**才能安全迁出。

含两块(均与 Flask/app 无关,故可独立测试):
  1. 运行时实例缓存与引擎优先序(`runtime_cached` / `_drv_order`);
  2. 引擎配置(常量 + 读写/应用/掩码),含「env 优先」规范。

注意 `_ENV_LOCKED_AT_BOOT` 在**本模块 import 时**快照:必须早于任何 `_apply_engine_cfg`
写 os.environ,否则分不清「运维注入」与「界面保存」(server 无模块级 env 写入,故安全)。
"""
import logging
import os
import re
import urllib.parse

import store
from runtime_settings import int_env
from srv_context import WORK

# ── 引擎回复语义(跨簇共用:deepqa / 本体 / 构建 / engine 自测都要判「这条回复其实是错误」)──
_ERR_REPLY = re.compile(r"API call failed|HTTP (?:4\d\d|5\d\d)|usage limit|rate ?limit|quota|Traceback|exceeded|无法.*(连接|执行)|Error:", re.I)


def _looks_like_error(reply):
    """引擎有时把错误文案当正文返回(ok=True 但内容是 429/超限等);识别后视为失败,交由规则降级处理。"""
    r = (reply or "").strip()
    return (not r) or (len(r) < 400 and bool(_ERR_REPLY.search(r)))

# ── 运行时实例缓存 ──
# 复用 driver 实例:get_runtime 每次返回新实例,会重置 _started/_primed,使会话式对话(稳定 cid)
# 的多轮续接失效。按 driver 缓存一份,让 hermes/claude-code 的多轮语境/续接生效。
_RT_CACHE = {}


def runtime_cached(drv):
    from agent_runtime import get_runtime
    if drv not in _RT_CACHE:
        _RT_CACHE[drv] = get_runtime(drv)
    return _RT_CACHE[drv]


def _drv_order(cands=("openai", "hermes", "claude-code", "openclaw")):
    # LLM 引擎尝试顺序遵循 CLAW_DRIVER:选中的排最前(其余按原序回退),
    # 使 /api/ont/runtime 的引擎切换对所有 LLM 流程真正生效(而非只改显示标签)。
    pin = os.environ.get("DATAMIND_PIN_DRIVER")
    if pin in cands:
        # DR-091 固定引擎:只用指定引擎,失败时同一引擎重试,不改用其他模型。
        # 评测与对比实验要求全程同一个模型;此前接口偶发失败会退到其他引擎,混入别的模型的答案
        return (pin,) * int_env("DATAMIND_PIN_RETRIES", 3)
    pref = os.environ.get("CLAW_DRIVER") or "hermes"
    if pref in cands:
        return (pref,) + tuple(d for d in cands if d != pref)
    return tuple(cands)   # 未知取值:按原序尝试,不因拼错而全盘停摆


def effective_driver(registered=None):
    """实际会被调用的引擎:尝试顺序里第一个已注册的。CLAW_DRIVER 没设时默认值是 hermes,
    但只配了 OpenAI 兼容端点的部署实际用的是 openai —— 界面要显示后者。都没注册时返回首选项。"""
    if registered is None:
        from agent_runtime import available
        registered = available()
    order = _drv_order()
    return next((name for name in order if name in registered), order[0])


# ── 引擎设置(DR-017):运行时/模型/API Key 实时切换;Key 只写不回读(掩码),文件 0600 ──
ENGINE_CFG_F = os.path.join(WORK, "engine_config.json")
# OpenAI 兼容端点:本仓自带驱动的全部配置项。此前仅可经环境变量注入,界面上无处可填 ——
# 而这恰是「不接上游引擎也能用」的唯一通路,配不了等于这条路只对读过源码的人开放。
LLM_ENV = {"base": "DATAMIND_LLM_BASE", "key": "DATAMIND_LLM_KEY", "model": "DATAMIND_LLM_MODEL",
           "timeout": "DATAMIND_LLM_TIMEOUT", "max_tokens": "DATAMIND_LLM_MAX_TOKENS"}
# 本地自建端点的默认前缀:不写死 IP —— 各家 vLLM/Ollama 的监听地址与端口并不一致,
# 部署方用 DATAMIND_LOCAL_LLM_BASE 覆盖即可,界面上的「一键填入」随之跟着变。
LOCAL_LLM_BASE = os.environ.get("DATAMIND_LOCAL_LLM_BASE") or "http://localhost:8000/v1"

LLM_PRESETS = [   # 常见服务商的端点前缀,供界面一键填入;模型名随各家版本变动,故只给端点
    {"id": "zhipu", "name": "智谱 GLM", "base": "https://open.bigmodel.cn/api/coding/paas/v4"},
    {"id": "deepseek", "name": "DeepSeek", "base": "https://api.deepseek.com"},
    {"id": "moonshot", "name": "Moonshot Kimi", "base": "https://api.moonshot.cn/v1"},
    {"id": "dashscope", "name": "阿里百炼", "base": "https://dashscope.aliyuncs.com/compatible-mode/v1"},
    {"id": "openai", "name": "OpenAI", "base": "https://api.openai.com/v1"},
    {"id": "local", "name": "本地自建(vLLM / Ollama)", "base": LOCAL_LLM_BASE},
]
ENGINE_KEY_VARS = ["OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ZHIPU_API_KEY",
                   "DEEPSEEK_API_KEY", "MOONSHOT_API_KEY", "DASHSCOPE_API_KEY"]
# 应用本地配置前记录部署方指定的字段。后续界面保存的值也会写入进程环境。
_ENV_LOCKED_AT_BOOT = {v for v in (*LLM_ENV.values(), *ENGINE_KEY_VARS) if os.environ.get(v)}
ENGINE_MODEL_OPTS = {
    # 以下是界面候选项。实际可用的模型和别名取决于本机运行时、账号和服务端配置。
    "claude-code": ["claude-opus-5", "claude-opus-4-8", "claude-sonnet-5", "claude-fable-5",
                    "claude-haiku-4-5-20251001", "opus", "sonnet", "haiku"],
    "hermes": ["gpt-5.5", "gpt-5.3-codex", "glm-4.6", "deepseek-v3", "kimi-k2"],
    "openclaw": ["openai/gpt-5.5", "openai/gpt-5.3-codex"],
}
ENGINE_HERMES_PROVIDERS = ["", "openai-codex", "zai", "deepseek", "moonshot", "qwen-oauth"]
# B4 按任务选模:每个环节可配独立模型(空=跟随当前引擎缺省)。SQL 计划/叙述可用轻量模型提速,诊断可用强模型保质。
ENGINE_TASKS = ["plan", "narrative", "diagnose", "bt_extract"]
ENGINE_TASK_CN = {"plan": "SQL 计划生成", "narrative": "洞察叙述", "diagnose": "根因诊断",
                  "bt_extract": "行为树任务抽取"}


def endpoint_id(url):
    """端点地址的规范形式,用于判断「是不是同一个端点」。全仓的比较都走这里:
    协议和主机名不分大小写、默认端口可省、末尾斜杠可有可无,这些写法指向的是同一个服务。
    路径区分大小写,原样保留。解析不了的地址只去掉首尾空白和末尾斜杠。"""
    raw = str(url or "").strip()
    try:
        parts = urllib.parse.urlsplit(raw)
        host, port = parts.hostname, parts.port
    except ValueError:
        return raw.rstrip("/")
    if not parts.scheme or not host:
        return raw.rstrip("/")
    scheme = parts.scheme.lower()
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != {"http": 80, "https": 443}.get(scheme):
        netloc += f":{port}"
    if "@" in parts.netloc:
        netloc = parts.netloc.rsplit("@", 1)[0] + "@" + netloc
    return urllib.parse.urlunsplit((scheme, netloc, parts.path.rstrip("/"), parts.query, ""))


def same_endpoint(a, b):
    return endpoint_id(a) == endpoint_id(b)


def _host_only(url):
    try:
        return urllib.parse.urlsplit(str(url or "")).hostname or "(未设置)"
    except ValueError:
        return "(无法识别)"


def legacy_key_base(llm):
    """旧版本的配置文件只存了 Key、没存端点(端点当时只能由部署环境给)。升级后这把 Key
    仍属于部署环境指定的那个端点:返回该端点;不属于这种情况时返回空串。"""
    llm = llm or {}
    if str(llm.get("key") or "").strip() and not str(llm.get("base") or "").strip() \
            and LLM_ENV["base"] in _ENV_LOCKED_AT_BOOT:
        return os.environ.get(LLM_ENV["base"], "").strip()
    return ""


def unused_key_reason(cfg):
    """界面保存过 Key 但当前没有用它时,给出一句能看懂的原因;正常情况返回空串。"""
    llm = (cfg or {}).get("llm") or {}
    if not str(llm.get("key") or "").strip():
        return ""
    if LLM_ENV["key"] in _ENV_LOCKED_AT_BOOT:
        return "部署环境已指定 API Key，界面里保存的 Key 没有被使用。"
    saved = str(llm.get("base") or "").strip() or legacy_key_base(llm)
    active = os.environ.get(LLM_ENV["base"], "").strip()
    if saved and same_endpoint(saved, active):
        return ""
    if not saved:
        return "已保存的 API Key 没有对应的端点地址，因此没有被使用；请填写端点地址后重新保存。"
    return (f"已保存的 API Key 属于端点 {_host_only(saved)}，当前生效的端点是 {_host_only(active)}，"
            "为避免把 Key 发给别的服务，没有使用它；请为当前端点重新填写 API Key，或把端点改回原地址。")


# 该文件含 API Key:0600 在替换前打到临时文件上,不留「短暂可读」的窗口;
# 读到坏档时退回 {} 但**留痕告警**(此前静默吞掉,配置损坏会伪装成「没配过」而悄悄重置驱动)。
_ENGINE_STORE = store.JsonStore(ENGINE_CFG_F, default={}, mode=0o600)


def _load_engine_cfg():
    return _ENGINE_STORE.load()


def _save_engine_cfg(cfg):
    _ENGINE_STORE.save(cfg)


def _apply_engine_cfg(cfg):
    """配置 → 进程环境,立即生效(_cmd 调用时读 env);清运行时实例缓存使模型切换即时。"""
    for k, var in (("driver", "CLAW_DRIVER"), ("claude_model", "CLAUDE_MODEL"),
                   ("hermes_model", "HERMES_MODEL"), ("hermes_provider", "HERMES_PROVIDER")):
        v = cfg.get(k)
        if v: os.environ[var] = v
        elif k != "driver" and v == "": os.environ.pop(var, None)
    # OpenAI 兼容端点:同样遵循「环境变量优先」——运维注入的 env 不被本地配置覆盖
    _llm = cfg.get("llm") or {}
    for fld, var in LLM_ENV.items():
        v = str(_llm.get(fld) or "").strip()
        if var in _ENV_LOCKED_AT_BOOT:
            continue
        if fld == "key" and v:
            # Key 跟着它的端点走:端点对不上就不用。旧配置只有 Key 时,它属于部署环境指定的端点
            configured = str(_llm.get("base") or "").strip() or legacy_key_base(_llm)
            if not configured or not same_endpoint(configured, os.environ.get(LLM_ENV["base"], "")):
                v = ""
        if v:
            os.environ[var] = v
        else:
            os.environ.pop(var, None)
    try:                                            # 端点变了要重新注册,否则改完仍用旧实例
        import agent_runtime as _arx, openai_runtime as _orx
        _orx.register(_arx)
    except Exception as exc:
        # 注册错误可能包含端点和密钥，只记录异常类型。
        logging.getLogger(__name__).warning("OpenAI 兼容驱动注册失败，异常类型为 %s", type(exc).__name__)
    for var, val in (cfg.get("keys") or {}).items():
        if var not in ENGINE_KEY_VARS: continue
        # 环境变量优先:部署时由运维注入的 env 不被本地配置文件覆盖
        if os.environ.get(var): continue
        if val: os.environ[var] = val
        else: os.environ.pop(var, None)
    _RT_CACHE.clear()
    if reason := unused_key_reason(cfg):
        logging.getLogger(__name__).warning("OpenAI 兼容端点的 Key 未生效:%s", reason)


def _mask_key(v):
    return "" if not v else ("*" * 6 + v[-4:] if len(v) > 8 else "*" * len(v))


def _mask_in_text(text, secret):
    """把可能出现在报错详情里的密钥替换掉 —— 上游错误体常把请求头原样回显。"""
    t = str(text or "")
    if secret and len(secret) >= 8:
        t = t.replace(secret, _mask_key(secret))
    return t
