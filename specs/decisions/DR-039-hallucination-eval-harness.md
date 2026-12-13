# DR-039 · 外键关系识别的离线评测

- **状态**　accepted
- **日期**　2026-07-31
- **关联**　[DR-002](DR-002-multimodal-llm-anti-hallucination-build.md)、[DR-035](DR-035-unified-adjudication-core.md)、[IR-009](../iterations/IR-009-eval-and-definition-quality.md);实证=`hallucination_eval.py`、`benchmark/adversarial_fk.py`、`tests/unit/test_hallucination_eval.py`

## 评测对象

`benchmark/adversarial_fk.py` 为合成数据库中的候选关联标明是否为真实外键。样例包括代理键数值碰巧重合、关联方向颠倒、共同引用同一维度、高基数外键只有部分值重合，以及低基数字段同名等情况。评测使用固定数据，不依赖在线模型。

`hallucination_eval.py` 调用 `dao_core` 的判定逻辑，检查取值重合、父键唯一性、命名和关联方向。统计时，系统判为 `verified` 的候选计为预测存在外键。按标签核对混淆矩阵、精确率、召回率和 F1。`hallucination_leak_rate` 表示在标为非外键的候选中，被误判为已验证关系的比例。

## 结果解释

样例中，订单状态可引用状态字典，而订单等级和仓位等级即使同名、取值相同，也可能没有业务关系。单靠取值重合和字段命名无法区分所有这类情况。需要查阅字段定义和约束，证据不足时交由业务人员确认。

`tests/unit/test_hallucination_eval.py` 分别检查常规样例与容易误判的样例。比较固定阈值与自适应阈值时，应报告同一组样例的漏判和误判情况。不能用常规样例的结果推断实际业务库的准确率。
