# IR-057 · 指标、关系与审批的版本核对

关联 [DR-196](../decisions/DR-196-ontology-contracts.md) 和[验收用例](../acceptance.json)。

## 验收范围

| 场景 | 检查方法 | 预期结果 |
| --- | --- | --- |
| 多模型问数 | 对调订单与辅助模型，切换缓存、同步与流式响应 | 已交付 100 元和待交付 60 元中，只计 100 元。保留售达方和送达方的独立连接键 |
| 指标计算 | 汇总两批初检件、读取月末快照 | 8/10 与 81/90 合计 89%。月初 10 件、月末 40 件时取 40 件 |
| 字段与单位 | 分别查询额定值、实测值和千伏值 | 额定 380 V 折合 0.38 kV。实测 372 V 不能替代额定值 |
| 本体导出 | 用六表样例建模，再解析关系表及 RDF | 保留 6 个对象、6 项表绑定、6 条关系和 30 个字段。未确认关系不产生正式公理 |
| 个体详情 | 给已有数据值的个体添加名称、注释和未声明谓词 | 交互图和版本详情均保留两条数据属性断言，名称和定义单独展示 |
| 状态判定 | 对未提供、空值、空字符串、运行和维护分别求值 | 仅“维护”满足状态不等于“运行”。数据库计数与逐条求值相符 |
| 版本与审核 | 更改技术复核后的定义、单位和待批准动作效果 | 拒绝沿用过期结论，已发布的历史依据仍可查阅 |

以上数值来自仓库样例和自动化测试构造的数据。比率和月末结存的输入要求见[指标计算与本体导出](../../docs/guides/ontology-contracts.md)。

## 复现

```sh
python -m pytest tests/unit/test_ontology_contracts.py tests/unit/test_deepqa_application_http.py tests/unit/test_turtle_iris.py tests/unit/test_action_boundary_regressions.py
python scripts/check.py --suite unit
python scripts/check.py --suite ui
```
