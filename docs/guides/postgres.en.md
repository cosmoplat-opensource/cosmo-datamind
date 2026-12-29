# PostgreSQL from start to finish

[中文](postgres.md)

Start with an empty PostgreSQL container, load the public Northwind sample, create a read-only account, connect DataMind, build an ontology, register two metrics, ask questions, and check the figures against PostgreSQL. No model key is needed. The output shown here comes from a real run on PostgreSQL 17.

If you already have a database, start at [step 2](#2-create-a-read-only-account). The command in step 5 needs version 1.2.2 or later.

Parts of the UI are still in Chinese. This guide gives those labels with a translation.

## 1. Prepare the sample database

Northwind is sample data for a trading company, first published by Microsoft under the Ms-PL license. This guide uses the PostgreSQL version from [pthom/northwind_psql](https://github.com/pthom/northwind_psql), pinned to one commit:

```bash
curl -fLO https://raw.githubusercontent.com/pthom/northwind_psql/cd0ef28d66369fbe177778e604e4be0f153c9e5c/northwind.sql
docker network create datamind-net
docker run -d --name northwind --network datamind-net \
  -e POSTGRES_PASSWORD=change-me -e POSTGRES_DB=northwind \
  -v "$PWD/northwind.sql":/docker-entrypoint-initdb.d/northwind.sql:ro \
  postgres:17-alpine
```

Wait a few seconds for the import. The database has 14 tables and 3,362 rows in total.

## 2. Create a read-only account

DataMind only needs to read. Create a separate account instead of using an administrator:

```bash
docker exec northwind psql -U postgres -d northwind \
  -c "CREATE ROLE datamind LOGIN PASSWORD 'readonly'" \
  -c "GRANT USAGE ON SCHEMA public TO datamind" \
  -c "GRANT SELECT ON ALL TABLES IN SCHEMA public TO datamind"
```

DataMind runs every query in a read-only transaction. An account without write permission adds a second safeguard:

```text
ERROR:  permission denied for table orders
```

If your tables are in several schemas, run the last two grants for each one. DataMind reads every schema the account can query.

## 3. Start DataMind and register the connection

```bash
docker run -d --pull always --name datamind --network datamind-net \
  -p 127.0.0.1:8092:8092 -v datamind-workdir:/app/workdir \
  ghcr.io/cosmoplat-opensource/cosmo-datamind:latest
```

Open http://127.0.0.1:8092/?lang=en, go to Data assets > Connections, click 新建连接 (new connection) and choose PostgreSQL:

| Field | Value |
|---|---|
| 连接名称 (name) | `Northwind` |
| 主机 (host) | `northwind` |
| 端口 (port) | `5432` |
| 数据库 (database) | `northwind` |
| 用户名 / 密码 (user / password) | `datamind` / `readonly` |

For your own database, use an address that the DataMind container can reach. If PostgreSQL runs on the same machine, `localhost` does not work, because inside the container it means the container itself. On Docker Desktop, use `host.docker.internal`. On Linux, also add `--add-host=host.docker.internal:host-gateway` to `docker run`, and make sure PostgreSQL accepts connections from the Docker network.

## 4. Sample the data and build an ontology

1. On the Build ontology page, click 只读抽样 (read-only sampling) on the `Northwind` source, then 开始抽样 (start).
2. When it finishes, click 使用该数据源 (use this source).
3. Name the ontology `Northwind`, describe the scope as "customers, orders, order details, products, suppliers and shippers", and click 构建 (build).

Sampling copies the table structure, comments, primary keys, foreign keys and data to a local file. Building and asking use that copy and no longer touch PostgreSQL. Tables of up to 50,000 rows are read in full; for larger ones the latest 20,000 rows are kept, and answers that use them say 基于部分数据 (based on partial data). Sample again to pick up changes in the source.

When a source was sampled from a single PostgreSQL connection, you can click 开启全表查询 (query full tables) on the sampled source on the Build ontology page. From then on, a query that uses an incomplete table is checked locally first and then run on the full table in PostgreSQL, and the answer uses that result. When you build an ontology, relations that held on the sample are also checked on the full tables. These queries are read-only and limited to 15 seconds each. They add load to the source, so the option is off by default. Queries that may not mean the same in both databases, metric queries and monthly summaries still use the local data and are marked as based on partial data.

Northwind declares 13 foreign keys. On the Ontology graph page you will see:

- **11 verified**: every row has a matching record in the parent table.
- **2 candidates**: the child table `customer_customer_demo` is empty, so there is no data to check, and they are not marked as verified.
- **1 more candidate**: every value of `orders.employee_id` also appears in `employee_territories`, but that column is already declared to point at `employees`. The values only happen to match. Reject it on the Review page.

## 5. Register metrics

Without a model, DataMind only answers questions about registered metrics. Create `metrics.json`:

```json
[
  {
    "id": "northwind.orders",
    "name": "Orders",
    "desc": "Number of orders, by order date.",
    "table": "orders",
    "measure": {"col": "order_id", "agg": "count"},
    "time": {"col": "order_date", "grain": "month"}
  },
  {
    "id": "northwind.freight",
    "name": "Freight",
    "unit": "USD",
    "desc": "Total freight, by order date.",
    "table": "orders",
    "measure": {"col": "freight", "agg": "sum"},
    "time": {"col": "order_date", "grain": "month"}
  }
]
```

Build an ontology with these metrics from the sampled copy:

```bash
docker cp metrics.json datamind:/tmp/metrics.json
docker exec datamind sh -c 'python quick_build.py /app/workdir/samples/smp_*.db \
  /app/workdir/built_northwind.json "Northwind with metrics" --metrics /tmp/metrics.json'
```

If you have sampled more than one database, `smp_*.db` matches several files. Use the exact file name instead; `docker exec datamind ls -l /app/workdir/samples` lists them.

## 6. Ask

Reload the page, choose `Northwind · 只读抽样` in the database selector at the top left, open the question page, and select `Northwind with metrics`:

| Question | Answer |
|---|---|
| Orders in 1997 | 408 |
| Orders by month | 1996-07 to 1998-05, 23 months |
| Orders by shippers | United Package 326, Federal Shipping 255, Speedy Express 249 |
| Top 3 customers by freight in 1997 | QUICK-Stop 3,537.00, Ernst Handel 3,120.90, Save-a-lot Markets 3,113.50 |

Without a model, objects keep their table names, so ask about `customers` and `shippers`. With a model, the build adds business names and you can ask free-form questions; see [Connect your own database](own-database.en.md#2-add-a-model-optional).

## 7. Check against PostgreSQL

查看 SQL (view SQL) shows the statement that ran. Compute the same figure in the source database, written a different way:

```bash
docker exec northwind psql -U datamind -d northwind -c "
  SELECT c.company_name, round(sum(o.freight)::numeric, 2) AS freight
  FROM orders o JOIN customers c USING (customer_id)
  WHERE extract(year FROM o.order_date) = 1997
  GROUP BY 1 ORDER BY 2 DESC LIMIT 3"
```

```text
    company_name    | freight
--------------------+---------
 QUICK-Stop         | 3537.00
 Ernst Handel       | 3120.90
 Save-a-lot Markets | 3113.50
```

The two match. Do the same with your own database: start with a question you know the answer to, and go on once it matches.

## 8. Clean up

```bash
docker rm -f datamind northwind
docker network rm datamind-net
```

The `datamind-workdir` volume holds the ontologies and the sampled copy. Delete it with `docker volume rm datamind-workdir` when you no longer need it.

## Troubleshooting

- **Sampling fails**: check the host, port, database name and password. When DataMind runs in a container, `localhost` means the container itself; see step 3.
- **It reports no readable tables**: the account is missing `USAGE` or `SELECT`. Grant them as in step 2.
- **A question returns 绑定的数据表尚未接入当前问数连接 (the tables are not connected)**: step 5 was run with version 1.2.1 or earlier. Upgrade and run that command again.

Next, [connect an agent](mcp-clients.en.md) or read [how metrics are defined](ontology-contracts.en.md).
