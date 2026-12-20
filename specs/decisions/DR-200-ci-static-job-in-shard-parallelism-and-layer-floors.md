# DR-200 · CI 静态检查独立成任务、分组内并行、分层覆盖率下限贴近实测

状态：accepted。日期：2026-12-16。
实现交付状态：implemented。
关联：部分取代 [DR-168](DR-168-isolated-test-seeds-and-bounded-parallel-checks.md) 中对 CI 分组结构的描述，以及 [DR-106](DR-106-gates-cover-route-layer.md) 中分层下限的数值；两份记录的其余内容不变。

## 上下文

对 `.github/workflows/ci.yml`、`scripts/check.py` 的复查发现：

1. 工作流由 `push`（所有分支）和 `pull_request` 同时触发。两者的 `github.ref` 不同，落在不同的并发组里，同一次提交的全套检查跑两遍。
2. lint 和类型检查只在汇总任务 `unit` 里执行，该任务依赖全部单测分组和隔离 HTTP 回归成功。任何一个用例失败，lint 和类型检查的结果就看不到。
3. 每个单测分组以单进程运行（`unit_command(py, reports, 1)`），而本地完整入口默认用 pytest-xdist 开最多 4 个进程（DR-168）。
4. 各任务每次重新下载 Python 依赖和浏览器二进制。
5. DR-106 设定的分层下限是确定性模块 87%、路由层 61%。全局下限后来提高到 99%，这两个分层下限远低于全局下限，不可能先于全局下限触发。
6. `pyproject.toml` 登记的 `integration` 标记没有任何用例使用；提交钩子运行整个 `tests/`，耗时以小时计。

## 决定

- 触发：`push` 只对 master 生效，分支上的提交由 `pull_request` 触发一次。并发组按 PR 编号划分，同一 PR 的新提交取消上一轮；master 上的运行不互相取消。
- 新增 `static` 任务，不依赖其他任务，分三步执行 `ruff check .`、`mypy .`、`pytest tests/meta`，前一步失败时后一步照常执行。它安装与测试任务相同的 Python 依赖，不安装浏览器。
- 汇总任务 `unit` 只合并覆盖率并检查下限。`scripts/check.py --combine-unit` 不再执行 lint 和类型检查；本地 `--suite unit`、`--suite all` 仍执行。
- 分组内并行：`--unit-shard` 使用 `--workers`（默认取 CPU 数，上限 4）构造命令，即 `-n <workers> --dist worksteal`。分组筛选（`--ci-shard`）在各工作进程内按同一规则执行，pytest-cov 合并各进程的覆盖率后写入该分组的 `coverage-data`。分组数由 8 改为 4；分组算法（按用例标识的 crc32 取模）不变。每组 CI 预算由 70 分钟改为 60 分钟，脚本内分组进程预算仍为 55 分钟。
- 缓存：各任务通过 `actions/setup-python` 缓存 pip 下载；单测分组和浏览器任务按 Playwright 版本缓存 `~/.cache/ms-playwright`。
- 分层下限改为确定性模块 99%、路由层 98.5%、治理模块 99%（不变），`tests/meta/test_gates.py` 检查这三个数不被调低。数值取自提出本决定时的复查读数（确定性模块 99.19%、路由层 98.86%、治理模块 99.48%），本记录没有重新跑全量覆盖率。
- 标记：删除未使用的 `integration`，登记 `slow`。本次不给任何用例加标记。
- 提交钩子改为 ruff、mypy 和 `pytest tests/meta`。

## 后果

- 任务名称变化：汇总任务显示名由「单元 + 前端行为 + 覆盖率 + lint + 类型」改为「覆盖率汇总与下限」；「单元与前端行为（分组 5）」至「（分组 8）」不再存在；新增「静态检查（lint + 类型 + 规约）」。分支保护若按名称要求这些检查，需要同步修改。
- 分支上不开 PR 的提交不再触发 CI。
- 分组内并行后，各分组的耗时取决于托管运行器的核数；本记录没有新的 CI 耗时数据，效果以合入后的实际运行为准。
- 分层下限离实测值不到 0.4 个百分点，路由层新增未覆盖分支会直接触发。
- 分组耗时不均的问题没有解决：没有可用的逐用例耗时数据来做按耗时分配，分组算法保持原样。

## 复核入口

`tests/unit/test_check_parallel.py`（工作流结构、分组入口、汇总入口、分组在并行进程内互斥且完整）；`tests/meta/test_gates.py::test_coverage_counts_the_route_layer_and_has_layered_floors`。
