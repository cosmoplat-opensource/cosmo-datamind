# Quick start

[中文](QUICKSTART.md) · **English**

How much did the gross margin fall from March to April 2026? This walkthrough answers that with six synthetic tables. By order month, the margin was **34.10%** in March and **14.97%** in April, a drop of **19.13 percentage points**. Everything runs on your machine, from building the ontology to checking the SQL, and no model is needed.

The [project page](README.en.md) describes the bundled manufacturing database. This walkthrough creates a separate SQLite file with different tables and orders, so the amounts in the two samples cannot be compared.

To look around first without installing anything, open the bundled sample [in your browser](https://codespaces.new/cosmoplat-opensource/cosmo-datamind?quickstart=1&devcontainer_path=.devcontainer%2Fen%2Fdevcontainer.json) or start it [with one Docker command](README.en.md#docker).

## 1. Install

You need macOS or Linux, Python 3.10 or later, and the `sqlite3` command line tool.

```bash
git clone https://github.com/cosmoplat-opensource/cosmo-datamind.git
cd cosmo-datamind
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## 2. Create the sample database

The [SQL script](examples/sample_db.sql) drops and recreates tables with the same names. The commands below use a new directory, so no existing database is touched. Run steps 2 to 4 in the same terminal.

```bash
export DATAMIND_WORKDIR="$(mktemp -d)"
export DATAMIND_DB="$DATAMIND_WORKDIR/demo.db"
sqlite3 -bail "$DATAMIND_DB" < examples/sample_db.sql
```

The six tables have 2,265 rows. Orders and production records run from December 2025 to May 2026.

| Table | One row is | Rows |
| --- | --- | ---: |
| `dim_customer` | a customer | 5 |
| `dim_product` | a product | 5 |
| `dim_production_line` | a production line | 4 |
| `fact_sales_order` | a sales order | 613 |
| `fact_production_output` | a production output record | 910 |
| `dws_production_daily` | one line on one day: actual output and pass rate | 728 |

## 3. Build the ontology and start the server

```bash
python quick_build.py "$DATAMIND_DB" "$DATAMIND_WORKDIR/built_myfirst.json" "My first ontology" \
  --metrics examples/sample_metrics.en.json
python server.py
```

`--metrics` registers the metrics in [examples/sample_metrics.en.json](examples/sample_metrics.en.json): sales, cost and output, plus gross profit and gross margin, which are calculated from sales and cost. Each metric names its table, date column, aggregation and unit. The build checks that every table and column exists and stops if one is missing. Questions about a registered metric are calculated with this definition, without a model writing SQL.

Open http://127.0.0.1:8092/?lang=en, go to **Ontology graph** and choose "My first ontology". It has 6 objects and 6 relationships. Click an edge to see the join columns and the evidence. The build log in the terminal is in Chinese, and edges are labelled 关联 (related to) until someone gives them a verb.

| Status | From | To | Columns |
| --- | --- | --- | --- |
| Verified | `fact_sales_order` | `dim_customer` | `cust_id` in both |
| Verified | `fact_sales_order` | `dim_product` | `prod_id` in both |
| Verified | `fact_production_output` | `dim_production_line` | `line_id` in both |
| Verified | `dws_production_daily` | `dim_production_line` | `line_id` in both |
| Candidate | `dim_product` and `fact_sales_order`, one each | `fact_production_output` | `prod_id` and `output_id` |

The database declares no foreign keys. Every `prod_id` value also appears in `output_id`, but one identifies a product and the other an output record. Joining them would attach orders to unrelated output records, so these two relationships stay candidates until a person decides.

## 4. Ask and check the result

Click **Ask about this ontology**, check that "My first ontology" is shown above the input box, type `Sales gross margin by order month` and send it.

![Line chart of monthly gross margin: 34.10% in March 2026, 14.97% in April and 14.71% in May](docs/img/en-quickstart-result.png)

Gross margin is calculated as `(Sales - Cost) / Sales * 100`: the month's totals are added up first and then divided. Averaging the margin of single orders would give small and large orders the same weight. "Sales" here is the order amount; the data has no date on which revenue was recognised.

| Order month | Orders | Sales (CNY) | Gross profit (CNY) | Gross margin |
| --- | ---: | ---: | ---: | ---: |
| 2025-12 | 110 | 2,588,922.33 | 890,701.69 | 34.40% |
| 2026-01 | 104 | 2,812,100.29 | 951,884.61 | 33.85% |
| 2026-02 | 93 | 2,147,321.16 | 741,270.69 | 34.52% |
| 2026-03 | 104 | 2,125,850.09 | 724,820.52 | 34.10% |
| 2026-04 | 94 | 2,510,916.34 | 375,832.94 | 14.97% |
| 2026-05 | 108 | 2,345,504.28 | 344,972.19 | 14.71% |

In April 2026, sales were higher than in March, but cost rose faster, so gross profit fell. The monthly totals alone do not say whether purchase prices, material use or the product mix caused it.

The answer says that the definition is not verified yet. That is expected: the metric was registered from a file and nobody has confirmed it. You can do that on the **Metric center** page.

Expand **View SQL** to see the statement that ran. To recheck the figures yourself, run this in another terminal against the same file:

```sql
SELECT substr(order_date, 1, 7) AS month,
       count(*) AS orders,
       round(sum(amount), 2) AS sales,
       round(sum(amount) - sum(cost), 2) AS gross_profit,
       round(100.0 * (sum(amount) - sum(cost)) / nullif(sum(amount), 0), 2) AS gross_margin_pct
FROM fact_sales_order
GROUP BY month
ORDER BY month;
```

## 5. See which tables were used

Click **Show details** above the answer. There are 3 candidate tables: `fact_sales_order`, which matches words in the question, and the customer and product tables linked to it. The date, amount and cost are all in the order table, so the SQL reads 1 table and has no `JOIN`. **Show in graph** highlights that table in the ontology graph.

## If something looks different

| What you see | What to check |
| --- | --- |
| "My first ontology" is not in the list | The server and the build must use the same work directory. In a new terminal, set `DATAMIND_WORKDIR` and `DATAMIND_DB` again |
| "Fallback query plan" next to the answer | Normal without a model: the answer comes from a built-in query |
| Margin by customer or region is not answered | Without a model, this sample answers registered metrics by month. Other groupings need a model, or your own read-only SQL |

Press Ctrl+C to stop the server. The database and the ontology are in the temporary directory from step 2; copy them elsewhere if you want to keep them.

## Next

- [Connect your own database](docs/guides/own-database.en.md)
- [Ask questions about Excel or CSV files](docs/guides/excel-csv.en.md)
- [PostgreSQL from start to finish](docs/guides/postgres.en.md)
- [Use DataMind from your MCP client](docs/guides/mcp-clients.en.md)
- Stuck? [Tell us where](https://github.com/cosmoplat-opensource/cosmo-datamind/issues/new?template=own_database.yml)
