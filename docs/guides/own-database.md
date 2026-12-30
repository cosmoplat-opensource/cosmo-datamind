# 接上自己的数据库

[English](own-database.en.md)

用一个 SQLite 文件从头走一遍：启动工作台、建本体、核对关系、提问、登记指标，最后接到智能体。文中的示例是一家小店的四张表：`customers`、`products`、`orders`、`order_items`。

数据源以只读方式打开，DataMind 不会改你的库。本体、上传的表和审计记录另存在工作目录。

## 1. 用你的库启动

```bash
docker run -d --pull always --name datamind -p 127.0.0.1:8092:8092 \
  -v /path/to/shop.db:/data/data.db:ro \
  -v datamind-workdir:/app/workdir \
  -e DATAMIND_DB=/data/data.db \
  ghcr.io/cosmoplat-opensource/cosmo-datamind:latest
```

把 `/path/to/shop.db` 换成你的文件的绝对路径。`datamind-workdir` 是保存本体的卷，重建容器后仍在。

从源码运行时设置同一个变量：`DATAMIND_DB=/path/to/shop.db python server.py`。

打开 http://127.0.0.1:8092 。左上角“当前数据库”里的“主库（data.db）”就是 `DATAMIND_DB` 指向的库，括号里是文件名（1.2.5 及更早版本显示为“示例主库”），后面的表数应与你的库一致。图谱列表里原有的几张属于自带示例，查不了你的库，可以不管。

**库不是 SQLite？** 在“数据资产”的“数据连接”里登记 MySQL、Doris 或 PostgreSQL，驱动和参数见[安装部署](../../INSTALL.md)；登记后在“本体构建”页的该数据源上点“只读抽样”，得到的本地副本就是后面几步使用的数据源。PostgreSQL 会读取账号能查询的所有 schema，不在当前 schema 的表在本地叫“schema__表名”。完整例子见[用 PostgreSQL 从头走一遍](postgres.md)。SQLite 文件是从别的数据库导出的，可以在调用 `/api/build/connect` 登记时加上 `"dialect": "mysql"` 这样的来源，标准差和方差函数就按那种数据库的口径计算；不写时按样本口径。手头只有 CSV 或 Excel 时，在“本体构建”页点“上传资料”，上传的表归在“上传数据库”下，完整例子见[用 Excel 或 CSV 表格提问](excel-csv.md)。

## 2. 配置模型（可选）

| | 不配模型 | 配了模型 |
|---|---|---|
| 建本体 | 可以，关系由数据推断并核验 | 另外补充业务名称和关系说明 |
| 提问 | 只回答登记过的指标 | 可以自由提问，执行前仍要通过校验 |

在“运维管理”的“引擎设置”里填写 OpenAI 兼容端点的地址、密钥和模型名，点“测试连接”，再点“保存并启用”。模型会收到表结构、少量取值样本和部分查询结果；数据不能出内网时，请用内网部署的模型。

## 3. 建本体

1. 打开“本体工程”的“本体构建”，数据源选“主库（data.db）”。
2. 给本体起个名字，例如 `My shop`。
3. 写一句建模范围，例如“客户、商品、订单和订单明细”，点“构建”。

四张表几秒到十几秒就能建完。

## 4. 核对关系

打开“本体工程”的“本体图谱”，选中 `My shop`。小店的库没有声明外键，DataMind 从取值里推断出三条关系并逐条核验：

| 来源 | 目标 | 连接字段 |
|---|---|---|
| `orders` | `customers` | `customer_id` |
| `order_items` | `orders` | `order_id` |
| `order_items` | `products` | `product_id` |

点连线可以看连接字段和核验依据。实线是已验证的关系；虚线是候选，到“本体评审”里逐条确认或驳回。这一步值得花时间：之后每次提问都按这些关系连表。

## 5. 提问

点“基于此本体问数”，先问一个你知道答案的问题：

> 各类商品的平均标价是多少？

小店的 `list_price` 是文本，写成 `$1,200.00` 这样。直接对它求平均，SQLite 不报错，只是把每个值当成 0。DataMind 会从取值里认出这种列，生成的查询先换算再计算：

```sql
SELECT category, ROUND(AVG(CAST(REPLACE(REPLACE(list_price, '$', ''), ',', '') AS REAL)), 2) AS avg_list_price
FROM products GROUP BY category ORDER BY avg_list_price DESC
```

点“查看 SQL”，拿它和你自己的查询对一对。

## 6. 登记常用指标

反复要看的数字，把口径登记下来，之后每次都按同一个定义计算，不靠模型临场判断。新建 `metrics.json`：

```json
[
  {
    "id": "shop.completed_orders",
    "name": "Completed orders",
    "synonyms": ["完成订单数"],
    "desc": "状态为 completed 的订单数，按下单日期统计。",
    "table": "orders",
    "measure": {"col": "order_id", "agg": "count"},
    "filters": [{"col": "status", "op": "=", "value": "completed"}],
    "time": {"col": "order_date", "grain": "month"}
  }
]
```

用它建一张带指标的本体：

```bash
docker cp metrics.json datamind:/tmp/metrics.json
docker exec datamind python quick_build.py /data/data.db /app/workdir/built_shop.json "My shop with metrics" \
  --metrics /tmp/metrics.json
```

刷新页面，选中新本体，问“按月统计完成订单数”。这一题不需要模型。表名或列名写错时，构建会停下并指出是哪个指标。字段的完整说明见[本体术语和指标口径](ontology-contracts.md)。

## 7. 接到智能体

工作台保持运行，在 Claude Code 里注册：

```bash
claude mcp add --scope user datamind -- uvx cosmo-datamind-mcp
```

其他客户端见[在各个 MCP 客户端里接入](mcp-clients.md)。智能体写好 SQL 后可以先调用 `check_sql` 核对。例如下面这条把商品编号和订单编号连在了一起：

```sql
SELECT p.category, SUM(p.list_price)
FROM orders o JOIN products p ON p.product_id = o.order_id
GROUP BY 1
```

两个编号都是从 1 开始的整数，数据库会照常返回结果。`check_sql` 的回答是：

```text
不通过:JOIN 键 products.product_id=orders.order_id 不在本体已验证关系上(关联未经数据验证,已拦截)
```

## 遇到问题

- **容器启动后立即退出，或提示打不开数据库**：检查挂载路径是不是绝对路径、文件是否存在。运行 `docker logs datamind` 看原因。
- **日志里出现 `attempt to write a readonly database` 或 `unable to open database file`**：你的库开着 WAL 模式，单个文件无法只读打开。导出一份快照再挂载：`sqlite3 app.db "VACUUM INTO 'shop.db'"`。
- **提示“当前内置查询未覆盖所问指标”**：没有配置模型，问题又不对应已登记的指标。配置模型，或登记这个指标。
- **该有的关系没有出现**：常见原因是子表里有主表查不到的编号，或两边类型不同。到“本体评审”看被驳回的候选和理由。
- **要给团队用**：DataMind 没有内置登录，请先放到带认证和 TLS 的反向代理后面，见[安装部署](../../INSTALL.md)。

卡住了，或者已经跑通想说说体验，都欢迎[填这张表单](https://github.com/cosmoplat-opensource/cosmo-datamind/issues/new?template=own_database.yml)，附上报错和表结构即可，不要贴真实数据。
