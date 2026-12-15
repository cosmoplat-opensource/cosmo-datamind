# DR-025 · 数据源结构变更与业务路径核对

- **状态**　accepted
- **日期**　2026-08-02
- **关联**　[DR-024](DR-024-competency-questions-driven-build.md)、[DR-011](DR-011-generalized-adjudication.md)、[DR-013](DR-013-human-review-relations.md)

## 表与字段的变更

`drift_check.py` 将本体中的表和字段声明与当前 SQLite 数据库结构逐项核对。`GET /api/ont/drift/<key>` 返回检查结果和修复建议。

| 类型 | 需要核实的内容 |
| --- | --- |
| `table_missing` | 对象绑定的表是否已经更名或删除 |
| `column_missing` | 属性引用的字段是否仍然存在 |
| `pk_missing` | 对象声明的主键列是否仍然存在 |
| `relation_broken` | 关联依据所用的父表键或子表键是否失效 |

对未绑定物理表的概念对象跳过此项检查。核对 SQLite 表名时忽略大小写。检查结果用于复核，修改绑定前仍需确认源表的变更原因。上述范围限于本地 SQLite 数据源。

## 逐段核对业务路径

`POST /api/ont/chain` 通过 `cq_check.check_chain` 检查相邻对象间的路径。对象名称须完整匹配。别名指向多个对象时，返回 `ambiguous` 清单，需改用唯一标识。各段均有可用的业务关系路径时，结果为 `intact`。存在路径但关系证据不足或审核未通过时标为 `weak`，任一段不连通时标为 `broken`。

指定 `directed: true` 时由 `cq_check.check_route` 逐段检查直接关系、方向和指定角色。仅存在反向关系或角色不符时，相关分段标为 `reversed`。

[能力问题检查](DR-024-competency-questions-driven-build.md)以业务问题为起点。这里的路径检查面向指定的对象序列，数据源检查面向具体的表和字段。
