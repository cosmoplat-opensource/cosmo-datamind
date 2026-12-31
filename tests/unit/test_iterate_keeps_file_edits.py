"""继续构建不覆盖直接写进构建文件的人工结论(DR-215 核对)。

关系的人审写在编辑记录里,由 DR-097 保证;指标认证(/api/metric/status)、对象成熟度(/api/ont/maturity)
直接写进构建文件。继续构建时合并以基础本体为准,这些结论不因模型本轮给出的新内容而被改写或撤销。"""
import json

import build_assembly


def _merge(base, new):
    return build_assembly._merge_ir(json.loads(json.dumps(base)), json.loads(json.dumps(new)))[0]


def test_a_certified_metric_and_reviewed_object_fields_survive_a_new_round():
    base = {"objects": [{"name": "A", "table": "a", "maturity": "Released", "definition": "人工写的定义"}],
            "relations": [],
            "metric_layers": {"atomic": [{"id": "m1", "name": "销售额", "status": "certified", "certified_by": "张三",
                                          "measure": {"col": "x", "agg": "sum"}}]}}
    new = {"objects": [{"name": "A", "table": "a", "definition": "模型新写的定义"},
                       {"name": "B", "table": "b"}],
           "relations": [],
           "metric_layers": {"atomic": [{"id": "m1", "name": "销售额", "status": "candidate",
                                         "measure": {"col": "x", "agg": "sum"}}]}}
    ir = _merge(base, new)
    a = next(o for o in ir["objects"] if o["name"] == "A")
    assert a["maturity"] == "Released" and a["definition"] == "人工写的定义"
    assert any(o["name"] == "B" for o in ir["objects"])                 # 新对象照常并入
    m = ir["metric_layers"]["atomic"][0]
    assert m["status"] == "certified" and m["certified_by"] == "张三"
