# Using DataMind from Claude Code over MCP

[中文](mcp-claude-code.md) · **English**

DataMind ships two stdio MCP servers that any MCP client can use. This guide uses Claude Code and the bundled demo database to walk through looking up a business concept, reading a metric definition, and checking SQL before it runs. The tool output below was captured on the demo database; these examples use the default Chinese messages, so English glosses are given after each block.

Both servers use only the Python standard library. They call a running DataMind instance over HTTP, so start DataMind first.

| File | Tools | Purpose |
| --- | --- | --- |
| `mcp_action_server.py` | `check_readiness`, `search_concept`, `describe_metric`, `query_metric`, `check_sql`, `search_docs`, `list_actions`, `invoke_action`, `get_action_status` | Check readiness, look up the ontology and metrics, check SQL before it runs, search documents, record proposed actions |
| `mcp_build_server.py` | `list_build_sources`, `start_build`, `get_build`, `wait_build`, `get_quality`, `review_queue`, and more | Start ontology builds, follow progress, read the review queue |

## Choose the action server language

Set `DATAMIND_MCP_LANG=en` in the action server environment and restart it. For a source checkout, register the server with the variable set:

```bash
claude mcp add datamind -e DATAMIND_MCP_LANG=en -- python3 "$PWD/mcp_action_server.py"
```

Only the exact value `en` enables English. Other values and an unset variable keep Chinese. The switch covers tool and argument descriptions, instructions, fixed response text and the sample data notice. Current DataMind servers also return English concept labels. Older versions may return Chinese labels. Business data, SQL, server errors and machine-readable codes are preserved. The build server `mcp_build_server.py` reads the same variable from 1.2.6.

## 1. Start DataMind

```bash
git clone https://github.com/cosmoplat-opensource/cosmo-datamind.git
cd cosmo-datamind
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python server.py          # http://127.0.0.1:8092, demo database, no model key needed
```

## 2. Register the servers in Claude Code

No clone needed: run the published package [`cosmo-datamind-mcp`](https://pypi.org/project/cosmo-datamind-mcp/) with [uv](https://docs.astral.sh/uv/):

```bash
claude mcp add datamind -- uvx cosmo-datamind-mcp
claude mcp add datamind-build -- uvx --from cosmo-datamind-mcp cosmo-datamind-build-mcp   # only if you want builds
```

From a clone of the repository you can also run the scripts directly:

```bash
claude mcp add datamind -- python3 "$PWD/mcp_action_server.py"
claude mcp add datamind-build -- python3 "$PWD/mcp_build_server.py"
```

If DataMind is not on `http://localhost:8092`, pass the address with `-e DATAMIND_URL=http://host:port`. Run `/mcp` inside Claude Code to confirm `datamind` is connected. Other MCP clients use the same command (`uvx cosmo-datamind-mcp`, or `python3` plus the absolute script path) and the optional `DATAMIND_URL` variable.

On connect, both servers tell the agent the recommended call order, and which tool writes, in the `initialize` handshake.

## 3. Check readiness first

An ontology can look fine while its data source cannot be read. Metric queries and SQL checks then fail only when called, and an empty answer is easy to mistake for a misunderstood question. Have the agent call `check_readiness` first. On the sample database it returns:

```text
结论:ready=true(可以开始问数)
服务可达:是 · 数据源可读:是 · 图谱「demo」存在:是(对象 108 个) · certified 指标:0 个
限制:没有 certified 指标:query_metric 无法取数;describe_metric 仍可查看规则,计算规则须由业务在 DataMind 确认
```

The first line is always `ready=true` or `ready=false`. Each blocker says how to fix it. A probe that fails to read is listed as unverified, and then the result is not `ready=true` either.

## 4. Look up a concept

Ask "Which table holds product lines in DataMind, and what is it related to?" Claude Code calls `search_concept` with `{"q": "产品线"}`:

```text
对象 产品线维度表(dim_product_line,表 dim_product_line)
定义:产品线是一种产品的分类归集,且仅以产品线编号与名称标识,用于把若干产品归到同一族。
属性:产品线ID(prod_line_id)、产品线名称(改性塑料/新材料等)(prod_line_name)
关系:产品维度表 归属 产品线维度表[verified]
```

The object `dim_product_line` has columns `prod_line_id` and `prod_line_name`, and `dim_product` belongs to it. `[verified]` means the relationship was checked against the data: every foreign key value exists in the referenced table, and the referenced key has no duplicates.

## 5. Read a metric definition

Ask "How is actual gross margin calculated?" `describe_metric` returns (shortened):

```text
指标「实际毛利率」 状态:candidate 分层:atomic 绑定表:fact_sales_order
计算规则:… 100.0 * SUM(gross_profit_actual) / NULLIF(SUM(amount), 0) … 汇总:分别汇总分子和分母后计算比率
提示:该计算规则尚未经业务确认(certified),对外作答请注明。
```

The ratio sums numerator and denominator separately, and the status is `candidate`, which means nobody has confirmed the definition yet. For that reason `query_metric` refuses to return numbers for it:

```text
拒绝取数:指标「实际毛利率」状态为 candidate,只有 certified 指标可对外取数;…
```

This is deliberate. Only a person can certify a metric, in DataMind's ontology review page; no MCP tool can change a status. Once certified, `query_metric` compiles SQL from the registered definition and runs it read-only.

## 6. Check SQL before running it

When Claude Code writes its own SQL, ask it to call `check_sql` first. Sales by product line, joined order → product → product line:

```text
通过
读到的表:dim_product、dim_product_line、fact_sales_order
连接条件:fact_sales_order.prod_id = dim_product.prod_id(verified); dim_product.prod_line_id = dim_product_line.prod_line_id(verified)
```

Passed: both join keys sit on verified relationships. Now a query that joins orders to deliveries and then sums the order amount, which counts an order once per delivery:

```sql
SELECT c.cust_name, SUM(o.amount)
FROM fact_sales_order o
JOIN fact_delivery d ON o.order_id = d.order_id
JOIN dim_customer c ON o.cust_id = c.cust_id
GROUP BY 1
```

```text
不通过:扇出风险:SUM(o.amount) 聚合的是 1:N JOIN 父侧表 fact_sales_order 的列 amount,结果会按子表行数放大(已拦截);请先在子表按 fact_sales_order 的键聚合再 JOIN
```

Rejected for fan-out: the sum is taken over the parent side of a one-to-many join, so it would be inflated. The fix is to aggregate the child table by the order key first. `check_sql` never executes anything. It checks that the statement is read-only, stays within the ontology's tables, joins on verified or human-confirmed relationships, does not double-count after joins, and uses columns that exist.

A line like this in your project's `CLAUDE.md` makes it a habit:

```markdown
When querying DataMind: find objects with search_concept and definitions with describe_metric;
pass any SQL you write to check_sql before running it, and rewrite it if the check fails.
```

## 7. Actions and approval

`invoke_action` is the only write in this server. It records a proposed decision, such as moving an order's due date. Low-risk actions are recorded directly; high-risk ones go to a human approval queue in DataMind's action center. Agents can propose but cannot approve. Unless an executor is configured for the action, nothing is written back to business systems.

The first line returned by `invoke_action` and `get_action_status` is a fixed-format outcome, for example:

```
结论:status=unknown(结果未知) · writeback=unknown(是否写回未知，须人工核对业务系统) · retry_safe=false · next=reconcile(由人核对业务系统后在动作中心处置，不要重复发起)
```

Use `writeback` (`written`, `not_written` or `unknown`) to tell whether the business system was changed, and submit again only when `retry_safe=true`. The codes stay the same in both languages.

Errors from DataMind end with a code in square brackets, such as `指标不存在 [metric_not_found]` (metric not found), so agents can branch on the code.

## Troubleshooting

- `DataMind 服务不可达` (service unreachable): DataMind is not running, or `DATAMIND_URL` is wrong.
- `未命中任何概念` (no concept matched): try another business term, or pass `graph` to pick an ontology.
- To use your own database, connect it in DataMind and build an ontology (see [the quick start](../../QUICKSTART.en.md)), or let an agent do it with `start_build` from `mcp_build_server.py`.
