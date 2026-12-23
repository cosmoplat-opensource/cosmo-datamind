"""Check scope, denominator, trace evidence and lineage at the SQL boundary."""

import pytest

import query_evidence as query
from tests.unit.test_governance import sales_ir


def test_contract_names_overlap_and_grouping_is_scoped():
    ir = sales_ir()
    amount = ir["metric_layers"]["atomic"][0]
    amount.update(synonyms=["净额", "GMV", "", None], time={"col": "day"})
    ir["metric_layers"]["atomic"].extend([dict(amount, name="金额", synonyms=[]), {}, None])
    assert query.contracts("已交付金额与已交付金额", ir) == [amount]
    assert query.contracts("GMV2", ir) == []
    assert query.contracts("gmv", ir) == [amount]
    assert not query.contracts("销售额", {"metric_layers": [amount]})
    base = "SELECT SUM(amount) FROM orders WHERE state='done'"
    assert not query.contract_problem(base + " AND day>'2026-01-01' GROUP BY day", [amount])
    assert "唯一的数据来源" in query.contract_problem(base.replace("orders", "production"), [amount])
    assert "分组维度" in query.contract_problem(base + " GROUP BY pid", [amount])
    assert "原始表" in query.contract_problem("SELECT SUM(amount) FROM (VALUES(1)) AS t", [amount])
    assert "无法比对" in query.contract_problem("SELECT (", [amount])
    assert "无法比对" in query.contract_problem(base, [{"name": "未配置指标"}])


@pytest.mark.parametrize(
    "predicate,allowed",
    [
        ("p.active = 1", True),
        ("p.active IS NULL", False),
        ("p.active = p.other", False),
        ("p.other = 1", False),
        ("p.active > 0", False),
        ("p.active NOT IN (0, 1)", False),
        ("p.active <> 0", True),
        ("COALESCE(p.active,0,1) = 1", False),
        ("COALESCE(p.active,0) = 1", False),
        ("COALESCE(p.active,1) = 1", False),
    ],
)
def test_live_row_checks_do_not_expand_null_scope(predicate, allowed):
    node = query.parse("SELECT * FROM products AS p WHERE " + predicate)
    assert query._matches_values(node.args["where"].this, "p", "active", [1], [0]) is allowed


def test_nullable_live_values_require_explicit_null_handling():
    def matches(expr):
        predicate = query.parse("SELECT * FROM products p WHERE " + expr).args["where"].this
        return query._matches_values(predicate, "p", "active", [1, None], [0])

    assert matches("p.active = 1 OR p.active IS NULL")
    assert matches("COALESCE(p.active,1) <> 0")
    assert not matches("p.active = 1")
    assert not matches("p.active = 1 OR p.active IS NULL OR p.id = 123")


PAIR = ("orders", "pid", "products", "pid")
JOIN = "SELECT o.amount FROM orders o JOIN products p ON p.pid=o.pid"


def test_join_needs_every_part_of_declared_scope():
    live = {"column": "active", "live": [1], "deleted": [0], "hint": "active=1"}
    scope = ("orders", "products", "tenant", ("category", "A"), live, ("type", "product"))

    def problem(sql):
        return query.join_problem(sql, {PAIR}, {}, {PAIR: scope}, {})

    sql = JOIN
    for missing, correction in [
        ("租户", " AND o.tenant=p.tenant"),
        ("分组", " AND p.category='A'"),
        ("多态", " AND o.type='product'"),
        ("已删除", " AND p.active=1"),
    ]:
        assert missing in problem(sql)
        sql += correction
    assert not problem(sql)
    assert "显式保留" in problem(sql.replace("products p", "(SELECT pid FROM products) p"))


def test_composite_keys_projections_and_aggregate_grain():
    family = [(("pid", "pid"), ("region", "area"))]
    reverse = ("products", "pid", "orders", "pid")

    def issue(sql, keys=None, parents=None):
        return query.join_problem(sql, {PAIR, reverse}, keys or {}, {}, parents or {})

    assert "复合键" in issue(JOIN, {PAIR: family})
    assert not issue(JOIN + " AND o.region=p.area", {PAIR: family})
    other = "SELECT o.amount FROM products p JOIN orders o ON p.pid=o.pid"
    assert not issue(other + " AND o.region=p.area", {reverse: [(("pid", "pid"), ("area", "region"))]})
    assert "扇出" in issue(JOIN.replace("o.amount", "SUM(p.price)"), parents={PAIR: "products"})
    assert not issue(JOIN.replace("o.amount", "SUM(p.price*o.qty)"), parents={PAIR: "products"})
    assert not issue(JOIN.replace("orders o", "(SELECT * FROM orders) o"))
    assert "JOIN 键" in issue(JOIN.replace("p.pid=o.pid", "p.id=p.id"))
    # DR-221 只有一行的常量子查询等于一个筛选条件,不需要关联证据;算出来的键仍然不认
    assert not issue(JOIN.replace("orders o", "(SELECT 1 AS pid) o"))
    assert "JOIN 键" in issue(JOIN.replace("orders o", "(SELECT pid + 1 AS pid FROM orders) o"))
    derived = "(SELECT pid FROM (SELECT 1 AS pid FROM orders) x) o"
    assert "JOIN 键" in issue(JOIN.replace("orders o", derived))


def test_trace_needs_a_connected_path_with_the_actual_join_keys():
    ir = sales_ir()
    assert not query.trace_problem("逐单追溯", JOIN, ir)
    assert not query.trace_problem("逐单追溯", "SELECT * FROM orders JOIN products USING(pid)", ir)
    assert "无法核实" in query.trace_problem("逐单追溯", "select (", ir)
    assert "跨表" in query.trace_problem("逐单追溯", JOIN.replace("p.pid=o.pid", "p.id=o.id"), ir)
    wrong = JOIN.replace("p.pid=o.pid", "p.id=o.pid")
    assert "跨表" in query.trace_problem("逐单追溯", wrong, ir)
    unrelated = JOIN + " UNION ALL SELECT id FROM production"
    assert "跨表" in query.trace_problem("逐单追溯", unrelated, ir)
    assert "共用" in query.trace_problem("逐单追溯", JOIN + " JOIN production w ON w.pid=p.pid", ir)


@pytest.mark.parametrize(
    "sql,reason",
    [
        (None, "请提供"),
        ("WITH RECURSIVE c AS (SELECT id FROM c) SELECT id FROM c", "递归"),
        ("SELECT COUNT(*) n FROM json_each(items)", "表值函数"),
        ("select (", "无法解析"),
        ("SELECT a FROM t UNION SELECT b FROM u", "集合运算"),
        ("SELECT v.a FROM (SELECT a FROM t UNION ALL SELECT a FROM u) v", "子查询类型"),
        ("SELECT t.a FROM t JOIN u USING(a)", "显式 ON"),
        ("SELECT t.a FROM t NATURAL JOIN u", "显式 ON"),
    ],
)
def test_untraceable_projections_are_rejected(sql, reason):
    with pytest.raises(ValueError, match=reason):
        query.lineage(sql)


def test_join_conditions_projection_aliases_and_cross_products():
    sql = """CREATE TABLE rollup AS
             SELECT p.pid AS product, SUM(o.amount) AS total
             FROM orders o JOIN products p ON o.pid=p.pid
             GROUP BY product HAVING total>100 ORDER BY total"""
    report = query.lineage(sql)
    assert report["outputs"]["total"] == ["orders.amount"]
    assert report["conditions"] == ["orders.amount", "orders.pid", "products.pid"]
    assert "ON o.pid = p.pid" in report["conditions_sql"]
    cross = query.lineage("SELECT COUNT(*) n FROM orders CROSS JOIN products")
    assert cross["outputs"] == {"n": ["orders.*", "products.*"]}


def test_context_and_scope_with_unresolved_sources():
    assert query.in_context("orders: pid,amount", None, ["orders"])
    assert not query.in_context("orders: pid,amount", "select (", ["orders"])
    for sql, col in [
        (JOIN, "pid"),
        ("SELECT * FROM orders", ""),
        ("SELECT (", "id"),
        ("SELECT amount FROM orders UNION SELECT 1", "id"),
        ("SELECT id FROM orders WHERE state='done' OR id=1", "state"),
    ]:
        assert not query.scope_literals(sql, "orders", col)


def test_result_comparison_preserves_duplicates_and_column_order():
    left = {"columns": ["a", "b"], "rows": [{"a": 2, "b": 3}, {"a": 2, "b": None}]}
    alias = {"columns": ["x", "y"], "rows": [{"x": 2, "y": None}, {"x": 2, "y": 3}]}
    assert query.strict_equal(left, alias)
    assert not query.strict_equal(left, dict(alias, columns=["y", "x"]))
    assert not query.strict_equal(left, dict(alias, rows=alias["rows"] * 2))
    assert not query.strict_equal(left, dict(alias, columns=["x"]))


def test_trace_rejects_broken_or_missing_parent_evidence_and_uses_compound_keys():
    ir = sales_ir()
    assert not query.trace_problem("追溯订单", "SELECT id FROM orders", ir)
    ev = ir["links"][0]["evidence"]
    ev["role_keys"] = [None]
    ev["child_key"] = "pid, region"
    assert "跨表" in query.trace_problem("追溯订单", JOIN, ir)
    ev["parent_key"] = "pid, area"
    assert "跨表" in query.trace_problem("追溯订单", JOIN, ir)
    assert not query.trace_problem("追溯订单", JOIN + " AND p.area=o.region", ir)
    ir["links"][0]["human_review"] = "rejected"
    assert "跨表" in query.trace_problem("追溯订单", JOIN + " AND p.area=o.region", ir)
