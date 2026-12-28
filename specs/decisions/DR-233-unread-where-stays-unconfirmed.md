# DR-233 · 筛选条件未能读入的指标单独成项，人工确认前不参与问数

状态：proposed。日期：2026-12-27。
实现交付状态：implemented。

关联：补充 [DR-054](DR-054-metric-contract-and-lifecycle.md) 第 3 条和 [DR-099](DR-099-evidence-strength.md) 的指标 id 规则，验收见 [MET-WHERE-01～03](../acceptance.json)。

## 上下文

从历史 SQL 反解指标时，只读入用 `AND` 连接的简单比较。`WHERE` 含 `IN`、`LIKE`、`BETWEEN`、`OR`、括号或 `IS NULL` 时放弃整段条件，
但指标仍沿用语句里的别名，id 也与没有条件的合计相同。

例如订单共 100 元，其中已支付和已结清 60 元。先后上传两条语句：

```sql
SELECT SUM(amount) AS paid_revenue FROM orders WHERE status IN ('paid','settled');
SELECT SUM(amount) AS total_amount FROM orders;
```

两条合并成一个指标，名称为 `paid_revenue`，规则为 `SUM(amount)`，用第二条语句核验后标为 `verified`，值为 100。
问到 `paid_revenue` 时，系统还要求模型按这条规则计算。

## 决定

1. 条件未能读入时，契约用 `unread_where` 记下原文，id 追加 `.w` 和条件摘要，与没有条件的合计分开。
   空白和引号外的大小写不影响摘要，引号内的取值原样参与。
2. 这类契约不与任何参照比对，包括参考基准的数值和重新核验时的来源语句。当前数据恰好都满足条件时，两者相等，不能说明规则相同。
3. 人工确认（`certified`）前，`metric_contract.suspension` 返回未读入的条件。问数核对、计算规则卡、即时查询、首页趋势图和语义模型导出都不采用它，
   写给模型的指标规则和概念画像也不含它的计算规则。撤回确认后恢复限制。
4. 它不会让问题被拒绝。别名常与正式指标同名，因为一条历史语句拒绝回答，影响过大。
   按名称查找指标时，同名的其他指标优先。

## 不在本次范围

- 把 `IN` 等条件读成契约的过滤条件。契约已支持 `in`、`not_in`、`is_null` 和 `not_null`，可以另行实现。
- 比率表达式的别名记到最后一个聚合上的问题。

## 后果

- 用 `BETWEEN` 限定日期的历史语句同样要先确认。
- 确认的是页面显示的计算规则，即不带条件的合计。确认不会补上条件。
- 能读入的条件和没有条件的语句，id 与核验结果不变。
- 已保存的图谱没有 `unread_where`，重新构建后才生效。两条来源语句都在时，未经人工确认的合计指标按原 id 更新并恢复名称。
  来源里只有带条件的语句，或旧条目已经人工确认时，旧条目保持原样，需要人工核对。
- 条件不同的语句各占一项候选，仍受每次构建 200 项的上限约束。
- 只有这类指标带时间列的表，不再据此给出数据覆盖的日期范围。

## 验证

`tests/unit/test_unread_where.py`，其中 `test_a_built_graph_keeps_the_total_apart_from_the_metric_whose_filter_was_not_read` 从上传 SQL 文件走到指标列表。
