# -*- coding: utf-8 -*-
"""DR-221:联表校验按列的来源和行的唯一性推导,不枚举 SQL 写法。"""
import pytest
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

import join_lineage as L
import query_evidence as Q
import runtime_join
import server
from tests.patching import patch_everywhere

COLS = {"orders": ["id", "cust_id", "amount", "day"], "customers": ["id", "name", "city_id"], "cities": ["id", "name"],
        "stores": ["id", "city_id"], "wide": []}
KEYS = {("orders", "cust_id", "customers", "id"): "customers", ("customers", "city_id", "cities", "id"): "cities"}
ALLOWED = set(KEYS) | {(c, d, a, b) for a, b, c, d in KEYS}


def columns(table):
    return COLS.get(table, [])


def check(sql, **kw):
    return Q.join_problem(sql, set(ALLOWED), kw.pop("companions", {}), kw.pop("scopes", {}), dict(KEYS), columns=columns,
                          single=lambda t, c: c == "id", **kw)


def scope(sql):
    return traverse_scope(L.name_derived_tables(Q.parse(sql)))[-1]


def origin(sql, name="k"):
    return L.origins(scope(sql), name, columns)


@pytest.mark.parametrize("sql,expected", [
    ("SELECT cust_id AS k FROM orders", {("orders", "cust_id")}),
    ("SELECT MAX(CAST((cust_id) AS TEXT)) AS k FROM orders", {("orders", "cust_id")}),
    ("SELECT k FROM (SELECT o.cust_id AS k, c.name FROM orders o JOIN customers c ON o.cust_id = c.id)", {("orders", "cust_id")}),
    ("SELECT name AS k FROM orders JOIN cities ON 1 = 1", {("cities", "name")}),                     # 没写表名,只有一张表有这一列
    ("SELECT id AS k FROM orders JOIN cities ON 1 = 1", set()),                                      # 两张表都有,不猜
    ("SELECT x AS k FROM wide JOIN cities ON 1 = 1", set()),                                         # 列清单取不到
    ("WITH s(k, v) AS (SELECT cust_id, amount FROM orders) SELECT k FROM s", {("orders", "cust_id")}),
    ("SELECT id AS k FROM customers UNION SELECT cust_id FROM orders", {("customers", "id"), ("orders", "cust_id")}),
    ("SELECT id AS k FROM customers UNION SELECT cust_id + 1 FROM orders", set()),
    ("SELECT id AS k FROM customers UNION SELECT cust_id, 1 FROM orders", set()),
    ("SELECT id AS other FROM customers UNION SELECT cust_id FROM orders", set()),
    ("SELECT id AS k, name AS k FROM customers", set()),
    ("SELECT id + 1 AS k FROM customers", set()),
    ("SELECT z.id AS k FROM customers", set()),
])
def test_a_column_is_traced_to_its_base_columns(sql, expected):
    assert origin(sql) == expected


def test_star_is_expanded_or_followed():
    assert origin("SELECT o.* FROM orders o JOIN cities c ON 1 = 1", "cust_id") == {("orders", "cust_id")}
    assert origin("SELECT * FROM (SELECT * FROM wide)", "anything") == {("wide", "anything")}
    assert origin("SELECT * FROM wide JOIN (SELECT * FROM wide) w ON 1 = 1", "anything") == set()
    assert L.origins(scope("SELECT 1"), "a", columns, depth=L.MAX_DEPTH + 1) == set()
    assert L._outputs(None, columns, 0) == []
    assert not L.computed(None, "a", columns)
    assert not L.computed(scope("SELECT id FROM cities"), "missing", columns)
    assert not L.computed(scope("SELECT 1 AS a"), "a", columns)


def unique(table, cols):
    return "id" in cols or (table == "orders" and {"cust_id", "day"} <= cols)


@pytest.mark.parametrize("sql,cols,one", [
    ("SELECT id, name FROM cities", {"id"}, True),
    ("SELECT id, name FROM cities", {"name"}, False),
    ("SELECT cust_id, day FROM orders", {"cust_id", "day"}, True),
    ("SELECT DISTINCT name FROM cities", {"name"}, True),
    ("SELECT name FROM cities UNION SELECT name FROM customers", {"name"}, True),
    ("SELECT name FROM cities UNION ALL SELECT name FROM customers", {"name"}, False),
    ("SELECT COUNT(*) AS n FROM orders", set(), True),
    ("SELECT id FROM orders ORDER BY id LIMIT 1", set(), True),
    ("SELECT id FROM orders LIMIT 5", set(), False),
    ("SELECT day AS d, SUM(amount) FROM orders GROUP BY 1", {"d"}, True),
    ("SELECT substr(day, 1, 7) AS m, SUM(amount) FROM orders GROUP BY m", {"m"}, True),
    ("SELECT substr(day, 1, 7) AS m, SUM(amount) FROM orders GROUP BY substr(day, 1, 7)", {"m"}, True),
    ("SELECT day, cust_id, SUM(amount) FROM orders GROUP BY day, cust_id", {"day"}, False),
    ("SELECT day, SUM(amount) FROM orders GROUP BY ROLLUP(day)", {"day"}, False),
    # 已知订单就能确定客户,再确定城市
    ("SELECT o.id AS k, t.name FROM orders o JOIN customers c ON o.cust_id = c.id JOIN cities t ON t.id = c.city_id", {"k"}, True),
    ("SELECT c.id AS k, o.amount FROM customers c JOIN orders o ON o.cust_id = c.id", {"k"}, False),
    ("SELECT o.id AS k FROM orders o LEFT JOIN customers c ON o.cust_id = c.id", {"k"}, True),
    ("SELECT o.id AS k FROM orders o, customers c WHERE o.cust_id = c.id AND c.name = 'x'", {"k"}, True),
    ("SELECT c.id AS k FROM customers c JOIN orders o ON o.cust_id = c.id AND o.day = '2024-01-01'", {"k"}, True),
    ("SELECT c.id AS k FROM customers c JOIN cities t USING (id)", {"k"}, True),
    ("SELECT o.id AS k FROM orders o JOIN customers c ON o.cust_id > c.id", {"k"}, False),
])
def test_rows_per_key_follow_functional_dependencies(sql, cols, one):
    assert L.at_most_one(scope(sql), cols, unique, columns) is one


def test_unknown_shapes_prove_nothing():
    assert not L.at_most_one(None, {"id"}, unique, columns)
    fake = scope("SELECT id FROM cities")
    fake.expression = exp.values([(1,)])
    assert not L.at_most_one(fake, {"id"}, unique, columns)
    assert L._outputs(fake, columns, 0) == []


@pytest.mark.parametrize("sql", [
    # 子查询里有联表、并集、SELECT *,键仍能追到原列
    "SELECT x.amount FROM (SELECT o.*, c.city_id FROM orders o JOIN customers c ON o.cust_id = c.id) x JOIN cities t ON x.city_id = t.id",
    "SELECT c.name FROM customers c JOIN (SELECT cust_id FROM orders UNION SELECT cust_id FROM orders) o ON o.cust_id = c.id",
    # 逗号并列的书写顺序不影响
    "SELECT o.id FROM cities t, orders o, customers c WHERE o.cust_id = c.id AND c.city_id = t.id",
    # 单行汇总可以和任何来源组合
    "SELECT o.id FROM orders o CROSS JOIN (SELECT AVG(amount) AS a FROM orders) m WHERE o.amount > m.a",
    "SELECT * FROM (SELECT MAX(amount) FROM orders) JOIN (SELECT COUNT(*) FROM cities)",
    # 两边都按月汇总后对齐
    "SELECT a.m, a.s, b.n FROM (SELECT substr(day, 1, 7) AS m, SUM(amount) AS s FROM orders GROUP BY m) a "
    "JOIN (SELECT substr(day, 1, 7) AS m, COUNT(*) AS n FROM orders GROUP BY m) b ON a.m = b.m",
    # 不写表名的键,只有一侧有这一列
    "SELECT amount FROM orders JOIN (SELECT id AS cid FROM customers) c ON cust_id = cid",
])
def test_joins_that_follow_from_the_evidence_pass(sql):
    assert check(sql) == ""


@pytest.mark.parametrize("sql,why", [
    ("SELECT o.id FROM orders o, stores s WHERE o.amount > 1", "stores"),
    ("SELECT o.id FROM orders o JOIN stores s ON o.id = s.id", "JOIN 键"),
    ("SELECT o.id FROM orders o JOIN (SELECT id + 1 AS k FROM customers) c ON o.cust_id = c.k", "JOIN 键"),
    # 父表一侧先被子表展开过,子表的列会重复
    ("SELECT SUM(s.amount) FROM orders s JOIN (SELECT c.id AS cid, o.id AS oid FROM customers c JOIN orders o ON o.cust_id = c.id) x "
     "ON s.cust_id = x.cid", "扇出"),
    ("SELECT SUM(x.amount) FROM (SELECT o.cust_id, o.amount FROM orders o) x JOIN "
     "(SELECT c.id AS cid, o.id AS oid FROM customers c JOIN orders o ON o.cust_id = c.id) y ON x.cust_id = y.cid", "扇出"),
])
def test_unproven_joins_and_repeated_rows_stay_blocked(sql, why):
    assert why in check(sql)


def test_composite_keys_and_scoped_relations_inside_subqueries():
    pair = ("orders", "cust_id", "customers", "id")
    family = {pair: {(("cust_id", "id"), ("day", "since"))}}
    sql = "SELECT o.id FROM orders o JOIN (SELECT * FROM customers) c ON o.cust_id = c.id"
    assert "复合键" in check(sql, companions=family)
    assert check(sql, companions=family, redundant=lambda p: p == pair) == ""
    assert "来源表" in check(sql, scopes={pair: ("orders", "customers", None, None, None, None)})


def test_key_domains_follow_parents_and_skip_composites():
    chain = {("a", "x", "b", "id"): "b", ("b", "id", "c", "id"): "c", ("d", "y", "c", "id"): "c", ("e", "z", "c", "id"): "c"}
    got = L.key_domains(chain, skip={("e", "z", "c", "id")})
    assert got[("a", "x")] & got[("d", "y")] == {("c", "id")}
    assert ("e", "z") not in got


@pytest.fixture
def hub_db(make_sqlite):
    ports = [f"P{i:02d}" for i in range(20)]
    return make_sqlite({
        "airport": ("code TEXT PRIMARY KEY, name TEXT", [(p, p.lower()) for p in ports]),
        "flight": ("id INTEGER PRIMARY KEY, from_port TEXT, days_code TEXT, qty INTEGER",
                   [(i, ports[i % 20], f"D{i % 15}", i) for i in range(60)]),
        "service": ("code TEXT, city TEXT, status INTEGER", [(ports[i % 20], f"c{i}", i % 2) for i in range(30)]),
        "days": ("days_code TEXT, day TEXT, alt TEXT", [(f"D{i % 15}", f"d{i % 7}", f"D{i % 15}") for i in range(45)]),
        "half": ("days_code TEXT, x TEXT", [(f"D{i}" if i < 9 else f"Q{i}", "x") for i in range(15)] * 2),
        "seq": ("days_code INTEGER, x TEXT", [(i % 20, "x") for i in range(40)]),
        "few": ("days_code TEXT, x TEXT", [("D1", "x"), ("D2", "x")] * 3),
    })


def _augment(db, pairs, relkeys=(), parents=None):
    rel, par = set(relkeys), dict(parents or {})
    cols = {"airport": ["code", "name"], "service": ["code", "city", "status"], "flight": ["id", "from_port", "days_code", "qty"],
            "days": ["days_code", "day"]}
    added = runtime_join.augment(pairs, rel, par, db, set(cols) | {"half", "seq", "few"}, {}, lambda t: cols.get(t, []))
    return rel, par, added


def test_two_columns_pointing_at_the_same_parent_may_be_joined(hub_db):
    pair = ("flight", "from_port", "service", "code")
    known = {("flight", "from_port", "airport", "code"): "airport", ("service", "code", "airport", "code"): "airport"}
    rel, _par, added = _augment(hub_db, [pair], parents=known)                        # 两侧都有登记
    assert pair in rel and added[0]["via"] == "airport.code"
    rel, par, _ = _augment(hub_db, [pair], parents=dict([next(iter(known.items()))]))   # 只登记了一侧
    assert pair in rel and par[("service", "code", "airport", "code")] == "airport"
    rel, _par, added = _augment(hub_db, [pair])                                         # 都没登记,按同名列找父表
    assert pair in rel and "都指向 airport.code" in runtime_join.describe(added)


def test_shared_codes_without_a_parent_need_name_values_and_variety(hub_db):
    rel, par, added = _augment(hub_db, [("flight", "days_code", "days", "days_code")])
    assert ("flight", "days_code", "days", "days_code") in rel and not par
    assert "取值域一致" in runtime_join.describe(added)
    assert _augment(hub_db, [("half", "days_code", "days", "days_code")])[2]             # 同名编码,一半以上对得上
    for other in ("seq", "few"):                                                         # 连续编号、只有两个取值的短码
        assert not _augment(hub_db, [(other, "days_code", "days", "days_code")])[2]
    assert not _augment(hub_db, [("flight", "qty", "service", "status")])[2]


def test_extra_conditions_and_redundant_composite_columns(hub_db, monkeypatch, tmp_path):
    assert runtime_join.overlaps(hub_db, "service", "code", "flight", "from_port")
    assert not runtime_join.overlaps(hub_db, "service", "city", "flight", "from_port")
    assert not runtime_join.overlaps(hub_db, "service", "status", "flight", "from_port")
    assert not runtime_join.overlaps(str(tmp_path / "none.db"), "a", "b", "c", "d")
    pair = ("flight", "from_port", "airport", "code")
    comp = {pair: {1}, ("airport", "code", "flight", "from_port"): {1}, ("x", "y", "z", "w"): {1}}
    runtime_join.drop_redundant_companions([pair], comp, "")
    assert len(comp) == 3
    runtime_join.drop_redundant_companions([pair, ("days", "day", "airport", "code")], comp, hub_db)
    assert list(comp) == [("x", "y", "z", "w")]


def test_gate_uses_the_inferred_joins(hub_db, monkeypatch):
    patch_everywhere(monkeypatch, "DB", hub_db)
    ir = {"objects": [{"id": t, "name": t, "table": t} for t in ("airport", "flight", "service", "days")], "relations": []}
    head = "FROM service s, flight f WHERE f.from_port = s.code"
    for strict in (True, False):
        assert server._validate_sql_ontology(f"SELECT DISTINCT f.id {head}", ir, strict=strict)[0]
        ok, why = server._validate_sql_ontology(f"SELECT SUM(f.qty) {head}", ir, strict=strict)
        assert not ok and "多对多" in why
    ok, why = server._validate_sql_ontology("SELECT SUM(f.qty) FROM flight f JOIN days d ON f.days_code = d.days_code", ir, strict=True)
    assert not ok and "扇出" in why
    # 已按有依据的键关联时,附加的等值条件只缩小结果;取值对不上的仍拦
    extra = "SELECT f.id FROM flight f JOIN days d ON f.days_code = d.days_code AND f.days_code = d.{}"
    assert server._validate_sql_ontology(extra.format("alt"), ir, strict=True)[0]
    assert not server._validate_sql_ontology(extra.format("day"), ir, strict=True)[0]
    both = "SELECT f.id FROM flight f JOIN airport a ON f.from_port = a.code JOIN service s ON s.code = a.code AND "
    assert not server._validate_sql_ontology(both + "s.city = a.name", ir, strict=True)[0]
