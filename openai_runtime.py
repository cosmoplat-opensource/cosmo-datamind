#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OpenAI 兼容的 Chat Completions 运行时（DR-029）。

驱动使用 DATAMIND_LLM_BASE 和 DATAMIND_LLM_KEY 注册，不依赖上游引擎。
模型和回复长度分别由 DATAMIND_LLM_MODEL、DATAMIND_LLM_MAX_TOKENS 控制。
服务未返回正文时，调用方会收到失败状态及诊断信息。
"""
import json
import os
import time
import logging
import re
import urllib.error
import urllib.request
from llm_diagnostics import safe_diagnostic, transport_diagnostic, describe

_LOG=logging.getLogger(__name__)

# DR-152: routing and the platform runtime share the same default model identity.
DEFAULT_MODEL = 'gpt-4o-mini'

# DR-152: verified thinking-toggle protocols only; never infer a provider from
# the OpenAI-compatible transport alone or change a reasoning-only model.
_TBOX_THINKING_MODELS = frozenset(('deepseek-flash', 'deepseek-v4-flash', 'deepseek-v4-pro'))


MAX_CHAT_BYTES = 2 * 1024 * 1024        # 非流式回复的读取上限
MAX_STREAM_BYTES = 16 * 1024 * 1024     # 流式回复(含思考增量)累计读取上限
MAX_MODELS_BYTES = 256 * 1024           # 模型列表的读取上限


class ResponseTooLarge(ValueError):
    """端点返回的内容超过读取上限。"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟随重定向:请求带着 Authorization 头,跟过去就把 Key 交给了另一个地址。3xx 一律按失败处理。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


# 只替换重定向处理;代理等其余行为与 urllib 默认一致(访问公网模型服务可能要走环境代理)
_OPENER = urllib.request.build_opener(_NoRedirect())


def open_endpoint(req, timeout=None):
    """向模型端点发请求的唯一出口(对话、连接测试、模型列表共用)。"""
    return _OPENER.open(req, timeout=timeout)


def read_limited(response, limit):
    data = response.read(limit + 1)
    if len(data) > limit:
        raise ResponseTooLarge("response exceeds %d bytes" % limit)
    return data


class ThinkingConfigurationError(ValueError):
    """Invalid backend TBox policy; fail before sending a model request."""


def _int_env(name, default):
    try: return max(1, int(os.environ.get(name) or default))
    except (TypeError, ValueError): return default


def _extra_body():
    """读取服务商扩展参数，忽略无法解析的 JSON 和非对象值。

    机器人 TBox 的推理设置在对应请求中优先于此处的全局参数。
    """
    raw = (os.environ.get("DATAMIND_LLM_EXTRA_BODY") or "").strip()
    if not raw:
        return {}
    try:
        v = json.loads(raw)
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


class OpenAICompatRuntime:
    """OpenAI 兼容 Chat Completions 驱动(无状态:每轮独立请求,不维护服务端会话)。"""

    name = "openai"

    def __init__(self):
        self.base = (os.environ.get("DATAMIND_LLM_BASE") or "").rstrip("/")
        self.key = os.environ.get("DATAMIND_LLM_KEY") or ""
        self.model = os.environ.get("DATAMIND_LLM_MODEL") or DEFAULT_MODEL

    def available(self):
        """端点与 Key 齐备才算可用 —— 缺一即视为未配置,不制造"看似可用"的假象。"""
        return bool(self.base and self.key)

    def run_turn(self, session_id, message, timeout=300, model=None):
        """Keep the existing two-tuple runtime API; detailed evidence is opt-in."""
        ok,text,_=self.run_turn_detailed(session_id,message,timeout=timeout,model=model)
        return ok,text

    def run_tbox_turn_detailed(self, session_id, message, timeout=300, model=None):
        """DR-152: per-call TBox policy, separate from QA/task runtime defaults."""
        mode = os.environ.get('DATAMIND_ROBOTICS_DESIGN_THINKING', 'disabled').strip().lower()
        if mode not in ('disabled', 'low', 'inherit'):
            raise ThinkingConfigurationError(
                'DATAMIND_ROBOTICS_DESIGN_THINKING 仅支持 disabled、low、inherit。')
        return self.run_turn_detailed(session_id, message, timeout=timeout, model=model,
                                      thinking_mode=mode)

    def run_turn_detailed(self, session_id, message, timeout=300, model=None, *, thinking_mode=None):
        """DR-152: return only allowlisted metadata alongside the usual result."""
        started=time.monotonic()
        maximum=_int_env('DATAMIND_LLM_MAX_TOKENS',16384)
        def outcome(ok,text,diagnostic):
            diagnostic=safe_diagnostic({**diagnostic,'max_tokens':maximum,
                'elapsed_ms':round((time.monotonic()-started)*1000)})
            identifier=session_id if isinstance(session_id,str) and re.fullmatch(r'(?:design|task)_[0-9a-f]{32}',session_id) else '(untracked)'
            _LOG.info('LLM response metadata session=%s %s',identifier,json.dumps(diagnostic,ensure_ascii=False))
            return ok,text if ok else describe(diagnostic),diagnostic
        if not self.available():return outcome(False,'',{'code':'model_unconfigured'})
        body={'model':model or self.model,'messages':[{'role':'user','content':message}],
            'temperature':0,'max_tokens':maximum,**_extra_body()}
        if body.get('model') in _TBOX_THINKING_MODELS and thinking_mode in ('disabled', 'low'):
            # Change this request only, after global extra_body; no env/runtime mutation.
            body['thinking'] = {'type': 'disabled' if thinking_mode == 'disabled' else 'enabled'}
            if thinking_mode == 'disabled':
                body.pop('reasoning_effort', None)
            else:
                body['reasoning_effort'] = 'low'
            _LOG.info('TBox thinking policy mode=%s', thinking_mode)
        maximum=body.get('max_tokens',maximum)
        req=urllib.request.Request(self.base+'/chat/completions',data=json.dumps(body).encode('utf-8'),
            headers={'Authorization':'Bearer '+self.key,'Content-Type':'application/json'})
        status=None
        try:
            with open_endpoint(req,timeout=timeout) as response:
                status=getattr(response,'status',200)
                raw=read_limited(response,MAX_CHAT_BYTES)
        except ResponseTooLarge:return outcome(False,'',{'code':'model_invalid_response','http_status':status})
        except Exception as exc:return outcome(False,'',transport_diagnostic(exc))
        try:
            data=json.loads(raw)
            choices=data.get('choices')
            if not isinstance(choices,list) or not choices or not isinstance(choices[0],dict):raise ValueError('choices')
            choice=choices[0];msg=choice.get('message')
            if not isinstance(msg,dict):raise ValueError('message')
            content=msg.get('content') or ''
            if not isinstance(content,str):raise ValueError('content')
            text=content.strip();reasoning=msg.get('reasoning_content')
            usage=data.get('usage')
            if not isinstance(usage,dict): usage={}
            details=usage.get('completion_tokens_details')
            if not isinstance(details,dict): details={}
            diagnostic={'code':'model_success' if text else 'model_empty_content','http_status':status,
                'finish_reason':choice.get('finish_reason'),'content_chars':len(text),
                'reasoning_chars':len(reasoning) if isinstance(reasoning,str) else 0,
                **{k:usage.get(k) for k in ('prompt_tokens','completion_tokens','total_tokens')},
                'reasoning_tokens':details.get('reasoning_tokens')}
            return outcome(bool(text),text,diagnostic)
        except (ValueError,TypeError,AttributeError,IndexError):
            return outcome(False,'',{'code':'model_invalid_response','http_status':status})

    def run_turn_stream(self, session_id, message, timeout=300, model=None, on_delta=None,
                        on_reasoning=None):
        """流式版 run_turn：返回同样的 (ok, text)，但正文增量经 on_delta(str) 逐块回报；
        推理型模型的思考增量（reasoning_content）经 on_reasoning(str) 回报——
        这类模型正文之前常先思考一两分钟，只回报正文会让面板在最需要它的时候空着。

        用途是让几分钟的长生成在界面上可见（本体构建的过程输出面板）。
        端点不支持流式（返回普通 JSON）时自动按整包解析，行为退化为 run_turn。"""
        if not self.available():
            return False, "未配置 DATAMIND_LLM_BASE / DATAMIND_LLM_KEY"
        body = json.dumps({
            "model": model or self.model,
            "messages": [{"role": "user", "content": message}],
            "temperature": 0,
            "max_tokens": _int_env("DATAMIND_LLM_MAX_TOKENS", 16384),
            **_extra_body(),
            "stream": True,
        }).encode("utf-8")
        req = urllib.request.Request(
            self.base + "/chat/completions", data=body,
            headers={"Authorization": "Bearer " + self.key,
                     "Content-Type": "application/json", "Accept": "text/event-stream"})
        parts = []
        try:
            with open_endpoint(req, timeout=timeout) as r:
                ctype = (r.headers.get("Content-Type") or "").lower()
                received = 0
                if "text/event-stream" not in ctype:
                    data = json.loads(read_limited(r, MAX_CHAT_BYTES))
                    txt = (data["choices"][0]["message"].get("content") or "").strip()
                    if txt:
                        parts.append(txt)
                        _notify(on_delta, txt)
                else:
                    while True:
                        # 每次最多读到剩余额度+1 字节:一条没有换行的超长行也不会被整行读进内存。
                        raw = r.readline(MAX_STREAM_BYTES - received + 1)
                        if not raw:
                            break
                        received += len(raw)
                        if received > MAX_STREAM_BYTES:
                            raise ResponseTooLarge("stream exceeds %d bytes" % MAX_STREAM_BYTES)
                        line = raw.decode("utf-8", "replace").strip()
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data)
                        except ValueError:
                            continue
                        delta = (chunk.get("choices") or [{}])[0].get("delta") or {}
                        piece = delta.get("content")
                        if piece:
                            if not isinstance(piece, str):
                                raise ValueError("content")
                            parts.append(piece)
                            _notify(on_delta, piece)
                        elif delta.get("reasoning_content"):
                            _notify(on_reasoning, delta["reasoning_content"])
        except ResponseTooLarge:
            return False, describe({"code": "model_invalid_response"})
        except Exception as exc:
            return False, describe(transport_diagnostic(exc))
        txt = "".join(parts).strip()
        if not txt:
            return False, "模型返回空 content"
        return True, txt


def _notify(callback, text):
    if callback:
        try:
            callback(text)
        except Exception:
            # A closed progress subscriber must not interrupt inference.
            pass


def register(agent_runtime):
    """把本驱动注册进上游注册表。上游不可用时静默跳过,不影响系统启动。"""
    try:
        rt = OpenAICompatRuntime()
        if not rt.available():
            # 端点或 Key 被清空:撤掉此前登记的驱动(DR-096),否则它仍被列为可用,
            # 并带着旧地址与旧 Key 继续被调用。
            getattr(agent_runtime, "_REGISTRY", {}).pop("openai", None)
            return False
        agent_runtime.register("openai", lambda: rt)
        return True
    except Exception:
        return False
