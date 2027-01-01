#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""静态文件与较大 JSON 的压缩和协商缓存(DR-262)。

静态文件每次都向服务端核对版本(no-cache + ETag):没变时只回 304,变了立即取到新文件,
不会出现新页面配旧脚本的情况。压缩结果按文件的修改时间和大小缓存在内存里。"""
import gzip
import mimetypes
import os
import threading

from flask import Response, request

MIN_BYTES = 2048                         # 小于这个长度时压缩省不了多少
TEXT = {"application/javascript", "text/javascript", "application/json", "text/css", "text/html", "image/svg+xml"}
_CACHE: dict = {}
_LOCK = threading.Lock()


def _accepts_gzip():
    return "gzip" in request.accept_encodings


def _compressed(path, stamp):
    with _LOCK:
        hit = _CACHE.get(path)
    if hit and hit[0] == stamp:
        return hit[1]
    with open(path, "rb") as source:
        body = gzip.compress(source.read(), 6, mtime=0)
    with _LOCK:
        _CACHE[path] = (stamp, body)
    return body


def static_file(path):
    """返回一个静态文件;路径是否允许访问由调用方检查。"""
    info = os.stat(path)
    stamp = (info.st_mtime_ns, info.st_size)
    kind = mimetypes.guess_type(path)[0] or "application/octet-stream"
    zipped = kind in TEXT and info.st_size >= MIN_BYTES and _accepts_gzip()
    etag = f"{info.st_mtime_ns:x}-{info.st_size:x}" + ("-gz" if zipped else "")
    response = Response(status=200, mimetype=kind)
    response.set_etag(etag)
    response.headers["Cache-Control"] = "no-cache"
    if kind in TEXT:
        response.headers["Vary"] = "Accept-Encoding"
    if request.if_none_match.contains_weak(etag):
        response.status_code = 304
        return response
    if zipped:
        response.headers["Content-Encoding"] = "gzip"
        response.set_data(_compressed(path, stamp))
    else:
        with open(path, "rb") as source:
            response.set_data(source.read())
    return response


def compress_json(response):
    """after_request:压缩较大的 JSON。流式响应、已有编码和非 200 的响应不动。"""
    if (response.status_code != 200 or response.mimetype != "application/json" or response.is_streamed
            or response.direct_passthrough or response.headers.get("Content-Encoding") or not _accepts_gzip()):
        return response
    body = response.get_data()
    if len(body) < MIN_BYTES:
        return response
    response.set_data(gzip.compress(body, 5, mtime=0))
    response.headers["Content-Encoding"] = "gzip"
    response.vary.add("Accept-Encoding")
    if response.headers.get("ETag"):                 # 同一份内容的压缩版不是逐字节相同的表示
        response.set_etag(response.get_etag()[0], weak=True)
    return response
