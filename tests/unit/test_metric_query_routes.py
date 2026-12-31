"""Lineage and immediate reads must identify the same metric and the same physical columns."""

import pytest
import server
from tests.patching import patch_everywhere


@pytest.fixture
def sales(make_sqlite, monkeypatch):
    path = make_sqlite({"sales": ("stamp TEXT, amount REAL", [("2024-02-01", 3.0), ("2024-02-02", 7.0)])})
    ir = {"objects": [{"table": "sales", "attrs": [{"col": "stamp", "type": "DATE"}]}], "metric_layers": {"atomic": []}}
    patch_everywhere(monkeypatch, "load_ir_edited", lambda key: ir)
    monkeypatch.setattr(server, "_source_graph_path", lambda data: path)
    return ir["metric_layers"]["atomic"]


def get(name, route="quick"):
    return server.app.test_client().get("/api/metric/" + route, query_string={"graph": "sales", "name": name})


def test_ambiguous_name_requires_metric_id(sales):
    sales.extend(
        dict(table="sales", name="金额", measure={"col": "amount", "agg": agg}, id=agg) for agg in ("sum", "avg")
    )
    for endpoint in ("lineage", "quick"):
        assert get("金额", endpoint).status_code == 409
        assert get("avg", endpoint).status_code == 200
    assert get("avg").json["metric"] == "金额" and get("avg").json["agg"] == "avg"


@pytest.mark.parametrize("name", ["余额", "完成率"])
def test_snapshot_and_ratio_are_labeled_as_heuristic(sales, name):
    sales.append(dict(name=name, table="sales", value_col="amount"))
    assert get(name).status_code == 409
    result = server.app.test_client().get("/api/metric/quick", query_string={
        "name": name, "graph": "sales", "preview": "mean"}).json
    name += "（观测均值）"
    assert result["metric"] == name
    assert result["status"] == "heuristic" and result["agg"] == "avg"
    assert result["data"]["rows"][0][name] == 5


@pytest.mark.parametrize(
    "binding",
    [
        {"table": "bad name"},
        {"value_col": ""},
        {"value_col": "unknown"},
        {"measure": {"agg": "total", "col": "amount"}},
        {"measure": {"agg": "sum", "col": "missing"}},
    ],
)
def test_unbound_columns_never_return_a_zero_total(sales, binding):
    sales.append({"name": "收入", "table": "sales", "value_col": "amount", **binding})
    result = get("收入")
    assert result.status_code == 400 and "error" in result.json and "data" not in result.json


def test_all_metric_routes_reject_invalid_graph():
    for path in ("/api/metrics", "/api/metric/lineage", "/api/metric/quick"):
        assert server.app.test_client().get(path, query_string={"graph": "invalid key"}).status_code == 400


def test_missing_and_unbound_metric_and_legacy_query_failure(sales, monkeypatch):
    from unittest.mock import Mock

    assert get("missing").status_code == 404
    sales.extend([dict(name="未绑定"), dict(name="销量", table="sales", value_col="amount")])
    assert get("未绑定").status_code == 404
    governance = Mock()
    monkeypatch.setattr(server, "_governance", lambda db: governance)
    governance.blocking.return_value = "数据质量异常"
    assert get("销量").status_code == 409
    governance.blocking.return_value = ""
    monkeypatch.setattr(server, "q", Mock(side_effect=ValueError("offline")))
    failed = get("销量")
    assert failed.status_code == 400 and "指标查询失败" in failed.json["error"]
    assert "offline" not in failed.get_data(as_text=True)
    assert "sales" in failed.json["sql"]


def test_a_grain_written_as_one_word_is_not_read_as_its_first_letter(sales):
    sales.append({"name": "收入", "table": "sales", "measure": {"agg": "sum", "col": "amount"}, "time": {"col": "stamp", "grain": "day"}})
    result = get("收入")
    assert result.status_code == 200, result.json
    assert [row["期间"] for row in result.json["data"]["rows"]] == ["2024-02-01", "2024-02-02"]
