"""构建输入的范围解析、字典合并、对象绑定与行业术语匹配。"""

import importlib.util
import json
import os

import pytest

import build_inputs as inputs
import build_references as refs
import quick_build
import relation_triage
import standard_assets

T = ["sales", "orders", "dim_customer"]
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _cross_check():
    path = os.path.join(ROOT, "skills_seed", "ontology-cross-check", "scripts", "cross_check.py")
    spec = importlib.util.spec_from_file_location("cross_check_scope_bindings", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cc = _cross_check()


# ── 范围解析 ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("question, supplied, expected", [
    # 表单里选了表：以表单为准，句子里的字段名、英文词不参与判断
    ("只用 sales 表的 qty 字段计算指标", ["sales"], ["sales"]),
    ("只用 order_id 判断关系", ["Sales", "orders"], ["sales", "orders"]),
    ("仅使用 orders 表", ["sales"], ["sales"]),
    ("只用以下 1 张表", ["sales"], ["sales"]),
    # 只从句子推断：认不出表时与没有限定词时一样，不限定范围
    ("只用 order_id 判断关系", None, []),
    ("构建本体，use only foreign keys for relations", None, []),
    ("只用 order_id 表示关系", None, []),
    ("只用", None, []),
    ("只用 qty、orders 字段", None, []),
    ("use only fields qty, orders", None, []),
    # 只有确实存在的表才算表
    ("只对 SPU 级别建模，使用 sales 表", None, ["sales"]),
    ("只用 sales 和 orders", None, ["sales", "orders"]),
    ("只用以下 3 张表：sales、orders、dim_customer", None, T),
    ("只用 sales, orders 列出关系", None, ["sales", "orders"]),
    # 字段语境里的标识符即使与别的表同名，也不扩大范围
    ("只用 sales 表的 orders 字段", None, ["sales"]),
    ("只用字段 qty、orders 关联 sales", None, ["sales"]),
    ("只用 sales 表的 qty、orders 字段和 dim_customer 表", None, ["sales", "dim_customer"]),
    # 带冒号的表头之后，分号也是清单分隔；分号后不是表名时仍是分句
    ("只用以下表: sales; orders", None, ["sales", "orders"]),
    ("仅使用以下表：sales；orders；dim_customer", None, T),
    ("only use the following tables: sales; orders", None, ["sales", "orders"]),
    ("只用以下表：sales；请识别 orders 相关的关系", None, ["sales"]),
    ("只用 sales；orders 另行处理", None, ["sales"]),
    # 逗号后的统计诉求里提到的表名不扩大范围
    ("只用 orders 表，统计 dim_customer 数量", None, ["orders"]),
    ("只用 sales 表，计算 orders 的金额", None, ["sales"]),
])
def test_scope_resolution(question, supplied, expected):
    assert inputs.resolve(question, T, supplied) == expected


@pytest.mark.parametrize("question, supplied, message", [
    ("只用 sales、ordres 两张表", None, "ordres"),            # 清单里的笔误仍要指出
    ("只用 ordres 表", None, "ordres"),
    # 紧跟限定词、只差几个字母的名称是笔误：报错并提示正确表名，不按全库构建
    ("只用 ordres", None, "是否为 orders"),
    ("Only use salse", None, "是否为 sales"),
    ("仅限 order", None, "是否为 orders"),
    ("only use the tables foo and bar", None, "foo、bar"),
    ("仅使用以下表", None, "无法确定"),
    ("只用以下 3 张表", ["sales"], "表数"),                   # 句子写明的张数与表单不符
    ("只用 sales 表", ["sales", "nope"], "nope"),
])
def test_scope_resolution_errors(question, supplied, message):
    with pytest.raises(inputs.ScopeError) as caught:
        inputs.resolve(question, T, supplied)
    assert message in caught.value.public_message


def test_scope_recognises_chinese_table_names_in_field_context():
    tables = ["工单", "状态", "emp"]
    assert inputs.resolve("只用工单表的状态字段", tables) == ["工单"]
    assert inputs.resolve("只用工单、状态", tables) == ["工单", "状态"]


# ── 数据字典 ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("rows, expected", [
    # 表说明只写在首行
    ("sales,销售,销售明细表,id,编号\nsales,销售,,qty,数量\nsales,,,amt,金额\n", ("销售", "销售明细表", "字典.csv")),
    # 首行没写，后面才补上
    ("sales,,,id,编号\nsales,销售,,qty,数量\nsales,,销售明细表,amt,金额\n", ("销售", "销售明细表", "字典.csv")),
    # 两处都写且不同才算矛盾
    ("sales,销售,销售明细表,id,编号\nsales,销售,订单汇总表,qty,数量\n", None),
    ("sales,销售,,id,编号\nsales,订单,,qty,数量\nsales,销售,,amt,金额\n", None),
])
def test_dictionary_ignores_blank_cells_when_detecting_conflicts(rows, expected):
    header = "table_name,table_name_cn,table_desc,column_name,column_name_cn\n"
    tables = {"sales": [("id", "INT"), ("qty", "INT"), ("amt", "REAL")]}
    notes = inputs.dictionary(tables, {}, {}, [("字典.csv", header + rows)])
    assert notes.get(("sales", "")) == expected
    assert notes[("sales", "id")] == ("编号", "", "字典.csv")


def test_dictionary_keeps_database_comment_over_uploaded_rows():
    header = "table_name,table_name_cn,table_desc\n"
    notes = inputs.dictionary({"sales": [("id", "INT")]}, {"sales": "销售单"}, {},
                              [("字典.csv", header + "sales,订单,上传说明\n")])
    assert notes == {("sales", ""): ("销售单", "销售单", "库表注释")}


# ── 按本轮范围收窄模型提议 ───────────────────────────────────────────────

def test_restrict_keeps_objects_bound_through_table_lists_and_id_endpoints():
    base = {"objects": [{"id": "obj_cust", "name": "客户", "table": "dim_customer"}, "坏记录"]}
    proposal = {"objects": [
        {"name": "销售", "tables": ["sales"]},
        {"id": "obj_order", "name": "订单", "table": "orders", "tables": ["orders", "ORDER_ITEMS", "archive"]},
        {"name": "sales_detail", "tables": "Sales"},
        {"name": "orders"},                                   # 没写表时按名称对表
        {"name": "库存", "table": "stock"},
        {"name": "下单", "kind": "action", "table": "orders"},
        None,
    ], "relations": [
        {"source": "销售", "target": "obj_order"},
        {"source_concept": "obj_order", "target_concept": "obj_cust"},
        {"source": "订单", "target": "客户"},
        {"source": "销售", "target": "库存"},
        {"source": "销售", "target": None},
        {"source": ["销售"], "target": "订单"},
        "坏记录",
    ]}
    inputs.restrict(proposal, ["sales", "orders", "order_items"], base)
    bound = {o["name"]: (o["table"], o["tables"]) for o in proposal["objects"]}
    assert bound == {"销售": ("sales", ["sales"]), "订单": ("orders", ["orders", "order_items"]),
                     "sales_detail": ("sales", ["sales"]), "orders": ("orders", ["orders"])}
    assert len(proposal["relations"]) == 3


def test_restrict_drops_relations_through_duplicated_names():
    proposal = {"objects": [{"id": "a", "name": "订单", "table": "sales"}, {"id": "b", "name": "订单", "table": "orders"}],
                "relations": [{"source": "订单", "target": "a"}, {"source": "b", "target": "a"}]}
    inputs.restrict(proposal, ["sales", "orders"], None)
    assert proposal["relations"] == [{"source": "b", "target": "a"}]


def test_restrict_keeps_name_endpoints_when_the_same_object_is_in_proposal_and_base():
    # 迭代构建：提议重复输出了基线里的同一个对象，不应被当成重名而丢掉按名称写的关系
    order = {"id": "o_order", "name": "订单", "table": "orders"}
    proposal = {"objects": [dict(order), {"id": "o_line", "name": "订单行", "table": "sales"}],
                "relations": [{"source": "订单行", "target": "订单"}, {"source": "o_line", "target": "o_order"}]}
    inputs.restrict(proposal, ["sales", "orders"], {"objects": [dict(order)]})
    assert len(proposal["relations"]) == 2


# ── 写盘前核查 ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("table", ["_dm_tables", "_dm_columns", "erp___dm_columns", "biz___dm_tables"])
def test_verify_does_not_require_objects_for_comment_tables(table):
    ir = {"objects": [{"name": "销售", "table": "sales"}]}
    inputs.verify(ir, ["sales", table])
    assert inputs.is_metadata_table(table)


def test_verify_still_requires_ordinary_tables_and_raises_a_dedicated_error():
    ir = {"objects": [{"name": "销售", "table": "sales"}]}
    assert not inputs.is_metadata_table("dm_orders")
    for scope in (["sales", "orders"], ["sales", "biz__orders_dm_"]):
        with pytest.raises(inputs.ScopeVerifyError) as caught:
            inputs.verify(ir, scope)
        assert isinstance(caught.value, ValueError) and "不一致" in caught.value.public_message
    for bad in ({"objects": [{"kind": "action", "name": "a"}]}, {"objects": [{"name": "x"}]},
                {"objects": [{"name": "销售", "table": "sales"}], "relations": [{"source": "销售", "target": "无"}]}):
        with pytest.raises(inputs.ScopeVerifyError):
            inputs.verify(bad, ["sales"])
    with pytest.raises(inputs.ScopeVerifyError):
        inputs.verify(ir, ["sales"], {"objects": [{"name": "旧对象", "table": "sales"}]})


# ── 行业参照与 ISA-95 候选 ──────────────────────────────────────────────

MANUFACTURING = {"industry": {"id": "manufacturing"}, "ontology_standard": {"id": "isa95"}}


def _aligned(cn, name, table=None, industry="manufacturing"):
    obj = {"cn": cn, "name": name, "table": table or name}
    refs.apply_profile({"objects": [obj]}, {"industry": {"id": industry}, "ontology_standard": {"id": "isa95"}})
    return ((obj.get("industry_reference") or {}).get("concept"),
            (obj.get("standard_alignment") or {}).get("candidate"), obj.get("aliases"))


@pytest.mark.parametrize("cn, name, concept, candidate", [
    # 不该对上的
    ("销售订单行", "sales_order_line", None, None),
    ("发票明细行", "invoice_line", None, None),
    ("生产看板", "prod_board", None, None),
    ("报表模板", "report_tpl", None, None),
    ("部门兼职", "dept_part", None, None),
    ("维修工单", "maint_wo", None, None),
    ("工单报工", "wo_report", None, None),
    ("设备维修", "maintenance_work_order", None, None),          # 针对设备的作业,不是设备本身
    ("设备保养记录", "equipment_maintenance_log", None, None),
    ("机器检修", "machine_repair", None, None),
    ("质检工单", "qc_wo", "quality_inspection", None),
    ("产品线", "dim_product_line", None, None),
    # 应该对上的
    ("生产工单", "fact_work_order", "work_order", "WorkOrder"),
    ("制造工单", "mfg_production_order", "work_order", "WorkOrder"),
    ("生产线", "dim_production_line", "production_line", "Equipment"),
    ("线体", "dim_line", "production_line", "Equipment"),
    ("线体", "mes__lines", "production_line", "Equipment"),
    ("装配线", "assembly_line", "production_line", "Equipment"),
    ("备件", "spare_part", "material", "Material"),
    ("零件", "dim_part", "material", "Material"),
    ("电路板", "pcb", None, "Material"),
])
def test_reference_terms_need_matching_business_meaning(cn, name, concept, candidate):
    assert _aligned(cn, name)[:2] == (concept, candidate)


def test_reference_rules_have_no_single_character_or_bare_generic_matches():
    terms = [t for _, group in refs.ISA95_RULES for t in group]
    terms += [a for spec in refs.INDUSTRIES.values() for c in spec["concepts"] for a in c["aliases"]]
    assert all(len(t) > 1 for t in terms)
    assert set(refs.GENERIC_TERMS) <= set(terms)


@pytest.mark.parametrize("cn, name, table, aliases", [
    ("机台", "machine", "dim_machine", ["设备", "生产设备", "机器"]),       # 表名就是术语
    ("机台", "dev", "erp__t_machine", ["设备", "生产设备", "机器"]),
    ("机台报警日志", "machine_alarm_log", None, None),                      # 只是表名里带这个词
    ("销售订单行", "sales_order_line", None, None),
    ("备件库存", "spare_part_stock", None, None),
    ("产线区域", "dim_co_area", None, ["生产线", "产线", "线别", "线体"]),  # 中文业务名里写着术语
])
def test_industry_aliases_only_reach_objects_named_after_the_term(cn, name, table, aliases):
    assert _aligned(cn, name, table)[2] == aliases


@pytest.mark.parametrize("obj, hits, score", [
    ({"cn": "生产工单", "name": "x"}, ["工单", "生产工单"], 3),
    ({"cn": "机台", "name": "dim_machine"}, ["machine"], 3),
    ({"cn": "机台", "name": "m", "table": "erp__fact_work_order"}, ["work_order"], 3),
    ({"cn": "机台", "name": "m", "id": "work order"}, ["work_order"], 3),
    ({"cn": "夜班生产工单", "name": "x"}, ["工单"], 2),
    ({"cn": "x", "name": "mes_work_order"}, ["work order"], 2),
    ({"cn": "工单配置", "name": "work_order_cfg"}, ["工单", "work_order"], 1),
    ({"cn": "", "name": ""}, [], 0),
])
def test_alias_score_reads_chinese_name_object_name_and_table(obj, hits, score):
    assert refs._alias_score(obj, hits)[0] == score


# ── 候选关系分流 ────────────────────────────────────────────────────────

def test_triage_resolves_endpoints_by_identifier_before_name():
    # 端点 enterprise 既是第一个对象的名称，也是第二个对象的标识：标识优先，按 enterprise 表判定。
    ir = {"objects": [{"id": "o1", "name": "enterprise", "table": "location_enterprise"},
                      {"id": "enterprise", "name": "企业", "table": "enterprise"},
                      {"id": "o3", "name": "meter", "table": "meter"}],
          "relations": [{"source_concept": "meter", "target_concept": target, "status": "candidate",
                         "evidence": {"child_key": "ent_no", "parent_key": "ent_no", "overlap": 100.0, "name_ok": True,
                                      "parent_unique": False}} for target in ("enterprise", "o1")]}
    assert relation_triage.triage(ir) == {"rejected": 1, "deferred": 0, "review": 1}
    assert ir["relations"][0]["target_concept"] == "enterprise"
    assert "location_enterprise" in ir["rejected_relations"][0]["triage"]["reason"]


def test_triage_does_not_guess_between_objects_sharing_a_name():
    ir = {"objects": [{"id": "a", "name": "订单", "table": "orders"}, {"id": "b", "name": "订单", "table": "orders_bak"},
                      {"id": "c", "name": "明细", "table": "order_item"}],
          "relations": [{"source_concept": "明细", "target_concept": "订单", "status": "candidate"},
                        {"source_concept": "c", "target_concept": "a", "status": "candidate"}]}
    stat = relation_triage.triage(ir)
    assert stat == {"rejected": 1, "deferred": 0, "review": 1}
    assert "重名" in ir["relations"][0]["review"]["reason"]
    assert ir["rejected_relations"][0]["target_concept"] == "a"      # 用标识写明的那条照常按证据判定


@pytest.mark.parametrize("target, configured, kind", [
    ("obj_order", ["订单"], "review"),         # 合并后端点改用标识，配置里仍是名称
    ("订单", ["obj_order"], "review"),
    ("obj_order", ["obj_order"], "review"),
    ("obj_order", ["客户", None], "reject"),
    ("不存在", ["不存在"], "reject"),
])
def test_action_binding_matches_targets_through_name_or_identifier(target, configured, kind):
    action = {"id": "act_1", "name": "action__close", "kind": "action", "action_id": "close",
              "action_spec": {"action_id": "close", "binding_status": "configured", "target_objects": configured}}
    ir = {"objects": [action, {"id": "obj_order", "name": "订单", "table": "orders"},
                      {"id": "obj_cust", "name": "客户", "table": "customer"}],
          "relations": [{"source_concept": "act_1", "target_concept": target, "status": "candidate",
                         "evidence": {"source": "action_registry", "action_id": "close"}}]}
    stat = relation_triage.triage(ir)
    assert stat["review" if kind == "review" else "rejected"] == 1


# ── 带 BOM 的文件与写盘 ─────────────────────────────────────────────────

def test_quick_build_reads_action_registry_saved_with_bom(make_sqlite, tmp_path, monkeypatch):
    db = make_sqlite({"dim_customer": ("id INTEGER PRIMARY KEY", [(1,)])})
    registry = tmp_path / "action_types.json"
    registry.write_bytes(b"\xef\xbb\xbf" + json.dumps([{"id": "close", "name": "关闭"}]).encode("utf-8"))
    seen = []
    monkeypatch.setattr(quick_build.action_ontology, "project_registered_actions",
                        lambda ir, actions, **kw: seen.append(actions))
    quick_build.build(db, str(tmp_path / "ir.json"), "fx", str(registry))
    assert seen == [[{"id": "close", "name": "关闭"}]]


def test_standard_manifest_saved_with_bom_is_read(tmp_path, monkeypatch):
    path = tmp_path / "manifest.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"schema_version": 1, "assets": {}}).encode("utf-8"))
    monkeypatch.setattr(standard_assets, "MANIFEST_PATH", str(path))
    assert standard_assets._manifest() == {"schema_version": 1, "assets": {}}


def _order_db(make_sqlite):
    return make_sqlite({"ent": ("id INTEGER PRIMARY KEY, ent_no TEXT, ent_name TEXT", [(i, f"E{i}", f"企业{i}") for i in range(1, 31)]),
                        "order_a": ("id INTEGER PRIMARY KEY, ent_no TEXT, ent_name TEXT",
                                    [(i, f"E{i}", f"企业{i}") for i in range(1, 31)])})


def _order_ir():
    return {"objects": [{"id": "obj_ent", "name": "企业", "tables": ["ent"]},
                        {"id": "obj_order", "name": "订单", "tables": "order_a"},
                        {"id": "x1", "name": "重名", "table": "ent"}, {"id": "x2", "name": "重名", "table": "order_a"},
                        {"name": "无表"}, None],
            "relations": [{"source_concept": "obj_order", "target_concept": "企业", "status": "verified",
                           "evidence": {"child_key": "ent_no", "parent_key": "ent_no", "overlap": 100.0,
                                        "matched_distinct": 30}}]}


def test_cross_check_reads_identifier_endpoints_and_table_lists(make_sqlite):
    ir = _order_ir()
    objs, table = cc._object_index(ir)
    assert (table("obj_order"), table("订单"), table("企业"), table("x2")) == ("order_a", "order_a", "ent", "order_a")
    assert table("重名") == "重名" and table("无表") == "无表" and "重名" not in objs
    db = cc.Db(_order_db(make_sqlite))
    try:
        rows, _ = cc.check(ir, db)
        assert rows[0]["channels"]["name"]["state"] == "support"       # 两端按 order_a / ent 取数复核
        assert [r["child"] for r in cc.usable_relations(ir, rows, db)] == ["order_a"]
    finally:
        db.con.close()


def test_cross_check_cli_accepts_bom_and_replaces_output_atomically(make_sqlite, tmp_path, monkeypatch, capsys):
    src, dest = tmp_path / "ir.json", tmp_path / "out.json"
    ir = _order_ir()
    ir["objects"].remove(None)
    src.write_bytes(b"\xef\xbb\xbf" + json.dumps(ir, ensure_ascii=False).encode("utf-8"))
    args = ["--ir", str(src), "--db", _order_db(make_sqlite), "--apply", str(dest)]
    assert cc.main(args) == 0
    assert "cross_check" in json.loads(dest.read_text(encoding="utf-8"))["relations"][0]["evidence"]
    capsys.readouterr()

    dest.write_text('{"kept": true}', encoding="utf-8")

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(cc.json, "dump", fail)
    with pytest.raises(OSError):
        cc.main(args)
    assert json.loads(dest.read_text(encoding="utf-8")) == {"kept": True}      # 写失败时原文件不变
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".json") == ["ir.json", "out.json"]


def test_configured_actions_and_unknown_comment_columns_are_accepted():
    action = {"name": "action__close", "kind": "action", "action_spec": {"target_objects": ["销售"]}}
    inputs.verify({"objects": [{"name": "销售", "table": "sales"}, action]}, ["sales"], include_actions=True)
    notes = inputs.dictionary({"sales": [("id", "INT")]}, {}, {"sales": [("gone", "INT", "已删除的列")]}, [])
    assert notes == {}
    with pytest.raises(inputs.ScopeError):
        inputs.validate_tables(["sales", " "])
