# 用 PostgreSQL 从头走一遍

[English](postgres.en.md)

从一个空的 PostgreSQL 容器开始：导入公开的 Northwind 示例库，建只读账号，连上 DataMind，建本体，登记两个指标，提问，最后回到 PostgreSQL 核对数字。全程不需要模型密钥。文中的输出来自 PostgreSQL 17 上的实际运行。

已经有自己的库，从[第 2 步](#2-建一个只读账号)开始看。第 5 步的命令需要 1.2.2 或更高版本。

## 1. 准备示例库

Northwind 是一家贸易公司的示例数据，最初由微软发布，许可为 Ms-PL。这里用 [pthom/northwind_psql](https://github.com/pthom/northwind_psql) 整理的 PostgreSQL 版本，固定在一个提交上：

```bash
curl -fLO https://raw.githubusercontent.com/pthom/northwind_psql/cd0ef28d66369fbe177778e604e4be0f153c9e5c/northwind.sql
docker network create datamind-net
docker run -d --name northwind --network datamind-net \
  -e POSTGRES_PASSWORD=change-me -e POSTGRES_DB=northwind \
  -v "$PWD/northwind.sql":/docker-entrypoint-initdb.d/northwind.sql:ro \
  postgres:17-alpine
```

等几秒导入完成。库里有 14 张表，共 3,362 行。

## 2. 建一个只读账号

DataMind 只需要查询权限。建一个单独的账号，不要用管理员账号：

```bash
docker exec northwind psql -U postgres -d northwind \
  -c "CREATE ROLE datamind LOGIN PASSWORD 'readonly'" \
  -c "GRANT USAGE ON SCHEMA public TO datamind" \
  -c "GRANT SELECT ON ALL TABLES IN SCHEMA public TO datamind"
```

DataMind 的每次查询都放在只读事务里。账号本身也没有写权限，就多一道保证：

```text
ERROR:  permission denied for table orders
```

表分在几个 schema 里时，对每个 schema 都执行后两条授权。DataMind 会读取账号能查询的所有 schema。

## 3. 启动 DataMind 并登记连接

```bash
docker run -d --pull always --name datamind --network datamind-net \
  -p 127.0.0.1:8092:8092 -v datamind-workdir:/app/workdir \
  ghcr.io/cosmoplat-opensource/cosmo-datamind:latest
```

打开 http://127.0.0.1:8092 ，进入“数据资产”的“数据连接”，点“新建连接”，类型选 PostgreSQL：

| 字段 | 填写 |
|---|---|
| 连接名称 | `Northwind` |
| 主机 | `northwind` |
| 端口 | `5432` |
| 数据库 | `northwind` |
| 用户名 / 密码 | `datamind` / `readonly` |

连自己的库时，主机填 DataMind 容器能访问到的地址。PostgreSQL 就装在本机的话，不能填 `localhost`，它在容器里指容器自己。Docker Desktop 上填 `host.docker.internal`；Linux 上还要给 `docker run` 加 `--add-host=host.docker.internal:host-gateway`，并确认 PostgreSQL 接受来自 Docker 网段的连接。

## 4. 抽样并建本体

1. 打开“本体工程”的“本体构建”，在数据源 `Northwind` 上点“只读抽样”，再点“开始抽样”。
2. 完成后点“使用该数据源”。
3. 本体名称填 `Northwind`，建模范围写“客户、订单、订单明细、产品、供应商和承运商”，点“构建”。

抽样把表结构、注释、主键、外键和数据读到本地副本，之后的构建和提问都用这份副本，不再访问 PostgreSQL。5 万行以内的表全量读取，更大的表取最新 2 万行，用到时答案会注明“基于部分数据”。源库更新后，重新抽样才会看到新数据。

只从一个 PostgreSQL 连接抽样时，可以在“本体构建”页的抽样数据源上点“开启全表查询”。之后，用到没有取全的表时，系统先在本地检查查询，再到源库全表上执行，并用源库的结果作答；构建时，抽样上成立的关系也会到源库全表核对。查询只读，每条最多 15 秒，会给源库增加负担，所以默认关闭。写法不能保证在两种数据库里含义相同的查询、指标取数和按月汇总，仍用本地数据并注明基于部分数据。

Northwind 声明了 13 个外键，打开“本体图谱”可以看到：

- **11 条已验证**：每一行都能在主表里找到对应记录。
- **2 条候选**：子表 `customer_customer_demo` 是空的，没有数据可以核验，所以不标为已验证。
- **另有 1 条候选**：`orders.employee_id` 的取值也都能在 `employee_territories` 里找到，但这一列已经声明指向 `employees`。它只是取值碰巧相符，应该在“本体评审”里驳回。

## 5. 登记指标

没有配置模型时，DataMind 只回答登记过的指标。新建 `metrics.json`：

```json
[
  {
    "id": "northwind.orders",
    "name": "订单数",
    "synonyms": ["Orders"],
    "desc": "订单笔数，按下单日期统计。",
    "table": "orders",
    "measure": {"col": "order_id", "agg": "count"},
    "time": {"col": "order_date", "grain": "month"}
  },
  {
    "id": "northwind.freight",
    "name": "运费",
    "synonyms": ["Freight"],
    "unit": "美元",
    "desc": "订单运费合计，按下单日期统计。",
    "table": "orders",
    "measure": {"col": "freight", "agg": "sum"},
    "time": {"col": "order_date", "grain": "month"}
  }
]
```

用抽样得到的副本建一张带指标的本体：

```bash
docker cp metrics.json datamind:/tmp/metrics.json
docker exec datamind sh -c 'python quick_build.py /app/workdir/samples/smp_*.db \
  /app/workdir/built_northwind.json "Northwind with metrics" --metrics /tmp/metrics.json'
```

抽样过不止一个库时，`smp_*.db` 会匹配到多个文件，请换成具体的文件名，用 `docker exec datamind ls -l /app/workdir/samples` 查看。

## 6. 提问

刷新页面，在左上角的“当前数据库”里选 `Northwind · 只读抽样`，打开“深度问数”，选中 `Northwind with metrics`：

| 问题 | 答案 |
|---|---|
| 1997年订单数 | 408 |
| 按月统计订单数 | 1996-07 到 1998-05，共 23 个月 |
| 按shippers统计订单数 | United Package 326，Federal Shipping 255，Speedy Express 249 |
| 1997年按customers的运费排名 | QUICK-Stop 3,537.00，Ernst Handel 3,120.90，Save-a-lot Markets 3,113.50 …… |

没有模型时，对象沿用表名，所以按 `customers`、`shippers` 提问。配置模型后，构建时会补充业务名称，也可以自由提问，步骤见[接上自己的数据库](own-database.md#2-配置模型可选)。

## 7. 回到 PostgreSQL 核对

点“查看 SQL”能看到执行的语句。换一种写法，直接在源库里算一遍：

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

两边一致。换成自己的库时也建议这样做：先挑一个你知道答案的问题，对上了再往下用。

## 8. 清理

```bash
docker rm -f datamind northwind
docker network rm datamind-net
```

`datamind-workdir` 卷里保存着本体和抽样副本，不再需要时用 `docker volume rm datamind-workdir` 删除。

## 遇到问题

- **抽样失败**：检查主机、端口、库名和密码。DataMind 在容器里时，`localhost` 指容器自己，见第 3 步。
- **提示没有可读取的表**：账号缺少 `USAGE` 或 `SELECT` 权限，按第 2 步授权。
- **提问时提示“绑定的数据表尚未接入当前问数连接”**：第 5 步用的是 1.2.1 或更早的版本。升级后重新执行那条命令。

接下来可以[接到智能体](mcp-clients.md)，或了解[指标怎么登记](ontology-contracts.md)。
