"""DR-223 没有连接部署时用随包附带的示例数据回答。"""
import io
import json
import os
import sys
from types import SimpleNamespace

import pytest

import mcp_action_server
import mcp_sample


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    root = tmp_path / "sample_service"
    (root / "workdir").mkdir(parents=True)
    (root / "examples").mkdir()
    (root / "server.py").write_text("")
    (root / "workdir" / "demo_ir.json").write_text("{}")
    (root / "examples" / "demo_metrics.db").write_bytes(b"db")
    monkeypatch.setattr(mcp_sample, "BUNDLE", str(root))
    for key in (*mcp_sample._CONNECTION, "DATAMIND_WORKDIR", "DATAMIND_DB"):
        monkeypatch.delenv(key, raising=False)
    return root


class Response:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def get_json(self, silent=False):
        return self._body


class Client:
    def __init__(self, replies, calls):
        self.replies, self.calls = replies, calls

    def open(self, path, method=None, json=None):
        self.calls.append((method, path, json))
        reply = self.replies[path]
        if isinstance(reply, Exception):
            raise reply
        return Response(*reply)


def _app(replies):
    calls = []
    return SimpleNamespace(test_client=lambda: Client(replies, calls), calls=calls)


@pytest.mark.parametrize("key", mcp_sample._CONNECTION)
def test_a_configured_connection_is_never_replaced_by_sample_data(bundle, monkeypatch, key):
    monkeypatch.setattr(mcp_sample, "reachable", lambda base: False)
    assert mcp_sample.wanted("http://x") is True
    monkeypatch.setenv(key, "http://127.0.0.1:9")
    assert mcp_sample.wanted("http://x") is False


def test_a_running_deployment_or_a_source_checkout_does_not_use_sample_data(bundle, monkeypatch):
    monkeypatch.setattr(mcp_sample, "reachable", lambda base: True)
    assert mcp_sample.wanted("http://x") is False
    monkeypatch.setattr(mcp_sample, "reachable", lambda base: False)
    (bundle / "server.py").unlink()
    assert mcp_sample.wanted("http://x") is False


@pytest.mark.parametrize("body, ok", [(b'{"ok": true}', True), (b"<html>", False), (b'{"ok": false}', False), (OSError("refused"), False)])
def test_reachable_requires_a_datamind_health_reply(monkeypatch, body, ok):
    def urlopen(url, timeout=None):
        assert url == "http://x/api/health"
        if isinstance(body, Exception):
            raise body
        return io.BytesIO(body)
    monkeypatch.setattr(mcp_sample.urllib.request, "urlopen", urlopen)
    assert mcp_sample.reachable("http://x") is ok


def test_start_works_on_a_copy_and_leaves_the_installed_files_alone(bundle, monkeypatch, tmp_path):
    monkeypatch.setenv("DATAMIND_WORKDIR", "/my/own/workdir")
    monkeypatch.setenv("DATAMIND_DB", "/my/own.db")
    monkeypatch.setenv("DATAMIND_SAMPLE_LANG", "")
    monkeypatch.setattr(sys, "path", list(sys.path))
    cleanups, confirmed = [], []
    monkeypatch.setattr(mcp_sample.atexit, "register", lambda fn, *a, **kw: cleanups.append((fn, a, kw)))
    monkeypatch.setattr(mcp_sample.tempfile, "mkdtemp", lambda prefix: str(tmp_path / "w") if not (tmp_path / "w").mkdir() else "")
    app = _app({})
    monkeypatch.setattr(mcp_sample.importlib, "import_module", lambda name: {
        "server": SimpleNamespace(app=app), "sample_locale": SimpleNamespace(prepare=lambda db, workdir: (db + ".en", workdir + "/en"))}[name])
    monkeypatch.setattr(mcp_sample, "_confirm_metrics", lambda client, english: confirmed.append(english))
    assert mcp_sample._start() is app
    assert os.environ["DATAMIND_WORKDIR"] == str(tmp_path / "w" / "workdir")
    assert open(os.environ["DATAMIND_DB"], "rb").read() == b"db"
    assert sys.path[0] == str(bundle) and confirmed == [False] and os.environ["DATAMIND_SAMPLE_LANG"] == "zh"
    mcp_sample._start.__globals__["tempfile"].mkdtemp = lambda prefix: str(tmp_path / "w2") if not (tmp_path / "w2").mkdir() else ""
    mcp_sample._start(True)                         # DR-226 英文客户端使用英文示例
    assert os.environ["DATAMIND_DB"] == str(tmp_path / "w2" / "demo_metrics.db.en") and os.environ["DATAMIND_WORKDIR"].endswith("/workdir/en")
    assert sys.path.count(str(bundle)) == 1 and confirmed == [False, True] and os.environ["DATAMIND_SAMPLE_LANG"] == "en"
    fn, args, kwargs = cleanups[0]
    fn(*args, **kwargs)
    assert not (tmp_path / "w").exists() and (bundle / "workdir" / "demo_ir.json").exists()


def test_only_sample_metrics_that_return_data_are_confirmed():
    posted = []

    class Metrics:
        def get(self, path, query_string):
            if path == "/api/metrics":
                return Response(200, {"graph": "demo", "atomic": [
                    {"id": "a", "measure": {"agg": "sum"}}, {"id": "b", "measure": {"agg": "sum"}}, {"id": "old"}]})
            assert query_string["name"] != "old"
            return Response(200, {"data": {"rows": [{"x": 1}]}}) if query_string["name"] == "a" else Response(400, {"error": "x"})

        def post(self, path, json):
            posted.append((path, json))

    mcp_sample._confirm_metrics(Metrics())
    ((path, body),) = posted
    assert path == "/api/metric/status" and body["metric"] == "a" and body["reviewer"] == "示例数据"


def test_replies_follow_the_http_client_contract():
    assert mcp_sample._reply(Response(200, {"a": 1})) == ({"a": 1}, None)
    assert mcp_sample._reply(Response(200, None)) == (None, "示例服务返回的不是 JSON")
    data, err = mcp_sample._reply(Response(404, {"error": {"message": "没有", "code": "not_found"}}))
    assert data is None and err == "没有 [not_found]" and err.code == "not_found"
    assert mcp_sample._reply(Response(400, {"error": "错", "code": "bad"}))[1] == "错 [bad]"
    assert mcp_sample._reply(Response(500, None))[1] == "HTTP 500"


def test_the_choice_is_made_once_per_session(monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(mcp_sample, "wanted", lambda base: asked.append(base) or True)
    app = _app({"/ok": (200, {"v": 1}), "/boom": RuntimeError("/secret/path")})
    monkeypatch.setattr(mcp_sample, "_start", lambda english: print("library noise") or app)
    s = mcp_sample.Sample()
    assert s.active("http://x") and s.active("http://x") and asked == ["http://x"]
    out, err = capsys.readouterr()
    assert out == "" and "library noise" in err          # 标准输出只能有协议消息
    assert s.request("POST", "/ok", {"q": 1}) == ({"v": 1}, None) and app.calls == [("POST", "/ok", {"q": 1})]
    assert s.request("GET", "/boom") == (None, "示例服务处理失败(RuntimeError)")


def test_a_failed_start_falls_back_to_the_normal_connection_error(monkeypatch, capsys):
    monkeypatch.setattr(mcp_sample, "wanted", lambda base: True)

    def broken(english):
        raise ImportError("flask")
    monkeypatch.setattr(mcp_sample, "_start", broken)
    s = mcp_sample.Sample()
    assert s.active("http://x") is False and "示例数据加载失败" in capsys.readouterr().err
    monkeypatch.setattr(mcp_sample, "wanted", lambda base: False)
    assert mcp_sample.Sample().active("http://x") is False


def test_every_sample_answer_says_so_and_real_answers_do_not(monkeypatch):
    s = mcp_sample.Sample()
    s._decided = True
    monkeypatch.setattr(mcp_sample, "SAMPLE", s)
    call = mcp_sample.with_notice(mcp_action_server.call_tool)
    monkeypatch.setattr(mcp_action_server, "request_json", lambda *a, **kw: ({"types": []}, None))
    assert not call("list_actions", {})[0].startswith("【示例数据")
    s._app = _app({"/api/actions": (200, {"types": []})})
    text, is_error = call("list_actions", {})
    assert text.startswith(mcp_sample.NOTICE) and is_error is False
    assert json.dumps(s._app.calls[0][:2]) == '["GET", "/api/actions"]'


def test_sample_notice_keeps_the_structured_result(monkeypatch):
    s = mcp_sample.Sample()
    s._app = object()
    monkeypatch.setattr(mcp_sample, "SAMPLE", s)
    out = mcp_sample.with_notice(lambda name, args: mcp_action_server._ToolResult("结论", False, {"id": "a1"}))("invoke_action", {})
    assert out == (mcp_sample.NOTICE + "结论", False, {"id": "a1"})
