# 在 Claude Code 里通过 MCP 使用 DataMind

**中文** · [English](mcp-claude-code.en.md)

DataMind 自带两个 MCP 服务，任何支持 MCP 的智能体都能接入。本文以 Claude Code 为例，用随仓库提供的示例库，走一遍“查业务概念 → 看指标口径 → 写 SQL 前先检查”。下面贴出的工具输出都是在示例库上实际运行得到的，换成你自己的库，对象和指标会不同。

两个服务都只用 Python 标准库，不需要另外安装依赖；它们通过 HTTP 调用正在运行的 DataMind，所以要先把 DataMind 启动起来。

| 文件 | 工具 | 用途 |
| --- | --- | --- |
| `mcp_action_server.py` | `check_readiness`、`search_concept`、`describe_metric`、`query_metric`、`check_sql`、`search_docs`、`list_actions`、`invoke_action`、`get_action_status` | 检查是否就绪、查本体和指标、执行前检查 SQL、检索知识库、登记动作决策 |
| `mcp_build_server.py` | `list_build_sources`、`start_build`、`get_build`、`wait_build`、`get_quality`、`review_queue` 等 | 发起本体构建、跟踪进度、看人审队列 |

动作服务和构建服务设置 `DATAMIND_MCP_LANG=en` 后重启可使用英文提示（构建服务从 1.2.6 起支持）。未设置或其他值仍为中文。业务原文、接口报错和状态码保留。见[英文配置示例](mcp-claude-code.en.md#choose-the-action-server-language)。

## 1. 启动 DataMind

```bash
git clone https://github.com/cosmoplat-opensource/cosmo-datamind.git
cd cosmo-datamind
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python server.py          # 默认 http://127.0.0.1:8092，打开示例库，不需要模型密钥
```

## 2. 在 Claude Code 里登记 MCP 服务

不需要克隆仓库，用 [uv](https://docs.astral.sh/uv/) 直接运行已发布的包 [`cosmo-datamind-mcp`](https://pypi.org/project/cosmo-datamind-mcp/)：

```bash
claude mcp add datamind -- uvx cosmo-datamind-mcp
claude mcp add datamind-build -- uvx --from cosmo-datamind-mcp cosmo-datamind-build-mcp   # 需要发起构建时再加
```

已经克隆了仓库时，也可以在仓库目录直接运行脚本：

```bash
claude mcp add datamind -- python3 "$PWD/mcp_action_server.py"
claude mcp add datamind-build -- python3 "$PWD/mcp_build_server.py"
```

DataMind 不在 `http://localhost:8092` 时，用 `-e` 传地址：

```bash
claude mcp add datamind -e DATAMIND_URL=http://127.0.0.1:18093 -- python3 "$PWD/mcp_action_server.py"
```

启动 Claude Code 后输入 `/mcp`，能看到 `datamind` 处于已连接状态即可。其他 MCP 客户端的配置方式相同：命令是 `uvx`、参数是 `cosmo-datamind-mcp`，或者命令是 `python3`、参数是脚本的绝对路径；环境变量 `DATAMIND_URL` 可选。

连接时，两个服务都会在握手（`initialize`）里告诉智能体推荐的调用顺序，以及哪个工具是写操作。

## 3. 先检查是否就绪

本体能查、看起来一切正常，但数据源读不了时，取数和检查 SQL 要到调用时才会失败，返回的空结果也很容易被当成“问题没理解”。第一次使用时先让它调用 `check_readiness`。示例库上的返回：

```text
结论:ready=true(可以开始问数)
服务可达:是 · 数据源可读:是 · 图谱「demo」存在:是(对象 108 个) · certified 指标:0 个
限制:没有 certified 指标:query_metric 无法取数;describe_metric 仍可查看规则,计算规则须由业务在 DataMind 确认
```

第一行固定是 `ready=true` 或 `ready=false`。每个阻断项都写明怎么处理；读取失败、无法确认的项单独列为“无法核实”，这时也不会报 `ready=true`。

## 4. 查业务概念

问 Claude Code：“DataMind 里产品线是哪张表，和哪些表有关系？”它会调用 `search_concept`，参数 `{"q": "产品线"}`，返回：

```text
对象 产品线维度表(dim_product_line,表 dim_product_line)
定义:产品线是一种产品的分类归集,且仅以产品线编号与名称标识,用于把若干产品归到同一族。
属性:产品线ID(prod_line_id)、产品线名称(改性塑料/新材料等)(prod_line_name)
关系:产品维度表 归属 产品线维度表[verified]
```

`[verified]` 表示这条关系用数据核对过：订单里的外键都能在被引用的表里找到，被引用的键没有重复。

## 5. 看指标口径

接着问：“实际毛利率是怎么算的？”调用 `describe_metric`，返回（有删节）：

```text
指标「实际毛利率」 状态:candidate 分层:atomic 绑定表:fact_sales_order
计算规则:… 100.0 * SUM(gross_profit_actual) / NULLIF(SUM(amount), 0) … 汇总:分别汇总分子和分母后计算比率
可下钻:order_id、order_date、cust_id、… | 关联对象:fact_delivery、fact_return、dim_product、dim_employee、dim_customer
提示:该计算规则尚未经业务确认(certified),对外作答请注明。
```

示例库里的指标都还是 `candidate`，所以 `query_metric` 会拒绝取数：

```text
拒绝取数:指标「实际毛利率」状态为 candidate,只有 certified 指标可对外取数;请先在 DataMind 由业务确认计算规则。
```

这是有意的。`certified` 只能由人在 DataMind 的本体评审页确认，MCP 里没有能改状态的工具。在界面里确认之后，`query_metric` 会按登记的口径编译 SQL 并只读执行。

## 6. 写 SQL 之前先检查

让 Claude Code 自己写 SQL 时，可以要求它先调用 `check_sql`。按产品线汇总销售额，沿“订单 → 产品 → 产品线”关联：

```text
通过
读到的表:dim_product、dim_product_line、fact_sales_order
连接条件:fact_sales_order.prod_id = dim_product.prod_id(verified); dim_product.prod_line_id = dim_product_line.prod_line_id(verified)
```

如果它把订单表连到发货表再对订单金额求和，一笔订单分几次发货就会被算几次：

```sql
SELECT c.cust_name, SUM(o.amount)
FROM fact_sales_order o
JOIN fact_delivery d ON o.order_id = d.order_id
JOIN dim_customer c ON o.cust_id = c.cust_id
GROUP BY 1
```

```text
不通过:扇出风险:SUM(o.amount) 聚合的是 1:N JOIN 父侧表 fact_sales_order 的列 amount,结果会按子表行数放大(已拦截);请先在子表按 fact_sales_order 的键聚合再 JOIN
读到的表:dim_customer、fact_delivery、fact_sales_order
连接条件:fact_sales_order.order_id = fact_delivery.order_id(verified); fact_sales_order.cust_id = dim_customer.cust_id(verified)
```

`check_sql` 只检查不执行：是否只读、表是否在本体范围内、连接键是否落在已验证或人工确认的关系上、关联后的聚合会不会重复计数、表和列是否存在。

可以把下面这段放进项目的 `CLAUDE.md`，让它每次都先检查：

```markdown
查 DataMind 的数据时：先用 search_concept 找对象，用 describe_metric 看口径；
自己写的 SQL 执行前先交给 check_sql，不通过就按返回的原因改写后再检查。
```

## 7. 动作与审批

`invoke_action` 是这个服务唯一的写操作，用来登记一条动作决策（比如调整订单交期）。低风险动作直接登记；高风险动作进入人工审批队列，由人在 DataMind 的动作中心批准或驳回。智能体可以提议，不能批准。没有为动作配置执行器时，只保存决策记录，不写回业务系统。

`invoke_action` 和 `get_action_status` 返回的第一行是固定格式的结论，例如：

```
结论:status=unknown(结果未知) · writeback=unknown(是否写回未知，须人工核对业务系统) · retry_safe=false · next=reconcile(由人核对业务系统后在动作中心处置，不要重复发起)
```

`writeback` 是 `written`、`not_written` 或 `unknown`，以它判断是否写回了业务系统；`retry_safe=true` 时才可以重新发起。

接口报错时，文字后面带方括号里的错误代码，例如 `指标不存在 [metric_not_found]`，智能体可以按代码判断错误类型。

## 常见问题

- **`DataMind 服务不可达`**：DataMind 没有启动，或 `DATAMIND_URL` 写错了。
- **`未命中任何概念`**：换一个业务词；`graph` 参数可以指定图谱，缺省是示例本体。
- **想接自己的数据库**：在 DataMind 里连接数据库并构建本体，见 [快速入门](../../QUICKSTART.md)。构建也可以交给智能体，用 `mcp_build_server.py` 的 `start_build`。
