"""字段类型不对时回 400 并说明是哪个字段,不能报服务内部错误。"""
import pytest

import server

client = server.app.test_client()


@pytest.mark.parametrize("value", [True, -1, 1.5, ["a"], {"a": 1}])
@pytest.mark.parametrize("path,field", [
    ("/api/viz/run", "sql"), ("/api/viz/save", "name"), ("/api/ont/save", "name"), ("/api/ont/forge", "name"),
    ("/api/ont/chat", "message"), ("/api/ont/maturity", "object"), ("/api/ont/decide/demo", "object"),
    ("/api/chat/save_skill", "question"), ("/api/build/connect", "name"), ("/api/build/connect", "path")])
def test_text_fields_must_be_strings(path, field, value):
    response = client.post(path, json={"graph": "demo", field: value})
    assert response.status_code == 400 and response.json["field"] == field


def test_other_malformed_values_are_rejected():
    assert client.post("/api/build/asset/delete", json={"name": "a\u0000"}).status_code == 400
    for limit in ("abc", "-1", "1.5"):
        assert client.get("/api/ont/rejected-patterns?limit=" + limit).status_code == 400
    assert client.get("/api/ont/rejected-patterns?limit=99999").status_code == 200
    # 名称为空按没填处理,不算类型错误
    assert "须为字符串" not in client.post("/api/viz/run", json={"sql": None}).get_data(as_text=True)
