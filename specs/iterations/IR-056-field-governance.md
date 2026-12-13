# IR-056 · 字段治理与查询核对

状态：delivered。关联 [DR-195](../decisions/DR-195-field-governance.md) 和[验收映射](../acceptance.json)中的 GOV 系列条目。

## 验收

- 核对台账筛选与 CSV 导出、同名术语、历史版本差异及批量字段影响。
- 验证数据源异常恢复、复合键、有效记录取值以及跨表追溯路径。
- 核对已确认指标的计算范围、关键数据元的审核顺序及同名术语消歧。
- 在合成数据上分别验证异常阻断、无关字段正常查询、预警认领及复查。
- 验证字段级加工血缘、无关子查询排除、模型证据与业务关系分离。
- 对照年度订单金额和加权毛利率，查看字段检查结果和计算口径。
- 在六表示例库上按月复算毛利率，验证同步和流式响应、起止月份、缺失成本、非数值、无穷值及零分母。

## 复现

运行下列命令。浏览器用例依赖 Chromium 和 Playwright。用例将复制示例数据库，在临时目录内启动服务。

```bash
python -m pytest tests/unit/test_governance*.py tests/unit/test_monthly_metrics.py tests/scenarios
python scripts/scenario_bench.py
python tests/frontend/governance-cycle.py
python tests/frontend/governance-journey.py
python tests/frontend/governance-candidates.py
python tests/frontend/governance-register.py
python tests/frontend/quickstart-browser.py
```
