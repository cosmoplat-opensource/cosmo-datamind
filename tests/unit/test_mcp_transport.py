"""HTTP 传输层的响应解析与错误分类。"""

import io
import urllib.error

import pytest

import mcp_transport


URL = "http://192.0.2.10:8092/api/actions"


def test_non_json_response_reports_wrong_service_without_leaking_body(monkeypatch):
    body = b"<html>login page secret</html>"
    monkeypatch.setattr(
        mcp_transport.urllib.request,
        "urlopen",
        lambda req, timeout=None: io.BytesIO(body),
    )

    result, err = mcp_transport.request_json("svc", URL, "GET", None, 1)

    assert result is None
    assert URL in err and "不是 JSON" in err and "DATAMIND_URL" in err
    assert "不可达" not in err
    assert "login page secret" not in err and "<html>" not in err


@pytest.mark.parametrize(
    "exc",
    [
        urllib.error.URLError("connection refused"),
        ConnectionRefusedError("connect refused"),
        TimeoutError("timed out"),
    ],
)
def test_unreachable_response_keeps_existing_message(monkeypatch, exc):
    def fail(req, timeout=None):
        raise exc

    monkeypatch.setattr(mcp_transport.urllib.request, "urlopen", fail)

    result, err = mcp_transport.request_json("svc", URL, "GET", None, 1)

    assert result is None
    assert err == (
        "DataMind 服务不可达(%s);请确认服务已启动、DATAMIND_URL 配置正确"
        % type(exc).__name__
    )
