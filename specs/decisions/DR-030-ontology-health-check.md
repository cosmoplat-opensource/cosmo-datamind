# DR-030 · 本体图谱的结构检查

- **状态**　accepted
- **日期**　2026-08-02
- **关联**　[DR-024](DR-024-competency-questions-driven-build.md)、[DR-025](DR-025-drift-and-penetration-chain.md)、[DR-010](DR-010-iof-bfo-alignment.md)

## 结构检查

`GET /api/ont/health/<key>` 调用 `health_check.py`，按以下两类返回图谱结构问题。

| 分类 | 检查项 | 处理方式 |
| --- | --- | --- |
| 结构错误 | 端点不存在（`dangling`）、自环（`self_loop`）、关系状态冲突（`status_conflict`） | 计入结构评分，逐条核对端点及状态 |
| 复核提示 | 孤立对象（`isolated`）、高度连接的对象（`hub`）、重复关系（`duplicate`）、双向关系（`bidirectional`） | 单独列出，不扣分 |

孤立的汇率表、编码表可以是独立的参考数据。连接较多的对象也可能是多个业务流程共同引用的维度。是否需要调整，取决于对象的职责和约束。双向关系应核实业务含义，结构检查本身不能判定哪个方向正确。

## 查询范围的复核

图谱内部一致并不能保证每条 SQL 都符合用户的提问。一次分析若包含多条查询，应逐条对照业务对象和实际用表，分别核对每个 `mismatch` 的原因。检查方法见 [DR-026](DR-026-doubleblind-intent-and-usage.md)。
