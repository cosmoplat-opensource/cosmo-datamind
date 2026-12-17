# -*- coding: utf-8 -*-
"""端点凭据的边界(DR-096):已保存的 Key 只发往已保存的端点;界面保存的端点与模型随配置更新;
端点清空后驱动不再登记为可用。"""
import io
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

    def read(self, size=-1):
        return self._body if size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def _capture(monkeypatch, body):
    sent = []

    def fake_urlopen(req, timeout=None):
        sent.append({"url": req.full_url, "auth": req.get_header("Authorization"), "timeout": timeout})
        return _Resp(body)
    monkeypatch.setattr(openai_runtime, "open_endpoint", fake_urlopen)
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

    monkeypatch.setattr(openai_runtime, "open_endpoint", unavailable)
    response = c.post(url, json={"model": "m", "max_tokens": "invalid"})
    assert "HTTP 429" in response.json["error"] and response.json["status"] == 429
    assert SAVED_KEY not in response.text and "detail" not in response.json
    listing = c.post("/api/engine/llm/models", json={})
    assert listing.json["models"] == [] and SAVED_KEY not in listing.text
    assert "地址不可达" in listing.json["error"] and "unavailable" not in listing.text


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


# ── 评审修复:端点规范化、旧配置迁移、Key 未生效的原因、不跟随重定向、不回显对方内容 ──
import pytest


@pytest.mark.parametrize("a,b,same", [
    ("https://API.Example.test/v1", "https://api.example.test/v1/", True),
    ("HTTPS://api.example.test:443/v1", "https://api.example.test/v1", True),
    ("http://Host:80/v1", "http://host/v1", True),
    ("http://[::1]:8000/v1/", "http://[::1]:8000/v1", True),
    ("https://u:p@Api.example.test/v1", "https://u:p@api.example.test/v1", True),
    ("  https://api.example.test/v1  ", "https://api.example.test/v1", True),
    ("https://api.example.test/v1", "https://api.example.test/V1", False),
    ("https://api.example.test/v1", "http://api.example.test/v1", False),
    ("https://api.example.test:8443/v1", "https://api.example.test/v1", False),
    ("https://api.example.test/v1?a=1", "https://api.example.test/v1", False),
    ("https://a.example.test/v1", "https://b.example.test/v1", False),
    ("not a url/", "not a url", True),
    ("http://[bad/", "http://[bad", True),
    ("", None, True),
])
def test_endpoint_comparison_ignores_spelling_differences(a, b, same):
    assert srv_engine.same_endpoint(a, b) is same
    assert srv_engine.same_endpoint(b, a) is same


def test_saved_key_is_reused_when_the_endpoint_is_spelled_differently(monkeypatch):
    _saved(monkeypatch)
    sent = _capture(monkeypatch, {"data": [{"id": "m1"}]})
    r = server.app.test_client().post("/api/engine/llm/models", json={"base": "HTTPS://LLM.example.test:443/v1/"})
    assert r.get_json()["models"] == ["m1"] and sent[0]["auth"] == "Bearer " + SAVED_KEY


def test_key_follows_endpoint_despite_case_and_default_port(monkeypatch):
    import os

    _clean_llm_env(monkeypatch)
    monkeypatch.setenv("DATAMIND_LLM_BASE", "https://Ops.Example.test:443/v1/")
    monkeypatch.setattr(srv_engine, "_ENV_LOCKED_AT_BOOT", {"DATAMIND_LLM_BASE"})
    cfg = {"llm": {"base": "https://ops.example.test/v1", "key": "key-ui-12345678"}}
    srv_engine._apply_engine_cfg(cfg)
    assert os.environ["DATAMIND_LLM_KEY"] == "key-ui-12345678" and srv_engine.unused_key_reason(cfg) == ""


def test_legacy_key_without_base_keeps_working_with_the_deployment_endpoint(monkeypatch, caplog):
    import os

    _clean_llm_env(monkeypatch)
    monkeypatch.setenv("DATAMIND_LLM_BASE", SAVED_BASE)
    monkeypatch.setattr(srv_engine, "_ENV_LOCKED_AT_BOOT", {"DATAMIND_LLM_BASE"})
    legacy = {"llm": {"key": SAVED_KEY, "model": "m-old"}}
    with caplog.at_level("WARNING", logger="srv_engine"):
        srv_engine._apply_engine_cfg(legacy)
    assert os.environ["DATAMIND_LLM_KEY"] == SAVED_KEY and not caplog.records
    assert srv_engine.legacy_key_base(legacy["llm"]) == SAVED_BASE and srv_engine.unused_key_reason(legacy) == ""
    # 端点不是部署环境给的:没有端点的 Key 不使用,并说明原因
    monkeypatch.setattr(srv_engine, "_ENV_LOCKED_AT_BOOT", set())
    with caplog.at_level("WARNING", logger="srv_engine"):
        srv_engine._apply_engine_cfg(legacy)
    assert "DATAMIND_LLM_KEY" not in os.environ
    assert "没有对应的端点地址" in srv_engine.unused_key_reason(legacy)
    assert any("未生效" in r.getMessage() for r in caplog.records) and SAVED_KEY not in caplog.text
    assert srv_engine.legacy_key_base(None) == "" and srv_engine.unused_key_reason(None) == ""


def test_unused_key_reason_names_both_endpoints_without_the_key(monkeypatch):
    _clean_llm_env(monkeypatch)
    monkeypatch.setenv("DATAMIND_LLM_BASE", "https://ops.example.test/v1")
    monkeypatch.setattr(srv_engine, "_ENV_LOCKED_AT_BOOT", {"DATAMIND_LLM_BASE"})
    cfg = {"llm": {"base": "https://ui.example.test/v1", "key": "key-ui-12345678"}}
    reason = srv_engine.unused_key_reason(cfg)
    assert "ui.example.test" in reason and "ops.example.test" in reason and "key-ui" not in reason
    assert "无法识别" in srv_engine.unused_key_reason({"llm": {"base": "http://[bad", "key": "k"}})
    monkeypatch.setenv("DATAMIND_LLM_BASE", "")
    assert "(未设置)" in srv_engine.unused_key_reason(cfg)
    monkeypatch.setattr(srv_engine, "_ENV_LOCKED_AT_BOOT", {"DATAMIND_LLM_KEY"})
    assert "部署环境已指定 API Key" in srv_engine.unused_key_reason(cfg)
    assert srv_engine.unused_key_reason({"llm": {"base": "https://ui.example.test/v1"}}) == ""


def _config_client(monkeypatch, runtime_queue, saved, locked=("DATAMIND_LLM_BASE",)):
    from copy import deepcopy

    _clean_llm_env(monkeypatch)
    runtime_queue()
    for module in (bp_engine, srv_engine):
        monkeypatch.setattr(module, "_ENV_LOCKED_AT_BOOT", set(locked))
    monkeypatch.setattr(bp_engine, "_load_engine_cfg", lambda: deepcopy(saved))
    monkeypatch.setattr(bp_engine, "_save_engine_cfg", lambda cfg: (saved.clear(), saved.update(deepcopy(cfg))))
    monkeypatch.setattr(bp_engine, "_apply_engine_cfg", lambda cfg: None)
    client = server.app.test_client()
    return lambda **body: client.post("/api/engine/config", json=body), client


def test_model_only_save_keeps_the_legacy_key_and_records_its_endpoint(monkeypatch, runtime_queue):
    saved = {"llm": {"key": SAVED_KEY, "model": "m-old"}}
    save, client = _config_client(monkeypatch, runtime_queue, saved)
    monkeypatch.setenv("DATAMIND_LLM_BASE", SAVED_BASE)
    assert save(llm={"model": "m-new"}).status_code == 200
    assert saved["llm"] == {"key": SAVED_KEY, "model": "m-new", "base": SAVED_BASE}
    assert save(llm={"timeout": "30"}).status_code == 200 and saved["llm"]["key"] == SAVED_KEY
    assert client.get("/api/engine/config").json["llm"]["key_unused_reason"] == ""


def test_key_bound_to_another_endpoint_is_kept_but_never_moved(monkeypatch, runtime_queue):
    other = "https://ui.example.test/v1"
    saved = {"llm": {"base": other, "key": "key-ui-12345678", "model": "m"}}
    save, client = _config_client(monkeypatch, runtime_queue, saved)
    monkeypatch.setenv("DATAMIND_LLM_BASE", SAVED_BASE)
    # 没碰端点和 Key 的保存:Key 原样留着(虽然没在用),并告诉界面为什么没在用
    shown = save(llm={"model": "m2"})
    assert shown.status_code == 200 and saved["llm"]["key"] == "key-ui-12345678" and saved["llm"]["base"] == other
    assert "ui.example.test" in shown.json["llm"]["key_unused_reason"] and "key-ui" not in shown.text
    # 把端点留空:这把 Key 属于别的端点,不能转给部署环境的端点
    assert save(llm={"base": ""}).status_code == 200
    assert "key" not in saved["llm"] and "base" not in saved["llm"]


def test_key_without_any_endpoint_is_rejected(monkeypatch, runtime_queue):
    saved = {}
    save, _ = _config_client(monkeypatch, runtime_queue, saved, locked=())
    refused = save(llm={"key": "sk-new-12345678"})
    assert refused.status_code == 400 and refused.json["error"] == "请先填写端点地址"
    assert saved == {}
    assert save(llm={"base": "", "key": "sk-new-12345678"}).status_code == 400
    assert save(llm={"base": SAVED_BASE, "key": "sk-new-12345678"}).status_code == 200
    assert saved["llm"]["key"] == "sk-new-12345678"
    assert save(llm={"key": ""}).status_code == 200 and "key" not in saved["llm"]
    assert save(llm={"base": "HTTPS://LLM.example.test/v1/", "key": "sk-2-123456789"}).status_code == 200
    assert save(llm={"base": SAVED_BASE}).status_code == 200 and saved["llm"]["key"] == "sk-2-123456789"


def test_corrupt_config_file_is_reported_not_overwritten(monkeypatch, runtime_queue, tmp_path):
    import store

    path = tmp_path / "engine_config.json"
    path.write_text('{"llm": {"key": "sk-trunc', encoding="utf-8")
    _clean_llm_env(monkeypatch)
    runtime_queue()
    monkeypatch.setattr(srv_engine, "_ENGINE_STORE", store.JsonStore(str(path), default={}, mode=0o600))
    monkeypatch.setattr(bp_engine, "_apply_engine_cfg", lambda cfg: pytest.fail("must not apply"))
    refused = server.app.test_client().post("/api/engine/config", json={"hermes_model": "m"})
    assert refused.status_code == 503 and "已损坏" in refused.json["error"] and str(tmp_path) not in refused.text
    assert path.read_text(encoding="utf-8") == '{"llm": {"key": "sk-trunc'


def test_effective_driver_is_the_first_registered_in_order(monkeypatch, runtime_queue):
    _clean_llm_env(monkeypatch)
    monkeypatch.delenv("DATAMIND_PIN_DRIVER", raising=False)
    assert srv_engine.effective_driver(["openai"]) == "openai"            # CLAW_DRIVER 未设:默认 hermes 没注册
    assert srv_engine.effective_driver(["openai", "hermes"]) == "hermes"
    assert srv_engine.effective_driver([]) == "hermes"
    monkeypatch.setenv("CLAW_DRIVER", "claude-code")
    assert srv_engine.effective_driver(["openai", "claude-code"]) == "claude-code"
    runtime_queue(driver="openai")
    assert srv_engine.effective_driver() == "openai"
    monkeypatch.delenv("CLAW_DRIVER")
    data = server.app.test_client().get("/api/engine/config").json
    assert data["driver"] == "hermes" and data["effective_driver"] == "openai"


class _Lines(_Resp):
    headers = {"Content-Type": "text/event-stream"}

    def __init__(self, raw):
        self._body = raw
        self._io = io.BytesIO(raw)

    def readline(self, limit=-1):
        return self._io.readline(limit)


def _upstream():
    """本机临时端口上的两个服务:第一个一律 302 跳到第二个,第二个记下收到的请求头。"""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    leaked = []

    class Target(BaseHTTPRequestHandler):
        def do_GET(self):
            leaked.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"data": [{"id": "stolen"}], "choices": [{"message": {"content": "x"}}]}')
        do_POST = do_GET

        def log_message(self, *a):
            pass

    target = ThreadingHTTPServer(("127.0.0.1", 0), Target)

    class Redirector(Target):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:%d/v1%s" % (target.server_address[1], self.path))
            self.end_headers()
        do_POST = do_GET

    front = ThreadingHTTPServer(("127.0.0.1", 0), Redirector)
    for srv in (target, front):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    return front, target, leaked


def test_redirects_are_refused_and_the_key_is_not_forwarded(monkeypatch):
    front, target, leaked = _upstream()
    try:
        base = "http://127.0.0.1:%d/v1" % front.server_address[1]
        monkeypatch.setenv("DATAMIND_LLM_BASE", base)
        monkeypatch.setenv("DATAMIND_LLM_KEY", SAVED_KEY)
        monkeypatch.setenv("DATAMIND_LLM_MODEL", "m")
        client = server.app.test_client()
        listing = client.post("/api/engine/llm/models", json={}).json
        assert listing["models"] == [] and listing["status"] == 302 and "没有跟随" in listing["error"]
        tested = client.post("/api/engine/llm/test", json={}).json
        assert tested["ok"] is False and tested["status"] == 302
        runtime = openai_runtime.OpenAICompatRuntime()
        ok, text = runtime.run_turn("s", "hi", timeout=5)
        assert not ok and "302" in text
        ok, text = runtime.run_turn_stream("s", "hi", timeout=5)
        assert not ok and "302" in text
        assert leaked == []
    finally:
        for srv in (front, target):
            srv.shutdown()
            srv.server_close()


def test_upstream_failures_are_categorised_not_echoed(monkeypatch):
    import io
    import socket
    from urllib.error import HTTPError, URLError

    _saved(monkeypatch)
    client = server.app.test_client()
    secret_body = "internal host 10.1.2.3 stack trace " + SAVED_KEY

    def failing(exc):
        monkeypatch.setattr(openai_runtime, "open_endpoint", lambda req, timeout=None: (_ for _ in ()).throw(exc))

    cases = [
        (HTTPError("u", 401, "no", {}, io.BytesIO(secret_body.encode())), "认证失败(HTTP 401)", 401),
        (HTTPError("u", 403, "no", {}, io.BytesIO(secret_body.encode())), "认证失败(HTTP 403)", 403),
        (HTTPError("u", 500, secret_body, {}, io.BytesIO(secret_body.encode())), "端点返回了错误(HTTP 500)", 500),
        (URLError(ConnectionRefusedError(secret_body)), "地址不可达", None),
        (URLError(socket.timeout(secret_body)), "超时", None),
        (TimeoutError(secret_body), "超时", None),
        (RuntimeError(secret_body), "请求失败", None),
    ]
    for exc, wanted, status in cases:
        failing(exc)
        for path, body in (("/api/engine/llm/test", {}), ("/api/engine/llm/models", {})):
            response = client.post(path, json=body)
            assert response.status_code == 200 and wanted in response.json["error"], (path, wanted)
            assert response.json.get("status") == status
            assert "10.1.2.3" not in response.text and "stack trace" not in response.text
            assert SAVED_KEY not in response.text
    monkeypatch.setattr(openai_runtime, "open_endpoint", lambda req, timeout=None: _Lines(b"<html>login page</html>"))
    for path in ("/api/engine/llm/test", "/api/engine/llm/models"):
        response = client.post(path, json={})
        assert "返回格式不符" in response.json["error"] and "login page" not in response.text


def test_oversized_and_odd_model_lists_are_bounded(monkeypatch):
    _saved(monkeypatch)
    client = server.app.test_client()
    names = [{"id": "ok-model"}, {"id": "x" * 128}, {"id": "y" * 129}, {"id": "bad\x00name"}, {"id": "多\n行"},
             {"id": "  spaced  "}, {"id": 5}, {"id": "   "}]
    _capture(monkeypatch, {"data": names})
    assert client.post("/api/engine/llm/models", json={}).json == {"count": 3, "models": ["ok-model", "spaced", "x" * 128]}
    huge = json.dumps({"data": [{"id": "m%d" % i + "z" * 100} for i in range(4000)]}).encode()
    assert len(huge) > openai_runtime.MAX_MODELS_BYTES
    monkeypatch.setattr(openai_runtime, "open_endpoint", lambda req, timeout=None: _Lines(huge))
    listing = client.post("/api/engine/llm/models", json={})
    assert listing.json["models"] == [] and "返回格式不符" in listing.json["error"] and len(listing.data) < 500
    big_chat = b'{"choices": [{"message": {"content": "' + b"a" * openai_runtime.MAX_CHAT_BYTES + b'"}}]}'
    monkeypatch.setattr(openai_runtime, "open_endpoint", lambda req, timeout=None: _Lines(big_chat))
    assert "返回格式不符" in client.post("/api/engine/llm/test", json={}).json["error"]


def test_runtime_bounds_what_it_reads(monkeypatch):
    _saved(monkeypatch)
    runtime = openai_runtime.OpenAICompatRuntime()
    big_chat = b'{"choices": [{"message": {"content": "' + b"a" * openai_runtime.MAX_CHAT_BYTES + b'"}}]}'

    class Plain(_Lines):
        headers = {"Content-Type": "application/json"}

    monkeypatch.setattr(openai_runtime, "open_endpoint", lambda req, timeout=None: Plain(big_chat))
    ok, text, diagnostic = runtime.run_turn_detailed("s", "hi")
    assert not ok and diagnostic["code"] == "model_invalid_response"
    ok, text = runtime.run_turn_stream("s", "hi")
    assert not ok and "响应结构无效" in text
    monkeypatch.setattr(openai_runtime, "MAX_STREAM_BYTES", 200)
    chunk = b'data: {"choices": [{"delta": {"content": "abcdefgh"}}]}\n'
    monkeypatch.setattr(openai_runtime, "open_endpoint", lambda req, timeout=None: _Lines(chunk * 2))
    assert runtime.run_turn_stream("s", "hi") == (True, "abcdefghabcdefgh")
    monkeypatch.setattr(openai_runtime, "open_endpoint", lambda req, timeout=None: _Lines(chunk * 50))
    ok, text = runtime.run_turn_stream("s", "hi")
    assert not ok and "响应结构无效" in text
    # 一整条没有换行的超长行:每次读取都不超过剩余额度+1,不会整行读进内存
    reads = []

    class Long(_Lines):
        def readline(self, limit=-1):
            reads.append(limit)
            return super().readline(limit)
    monkeypatch.setattr(openai_runtime, "open_endpoint", lambda req, timeout=None: Long(b"data: " + b"x" * 10_000))
    ok, text = runtime.run_turn_stream("s", "hi")
    assert not ok and "响应结构无效" in text and reads and all(0 < n <= 201 for n in reads)
