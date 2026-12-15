# DR-037 · 按字段唯一性核对候选外键方向

- **状态**　accepted
- **日期**　2026-07-31
- **关联**　[DR-035](DR-035-unified-adjudication-core.md)、[DR-036](DR-036-self-referential-and-role-keys.md)、[IR-008](../iterations/IR-008-adjudication-core-convergence.md)

## 背景

小型维度表中的外键可能只有一两个不同取值，也可能在现有样本中恰好唯一。例如，供应商分类表的上级分类编号可以重复，物料清单中的产品编号在小样本中则可能暂时没有重复值。仅按基数和唯一性排除候选键，会漏掉这两类关系。

IR-008 在引入自引用关系后，以 108 表演示库中的 266 条关系为基准，分别检查两项筛选条件。表中的数量记录当时的试算结果。

| 试算条件 | 受影响的关系数 | 需要保留的示例 |
| --- | ---: | --- |
| 子键不同取值少于 3 个 | 11 | `dim_business_unit.enterprise_id` 关联企业表，`dim_supplier_category.parent_id` 关联本表的上级分类 |
| 子键在样本中唯一 | 80 | `dim_bom.product_id` 关联产品表，`dim_factory.bu_id` 关联业务单元表 |

上述 80 个唯一子键中，48 个是声明的主键，32 个未声明为主键。主键出现在引用端时，需结合另一端的唯一性核对方向。若双方均唯一，仅凭当前样本不能判断引用方向。

## 实现规则

[dao_core.py](../../dao_core.py) 的 `fk_direction` 对两列的唯一性分别判断。只有一侧唯一时，该侧为候选被引用端。两侧均唯一时返回 `ambiguous`，均不唯一时返回 `none`。

[quick_build.py](../../quick_build.py) 使用兼容模式。对非自引用关系，当重叠率达到 60%、拟作为子键的列唯一且拟作为父键的列不唯一时，`should_reverse` 触发方向检查。构建程序跳过当前方向，不将该字段组合标记为已处理。扫描另一侧时，再依据实际重叠率、名称和唯一性判断是否保留关系。

## 验证结果及限制

当时的演示库中，关系数由 266 条减至 263 条，已验证关系数保持 105 条。物料清单、工艺路线和定价与产品表之间的关联仍在。该次检查不能证明其他库中的关系均可保留。

当时的集成记录列出 531 项通过，环境差异见 [IR-008 的验收记录](../iterations/IR-008-adjudication-core-convergence.md)。方向识别用例见 [test_quick_build.py](../../tests/unit/test_quick_build.py)。基数自适应阈值的试验和适用范围见 [DR-038](DR-038-cardinality-adaptive-threshold.md)。
