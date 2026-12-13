# DR-049 · 本体的关系型投影与问数流程说明

- **状态**　accepted
- **日期**　2026-08-24
- **关联**　[DR-035](DR-035-unified-adjudication-core.md)、[DR-044](DR-044-json-store-abstraction.md);
  实证=`ir_relational.py`、`docs/pipelines/deep_qa.yaml`、`tests/unit/test_ir_relational.py`、`tests/meta/test_pipeline_doc.py`

## 本体的关系型视图

`ir_relational.py` 从本体的中间表示（IR）生成关系表，供使用 SQL 的系统查询。对象、属性、关系、证据和指标分别存入 `ont_object`、`ont_attribute`、`ont_relation`、`ont_evidence` 和 `ont_metric`。`v_verified_join` 用于查看已验证的关联，不代表任意统计口径下都可以直接连接。

投影保留关系状态、父子键和取值重合等证据。候选关系不会因导出升级为已验证关系。修改本体仍通过原编辑接口处理，变更后应重新生成投影。[关系投影测试](../../tests/unit/test_ir_relational.py)检查状态保留和证据传递。

## 问数流程

[深度问数流程说明](../../docs/pipelines/deep_qa.yaml)记录 `POST /api/chat` 的主要步骤。执行前分别检查只读访问和单条语句、本体约束、业务依据与字段质量、查询对象。各步的处理结果可能是跳过当前语句、尝试改写或保留提示。

这份流程说明不参与请求执行。[文档一致性测试](../../tests/meta/test_pipeline_doc.py)检查所列源码文件、符号和检查项。各分支实际是否生效，还需对应的查询测试验证。
