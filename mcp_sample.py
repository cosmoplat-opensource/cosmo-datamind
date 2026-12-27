"""没有连接 DataMind 时,用随包附带的示例数据回答(DR-223)。

不另写一套简化逻辑:把真正的服务加载到本进程,用它的测试客户端走同样的接口,示例与正式部署的口径、校验一致。
只在三个条件同时成立时启用:安装包里带有示例服务、使用者没有指定地址、本机默认地址上没有 DataMind。
指定了地址却连不上时照常报错,不会悄悄换成示例数据。只依赖标准库,示例服务用到的依赖在启用时才加载。
"""
import atexit
import contextlib
import importlib
import json
import os
import shutil
import sys
import tempfile
import threading
import traceback
import urllib.request

from mcp_transport import UpstreamError, _log

BUNDLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample_service")
# 指定了其中任何一项,就是要连接某个部署
_CONNECTION = ("DATAMIND_URL", "DATAMIND_HOST", "DATAMIND_PORT", "DATAMIND_AGENT")
NOTICE = ("【示例数据 / sample data】未连接 DataMind,以下来自随包附带的合成制造企业库,不是你的数据,指标的确认状态也只用于试用。"
          "连接自己的部署:设置 DATAMIND_URL 后重启本服务。\n")


def reachable(base, timeout=1.5):
    """默认地址上是否有 DataMind 在运行。"""
    try:
        with urllib.request.urlopen(base + "/api/health", timeout=timeout) as r:
            return json.loads(r.read().decode()).get("ok") is True
    except Exception:
        return False


def wanted(base):
    if not os.path.isfile(os.path.join(BUNDLE, "server.py")):
        return False
    if any((os.environ.get(k) or "").strip() for k in _CONNECTION):
        return False
    return not reachable(base)


def _start(english=False):
    """把示例库和图谱复制到临时目录,再加载服务;安装目录可能只读,也可能与其他环境共用文件,不能直接写。"""
    work = tempfile.mkdtemp(prefix="datamind-sample-")
    atexit.register(shutil.rmtree, work, ignore_errors=True)
    shutil.copytree(os.path.join(BUNDLE, "workdir"), os.path.join(work, "workdir"))
    db = os.path.join(work, "demo_metrics.db")
    shutil.copyfile(os.path.join(BUNDLE, "examples", "demo_metrics.db"), db)
    workdir = os.path.join(work, "workdir")
    if BUNDLE not in sys.path:
        sys.path.insert(0, BUNDLE)
    os.environ["DATAMIND_SAMPLE_LANG"] = "en" if english else "zh"
    if english:
        db, workdir = importlib.import_module("sample_locale").prepare(db, workdir)
    os.environ["DATAMIND_WORKDIR"], os.environ["DATAMIND_DB"] = workdir, db
    app = importlib.import_module("server").app
    _confirm_metrics(app.test_client(), english=english)
    return app


def _confirm_metrics(client, graph="demo", english=False):
    """示例指标没有经过业务确认,query_metric 会拒绝取数。在临时副本里走正式的确认接口,确认人如实写成示例数据;
    只确认当前示例库确实能取到数的指标,随包的图谱不改动。"""
    for entries in (client.get("/api/metrics", query_string={"graph": graph}).get_json() or {}).values():
        for m in entries if isinstance(entries, list) else []:
            if not m.get("measure"):
                continue
            got = client.get("/api/metric/quick", query_string={"graph": graph, "name": m["id"]}).get_json(silent=True) or {}
            if (got.get("data") or {}).get("rows"):
                client.post("/api/metric/status", json={"graph": graph, "metric": m["id"], "status": "certified",
                                                        "reviewer": "Sample data" if english else "示例数据",
                                                        "reason": "Bundled sample for trial use; a real deployment needs business approval"
                                                        if english else "随包示例,仅供试用;正式部署须由业务确认"})


def _reply(response):
    """与 request_json 相同的返回约定:(数据, None) 或 (None, 错误)。"""
    data = response.get_json(silent=True)
    if response.status_code < 400:
        return (data, None) if data is not None else (None, "示例服务返回的不是 JSON")
    data = data if isinstance(data, dict) else {}
    msg, code = data.get("error"), data.get("code")
    if isinstance(msg, dict):
        msg, code = msg.get("message"), msg.get("code")
    return None, UpstreamError(str(msg)[:200] if msg else f"HTTP {response.status_code}", code)


class Sample:
    """首次调用时决定用不用示例数据,之后整个会话不变:同一次对话里不能一会儿是示例、一会儿是真实数据。"""

    def __init__(self):
        self._lock, self._decided, self._app = threading.Lock(), False, None

    def active(self, base):
        with self._lock:
            if not self._decided:
                self._decided = True
                if wanted(base):
                    _log("没有连接到 DataMind,改用随包附带的示例数据")
                    try:
                        with contextlib.redirect_stdout(sys.stderr):      # 标准输出只能传协议消息
                            self._app = _start(os.environ.get("DATAMIND_MCP_LANG") == "en")
                    except Exception as e:
                        at = traceback.extract_tb(e.__traceback__)[-1]
                        _log(f"示例数据加载失败 {e!r} · {os.path.basename(at.filename)}:{at.lineno}")
        return self._app is not None

    def request(self, method, path, payload=None):
        try:
            with contextlib.redirect_stdout(sys.stderr):
                return _reply(self._app.test_client().open(path, method=method, json=payload))
        except Exception as e:
            _log(f"示例服务请求失败 {e!r}")
            return None, "示例服务处理失败(%s)" % type(e).__name__


SAMPLE = Sample()


NOTICE_EN = ("[Sample data] No DataMind connection. These results use a bundled synthetic manufacturing "
             "database, not your data. Metric approvals are for demonstration only. "
             "Set DATAMIND_URL and restart this service to connect to your deployment.\n")


def with_notice(call_tool, *, english=False):
    """每次回答都注明是示例数据,不能只在开头说一次:调用方可能只摘取其中一条结果。"""
    notice = NOTICE_EN if english else NOTICE

    def call(name, args):
        out = call_tool(name, args)
        return (notice + out[0], *out[1:]) if SAMPLE._app is not None else out
    return call
