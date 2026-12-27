"""指标接口按 lang=en 给英文列名和计算规则,数值不变;不带参数时与原来一样(DR-226)。"""
import mcp_action_server as mcp
import server


def test_metric_routes_answer_in_the_requested_language():
    client = server.app.test_client()
    get = lambda path, lang="": client.get(f"/api/metric/{path}?graph=demo&name=实际毛利率{lang}").get_json()
    zh, en = get("contract"), get("contract", "&lang=en")
    assert "汇总:" in zh["caliber"] and zh["compiled_sql"] == en["compiled_sql"]
    assert en["caliber"].startswith("100 × SUM(gross_profit_actual) / SUM(amount)")
    zh, en = get("quick"), get("quick", "&lang=en")
    assert (zh["agg_note"], en["agg_note"]) == ("契约计算规则(确定性编译)", "registered metric definition")
    assert [(r["期间"], r["实际毛利率"]) for r in zh["data"]["rows"]] == [(r["Period"], r["实际毛利率"]) for r in en["data"]["rows"]]


def test_the_english_mcp_service_asks_for_english(monkeypatch):
    asked = []
    monkeypatch.setattr(mcp, "_text", lambda zh, en: en)

    def http(_method, path, _payload=None):
        asked.append(path)
        return ({"metric": {"name": "Sales", "status": "certified"}, "data": {"rows": []}}, None)
    mcp.call_tool("query_metric", {"name": "Sales"}, http=http)
    assert len(asked) == 2 and all(p.endswith("&lang=en") for p in asked)
