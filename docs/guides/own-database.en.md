# Connect your own database

[中文](own-database.md)

This guide takes one SQLite file from start to finish: start the workbench, build an ontology, check the relationships, ask questions, register a metric, and connect an agent. The example is a small shop with four tables: `customers`, `products`, `orders` and `order_items`.

Data sources are opened read-only, so DataMind does not change your database. Ontologies, uploaded tables and audit records go to a separate work directory.

## 1. Start with your file

```bash
docker run -d --pull always --name datamind -p 127.0.0.1:8092:8092 \
  -v /path/to/shop.db:/data/data.db:ro \
  -v datamind-workdir:/app/workdir \
  -e DATAMIND_DB=/data/data.db \
  ghcr.io/cosmoplat-opensource/cosmo-datamind:latest
```

Replace `/path/to/shop.db` with the absolute path of your file. The `datamind-workdir` volume keeps your ontologies when the container is recreated.

When running from source, set the same variable: `DATAMIND_DB=/path/to/shop.db python server.py`.

Open http://127.0.0.1:8092/?lang=en. In the database selector at the top left, "Main database (data.db)" is the file `DATAMIND_DB` points to (version 1.2.5 and earlier show 示例主库), and the table count next to it should match yours. The ontologies already in the list belong to the bundled sample. They cannot query your file, so ignore them.

**Not using SQLite?** Register MySQL, Doris or PostgreSQL under Data > Connections; drivers and settings are in [INSTALL.md](../../INSTALL.md) (Chinese). Then click 只读抽样 (read-only sampling) on that source on the Build ontology page; the local copy it creates is the source for the next steps. For PostgreSQL, every schema the account can read is included, and tables outside the current schema are named `schema__table` locally. See [PostgreSQL from start to finish](postgres.en.md) for a full example. If your SQLite file was exported from another database, you can add its origin, such as `"dialect": "mysql"`, when you register it through `/api/build/connect`. Standard deviation and variance functions then follow that database; without it they use the sample formula. For CSV and Excel files, click 上传资料 (upload files) on the Build ontology page; the tables appear under 上传数据库 (uploads). See [Ask questions about Excel or CSV files](excel-csv.en.md).

Parts of the UI are still in Chinese. This guide gives those labels with a translation.

## 2. Add a model (optional)

| | Without a model | With a model |
|---|---|---|
| Building | Works; relationships are inferred from the data and verified | Also adds business names and describes relationships |
| Asking | Registered metrics only | Free-form questions, still checked before they run |

Under Evaluation and settings > Engine settings, enter the base URL, key and model name of an OpenAI-compatible endpoint, click 测试连接 (test connection), then 保存并启用 (save and enable). The model receives table structures, a few sample values and some query results. If your data must stay inside your network, use a model hosted there.

## 3. Build the ontology

1. Open Ontology > Build ontology and choose 主库（data.db） (main database) as the data source.
2. Give the ontology a name, such as `My shop`.
3. Describe the scope in one sentence, such as "customers, products, orders and order items", and click 构建 (build).

Four tables take between a few seconds and about fifteen.

## 4. Check the relationships

Open Ontology > Ontology graph and select `My shop`. The shop database declares no foreign keys. DataMind infers three relationships from the values and verifies each one:

| From | To | Join column |
|---|---|---|
| `orders` | `customers` | `customer_id` |
| `order_items` | `orders` | `order_id` |
| `order_items` | `products` | `product_id` |

Click an edge to see its join columns and evidence. Solid edges are verified. Dashed edges are candidates: confirm or reject them on the Review page. This is worth the time, because every later question joins tables through these relationships.

## 5. Ask a question

Click 基于此本体问数 (ask with this ontology) and start with something you already know the answer to:

> What is the average list price of products in each category?

In the shop database `list_price` is text, written like `$1,200.00`. If you average it directly, SQLite raises no error and treats every value as 0. DataMind recognises such columns from their values, so the query it writes converts them first:

```sql
SELECT category, ROUND(AVG(CAST(REPLACE(REPLACE(list_price, '$', ''), ',', '') AS REAL)), 2) AS avg_list_price
FROM products GROUP BY category ORDER BY avg_list_price DESC
```

Open the SQL under the answer and compare it with a query of your own.

## 6. Register a metric

For numbers you look at often, register the definition. They are then calculated the same way every time, without relying on a model. Create `metrics.json`:

```json
[
  {
    "id": "shop.completed_orders",
    "name": "Completed orders",
    "desc": "Orders with status completed, by order date.",
    "table": "orders",
    "measure": {"col": "order_id", "agg": "count"},
    "filters": [{"col": "status", "op": "=", "value": "completed"}],
    "time": {"col": "order_date", "grain": "month"}
  }
]
```

Build an ontology that includes it:

```bash
docker cp metrics.json datamind:/tmp/metrics.json
docker exec datamind python quick_build.py /data/data.db /app/workdir/built_shop.json "My shop with metrics" \
  --metrics /tmp/metrics.json
```

Reload the page, select the new ontology and ask "Completed orders by month". This one needs no model. If a table or column name is wrong, the build stops and names the metric. All fields are described in [Ontology terms and metric definitions](ontology-contracts.en.md).

## 7. Connect an agent

Keep the workbench running and register it in Claude Code:

```bash
claude mcp add --scope user datamind -- uvx cosmo-datamind-mcp
```

For other clients, see [Connect DataMind to your MCP client](mcp-clients.en.md). Before running SQL it has written, an agent can call `check_sql`. This query joins a product number to an order number:

```sql
SELECT p.category, SUM(p.list_price)
FROM orders o JOIN products p ON p.product_id = o.order_id
GROUP BY 1
```

Both columns are integers starting at 1, so the database returns rows as usual. `check_sql` answers (in Chinese for now):

```text
不通过:JOIN 键 products.product_id=orders.order_id 不在本体已验证关系上(关联未经数据验证,已拦截)
```

That is: rejected, because `products.product_id = orders.order_id` is not a verified relationship.

## Troubleshooting

- **The container exits right away or cannot open the database.** Check that the mount path is absolute and the file exists, then read `docker logs datamind`.
- **The log says `attempt to write a readonly database` or `unable to open database file`.** Your database is in WAL mode and cannot be opened read-only as a single file. Export a snapshot and mount that instead: `sqlite3 app.db "VACUUM INTO 'shop.db'"`.
- **"当前内置查询未覆盖所问指标" (the built-in queries do not cover this metric).** No model is configured and the question does not match a registered metric. Add a model or register the metric.
- **A relationship you expected is missing.** Usually the child table holds IDs that the parent does not have, or the column types differ. The Review page lists rejected candidates and the reasons.
- **Sharing with a team.** There is no built-in login. Put it behind a reverse proxy with authentication and TLS first; see [INSTALL.md](../../INSTALL.md).

If you get stuck, or it works and you have feedback, [use this form](https://github.com/cosmoplat-opensource/cosmo-datamind/issues/new?template=own_database.yml) and include the error and the table structure. Please leave real data out.
