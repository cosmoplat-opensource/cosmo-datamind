"""DataMind MCP servers share a stdlib-only HTTP client and stdio transport."""

import json
import re
import sys
import urllib.error
import urllib.request

SUPPORTED_PROTOS = ("2025-06-18", "2025-03-26", "2024-11-05")
_STRUCTURED_FROM = "2025-06-18"
# MCP 客户端与目录从 initialize 读取此版本。须与 packaging/mcp/pyproject.toml、server.json 一致
# (单测锁定);发版工作流按 git 标签改写三处并校验。
__version__ = "1.2.0"
_LOG_CTRL = re.compile(r"\r\n|[\r\n\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _supports_structured(protocol_version):
    """MCP 2025-06-18 起支持 tools/call structuredContent 与 tools/list outputSchema。"""
    return isinstance(protocol_version, str) and protocol_version >= _STRUCTURED_FROM


def _tools_for_protocol(tools, protocol_version):
    """旧协议客户端不认 outputSchema:返回去掉它的副本,不改动共享 TOOLS。

    未 initialize 的会话保持既有行为(原样返回 tools),避免破坏离线/旧调用方;
    只有明确协商到旧版本时才剥离 outputSchema。"""
    if protocol_version is None or _supports_structured(protocol_version):
        return tools
    out = []
    for tool in tools:
        if "outputSchema" in tool:
            tool = {k: v for k, v in tool.items() if k != "outputSchema"}
        out.append(tool)
    return out


def _log(msg):
    """控制字符转义后写入标准错误，标准输出只传输协议消息。"""
    print(_LOG_CTRL.sub("␊", str(msg)), file=sys.stderr, flush=True)


_CODE = re.compile(r"[a-z][a-z0-9_]{0,47}")


class UpstreamError(str):
    """DataMind 返回的业务错误。文字后面附上稳定的错误代码(DR-211),智能体按代码判断,不靠解析中文;
    代码同时放在 .code 上。代码不合规范(可能是上游拼进来的任意文字)时不附加。"""

    code: "str | None"

    def __new__(cls, message, code=None):
        code = code if isinstance(code, str) and _CODE.fullmatch(code) else None
        self = super().__new__(cls, f"{message} [{code}]" if code else message)
        self.code = code
        return self


def request_json(service, url, method, payload, timeout, headers=None):
    req = urllib.request.Request(
        url,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
        data=json.dumps(payload).encode() if payload is not None else None,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        # 只透出 DataMind 自己给的业务错误;解析不出就只给状态码——
        # 上游返回体可能含栈/路径,不该原样转给 Agent。
        try:
            body = json.loads(e.read().decode())
            body = body if isinstance(body, dict) else {}
            msg, code = body.get("error"), body.get("code")
            if isinstance(msg, dict):       # 统一错误格式 {"error":{"code","message"}}:只取给人看的那句
                structured: dict = msg
                msg, code = structured.get("message"), structured.get("code")
            return None, UpstreamError(str(msg)[:200] if msg else f"HTTP {e.code}", code)
        except Exception:
            return None, f"HTTP {e.code}"
    except Exception as e:
        _log(f"[{service}] 请求失败 {e!r}")
        return None, "DataMind 服务不可达(%s);请确认服务已启动、DATAMIND_URL 配置正确" % type(e).__name__
    try:
        return json.loads(body.decode()), None
    except ValueError:
        # 响应体可能含页面内容/路径,不能原样转给 Agent。
        return None, f"{url} 返回的不是 JSON,DATAMIND_URL 可能指向了别的服务"


_INVALID = {"code": -32600, "message": "invalid request: expected a JSON-RPC request object"}


def _write(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def serve(service, title, tools, call_tool, instructions=None):
    """Handle one JSON-RPC message (or batch array) per line, without replying to notifications.

    instructions(DR-212):在 initialize 里告诉客户端这些工具怎么配合使用(先做什么、哪个是写操作)。
    工具描述只说各自做什么,先后顺序要在这里讲清,否则模型往往直接调最重的那个。

    批量(JSON-RPC 2.0 / MCP 2025-03-26):逐个处理,所有应答合成一个数组写在同一行;
    全是通知时不写任何东西;空数组或非对象元素按规范答 -32600。"""
    state = {"protocol_version": None}
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            # 解析失败取不到 id:按规范以 id=null 答 Parse error,否则对方会一直等
            _write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        if isinstance(msg, list):
            if not msg:
                _write({"jsonrpc": "2.0", "id": None, "error": _INVALID})
                continue
            replies = [r for r in (_handle(service, title, tools, call_tool, m, instructions, state) for m in msg) if r is not None]
            if replies:
                _write(replies)
            continue
        reply = _handle(service, title, tools, call_tool, msg, instructions, state)
        if reply is not None:
            _write(reply)


def _handle(service, title, tools, call_tool, msg, instructions=None, state=None):
    """处理一条消息,返回应答对象;通知返回 None。state 保存本会话协商的协议版本,单独处理一条消息时可省略。"""
    state = {} if state is None else state
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": _INVALID}
    if "method" not in msg and ("result" in msg or "error" in msg):
        return None  # 对端发来的是应答(JSON-RPC 规定不对应答再作应答)
    mid, method = msg.get("id"), msg.get("method", "")
    params = msg.get("params", {})

    def reply(result=None, error=None):
        if mid is None:  # notification,不回
            return None
        out = {"jsonrpc": "2.0", "id": mid}
        if error is not None:
            out["error"] = error
        else:
            out["result"] = result
        return out

    if not isinstance(params, dict):
        return reply(error={"code": -32602, "message": "params must be an object"})
    if method == "initialize":
        want = params.get("protocolVersion")
        negotiated = want if want in SUPPORTED_PROTOS else SUPPORTED_PROTOS[0]
        state["protocol_version"] = negotiated
        result = {
            "protocolVersion": negotiated,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": service, "title": title, "version": __version__},
        }
        if instructions:
            result["instructions"] = instructions
        return reply(result)
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "ping":
        return reply({})
    if method == "tools/list":
        return reply({"tools": _tools_for_protocol(tools, state.get("protocol_version"))})
    if method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments", {})
        if not isinstance(args, dict):
            return reply(error={"code": -32602, "message": "arguments must be an object"})
        try:
            out = call_tool(name, args)
        except Exception as e:
            _log(f"[{service}] 工具 {name} 执行异常 {e!r}")
            out = ("工具执行异常(%s),详见服务端日志" % type(e).__name__, True)
        structured = None
        if isinstance(out, tuple) and len(out) == 3:
            text, is_err, structured = out[0], out[1], out[2]
        elif isinstance(out, tuple) and len(out) == 2:
            text, is_err = out[0], out[1]
        else:
            _log(f"[{service}] 工具 {name} 返回了非法结果形状")
            text, is_err = "工具执行异常(TypeError),详见服务端日志", True
        result = {"content": [{"type": "text", "text": text}], "isError": bool(is_err)}
        if structured is not None and _supports_structured(state.get("protocol_version")):
            result["structuredContent"] = structured
        return reply(result)
    return reply(error={"code": -32601, "message": f"method not found: {method}"})
