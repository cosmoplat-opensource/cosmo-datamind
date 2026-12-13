"""用仓库原始数据运行文档中的 SQL，核对报表、图注和规则适用范围。"""

from contextlib import closing
from pathlib import Path
import re
import sqlite3


ROOT = Path(__file__).resolve().parents[2]


def sql_in(document):
    query, = re.findall(r"^```sql\n(.*?)\n```$", document, flags=re.M | re.S)
    return query


def test_tutorial_months_and_customer_totals():
    book = (ROOT / "QUICKSTART.md").read_text(encoding="utf-8")
    tutorial = (ROOT / "docs/TUTORIAL-llm-build-qa.md").read_text(encoding="utf-8")
    with closing(sqlite3.connect(":memory:")) as con:
        con.executescript((ROOT / "examples/sample_db.sql").read_text(encoding="utf-8"))
        tables = con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        assert len(tables) == 6
        for (table,) in tables:
            count = con.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
            assert re.search(rf"^\| `{table}` \| [^|]+ \| {count} \|$", book, re.M)

        sql = sql_in(book)
        months = con.execute(sql).fetchall()
        assert len(months) == 6 and sum(row[1] for row in months) == 613
        for month, orders, revenue, profit, rate in months:
            assert f"| {month} | {orders} | {revenue:.2f} | {profit:.2f} | {rate:.2f}% |" in book
        assert f"{months[3][4] - months[4][4]:.2f} 个百分点" in book

        by_customer = con.execute(sql_in(tutorial)).fetchall()
        assert sum(row[2] for row in by_customer) == months[4][1] == 94
        assert round(sum(row[3] for row in by_customer) / 10000, 2) == months[4][2]

        con.execute("UPDATE fact_sales_order SET cost='待核对' WHERE order_id=613")
        assert con.execute(sql).fetchall()[-1][2:] == (234.55, None, None)


def test_governance_guides_amounts_and_exceptions():
    fields = (ROOT / "docs/guides/field-governance.md").read_text(encoding="utf-8")
    review = (ROOT / "docs/guides/governance-review.md").read_text(encoding="utf-8")
    sample = (ROOT / "examples/demo_metrics.db").as_uri()
    with closing(sqlite3.connect(sample + "?mode=ro", uri=True)) as con:
        total = con.execute("SELECT round(sum(amount),2) FROM fact_sales_order").fetchone()[0]
        delivered = con.execute(sql_in(fields)).fetchone()[0]
        for amount in (total, delivered, total - delivered):
            assert f"{amount:,.2f}" in fields
        groups = con.execute(sql_in(review)).fetchall()
        assert len(groups) == 3
        for status, orders, low, exceptions, negatives in groups:
            assert f"（{status}） | {orders:,} | {low:,.2f} | {exceptions} | {negatives} |" in review


def test_shipped_database_row_and_table_counts():
    doc = (ROOT / "examples/README-demo.md").read_text(encoding="utf-8")
    uri = (ROOT / "examples/demo_metrics.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as con:
        tables = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'"
        ).fetchall()
        count = sum(
            con.execute('SELECT COUNT(*) FROM "' + name.replace('"', '""') + '"').fetchone()[0]
            for (name,) in tables
        )
    assert f"{len(tables)} 张业务表合计 {count:,} 行" in doc
