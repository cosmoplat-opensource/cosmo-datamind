# -*- coding: utf-8 -*-
"""端点凭据的边界(DR-096):已保存的 Key 只发往已保存的端点;界面保存的端点与模型随配置更新;
端点清空后驱动不再登记为可用。"""
import json
import sys

import bp_engine
import openai_runtime
import server
import srv_engine

SAVED_BASE = "https://llm.example.test/v1"
SAVED_KEY = "sk-saved-0123456789"


class _Resp:
    def __init__(self, body):
        self._body = json.dumps(body).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def _capture(monkeypatch, body):
    sent = []

    def fake_urlopen(req, timeout=None):
        sent.append({"url": req.full_url, "auth": req.get_header("Authorization"), "timeout": timeout})
        return _Resp(body)
    monkeypatch.setattr(bp_engine.urllib.request, "urlopen", fake_urlopen)
    return sent


def _saved(monkeypatch):
    monkeypatch.setenv("DATAMIND_LLM_BASE", SAVED_BASE)
    monkeypatch.setenv("DATAMIND_LLM_KEY", SAVED_KEY)
    monkeypatch.setenv("DATAMIND_LLM_MODEL", "m-saved")


def test_models_does_not_send_saved_key_to_another_endpoint(monkeypatch):
    _saved(monkeypatch)
    sent = _capture(monkeypatch, {"data": [{"id": "m1"}]})
    r = server.app.test_client().post("/api/engine/llm/models", json={"base": "https://other.example.test/v1"})
    assert r.status_code == 400 and "Key" in r.get_json()["error"]
    assert sent == []


def test_test_endpoint_does_not_send_saved_key_to_another_endpoint(monkeypatch):
    _saved(monkeypatch)
    sent = _capture(monkeypatch, {"choices": [{"message": {"content": "在线"}}]})
    r = server.app.test_client().post("/api/engine/llm/test",
                                      json={"base": "https://other.example.test/v1", "model": "m"})
    assert r.status_code == 400 and sent == []


def test_saved_key_is_reused_for_the_saved_endpoint(monkeypatch):
    _saved(monkeypatch)
    sent = _capture(monkeypatch, {"data": [{"id": "m1"}]})
    for body in ({}, {"base": SAVED_BASE + "/"}):
        r = server.app.test_client().post("/api/engine/llm/models", json=body)
        assert r.get_json()["models"] == ["m1"]
    assert [s["auth"] for s in sent] == ["Bearer " + SAVED_KEY] * 2
    assert all(s["url"] == SAVED_BASE + "/models" for s in sent)


def test_explicit_key_goes_to_the_endpoint_being_tested(monkeypatch):
    _saved(monkeypatch)
    sent = _capture(monkeypatch, {"choices": [{"message": {"content": "在线"}}]})
    r = server.app.test_client().post("/api/engine/llm/test", json={
        "base": "https://other.example.test/v1", "key": "sk-other-abcdefgh", "model": "m", "timeout": "abc"})
    assert r.get_json()["ok"] is True
    assert sent[0]["auth"] == "Bearer sk-other-abcdefgh" and sent[0]["timeout"] == 60


def test_test_timeout_is_bounded(monkeypatch):
    _saved(monkeypatch)
    sent = _capture(monkeypatch, {"choices": [{"message": {"content": "在线"}}]})
    server.app.test_client().post("/api/engine/llm/test", json={"timeout": 99999})
    assert sent[0]["timeout"] == 300


def _clean_llm_env(monkeypatch):
    # Applying config also replaces the process-wide registered runtime.
    ar = sys.modules["agent_runtime"]
    monkeypatch.setattr(ar, "_REGISTRY", dict(ar._REGISTRY))
    for var in ("CLAW_DRIVER", *srv_engine.LLM_ENV.values()):
        # Track absent keys too: _apply_engine_cfg writes directly to os.environ.
        # delenv alone records nothing when the key did not exist at test entry.
        monkeypatch.setenv(var, "")
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(srv_engine, "_ENV_LOCKED_AT_BOOT", set())


def test_reapplying_config_switches_endpoint_and_model_with_the_key(monkeypatch):
    _clean_llm_env(monkeypatch)
    srv_engine._apply_engine_cfg({"llm": {"base": "https://a.example.test/v1", "key": "key-a-12345678", "model": "m1"}})
    srv_engine._apply_engine_cfg({"llm": {"base": "https://b.example.test/v1", "key": "key-b-12345678", "model": "m2"}})
    import os
    assert os.environ["DATAMIND_LLM_BASE"] == "https://b.example.test/v1"
    assert os.environ["DATAMIND_LLM_MODEL"] == "m2"
    assert os.environ["DATAMIND_LLM_KEY"] == "key-b-12345678"


def test_endpoint_injected_at_boot_is_not_overridden_by_saved_config(monkeypatch):
    _clean_llm_env(monkeypatch)
    monkeypatch.setenv("DATAMIND_LLM_BASE", "https://ops.example.test/v1")
    monkeypatch.setattr(srv_engine, "_ENV_LOCKED_AT_BOOT", {"DATAMIND_LLM_BASE"})
    srv_engine._apply_engine_cfg({"llm": {"base": "https://ui.example.test/v1", "key": "key-ui-12345678"}})
    import os
    assert os.environ["DATAMIND_LLM_BASE"] == "https://ops.example.test/v1"


def test_clearing_the_endpoint_unregisters_the_driver(monkeypatch):
    _clean_llm_env(monkeypatch)
    ar = sys.modules["agent_runtime"]
    monkeypatch.setitem(ar._REGISTRY, "openai", ar._REGISTRY.get("openai"))
    monkeypatch.setenv("DATAMIND_LLM_BASE", "https://a.example.test/v1")
    monkeypatch.setenv("DATAMIND_LLM_KEY", "key-a-12345678")
    assert openai_runtime.register(ar) is True and "openai" in ar.available()
    monkeypatch.delenv("DATAMIND_LLM_BASE")
    assert openai_runtime.register(ar) is False
    assert "openai" not in ar.available()

def test_incompatible_chat_payloads_do_not_become_success_or_server_error(monkeypatch):
    _saved(monkeypatch)
    for body in ([], {"choices": {}}, {"choices": [None]}, {"choices": [{"message": ["无正文"]}]},
                 {"choices": [{"message": {"content": 1}}]}, {"choices": [{"message": {}}]}):
        _capture(monkeypatch, body)
        response = server.app.test_client().post("/api/engine/llm/test", json={})
        assert response.status_code == 200
        data = response.get_json()
        assert not data["ok"] and data["error"]


def test_endpoint_distinguishes_truncation_and_malformed_optional_fields(monkeypatch):
    _saved(monkeypatch)
    _capture(monkeypatch, {"choices": [{"message": {"content": None}, "finish_reason": "length"}]})
    data = server.app.test_client().post("/api/engine/llm/test", json={}).get_json()
    assert not data["ok"] and "回复上限" in data["error"]
    _capture(monkeypatch, {"choices": [{"message": {"content": "在线", "reasoning_content": 9}}], "usage": "?"})
    data = server.app.test_client().post("/api/engine/llm/test", json={}).get_json()
    assert data["ok"] and data["reply"] == "在线" and data["reasoning_chars"] == 0


def test_malformed_model_list_has_a_readable_error(monkeypatch):
    _saved(monkeypatch)
    for body in (None, {"data": 4}, {"data": [None, "id"]}):
        _capture(monkeypatch, body)
        response = server.app.test_client().post("/api/engine/llm/models", json={})
        assert response.status_code == 200 and "error" in response.get_json()
    _capture(monkeypatch, {"data": [None, {}, {"id": "a"}, {"id": "a"}, {"id": "b"}]})
    data = server.app.test_client().post("/api/engine/llm/models", json={}).get_json()
    assert data == {"count": 2, "models": ["a", "b"]}


def test_config_edit_is_atomic_and_preserves_locked_endpoint(monkeypatch, runtime_queue):
    import os
    from copy import deepcopy

    runtime_queue()
    saved = {"driver": "hermes", "llm": {"model": "before"}}
    _saved(monkeypatch)
    monkeypatch.setattr(bp_engine, "_load_engine_cfg", lambda: deepcopy(saved))
    monkeypatch.setattr(bp_engine, "_save_engine_cfg", saved.update)
    monkeypatch.setattr(bp_engine, "_apply_engine_cfg", lambda cfg: None)
    monkeypatch.setattr(bp_engine, "_ENV_LOCKED_AT_BOOT", {"DATAMIND_LLM_BASE"})

    def save(**settings):
        return server.app.test_client().post("/api/engine/config", json=settings)

    for invalid in (0, False, "²", "1" * 4500):
        assert save(llm={"base": "", "timeout": invalid}).status_code == 400
        assert os.getenv("DATAMIND_LLM_BASE") == SAVED_BASE
        assert saved["driver"] == "hermes"
    result = save(llm={"base": SAVED_BASE, "key": SAVED_KEY, "timeout": 7, "max_tokens": 256})
    assert result.json["switched_from"] == "hermes"
    assert saved["driver"] == "openai" and saved["llm"]["timeout"] == "7"
    assert SAVED_KEY not in result.text
    assert save(llm={"base": "", "model": ""}).status_code == 200
    assert "model" not in saved["llm"]
    assert os.getenv("DATAMIND_LLM_BASE") == SAVED_BASE
    assert save(driver="openai").status_code == 200


def test_test_endpoints_handle_http_errors_without_echoing_credentials(monkeypatch):
    import io
    from urllib.error import HTTPError

    _saved(monkeypatch)
    monkeypatch.delenv("DATAMIND_LLM_MODEL")
    c = server.app.test_client()
    url = "/api/engine/llm/test"
    assert c.post(url, json={}).status_code == 400
    assert c.post(url, json={"base": "file:///invalid", "key": "unused"}).status_code == 400

    def unavailable(req, timeout):
        if req.data:
            assert json.loads(req.data)["max_tokens"] == 1024
            raise HTTPError(req.full_url, 429, "limited", {}, io.BytesIO(SAVED_KEY.encode()))
        raise OSError("unavailable " + SAVED_KEY)

    monkeypatch.setattr(bp_engine.urllib.request, "urlopen", unavailable)
    response = c.post(url, json={"model": "m", "max_tokens": "invalid"})
    assert response.json["error"] == "HTTP 429" and SAVED_KEY not in response.text
    listing = c.post("/api/engine/llm/models", json={})
    assert listing.json["models"] == [] and SAVED_KEY not in listing.text


def test_driver_connection_needs_a_usable_response(runtime_queue):
    _, calls = runtime_queue("OK", "", OSError("offline"))
    client = server.app.test_client()
    results = [client.post("/api/engine/test", json={"driver": "openai"}).json for _ in range(3)]
    assert [r["ok"] for r in results] == [True, False, False]
    assert len(calls) == 3


def test_runtime_reuse_and_key_precedence(monkeypatch):
    import os

    _clean_llm_env(monkeypatch)
    monkeypatch.setattr(srv_engine, "_RT_CACHE", {})
    monkeypatch.setattr(sys.modules["agent_runtime"], "get_runtime", lambda name: object())
    instance = srv_engine.runtime_cached("hermes")
    assert instance is srv_engine.runtime_cached("hermes")
    monkeypatch.delenv("DATAMIND_PIN_DRIVER", raising=False)
    monkeypatch.setenv("CLAW_DRIVER", "unknown")
    assert srv_engine._drv_order(["a", "b"]) == ("a", "b")
    monkeypatch.setenv("OPENAI_API_KEY", "deployment")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("ZHIPU_API_KEY", "")
    monkeypatch.delattr(openai_runtime, "register")
    srv_engine._apply_engine_cfg(
        {
            "keys": {
                "OPENAI_API_KEY": "local",
                "ANTHROPIC_API_KEY": "configured",
                "ZHIPU_API_KEY": "",
                "UNSUPPORTED_KEY": "ignored",
            }
        }
    )
    assert os.environ["OPENAI_API_KEY"] == "deployment" and os.environ["ANTHROPIC_API_KEY"] == "configured"
    assert "ZHIPU_API_KEY" not in os.environ and os.getenv("UNSUPPORTED_KEY") != "ignored"
    assert instance is not srv_engine.runtime_cached("hermes")


def test_clear_saved_key_and_invalid_config_shape(monkeypatch):
    import os

    saved = {}
    monkeypatch.setattr(bp_engine, "_load_engine_cfg", lambda: {"keys": {"OPENAI_API_KEY": "previous"}})
    monkeypatch.setattr(bp_engine, "_save_engine_cfg", saved.update)
    monkeypatch.setattr(bp_engine, "_apply_engine_cfg", lambda cfg: None)
    monkeypatch.setenv("OPENAI_API_KEY", "previous")
    client = server.app.test_client()
    assert client.post("/api/engine/config", json=[]).status_code == 400
    assert client.post("/api/engine/config", json={"keys": {"OPENAI_API_KEY": ""}}).status_code == 200
    assert saved["keys"] == {} and "OPENAI_API_KEY" not in os.environ


def test_saved_key_changes_only_with_matching_endpoint(monkeypatch, runtime_queue):
    from copy import deepcopy

    _clean_llm_env(monkeypatch)
    runtime_queue()
    _saved(monkeypatch)
    saved = {"llm": {"base": SAVED_BASE, "key": SAVED_KEY}}
    monkeypatch.setattr(bp_engine, "_load_engine_cfg", lambda: deepcopy(saved))
    monkeypatch.setattr(bp_engine, "_save_engine_cfg", saved.update)
    monkeypatch.setattr(bp_engine, "_apply_engine_cfg", lambda cfg: None)
    client = server.app.test_client()

    def update(**fields):
        return client.post("/api/engine/config", json={"llm": fields})

    other = "https://new.example.test/v1"
    assert update(base=other).status_code == 400
    assert update(key="x" * 401).status_code == 400
    assert update(base=["bad"]).status_code == 400
    assert saved["llm"] == {"base": SAVED_BASE, "key": SAVED_KEY}
    assert update(base=SAVED_BASE + "/", model="m2").status_code == 200
    assert saved["llm"]["key"] == SAVED_KEY
    assert update(base=other, key="local-test").status_code == 200
    assert saved["llm"]["base"] == other and saved["llm"]["key"] == "local-test"
    assert update(base="").status_code == 200
    assert "key" not in saved["llm"]


def test_locked_engine_configuration_and_key_rotation(monkeypatch, runtime_queue):
    from copy import deepcopy
    import os

    _clean_llm_env(monkeypatch)
    runtime_queue()
    _saved(monkeypatch)
    locks = {"DATAMIND_LLM_BASE", "DATAMIND_LLM_KEY", "OPENAI_API_KEY"}
    monkeypatch.setattr(bp_engine, "_ENV_LOCKED_AT_BOOT", locks)
    monkeypatch.setattr(srv_engine, "_ENV_LOCKED_AT_BOOT", locks)
    saved = {"llm": {"base": "https://other.example.test", "key": "previous"}}
    monkeypatch.setenv("OPENAI_API_KEY", "deployment")
    monkeypatch.setenv("MOONSHOT_API_KEY", "before")
    monkeypatch.setattr(bp_engine, "_load_engine_cfg", lambda: deepcopy(saved))
    monkeypatch.setattr(bp_engine, "_save_engine_cfg", saved.update)
    monkeypatch.setattr(openai_runtime, "register", lambda ar: None)
    client = server.app.test_client()
    url = "/api/engine/config"
    srv_engine._apply_engine_cfg(saved)
    assert os.getenv("DATAMIND_LLM_KEY") == SAVED_KEY
    assert client.get(url).json["llm"]["env_locked"] == ["base", "key"]
    for body in ({"llm": {"base": "https://other.example.test"}}, {"llm": {"key": "changed"}},
                 {"keys": {"OPENAI_API_KEY": ""}}, {"keys": {"MOONSHOT_API_KEY": "x" * 201}}):
        assert client.post(url, json=body).status_code == 400
    assert os.getenv("OPENAI_API_KEY") == "deployment" and os.getenv("MOONSHOT_API_KEY") == "before"
    for value in ("first-local", "updated-local"):
        response = client.post(url, json={"keys": {"MOONSHOT_API_KEY": value}})
        assert response.status_code == 200 and value not in response.text
        assert os.getenv("MOONSHOT_API_KEY") == saved["keys"]["MOONSHOT_API_KEY"] == value
    locks.remove("DATAMIND_LLM_KEY")
    srv_engine._apply_engine_cfg(saved)
    assert "DATAMIND_LLM_KEY" not in os.environ
    assert client.post(url, json={"llm": {"key": "new-local"}}).status_code == 200
    assert saved["llm"]["base"] == SAVED_BASE and os.getenv("DATAMIND_LLM_KEY") == "new-local"
