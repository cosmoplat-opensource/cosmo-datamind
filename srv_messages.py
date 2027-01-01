#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""服务端提示的英文(DR-266)。

业务模块只写中文提示;界面语言为英文时,响应里的 error 在返回前按 server_messages_en.json 换成英文。
对照表的键是中文原文,变化的部分写作 {}。表里没有的提示保持原样,不会报错。
语言由同源页面写入的 cookie 决定,没有 cookie 的调用方(脚本、智能体)仍得到中文。"""
import functools
import json
import os
import re

from flask import request

COOKIE = "datamind_lang"
CATALOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "server_messages_en.json")
MAX_BYTES = 262144                       # 提示都很短;更大的响应是数据,不解析
MAX_TEXT = 2000                          # 更长的多半是带出来的内容,不逐条比对
_CJK = re.compile("[\u4e00-\u9fff]")
_SLOT = "{}"


@functools.lru_cache(maxsize=1)
def _catalog():
    """→ (原文直接对应的表, 带变化部分的 [(表达式, 英文)])。固定文字越长越先匹配,避免被更宽的写法抢先。"""
    with open(CATALOG, encoding="utf-8") as source:
        table = json.load(source)
    patterns = [(re.compile("(.*?)".join(re.escape(part) for part in zh.split(_SLOT)), re.S), en)
                for zh, en in sorted(table.items(), key=lambda item: -len(item[0])) if _SLOT in zh]
    return table, patterns


@functools.lru_cache(maxsize=2048)
def english(text, depth=3):
    """中文提示 → 英文;嵌在里面的另一条提示一并转换,对象名、表名等原样保留。没有对应的原样返回。"""
    if len(text) > MAX_TEXT or not _CJK.search(text):
        return text
    table, patterns = _catalog()
    if text in table and _SLOT not in text:
        return table[text]
    if depth:
        for pattern, en in patterns:
            found = pattern.fullmatch(text)
            if found:
                values = iter(found.groups())
                return "".join(part if not i else english(next(values).strip(), depth - 1) + part
                               for i, part in enumerate(en.split(_SLOT)))
    return text


def wants_english():
    return request.cookies.get(COOKIE) == "en"


def translate_errors(response):
    """after_request:把 JSON 响应里的 error 换成界面语言。流式响应和较大的数据不动。"""
    if (response.mimetype != "application/json" or response.is_streamed or response.direct_passthrough
            or response.headers.get("Content-Encoding") or not wants_english() or (response.content_length or 0) > MAX_BYTES):
        return response
    body = response.get_json(silent=True)
    if isinstance(body, dict):
        keys = ("error", "message", "detail") if response.status_code >= 400 else ("error",)
        changed: dict = {k: english(body[k]) for k in keys if isinstance(body.get(k), str) and _CJK.search(body[k])}
        inner = body.get("error")                # 机器人接口的 error 是 {code, message}
        if isinstance(inner, dict) and isinstance(inner.get("message"), str):
            changed["error"] = {**inner, "message": english(inner["message"])}
        if changed:
            response.set_data(json.dumps({**body, **changed}, ensure_ascii=False))
    return response
