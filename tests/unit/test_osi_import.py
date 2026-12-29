"""Apache Ossie 导入(DR-239):往返一致、外部声明只作候选、不合法时不生成图谱。"""
import copy
import json
import re
from pathlib import Path

import pytest

import cq_check
import ir_shape
import metric_contract as MC
import osi_export as OE
import osi_import as OI

pytest.importorskip("jsonschema")
SAMPLES = [p for p in sorted(Path(__file__).resolve().parents[2].glob("workdir/*.json"))
           if p.name == "demo_ir.json" or p.name.startswith("built_")]
RULE = ("id", "name", "synonyms", "desc", "unit", "table", "measure", "filters", "time", "dimensions", "inputs", "formula", "decimals")


def _objects(ir):
    return {OE._key(o, i): (ir_shape.table_bindings(o), o.get("cn"), o.get("pk") or None, o.get("definition") or "",
                            [(a["col"], a.get("cn") or None, a.get("type") or None) for a in o.get("attrs") or []])
            for i, o in enumerate(ir["objects"])}


def _relations(ir, known):
    return sorted((ir_shape.relation_key(r), r["source"], r["target"], ir_shape.rel_role(r),
                   str((r.get("evidence") or {}).get("child_key")), str((r.get("evidence") or {}).get("parent_key")))
                  for r in ir_shape.bound_relations(ir) if r["source"] in known and r["target"] in known)


def _rules(ir):
    return [{"layer": name, **{k: MC.normalize(m, ir).get(k) for k in RULE}}
            for name, layer in (ir.get("metric_layers") or {}).items() for m in layer]


def _by_id(rules):
    return sorted(rules, key=lambda r: (r["layer"], r["id"]))


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.stem)
def test_sample_graphs_survive_a_round_trip(path):
    ir = json.loads(path.read_text(encoding="utf-8"))
    doc = OI.load(OE.to_yaml(ir))
    assert doc == OE.semantic_model(ir)
    back, errors = OI.to_ir(doc)
    assert errors == [] and back["import_notes"] == []
    assert _objects(back) == _objects(ir)
    assert _relations(back, _objects(ir)) == _relations(ir, _objects(ir))
    assert _by_id(_rules(back)) == _by_id(_rules(ir))
    assert {r["status"] for r in back["links"]} <= {"candidate"}
    assert {m["status"] for layer in back["metric_layers"].values() for m in layer} <= {"candidate"}


GRAPH: dict = {
    "scenario": {"name": "g"},
    "objects": [{"id": "order", "cn": "订单", "table": "orders", "pk": "id", "attrs": [
                    {"col": "id", "type": "INTEGER"}, {"col": "cust", "type": "INTEGER"}, {"col": "amount", "cn": "金额", "type": "DECIMAL(18,2)"},
                    {"col": "cost", "type": "REAL"}, {"col": "day", "type": "DATE"}, {"col": "status", "type": "TEXT"}]},
                {"id": "customer", "cn": "客户", "table": "customers", "pk": "id", "attrs": [{"col": "id", "type": "INTEGER"}]},
                {"id": "party", "cn": "往来方", "tables": ["customers", "vendors"]}],
    "links": [{"source": "order", "target": "customer", "verb": "归属", "role": "付款方", "status": "asserted", "note": "说明",
               "evidence": {"child_key": "cust", "parent_key": "id", "overlap": 99.5, "parent_unique": True}},
              {"source": "order", "target": "party", "verb": "涉及", "status": "candidate"},
              {"source": "order", "target": "customer", "verb": "送达", "status": "verified", "semantic_status": "rejected",
               "evidence": {"child_key": "cust", "parent_key": "id"}}],
    "metric_layers": {"atomic": [
        {"id": "m1", "name": "销售额", "unit": "元", "table": "orders", "measure": {"agg": "sum", "col": "amount"}, "status": "certified",
         "certified_by": "复核人", "time": {"col": "day", "grain": ["month"]}, "filters": [{"col": "status", "op": "in", "value": ["a", "it's"]}],
         "evidence": {"executed": True, "match": True}},
        {"id": "m2", "name": "成本", "unit": "元", "table": "orders", "measure": {"agg": "sum", "col": "cost"},
         "time": {"col": "day", "grain": ["month"]}, "filters": [{"col": "status", "op": "in", "value": ["a", "it's"]}]},
        {"id": "m3", "name": "旧指标", "table": "orders", "measure": {"agg": "max", "col": "cost"}, "status": "deprecated"}],
        "composite": [{"id": "m4", "name": "毛利", "unit": "元", "layer": "composite", "table": "orders", "measure": {"agg": "formula"},
                       "inputs": ["m1", "m2"], "formula": "销售额 - 成本", "decimals": 1, "time": {"col": "day", "grain": ["month"]},
                       "filters": [{"col": "status", "op": "in", "value": ["a", "it's"]}]}]},
}


def _metrics(ir):
    return {m["name"]: m for layer in ir["metric_layers"].values() for m in layer}


def test_own_export_keeps_evidence_but_no_granted_status():
    back, errors = OI.to_ir(OE.semantic_model(GRAPH))
    assert errors == []
    pay = next(r for r in back["links"] if r.get("role") == "付款方")
    assert pay["evidence"]["parent_unique"] is True and pay["evidence"]["overlap"] == 99.5 and pay["note"] == "说明"
    assert not any(cq_check.relation_is_strong(r) for r in back["links"])
    refused = next(r for r in back["links"] if r["verb"] == "送达")
    assert refused["semantic_status"] == "rejected"                   # 否决不因导入而消失
    assert next(o for o in back["objects"] if o["id"] == "party")["tables"] == ["customers", "vendors"]
    metrics = _metrics(back)
    assert metrics["销售额"]["status"] == "candidate" and "certified_by" not in metrics["销售额"]
    assert metrics["销售额"]["previous_certified_by"] == "复核人" and "match" not in metrics["销售额"]["evidence"]
    assert metrics["销售额"]["filters"][0]["value"] == ["a", "it's"]
    assert metrics["旧指标"]["status"] == "deprecated"
    assert MC.compile_sql(MC.normalize(metrics["毛利"], back)) == MC.compile_sql(MC.normalize(GRAPH["metric_layers"]["composite"][0], GRAPH))


def test_composite_metrics_are_not_exported_as_a_broken_expression():
    ready = copy.deepcopy(GRAPH)
    ready["metric_layers"]["composite"][0] = MC.normalize(ready["metric_layers"]["composite"][0], ready)
    model = OE.semantic_model(ready)["semantic_model"][0]
    assert "毛利" not in {m["name"] for m in model["metrics"]}


def _sql(text, dialect="ANSI_SQL"):
    return {"dialects": [{"dialect": dialect, "expression": text}]}


def _external(**changes):
    model = {
        "name": "shop",
        "datasets": [
            {"name": "sales", "source": "dw.public.fact_sales", "primary_key": ["id"], "description": "One row per sale",
             "ai_context": {"synonyms": ["Sale", "deal"]},
             "fields": [{"name": "id", "expression": _sql("id"), "datatype": "Integer"},
                        {"name": "revenue", "expression": _sql("sales.amt"), "datatype": "Decimal", "label": "Revenue"},
                        {"name": "state", "expression": _sql("state"), "datatype": "String"},
                        {"name": "buyer", "expression": _sql("buyer_id"), "datatype": "Integer"},
                        {"name": "net", "expression": _sql("amt - tax"), "datatype": "Decimal"}]},
            {"name": "buyers", "source": "dim_buyer", "primary_key": ["id", "region"], "fields": [{"name": "id", "expression": _sql("id")}]},
            {"name": "recent", "source": "SELECT * FROM fact_sales"}],
        "relationships": [{"name": "r", "from": "sales", "to": "buyers", "from_columns": ["buyer"], "to_columns": ["id"],
                           "ai_context": "A sale has one buyer",
                           "custom_extensions": [{"vendor_name": "datamind", "data": '{"status": "verified"}'},
                                                 {"vendor_name": "OTHER", "data": "x"}]}],
        "metrics": []}
    model.update(changes)
    return {"version": OE.SPEC_VERSION, "semantic_model": [model]}


def test_external_model_becomes_candidates_bound_to_physical_columns():
    ir, errors = OI.to_ir(_external())
    assert errors == []
    sale, buyer, recent = ir["objects"]
    assert (sale["table"], sale["pk"], sale["cn"], sale["aliases"]) == ("fact_sales", "id", "Sale", ["deal"])
    assert {"col": "amt", "cn": "Revenue", "type": "DECIMAL"} in sale["attrs"] and sale["candidate"] is True
    assert "amt - tax" not in json.dumps(ir["objects"]) and any("amt - tax" in n for n in ir["import_notes"])
    assert buyer["pk"] is None and any("region" in n for n in ir["import_notes"])
    assert recent["table"] == "" and any("recent" in n for n in ir["import_notes"])
    rel = ir["links"][0]
    assert rel["status"] == "candidate" and rel["evidence"]["child_key"] == "buyer_id" and rel["evidence"]["parent_key"] == "id"
    assert rel["note"] == "A sale has one buyer"


@pytest.mark.parametrize("text,measure,filters", [
    ("SUM(sales.revenue)", {"agg": "sum", "col": "amt"}, []),
    ("COUNT(DISTINCT buyer)", {"agg": "count_distinct", "col": "buyer_id"}, []),
    ("COUNT(CASE WHEN sales.state = 'ok' THEN 1 END)", {"agg": "count", "col": ""}, [{"col": "state", "op": "=", "value": "ok"}]),
    ("AVG(CASE WHEN sales.revenue > -1.5 AND NOT sales.state IN ('a', 'b') AND sales.buyer IS NOT NULL THEN sales.revenue END)",
     {"agg": "avg", "col": "amt"}, [{"col": "amt", "op": ">", "value": -1.5}, {"col": "state", "op": "not_in", "value": ["a", "b"]},
                                    {"col": "buyer_id", "op": "not_null", "value": None}]),
])
def test_external_aggregates_become_metric_rules(text, measure, filters):
    ir, errors = OI.to_ir(_external(metrics=[{"name": "m", "expression": _sql(text)}]))
    m = _metrics(ir)["m"]
    assert errors == [] and (m["table"], m["measure"], m["filters"], m["status"]) == ("fact_sales", measure, filters, "candidate")


@pytest.mark.parametrize("text", [
    "SUM(sales.revenue) / COUNT(*)", "SUM(sales.revenue * 2)", "COUNT(*)", "SUM(id)", "SUM(other.x)", "SUM(recent.x)", "SUM((",
    "SUM(CASE WHEN sales.state = 'ok' THEN sales.revenue ELSE 0 END)", "SUM(CASE WHEN sales.state LIKE 'o%' THEN sales.revenue END)",
    "SUM(CASE WHEN sales.state = 'a' OR sales.state = 'b' THEN sales.revenue END)", "SUM(CASE WHEN sales.state = NULL THEN sales.revenue END)",
    "SUM(CASE WHEN buyers.id = 1 THEN sales.revenue END)", "MAX(CASE sales.state WHEN 'a' THEN sales.revenue END)",
])
def test_metrics_that_cannot_be_represented_are_kept_as_text_and_reported(text):
    ir, errors = OI.to_ir(_external(metrics=[{"name": "m", "expression": _sql(text)}]))
    m = _metrics(ir)["m"]
    assert errors == [] and m["measure"]["agg"] == "" and m["formula"] == text
    assert any("「m」" in n for n in ir["import_notes"])


def test_malformed_extensions_are_reported_not_raised():
    data = json.dumps({"unbound_metrics": [{"name": "a", "definition": "x"}, {"name": "b", "definition": {"name": "b", "filters": 3}}, {}, 5],
                       "unbound_objects": [{}, {"id": "o", "tables": None}], "candidate_relations": [{"source": ["x"]}, "y"]})
    ir, errors = OI.to_ir(_external(custom_extensions=[{"vendor_name": "datamind", "data": data}]))
    assert errors == [] and set(_metrics(ir)) == {"a"} and len(ir["links"]) == 1
    assert sum("没有导入" in n for n in ir["import_notes"]) == 2


def test_an_edited_expression_wins_over_the_saved_definition():
    doc = OE.semantic_model(GRAPH)
    metric = next(m for m in doc["semantic_model"][0]["metrics"] if m["name"] == "销售额")
    metric["expression"] = _sql("MIN(orders.cost)")
    ir, _ = OI.to_ir(doc)
    assert _metrics(ir)["销售额"]["measure"] == {"agg": "min", "col": "cost"}
    assert any("以表达式为准" in n for n in ir["import_notes"])


def test_invalid_files_list_every_error_and_build_nothing():
    broken = _external(relationships=[{"name": "r", "from": "sales", "to": "nobody", "from_columns": ["buyer"], "to_columns": ["id", "x"]}])
    broken["semantic_model"][0]["datasets"].append({"name": "sales", "source": "t"})
    ir, errors = OI.to_ir(broken)
    assert ir is None and len(errors) == 3 and "nobody" in "".join(errors)
    ir, errors = OI.to_ir({"version": "9", "semantic_model": [{"name": "x", "datasets": [{"name": "a"}]}]})
    assert ir is None and len(errors) == 2 and any("$.semantic_model[0].datasets[0]" in e for e in errors)


def test_a_file_with_several_models_needs_a_name(monkeypatch):
    doc = _external()
    doc["semantic_model"].append({**doc["semantic_model"][0], "name": "other"})
    assert OI.to_ir(doc)[0] is None and "other" in OI.to_ir(doc)[1][0]
    assert OI.to_ir(doc, "other")[0]["scenario"]["name"] == "other"
    monkeypatch.setattr(OE, "validate", lambda d: None)                # 没有校验器时不假装通过
    assert OI.to_ir(doc, "other")[0] is None


@pytest.mark.parametrize("value", [
    {"a": 'x"y\\z', "b": [1, -2.5, 1e-07, "z\nw\r\t\x01\x7f\x85\u2028\u2029", {"c": True, "d": {"e": [], "f": {}}}, [["n"], "k: v", "- x"]]},
    [], {}, ["中文", False], {"k": ["{}", "true", "12"]}])
def test_yaml_written_by_the_exporter_is_read_back(value):
    assert OI.parse_yaml(OE.emit(value) + "\n") == value


@pytest.mark.parametrize("text", ["", "a: b", "a: 'x'", "a:\n- 1", "a: 1\na: 2", "a: |\n  x", "a: 1\n   b: 2", "a: \"x\\q\"", "- 1\nb: 2", "a:"])
def test_other_yaml_is_refused_with_a_reason(text):
    with pytest.raises(ValueError, match="行|空"):
        OI.parse_yaml(text)


def test_command_line(tmp_path, capsys):
    source, out = tmp_path / "m.json", tmp_path / "ir.json"
    source.write_text(json.dumps(_external()), encoding="utf-8")
    assert OI.main([str(source), "-o", str(out)]) == 0
    assert len(json.loads(out.read_text(encoding="utf-8"))["objects"]) == 3 and re.search("候选关系 1", capsys.readouterr().out)
    out.unlink()
    source.write_text("{", encoding="utf-8")
    assert OI.main([str(source), "-o", str(out)]) == 1 and not out.exists() and "未导入" in capsys.readouterr().err


def _own(data):
    return [{"vendor_name": "datamind", "data": data if isinstance(data, str) else json.dumps(data)}]


def test_unreadable_own_extensions_fall_back_to_the_standard_fields():
    metric = {"name": "m", "expression": _sql("SUM(sales.revenue)")}
    for data in ("{", "[1]", {"definition": {"name": "m", "time": 1, "filters": 5}}, {"definition": {"name": "m", "measure": {"agg": "sum"}}}):
        ir, errors = OI.to_ir(_external(metrics=[{**metric, "custom_extensions": _own(data)}]))
        assert errors == [] and _metrics(ir)["m"]["measure"] == {"agg": "sum", "col": "amt"}


def test_counting_rows_needs_no_table_name_when_there_is_one_dataset():
    one = [{"name": "visits", "source": "web.visits"}]
    ir, _ = OI.to_ir(_external(datasets=one, relationships=[], metrics=[{"name": "rows", "expression": _sql("COUNT(*)", "SNOWFLAKE")}]))
    assert (_metrics(ir)["rows"]["table"], _metrics(ir)["rows"]["measure"]) == ("visits", {"agg": "count", "col": ""})


def test_names_the_metric_rules_cannot_hold_are_reported():
    ir, errors = OI.to_ir(_external(metrics=[{"name": "长" * 81, "expression": _sql("SUM(sales.revenue)")},
                                             {"name": "odd", "expression": _sql('SUM(sales."unit price")')}]))
    assert errors == [] and set(_metrics(ir)) == {"odd"} and _metrics(ir)["odd"]["measure"]["agg"] == ""
    assert sum("没有转成计算规则" in n for n in ir["import_notes"]) == 2 and any("没有导入" in n for n in ir["import_notes"])


def test_objects_must_keep_distinct_identifiers():
    doc = _external()
    for dataset in doc["semantic_model"][0]["datasets"][:2]:
        dataset["custom_extensions"] = _own({"object": "same"})
    ir, errors = OI.to_ir(doc)
    assert ir is None and errors == ["对象标识「same」重复"]


def test_an_explicit_relation_identifier_is_kept():
    graph = copy.deepcopy(GRAPH)
    graph["links"][0]["relation_id"] = "R-7"
    ir, _ = OI.to_ir(OE.semantic_model(graph))
    assert next(r for r in ir["links"] if r.get("role") == "付款方")["relation_id"] == "R-7"
