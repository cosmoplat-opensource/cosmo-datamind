"""Fan-out guidance must preserve the requested aggregation."""

import pytest

from query_evidence import join_problem


@pytest.mark.parametrize("aggregate", ["SUM", "AVG", "COUNT"])
def test_fanout_only_suggests_distinct_count_for_count(aggregate):
    pair = ("orders", "pid", "products", "pid")
    sql = f"SELECT {aggregate}(p.price) FROM orders o JOIN products p ON p.pid=o.pid"

    hint = join_problem(sql, {pair}, {}, {}, {pair: "products"})

    assert "扇出风险" in hint and "先按键汇总子表" in hint
    if aggregate == "COUNT":
        assert "COUNT(DISTINCT p.price)" in hint
    else:
        assert "COUNT(DISTINCT" not in hint
