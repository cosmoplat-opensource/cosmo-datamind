# DR-045 · 工程检查与测试驱动开发

- **状态**　accepted
- **日期**　2026-07-31
- **关联**　[IR-007](../iterations/IR-007-tdd-foundation.md)、[DR-046](DR-046-deterministic-module-unit-tests.md)

## 背景

建立持续集成之前，代码检查、集成测试和文档核对主要依靠人工执行。架构文档曾记录 119 个路由和 531 个检查点，当时的源码已有 121 个路由和 535 个检查点。部分计算逻辑只能经 HTTP 接口间接验证，定位失败原因较为困难。

## 设计决定

1. 在 [pyproject.toml](../../pyproject.toml) 配置 pytest、覆盖率统计、Ruff 和 mypy。Ruff 的 F 类与 B 类规则用于识别重复键、循环变量捕获等问题。
2. 单元测试用独立的规则集、示例本体和临时数据库核对计算边界。HTTP 集成测试另起隔离服务，检查从请求到响应的行为。
3. [文档一致性测试](../../tests/meta/test_doc_consistency.py) 从源码统计路由与集成检查点。检查点数量和某次运行通过的项目数分开记录。
4. [持续集成](../../.github/workflows/ci.yml) 分组运行测试，汇总覆盖率，并执行集成、部署和浏览器检查。外部依赖缺失时，分别记录跳过条件和失败原因。
5. 本地验证参照[开发与测试说明](../../docs/guide/README.md#开发与测试)。浏览器选择逻辑见 [browser_runtime.py](../../tests/browser_runtime.py)。

## 历史数据与现行口径

IR-007 的首批 43 项测试通过，确定性计算模块的覆盖率为 72.0%。2026-08-29 的记录中，下限为 81.0%，实测为 81.6%。不同阶段的统计范围有调整。

现行检查按 `pyproject.toml` 中的 `source` 和 `omit` 汇总 Python 生产代码的语句与分支覆盖率，下限为 99%。前端交互另用 JavaScript 行为测试和浏览器验收。各模块的附加检查见 [scripts/check.py](../../scripts/check.py)。
