# DR-216 · 漂移检测覆盖指标，引用失效的已认证指标可撤回为候选

状态：accepted。日期：2026-12-21。
实现交付状态：implemented。

## 上下文

对照 NVIDIA/auto-ontology 的改进计划里，DR-215 一节还列了两项。

**1. 漂移后已认证的指标不降级。**

`drift_check.py`（DR-025）只核对对象、属性、主键和关系，不看指标。例如数据源删掉了 `fact_sales_order.amount`，“销售金额”仍显示为 certified，确认人也还在。认证确认的是“这条计算规则在这份数据上成立”，规则引用的列没了，确认就失去了对象。

**2. 重建丢弃人工编辑。**

核对后，这一项在继续构建中已经成立，不是缺口：

- 关系的人审写在编辑记录里，读取时回放到新基线上，回放失败的操作有报告，由 DR-097 保证。
- 指标认证、对象成熟度、人工写的定义直接写在构建文件里。继续构建合并时以基础本体为准，模型本轮给出的新内容不覆盖它们。

`POST /api/ont/rebuild` 的用途本来就是丢弃草案层、回到构建产物基线：要显式 confirm，并留 `.discarded` 备份。计划里把它当作缺口，是误读。

## 决定

1. **`drift_check.check` 增加 `metric_broken`。**
   - 只检查状态为 certified 或 verified、有可编译计算规则的指标。
   - 用 `metric_contract.schema_missing` 核对规则引用的表和列。
   - 只有“表不存在”“列不存在”算漂移，打不开库之类的不算。
   - `scanned` 增加 `trusted_metrics`，一致率把这些指标计入。
2. **新增 `drift_check.downgrade_metrics(ir, report)`。** 把 `metric_broken` 的指标撤回为 candidate：
   - 原确认人移到 `previous_certified_by`；
   - 状态历史追加一条，`by` 为“漂移检测”，理由写明缺了哪些表或列；
   - 计算规则不动。
3. **新增 `POST /api/ont/drift/<key>/downgrade`。**
   - 在写锁内用可回写的图谱重新检测并撤回，返回撤回的指标和计数。
   - 数据源不可读时返回 503，不撤回。
   - `GET /api/ont/drift/<key>` 仍只报告。DR-025 的原则是“检测只报事实”，这里沿用：撤回认证只能由显式的写请求触发。
4. **补一条回归测试**，锁住“继续构建不覆盖直接写进文件的人工结论”。

## 备选

- **GET 检测时直接撤回：** 读接口有了副作用，打开一次检查就会改动认证。
- **删除失效指标：** 漂移可能是数据源暂时回滚，删掉后人工确认过的计算规则就找不回来了。

## 后果

- 工作台目前没有漂移面板，撤回只能经接口或智能体调用。
- 撤回后需要数据恢复或改正计算规则，再重新核验或确认。

验收见 [DRIFT-METRIC-01 至 DRIFT-METRIC-03](../acceptance.json)、[测试](../../tests/unit/test_drift_metric_downgrade.py) 和 [继续构建保留人工结论的回归测试](../../tests/unit/test_iterate_keeps_file_edits.py)。
