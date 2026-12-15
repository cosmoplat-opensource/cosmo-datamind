"""建模范围、数据字典及最终图谱的交叉核对。"""

import pytest

import build_inputs as inputs


def test_scope_interprets_only_explicit_lists():
    tables = ["Emp", "dept", "工单"]
    assert inputs.resolve("员工和部门", tables) == []
    assert inputs.resolve("仅使用已声明外键判断关系", tables) == []
    assert inputs.resolve("只用这三张表：emp、DEPT、工单。其他条件略", tables) == tables
    assert inputs.resolve("Use only EMP, Dept for modeling", tables) == tables[:2]
    assert inputs.resolve("工单", tables, ["emp", "EMP"]) == ["Emp"]
    assert inputs.resolve("仅使用工单表", ["工单", "工单表"]) == ["工单表"]
    assert inputs.resolve("Only use the tables Emp and DEPT", tables) == tables[:2]
    assert inputs.resolve("基于以下两张表：Emp、dept", tables) == tables[:2]
    assert inputs.resolve("仅使用这2张表：emp、DEPT", tables) == tables[:2]
    for q in ("仅使用这两张表：emp", "仅使用以下表", "限于以下三张表：emp、dept、unknown"):
        with pytest.raises(ValueError):
            inputs.resolve(q, tables)
    with pytest.raises(ValueError):
        inputs.resolve("仅限于这十二张表", tables, tables)
    full = ["t" + str(i) for i in range(301)]
    with pytest.raises(ValueError):
        inputs.resolve("只用" + "、".join(full), full)


def test_dictionary_uses_known_bindings_and_discards_conflicts():
    tables = {"emp": [("id", "INT"), ("name", "TEXT")], "dept": [("id", "INT")]}
    csv = "\ufefftable_name,table_name_cn,column_name,column_name_cn,column_desc\n"
    docs = [
        ("readme.md", "emp"),
        ("bad.csv", "Other\nfoo"),
        ("code.csv", csv + "EMP,员工,ID,编号,编号说明\nemp,员工,age,年龄,\nx,未知,id,编号,\n"),
        ("补充.tsv", "物理表名\t字段名\t字段中文名\t字段说明\nemp\tname\t姓名\t员工姓名\n"),
        ("conflict.csv", csv + "dept,部门,id,部门编号,\ndept,组织,id,组织编号,\n"),
    ]
    notes = inputs.dictionary(tables, {"emp": "职工;在职人员"}, {"EMP": [("id", "INT", "工号")]}, docs)
    assert notes == {("emp", ""): ("职工", "在职人员", "库表注释"), ("emp", "id"): ("工号", "", "库表注释"),
                     ("emp", "name"): ("姓名", "员工姓名", "补充.tsv")}
    obj = {"table": "emp", "cn": "emp", "attrs": [{"col": "id", "cn": "员工号"}, {"col": "name"}]}
    inputs.apply_dictionary({"objects": [obj, {}, {"table": "dept"}]}, notes)
    assert obj["cn"] == "职工" and obj["definition"] == "在职人员"
    assert obj["attrs"][0]["cn"] == "员工号"
    assert obj["attrs"][1]["definition_source"] == "补充.tsv"


def test_refuse_unbound_or_unrequested_objects_and_dangling_edges():
    existing = {"objects": [{"name": "dep", "table": "dept"}]}
    emp = {"table": "emp", "name": "employee"}
    proposal = {"objects": [None, emp, {"table": "extra"}], "relations": [
        {"source": "employee", "target": "dep"}, {"source": "employee", "target": "unknown"}]}
    inputs.restrict(proposal, ["emp"], existing)
    assert len(proposal["objects"]) == len(proposal["relations"]) == 1
    proposal["objects"].extend(existing["objects"])
    inputs.verify(proposal, ["emp"], existing)
    with pytest.raises(ValueError):
        inputs.verify({"objects": [emp]}, ["emp"], existing)
    for bad in ({"kind": "action"}, {"name": "unknown"}, {"table": "other"}):
        with pytest.raises(ValueError):
            inputs.verify({"objects": [emp, bad]}, ["emp"])
    with pytest.raises(ValueError):
        inputs.verify({"objects": [emp], "relations": [{"source": "employee", "target": "missing"}]}, ["emp"])


def test_table_only_dictionary_skips_unrelated_notes_and_continues_after_csv_read_error():
    import csv

    docs = [
        ("超长.csv", "表名,表中文名\nemp," + "x" * (csv.field_size_limit() + 1)),
        ("说明.csv", "表名,表中文名,表说明\nemp,员工,在职员工名录\n"),
    ]
    notes = inputs.dictionary({"emp": [("id", "INT")]}, {"dept": "部门"}, {}, docs)
    assert notes == {("emp", ""): ("员工", "在职员工名录", "说明.csv")}
