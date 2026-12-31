# -*- coding: utf-8 -*-
"""核对问题所指的业务对象与 SQL 查询范围（DR-026）。"""
import intent_check


def test_aligned_when_sql_covers_question(ir_healthy):
    res = intent_check.cross_check("员工分布在哪些部门",
                                   "SELECT * FROM employees JOIN departments ON 1=1", ir_healthy)
    assert res["verdict"] == "aligned"
    assert res["overlap"] == 100.0


def test_mismatch_when_sql_hits_unrelated_table(ir_healthy):
    # 问句锚到「员工」,SQL 查了不相干的表 → 答非所问
    res = intent_check.cross_check("员工有多少", "SELECT count(*) FROM some_other", ir_healthy)
    assert res["verdict"] == "mismatch"


def test_near_miss_table_name_is_not_fuzzy_matched(ir_healthy):
    """表名须精确匹配:`departments_xyz` 不得被当作 `departments`。
    子串匹配会把未查询的表也计入查询范围。"""
    res = intent_check.cross_check("员工有多少", "SELECT count(*) FROM departments_xyz", ir_healthy)
    assert res["actual"]["tables"] == ["departments_xyz"]
    assert res["actual"]["objects"] == []          # 未映射到任何本体对象
    assert res["verdict"] == "mismatch"


def test_partial_when_one_dimension_missing(ir_healthy):
    res = intent_check.cross_check("员工和部门的关系",
                                   "SELECT * FROM employees", ir_healthy)
    assert res["verdict"] == "partial"
    assert any(m["key"] == "dept" for m in res["missed"])


def test_unknown_when_question_anchors_nothing(ir_healthy):
    res = intent_check.cross_check("今天天气如何", "SELECT 1", ir_healthy)
    assert res["verdict"] == "unknown"


def test_actual_intent_ignores_cte(ir_healthy):
    # CTE 名不能被当成真实表(否则 SQL「查了什么」失真)
    sql = "WITH employees AS (SELECT 1) SELECT * FROM departments"
    b = intent_check.actual_intent(sql, ir_healthy)
    assert "employees" not in b["tables"]
    assert "departments" in b["tables"]


def test_query_comments_and_projected_labels_cannot_substitute_for_an_object(ir_healthy):
    for sql in (
        "WITH unused AS (SELECT * FROM employees WHERE role='员工') SELECT * FROM departments",
        "SELECT * FROM departments /* JOIN employees */",
        "SELECT '员工' AS title, count(*) FROM departments",
        "SELECT * FROM departments -- '员工'",
        "SELECT * FROM departments WHERE '员工' = '员工'",
    ):
        result = intent_check.cross_check("员工有多少", sql, ir_healthy)
        assert result["actual"]["tables"] == ["departments"]
        assert result["verdict"] == "mismatch"


def test_intent_uses_physical_sources_for_ctes_commas_and_quoted_identifiers(ir_healthy):
    sql = "WITH src(x) AS (SELECT 1 FROM up.employees) SELECT x FROM src, departments"
    assert intent_check.actual_intent(sql, ir_healthy)["tables"] == ["departments", "up.employees"]
    assert intent_check.actual_intent('SELECT * FROM "工单 明细"', ir_healthy)["tables"] == ["工单 明细"]
    assert intent_check.actual_intent("SELECT * FROM", ir_healthy)["tables"] == []


def test_filter_literals_still_qualify_names():
    ir = {"objects": [{"id": "fault", "cn": "设备故障", "table": "failures"}]}
    sql = "SELECT * FROM t WHERE reason IN ('设备故障', '其他')"
    assert intent_check.cross_check("设备故障", sql, ir)["verdict"] == "unknown"
    assert intent_check.cross_check("设备故障", "SELECT * FROM (", ir)["verdict"] == "mismatch"


def test_nested_query_sources_include_filters_and_set_operands(ir_healthy):
    sql = ("SELECT * FROM (SELECT id FROM employees UNION SELECT id FROM departments) "
           "WHERE EXISTS (SELECT 1 FROM sites)")
    assert intent_check.actual_intent(sql, ir_healthy)["tables"] == ["departments", "employees", "sites"]


def test_step_of_marks_mismatch_not_ok(ir_healthy):
    res = intent_check.cross_check("员工有多少", "SELECT * FROM some_other", ir_healthy)
    step = intent_check.step_of(res)
    assert step["ok"] is False
    assert step["step"] == "intent_crosscheck"


def test_object_name_inside_a_filter_value_is_not_a_declared_object():
    """「设备故障导致的停机总时长」里的「设备」是停机原因的取值「设备故障」的一部分,不是在问设备。
    SQL 按 reason_name='设备故障' 过滤、没有 JOIN 设备表时,不能判为答非所问(DR-077)。"""
    ir = {"objects": [{"id": "eq", "cn": "设备", "table": "dim_equipment"},
                      {"id": "dt", "cn": "停机记录", "table": "fact_downtime"},
                      {"id": "rs", "cn": "停机原因", "table": "dim_downtime_reason"}]}
    sql = ("SELECT SUM(d.duration_hours) FROM fact_downtime d JOIN dim_downtime_reason r "
           "ON d.reason_code = r.reason_id WHERE r.reason_name = '设备故障'")
    res = intent_check.cross_check("设备故障导致的停机总时长是多少小时?", sql, ir)
    assert res["verdict"] != "mismatch"
    # 问句另外单独提到设备时照常比对
    res2 = intent_check.cross_check("各设备因设备故障导致的停机时长?", sql, ir)
    assert res2["verdict"] == "mismatch"


def test_table_linked_by_verified_relation_is_not_off_topic():
    """「参加过 7 次以上活动的学生」:SQL 用考勤表(经已验证关系指向活动)计数,没有 JOIN 活动表,
    不能判为答非所问(BIRD 对比实验中被拒答,DR-080)。与问句对象没有关系的表仍判 mismatch。"""
    ir = {"objects": [{"name": "event", "cn": "活动", "table": "event"},
                      {"name": "attendance", "cn": "出勤", "table": "attendance"},
                      {"name": "member", "cn": "成员", "table": "member"},
                      {"name": "budget", "cn": "预算", "table": "budget"}],
          "relations": [{"source_concept": "attendance", "target_concept": "event", "status": "verified"},
                        {"source_concept": "attendance", "target_concept": "member", "status": "verified"}]}
    res = intent_check.cross_check("哪些人参加过 7 次以上活动",
                                   "SELECT m.name FROM member m JOIN attendance a ON a.member_id = m.id GROUP BY m.id HAVING COUNT(*) > 7", ir)
    assert res["verdict"] == "aligned" or res["verdict"] == "partial"
    res2 = intent_check.cross_check("活动有哪些", "SELECT * FROM budget", ir)
    assert res2["verdict"] == "mismatch"


def test_business_link_cannot_be_inferred_from_a_disputed_or_nonbusiness_relation():
    relation = {"source": "line", "target": "order", "status": "verified"}
    ir = {"objects": [{"id": "line", "cn": "明细", "table": "items"},
                      {"id": "order", "cn": "订单", "table": "orders"}]}
    for review in ({"semantic": "fail"}, {"semantic_status": "disputed"},
                   {"human_review": "rejected"}, {"relation_kind": "lineage"}):
        ir["links"] = [dict(relation, **review)]
        assert intent_check.cross_check("订单数量", "SELECT COUNT(*) FROM items", ir)["verdict"] == "mismatch"


def test_nested_terms_and_physical_identifiers_match_the_same_object_as_acceptance_checks():
    ir = {"objects": [{"id": "supplier", "cn": "供应商", "table": "fact_ap"},
                      {"id": "category", "cn": "供应商分类", "tables": ["fact_ap_archive", "classes"]}]}
    for q in ("供应商分类有哪些", "查fact_ap_archive"):
        result = intent_check.cross_check(q, "SELECT * FROM classes", ir)
        assert result["verdict"] == "aligned"
        assert [row["key"] for row in result["declared"]["objects"]] == ["category"]
    both = intent_check.actual_intent("SELECT * FROM classes, fact_ap_archive", ir)
    assert len(both["objects"]) == 1 and both["unmapped"] == []
    assert intent_check.cross_check("供应商数量", "SELECT COUNT(*) FROM up.fact_ap", ir)["verdict"] == "mismatch"


def test_object_restricted_through_a_verified_foreign_key_column_is_not_missed():
    """「销售额最高客户的月度销售额」:SQL 只读订单表,用子查询按 cust_id 锁定客户。
    客户经已核实关系的外键列被限定,不算「SQL 未查询客户」(12-22 验证中的误报)。"""
    ir = {"objects": [{"id": "order", "cn": "销售订单", "table": "fact_sales_order"},
                      {"id": "cust", "cn": "客户", "table": "dim_customer"}],
          "relations": [{"source_concept": "order", "target_concept": "cust", "verb": "属于客户", "status": "verified",
                         "evidence": {"child_key": "cust_id", "parent_key": "cust_id"}}]}
    sql = ("SELECT substr(o.order_date,1,7) AS month, SUM(o.amount) FROM fact_sales_order o WHERE o.cust_id = "
           "(SELECT cust_id FROM fact_sales_order GROUP BY cust_id ORDER BY SUM(amount) DESC LIMIT 1) GROUP BY 1")
    res = intent_check.cross_check("销售订单中销售额最高客户的月度销售额", sql, ir)
    assert res["verdict"] == "aligned" and res["missed"] == []
    assert "cust_id" in res["reason"]
    unkeyed = intent_check.cross_check("销售订单中销售额最高客户的月度销售额",
                                       "SELECT substr(order_date,1,7), SUM(amount) FROM fact_sales_order GROUP BY 1", ir)
    assert unkeyed["verdict"] == "partial"
    ir["relations"][0]["status"] = "candidate"
    assert intent_check.cross_check("销售订单中销售额最高客户的月度销售额", sql, ir)["verdict"] == "partial"


def test_sql_columns_of_unparseable_sql_is_empty():
    assert intent_check._sql_columns("SELECT (") == set()
    assert intent_check._sql_columns("SELECT a.cust_id FROM t a") == {"cust_id"}


def _schools_ir(**rel):
    return {"objects": [{"id": "schools", "cn": "学校", "table": "schools"},
                        {"id": "frpm", "cn": "免费餐统计", "table": "frpm"},
                        {"id": "colour", "cn": "颜色", "table": "colour"}],
            "relations": [{"source_concept": "frpm", "target_concept": "schools", "status": "verified",
                           "semantic": "fail", "semantic_status": "disputed",
                           "evidence": {"child_key": "CDSCode", "parent_key": "CDSCode", "declared": True}, **rel}]}


def test_question_object_reached_by_a_data_backed_relation_is_not_a_mismatch():
    """DR-217:问「学校」,SQL 只查 frpm(按库里声明的外键 CDSCode 引用学校,模型语义评审存疑)→ 部分一致,不拦。
    没有声明外键时仍按 DR-080 只认强关系;人工否决的照旧不算。"""
    q, sql = "学校里免费餐比例最高的是哪个", "SELECT CDSCode FROM frpm ORDER BY 1 DESC LIMIT 1"
    assert intent_check.cross_check(q, sql, _schools_ir())["verdict"] == "partial"
    assert intent_check.cross_check(q, "SELECT * FROM colour", _schools_ir())["verdict"] == "mismatch"
    assert intent_check.cross_check(q, sql, _schools_ir(human_review="rejected"))["verdict"] == "mismatch"
    undeclared = _schools_ir(); undeclared["relations"][0]["evidence"].pop("declared")
    assert intent_check.cross_check(q, sql, undeclared)["verdict"] == "mismatch"
    refuted = _schools_ir(); refuted["relations"][0]["evidence"]["cross_check"] = {"verdict": "refuted"}
    assert intent_check.cross_check(q, sql, refuted)["verdict"] == "mismatch"


def test_sql_keyword_in_an_english_question_does_not_name_a_table():
    ir = {"objects": [{"id": "order", "cn": "转账指令", "table": "order"}, {"id": "client", "cn": "客户", "table": "client"}],
          "relations": []}
    res = intent_check.cross_check("list districts in descending order of female client counts",
                                   "SELECT district_id, COUNT(*) FROM client GROUP BY 1", ir)
    assert [o["key"] for o in res["declared"]["objects"]] == ["client"]
    assert res["verdict"] == "aligned"


def test_the_end_of_a_case_expression_is_not_taken_for_a_column():
    ir = {"objects": [{"name": "orders", "cn": "订单", "table": "orders", "attrs": [{"col": "kind"}]}]}
    case = "SELECT CASE WHEN COUNT(*) > 0 THEN SUM(a) / SUM(b) END AS {q}毛利率{q} FROM orders"
    for quote in ('"', ""):
        assert intent_check.dimension_check("统计毛利率", case.format(q=quote), ir) == []
    assert intent_check.dimension_check("统计毛利率", "SELECT NULL AS 毛利率 FROM orders", ir) == []
    # 真正的列照常提示
    assert intent_check.dimension_check("按渠道统计", 'SELECT kind AS "渠道" FROM orders', ir)[0]["column"] == "kind"


def test_identifier_words_split_camel_case_and_underscores():
    words = intent_check.name_words
    assert words("HTTPServerURL") == {"http", "server", "url"}
    assert words("Breeding_Codes") == {"breeding", "code"} and words("orderID") == {"order", "id"}
    assert words("order_categories") == {"order", "category"} and words(None) == set()
