# DR-248 · 一条 SQL 算出多项指标时，各项与自己的那一列比较

状态：proposed。日期：2026-12-30。
实现交付状态：implemented。

关联：补充 [DR-054](DR-054-metric-contract-and-lifecycle.md) 第 2、3 条，验收见 [MET-COLUMN-01、02](../acceptance.json)。

## 上下文

反解出的指标与来源 SQL 的整个结果比较。`SELECT region, COUNT(*) AS n, SUM(revenue) AS rev …` 有三列，
而每项指标重新计算后只有两列，形状总是不同，所以 `n` 和 `rev` 都记为与参照不一致，不能用于问数。报表里的 SQL 多数是这种写法。

另外，`SUM(profit) / SUM(revenue) AS margin` 会把 `margin` 登记成 `SUM(revenue)`。此前它总是比对不一致，没有被使用；
按列比较后，如果同一条语句里还有 `SUM(revenue) AS revenue`，两者合并就会成为已核验，所以要一起处理。

## 决定

1. 语句的 SELECT 列表里有两列以上含聚合时，参照记下 `columns`：各分组列和本指标那一列的位置。核验时只取这几列，其余规则不变，仍逐行比较。
2. 位置对不上结果列时不记：子查询、CTE、`UNION` 或 `*` 列。这些语句仍按整个结果比较。
3. 一列里有两个以上聚合时，不把其中的聚合登记为指标，在跳过项里写明原表达式。
4. 别名只在这一列就是聚合本身，或聚合乘以 1、1.0 时才作为名称。`100 * SUM(a) AS x` 里的聚合用默认名称 `a_sum`。

## 后果

- 只有一项聚合的语句，结果和 id 不变。
- 已保存的图谱重新构建后才生效；旧的 `margin` 这类条目仍在，仍标为与参照不一致，需要人工停用。
- 比率和差额还不会自动成为组合指标。

## 验证

`tests/unit/test_several_measures_per_statement.py`。
