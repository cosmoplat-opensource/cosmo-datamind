# IR-008 · 表间关系判定与外键方向检查

- **状态 / Status**: in-progress
- **日期 / Date**: 2026-07-31
- **关联 / Refs**: [DR-035](../decisions/DR-035-unified-adjudication-core.md)、[DR-036](../decisions/DR-036-self-referential-and-role-keys.md)、[DR-037](../decisions/DR-037-direction-aware-adjudication.md)、[DR-038](../decisions/DR-038-cardinality-adaptive-threshold.md)

## 目标 Goal

统一本地构建程序的关系判定规则，保留与上游引擎的样例对照。核对低基数字段、自引用外键和候选关系方向。以下数字均为该迭代的历史记录。

## 交付 Deliverables

- [x] `dao_core.py` 统一计算重叠率，核对字段名称、唯一性和基数，区分已验证、候选和排除三种结果。
- [x] `tests/unit/test_dao_core.py` 的首批 20 个用例覆盖精度、阈值、兼容模式及与上游名称评分的样例对照。
- [x] `quick_build.py` 接入兼容模式。108 表演示库重构前后均生成 265 条关系，其中 104 条通过验证，备注和证据字段逐项一致。
- [x] DR-036 增加按角色识别自引用外键的逻辑，演示库新增 1 条自引用关系，原有关系保持不变。
- [x] DR-037 增加 `fk_direction` 和 `should_reverse` 及 4 项测试。方向检查后，关系数从 266 条减至 263 条，已验证关系保持 105 条。
- [ ] 原计划将自适应阈值接入构建流程。DR-038 保留了试验函数，未在 `quick_build` 中启用。

## 任务 Tasks

1. 提取关系判定函数，比较两种命名评分和取值重叠率的计算方法。
2. 比较兼容模式重构前后的关系、备注和证据。
3. 增加自引用和方向检查，评估筛选条件对维度表的影响。

## 验收 Acceptance

- [x] 首轮 `pytest tests/` 通过 63 项，其中 IR-007 原有 43 项，关系判定模块新增 20 项。
- [x] 当时的 `dao_core` 覆盖率为 83.3%，确定性计算相关模块合计为 72.9%。
- [x] `ruff check dao_core.py quick_build.py` 未报告 F 类或 B 类问题。
- [x] 兼容模式的初次重构逐项核对通过。后续自引用和方向检查会改变关系数量。
- [ ] 原计划提高子键基数要求并排除唯一子键，DR-037 评估后决定保留兼容模式。原计划的 535 项检查不作为通过记录。

## 备注

历史集成记录分阶段统计。筛选条件试验记载 531 项通过，另有 5 项原环境中已存在的失败。方向检查接入后的记录为 531 项通过。两次执行的范围不同，不能合并计算通过率。

自引用和关联方向的回归用例见 [test_quick_build.py](../../tests/unit/test_quick_build.py) 中的 `test_build_self_referential_fk_discovered` 与 `test_direction_dim_pk_matched_by_fact_is_fact_to_dim`。
