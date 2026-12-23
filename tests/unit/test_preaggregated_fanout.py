"""A joined result is unique only if the join fixes every plain grouping column."""
import sqlite3
from contextlib import closing

import pytest

from query_evidence import join_problem


ORDER = ("deliveries", "order_id", "orders", "order_id")
TENANT = ("deliveries", "tenant", "orders", "tenant")
CUSTOMER = ("orders", "cust_id", "customers", "cust_id")
GROUPED = "SELECT order_id, SUM(qty) AS shipped FROM deliveries GROUP BY order_id"
TOTALS = ("SELECT c.name, SUM(o.amount), SUM(s.shipped) FROM orders o "
          "LEFT JOIN {source} ON s.order_id = o.order_id "
          "JOIN customers c ON c.cust_id = o.cust_id GROUP BY c.name")


def _check(sql, *, matched=None, companions=None):
    edges = {ORDER, TENANT, CUSTOMER}
    allowed = edges | {(r, y, l, x) for l, x, r, y in edges}
    return join_problem(sql, allowed, companions or {}, {}, {e: e[2] for e in edges}, matched=matched)


@pytest.mark.parametrize("cte", [True, False])
def test_preaggregation_keeps_order_totals_and_relation_evidence(cte):
    sql = (f"WITH s AS ({GROUPED}) " + TOTALS.format(source="s") if cte
           else TOTALS.format(source=f"({GROUPED}) s"))
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE customers(cust_id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE orders(order_id INTEGER PRIMARY KEY, cust_id INTEGER, amount INTEGER);
            CREATE TABLE deliveries(order_id INTEGER, qty INTEGER);
            INSERT INTO customers VALUES (1, 'A');
            INSERT INTO orders VALUES (10, 1, 50), (11, 1, 70);
            INSERT INTO deliveries VALUES (10, 1), (10, 2);
        """)
        assert db.execute(sql).fetchall() == [("A", 120, 3)]
        raw = TOTALS.format(source="deliveries s").replace("s.shipped", "s.qty")
        assert db.execute(raw).fetchall() == [("A", 170, 3)]
        assert "扇出" in _check(raw)
    matched = set()
    assert _check(sql, matched=matched) == ""
    assert ("orders", "order_id", "deliveries", "order_id") in matched
    assert CUSTOMER in matched


def test_grouped_child_on_left_with_renamed_key_and_using_on_right():
    left = "SELECT d.order_id AS id, SUM(d.qty) AS shipped FROM deliveries d GROUP BY d.order_id"
    assert not _check(f"SELECT AVG(o.amount) FROM ({left}) s JOIN orders o ON o.order_id=s.id")
    assert not _check(f"SELECT COUNT(o.amount) FROM orders o JOIN ({GROUPED}) s USING(order_id)")


def test_compound_group_needs_both_equalities_and_still_checks_declared_keys():
    sql = ("SELECT SUM(o.amount) FROM orders o JOIN "
           "(SELECT order_id, tenant FROM deliveries GROUP BY order_id, tenant) s "
           "ON o.order_id=s.order_id")
    family = {("orders", "order_id", "deliveries", "order_id"):
              [(("order_id", "order_id"), ("tenant", "tenant"))]}
    assert "扇出" in _check(sql)
    assert "复合键" in _check(sql, companions=family)
    assert not _check(sql + " AND o.tenant=s.tenant", companions=family)


@pytest.mark.parametrize("child", [
    "SELECT order_id, qty FROM deliveries",
    "SELECT order_id, SUM(qty) FROM deliveries GROUP BY order_id, qty",
    "SELECT order_id, SUM(qty) FROM deliveries GROUP BY order_id + qty",
    "SELECT order_id, SUM(qty) FROM deliveries GROUP BY ROLLUP(order_id)",
    "SELECT order_id, SUM(qty) FROM deliveries GROUP BY order_id, ROLLUP(qty)",
    "SELECT order_id, SUM(qty) FROM deliveries GROUP BY tenant",
    "SELECT *, SUM(qty) AS shipped FROM deliveries GROUP BY tenant",
    "SELECT *, order_id FROM deliveries GROUP BY tenant",
])
def test_unknown_or_finer_grain_keeps_the_guard(child):
    assert "扇出" in _check(f"SELECT SUM(o.amount) FROM orders o JOIN ({child}) s ON o.order_id=s.order_id")


def test_other_child_can_still_duplicate_an_order():
    sql = f"SELECT SUM(o.amount) FROM orders o JOIN ({GROUPED}) s ON o.order_id=s.order_id"
    assert "JOIN 键" in _check(sql.replace("o.order_id", "o.other_id"))
    assert "扇出" in _check(sql + " JOIN deliveries d ON o.order_id=d.order_id")


@pytest.mark.parametrize("child", [
    "SELECT order_id, tenant AS order_id FROM deliveries GROUP BY tenant",
    "SELECT tenant AS order_id, order_id FROM deliveries GROUP BY order_id",
])
def test_untraceable_join_column_still_needs_evidence(child):
    assert "JOIN 键" in _check(f"SELECT SUM(o.amount) FROM orders o JOIN ({child}) s ON o.order_id=s.order_id")


def test_grouping_does_not_bypass_source_constraints():
    sql = f"SELECT SUM(o.amount) FROM orders o JOIN ({GROUPED}) s ON o.order_id=s.order_id"
    reverse = ("orders", "order_id", "deliveries", "order_id")
    scopes = {reverse: ("deliveries", "orders", "tenant", None, None, None)}
    assert "显式保留" in join_problem(sql, {reverse}, {}, scopes, {ORDER: "orders"})
