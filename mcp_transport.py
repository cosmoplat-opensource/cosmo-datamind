"""DataMind MCP servers share a stdlib-only HTTP client and stdio transport."""

import json
import os
import re
import sys
import urllib.error
import urllib.request

SUPPORTED_PROTOS = ("2025-06-18", "2025-03-26", "2024-11-05")
_LOG_CTRL = re.compile(r"\r\n|[\r\n\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _log(msg):
    """控制字符转义后写入标准错误，标准输出只传输协议消息。"""
    print(_LOG_CTRL.sub("␊", str(msg)), file=sys.stderr, flush=True)


def _default_base():
    """默认服务地址由 DATAMIND_HOST/PORT 组合而来,与 server.py 的监听配置同源。
    服务端绑全网卡时客户端仍走回环(0.0.0.0 不是可连接地址)。"""
    host = os.environ.get("DATAMIND_HOST") or "localhost"
    if host in ("0.0.0.0", "::"):
        host = "localhost"
    return "http://%s:%s" % (host, os.environ.get("DATAMIND_PORT") or "8092")


def request_json(service, url, method, payload, timeout, headers=None):
    req = urllib.request.Request(
        url,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
        data=json.dumps(payload).encode() if payload is not None else None,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode()), None
    except urllib.error.HTTPError as e:
        # 只透出 DataMind 自己给的业务错误;解析不出就只给状态码——
        # 上游返回体可能含栈/路径,不该原样转给 Agent。
        try:
            msg = json.loads(e.read().decode()).get("error")
            return None, (str(msg)[:200] if msg else f"HTTP {e.code}")
        except Exception:
            return None, f"HTTP {e.code}"
    except Exception as e:
        _log(f"[{service}] 请求失败 {e!r}")
        return None, "DataMind 服务不可达(%s);请确认服务已启动、DATAMIND_URL 配置正确" % type(e).__name__


def serve(service, title, tools, call_tool):
    """Handle one JSON-RPC message per line, without replying to notifications."""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue  # 解析失败取不到 id,JSON-RPC 规定无从应答
        if not isinstance(msg, dict):
            continue
        mid, method = msg.get("id"), msg.get("method", "")
        params = msg.get("params", {})

        def reply(result=None, error=None, mid=mid):  # mid 默认参数绑定当轮消息 id
            if mid is None:  # notification,不回
                return
            out = {"jsonrpc": "2.0", "id": mid}
            if error is not None:
                out["error"] = error
            else:
                out["result"] = result
            sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
            sys.stdout.flush()

        if not isinstance(params, dict):
            reply(error={"code": -32602, "message": "params must be an object"})
            continue

        if method == "initialize":
            want = params.get("protocolVersion")
            reply(
                {
                    "protocolVersion": want if want in SUPPORTED_PROTOS else SUPPORTED_PROTOS[0],
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": service, "title": title, "version": "0.1.0"},
                }
            )
        elif method in ("notifications/initialized", "initialized"):
            pass
        elif method == "ping":
            reply({})
        elif method == "tools/list":
            reply({"tools": tools})
        elif method == "tools/call":
            name = params.get("name", "")
            args = params.get("arguments", {})
            if not isinstance(args, dict):
                reply(error={"code": -32602, "message": "arguments must be an object"})
                continue
            try:
                text, is_err = call_tool(name, args)
            except Exception as e:
                _log(f"[{service}] 工具 {name} 执行异常 {e!r}")
                text, is_err = "工具执行异常(%s),详见服务端日志" % type(e).__name__, True
            reply({"content": [{"type": "text", "text": text}], "isError": bool(is_err)})
        else:
            reply(error={"code": -32601, "message": f"method not found: {method}"})
