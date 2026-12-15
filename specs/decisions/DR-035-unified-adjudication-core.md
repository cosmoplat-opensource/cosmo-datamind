# DR-035 · 统一表间关系的判定规则

- **状态**　accepted
- **日期**　2026-07-31
- **关联**　[DR-002](DR-002-multimodal-llm-anti-hallucination-build.md)、[DR-011](DR-011-generalized-adjudication.md)、[IR-008](../iterations/IR-008-adjudication-core-convergence.md)

## 背景

重构前，本地构建程序与上游引擎分别判断候选外键。两者对小表、非唯一键和异名字段的处理有差异。下表记录当时的实现。

| 条件 | 本地 `quick_build.py` | 上游 `relation_discovery.py` |
| --- | --- | --- |
| 重叠率 | 子键与父键交集的基数除以子键基数，保留原始精度 | 计算后取整 |
| 重叠率阈值 | 60% | 60% |
| 父键唯一性 | 非空值全部唯一 | 唯一值比例至少为 95% |
| 子键不同取值的数量 | 未设下限 | 至少 3 个 |
| 主键作为子键 | 允许 | 排除 |
| 名称校验 | 比较两个字段的词根 | 还考虑父表名和同义词 |
| 父键不唯一 | 重叠率达到 20% 时可列为候选 | 跳过 |
| 自引用 | 跳过 | 跳过 |

## 设计决定

关系判定由 [dao_core.py](../../dao_core.py) 实现，数据库访问由调用方负责。调用方传入重叠率、唯一性、名称匹配结果和子键基数等信息。`classify` 返回已验证（`verified`）、候选（`candidate`）或排除（`drop`）。

- `overlap_pct` 保留原始精度，避免在阈值附近因取整而改变判定。
- `key_name_ok` 与 `name_score` 分别保留两套名称匹配方法。上游引擎由独立仓库维护，一致性测试只覆盖列出的样例。
- `classify` 默认使用 `min_distinct=3` 和 `exclude_pk_child=True`。本地兼容模式使用 `min_distinct=1` 和 `exclude_pk_child=False`。

## 验证范围

当时使用 108 表演示库逐项对照兼容模式重构前后的输出。两次均生成 265 条关系，其中 104 条通过验证，备注和证据文本一致。该结果仅适用于当时的样本和规则。

自引用识别和关系方向检查在后续版本中调整，详见 [DR-036](DR-036-self-referential-and-role-keys.md) 和 [DR-037](DR-037-direction-aware-adjudication.md)。相关测试见 [判定规则](../../tests/unit/test_dao_core.py) 和 [本地构建](../../tests/unit/test_quick_build.py)。
