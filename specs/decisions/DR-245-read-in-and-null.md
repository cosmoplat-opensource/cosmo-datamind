# DR-245 · 历史 SQL 里的 IN 和 IS NULL 读成过滤条件

状态：proposed。日期：2026-12-28。
实现交付状态：implemented。

关联：补充 [DR-054](DR-054-metric-contract-and-lifecycle.md) 第 3 条和 [DR-233](DR-233-unread-where-stays-unconfirmed.md)，对应 issue #124，验收见 [MET-WHERE-04、05](../acceptance.json)。

## 上下文

契约支持 `in`、`not_in`、`is_null` 和 `not_null`，但反解只读入与字面量的比较。
`status IN ('paid','settled')` 这类条件读不进来，指标要等人工确认，而确认的规则又不含这个条件。

## 决定

1. `IN`、`NOT IN` 的取值全部是字符串或数字时，以及 `IS NULL`、`IS NOT NULL`，写入 `filters`，可以和比较条件用 `AND` 连接。
2. 取值按整个字面量读取。引号里的逗号、括号、`AND`、`OR` 和 `LIKE` 等词不影响读取，比较条件也一样。
3. 列表里的取值统一排序并去掉重复。先后不同的两条语句是同一项指标。
4. 子查询、函数、`OR`、`LIKE`、`BETWEEN`、超过 50 个取值或取值里有 `NULL` 时，仍按 DR-233 处理。
   条件写在 `FROM` 的子查询里时也一样，后面有没有 `LIMIT`、`ORDER BY` 或 `GROUP BY` 都不读，因为外层的计算范围不同。

## 后果

- 已经能读入的条件和仍读不懂的条件，id 不变。
- 新读入的条件换了 id。已保存的图谱重新构建后，旧条目仍在，仍需确认；同名时按名称查找取新条目。
  旧条目已经人工确认时，它的规则不含条件，需要人工核对。
- `NOT IN` 不包含该列为空的行，与原语句一致。

## 验证

`tests/unit/test_mined_in_and_null.py`，每种写法都与原语句在同一个库上的结果比较。
