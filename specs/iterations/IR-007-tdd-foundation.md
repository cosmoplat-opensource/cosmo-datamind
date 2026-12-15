# IR-007 · 工程校验与 TDD 基础设施

- **状态 / Status**: delivered
- **日期 / Date**: 2026-07-31
- **关联 / Refs**：[DR-045（工程校验）](../decisions/DR-045-engineering-harness-and-tdd.md)、[DR-046（确定性模块单测）](../decisions/DR-046-deterministic-module-unit-tests.md)。
  实证=`pyproject.toml`、`tests/`、`requirements-dev.txt`、`.github/workflows/ci.yml`、`.pre-commit-config.yaml`

## 目标 Goal

本阶段建立单元测试和持续集成流程，使计算模块可以独立验证。
当时已有 535 个 HTTP 集成检查点，11 个计算模块主要通过接口间接验证。
以下工具配置、检查数量和覆盖率为初次交付记录，后续变更见 [DR-045](../decisions/DR-045-engineering-harness-and-tdd.md)。

## 交付 Deliverables

- [x] 在 `pyproject.toml` 中配置 pytest、覆盖率、Ruff 和 mypy。
- [x] 在 `tests/` 中增加独立测试。
  - [x] `tests/unit/test_quick_build.py` 检查模块导入和命令行入口。
  - [x] `tests/unit/test_health_check.py`(孤岛/悬空/自反/状态矛盾/空图)
  - [x] `tests/unit/test_rule_engine.py`(校验/求值/追溯/冲突/一致性矛盾)
  - [x] `tests/unit/test_intent_check.py`(aligned/partial/mismatch/unknown/CTE 剔除)
  - [x] `tests/unit/test_cq_check.py`(answerable/partial/unanswerable)
  - [x] `tests/unit/test_drift_check.py`(表缺失检出/一致时不误报)
  - [x] `tests/unit/test_compat_module_usage.py`(兼容 diff/破坏性;模块化;使用度覆盖率)
- [x] `tests/meta/test_doc_consistency.py` 核对路由数和集成检查点数。
- [x] `requirements-dev.txt`:固定版本的测试工具链 + 运行时可复现下界。
- [x] `.github/workflows/ci.yml` 配置单元测试、静态检查和 108 表演示库的集成回归。
- [x] `.pre-commit-config.yaml`:提交即跑 ruff + 单测 + mypy。
- [x] 2026-08-29 记录的覆盖率下限为 81.0%，当时实测为 81.6%。

## 任务 Tasks

1. 编写 `conftest.py`，为测试准备本体、规则和临时 SQLite 数据库。
2. 将构建逻辑移至 `build()`，仅在命令行入口解析参数，核对原有子进程调用结果。
3. 补充 8 个计算模块的单元测试。
4. 为 Ruff 配置 F 类和 B 类规则。
5. 将当时架构文档中的 119 个路由和 531 个检查点修正为 121 个路由和 535 个检查点。
6. 配置开发依赖、持续集成和提交前检查。

## 验收 Acceptance

- [x] `pytest tests/` 通过 43 项（40 项单元测试、3 项元测试）。
- [x] `coverage report`:确定性模块 **72.0%** 基线(此前无覆盖率度量)。
- [x] Ruff 检出 25 项，其中 13 项为值相同的重复键（F601），另有 4 项闭包捕获（B023）列入后续核查。
- [x] 模块导入时的参数解析曾引发 `IndexError`，修正后 5 项构建测试通过。
- [x] 重构后 `quick_build.py` 子进程 CLI 产物与改造前逐值一致(orders→customers verified,overlap 100)。
- [x] 后续版本的[远端 CI 运行](https://github.com/cosmoplat-opensource/cosmo-datamind/actions/runs/45526079722)成功，确认远端工程校验已运行。上面的测试数量和覆盖率保留为最初的本地基线记录。

## 备注

- 单元测试覆盖计算逻辑和异常输入，集成测试核对服务行为。
- [IR-008](IR-008-adjudication-core-convergence.md) 继续核对关系判断与自引用外键。
