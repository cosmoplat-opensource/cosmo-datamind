# IR-009 · 外键关系识别与概念定义质量评测

- **状态 / Status**: in-progress
- **日期 / Date**: 2026-07-31
- **关联 / Refs**: [DR-038](../decisions/DR-038-cardinality-adaptive-threshold.md)、[DR-039](../decisions/DR-039-hallucination-eval-harness.md)、[DR-040](../decisions/DR-040-definition-quality-eval.md)

## 目标 Goal

分别评估候选外键的识别结果和概念定义的质量。调整阈值时，同时核对带标签的合成样本与演示库中的易错案例。

## 交付 Deliverables

- [x] 在 `benchmark/adversarial_fk.py` 中构造真实外键、代理键碰巧重合、方向颠倒和低基数同名等样例。
- [x] `hallucination_eval.py` 复用 `dao_core` 的关系判定逻辑，计算混淆矩阵、精确率、召回率、F1 和非外键误判比例。
- [x] 比较固定阈值与 `adaptive_theta` 方案。保留对照测试，不将自适应阈值用于默认构建流程。
- [x] 用 `definition_eval` 检查定义结构、循环表述、反例和与参考定义的文本重合程度。
- [ ] 使用在线引擎独立评估错误候选的提出比例及后续识别情况。固定候选的离线测试无法回答这一问题。

## 任务 Tasks

1. 核对样例标签与数据生成规则。对状态字段等低基数数据，通过业务含义核实引用方向。
2. 分别记录常规样例、容易误判的样例和演示库的结果，检查阈值调整是否引入新的误判。
3. 将概念定义与参考文本的相似度单列，不据此认定业务含义完全相同。

## 验收 Acceptance

- [x] [外键评测测试](../../tests/unit/test_hallucination_eval.py)覆盖常规样例、代理键值域重合、方向颠倒和固定阈值的漏判与误判。
- [x] [定义评测测试](../../tests/unit/test_definition_eval.py)分别核对定义结构、参考文本和批量评分。
- [x] 自适应阈值在部分合成样例中提高了召回率，但在当时的 108 表演示库中产生了新的误判。适用边界和取舍见 DR-038。
