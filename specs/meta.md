# 设计与验收记录编写规范

本规范说明 DataMind 的设计决定（DR）、迭代记录（IR）和验收映射如何组织，以及改动行为时怎样先写测试。按主题查阅时，从[设计与验收索引](map.md)进入。下文标注的规约检查在 `tests/meta` 中，提交钩子和 CI 都会运行；规则以这些检查为准，早期记录的格式不回头改写。

## 目录结构

| 路径 | 内容 | 命名 |
|---|---|---|
| `decisions/` | 设计决定（ADR 格式） | `DR-<NNN>-<kebab>.md` |
| `iterations/` | 迭代记录 | `IR-<NNN>-<kebab>.md` |
| `acceptance.json` | 验收条目与测试入口的对应关系 | — |
| `models/` | 构建规则等机器可读的模型文件 | — |
| `map.md` | 索引入口 | — |
| `meta.md` | 本文件 | — |

## 设计决定（DR）

- 第一行写 `# DR-<NNN> · 标题`，编号与文件名一致。编号从已有最大号递增，不复用；DR-159 起编号连续，不留空号。
- 第二段写 `状态：<值>。日期：YYYY-MM-DD。`，需要时另起一行写关联的 DR 或议题。
  - `proposed`：已提出，维护者尚未确认。
  - `accepted`：维护者确认采纳。
  - 被后来的决定取代时，原记录保留不删，在新 DR 的关联行写明取代或部分取代的范围。
- 实现交付状态单独成句，写成 `实现交付状态：<值>。`，作为所在行的最后一句，不附测试数量或“已通过”之类的说明（DR-193）。取值：
  - `planned`、`in_progress`：尚未实现或正在实现。
  - `implemented`：代码已合入，映射的自动测试通过，等待维护者验收。
  - `delivered`：维护者按版本验收确认后才写。
  - `withdrawn`：撤回。
- 正文至少有 `## 上下文`、`## 决定`、`## 后果`。可按需加 `## 不在本次范围`、`## 前置条件`、`## 验证` 或 `## 复核入口`。验证部分写到测试文件和测试函数，不写测试数量。
- 新增或修改 DR 后在 `map.md` 登记，条目括号里写状态。

## 迭代记录（IR）

- 跨多个提交、需要分步验收或人工确认的工作才写 IR；单次提交能说清的改动只写 DR 和验收条目。
- 写明关联的 DR、目标和不在本轮范围的内容。
- `## 验收` 下每条独占一行，写成 `- [ ] <验收 ID> <输入、动作与可观察的结果>`，ID 与 `acceptance.json` 一致。交付物清单和人工验收分开；人工验收只按维护者对相应版本的确认勾选。
- `## 复现` 写可直接运行的命令。
- 早期 IR 用表格写验收范围，保留原样。

## 验收映射（acceptance.json）

- 顶层 `iteration` 写已覆盖的 IR 范围，终点是最新的 IR。
- `requirements` 与 `planned_requirements` 中每个条目的字段按此顺序：`id`、`decision`、`iteration`、`status`、`criterion`、`tests`。必填 `id`、`criterion`、`tests`，其余可省。
  - `id`：大写字母和连字符组成的前缀加编号，如 `ACT-OUT-01`，全仓唯一。
  - `decision`：对应的 DR。DR-198 起每份 DR 至少有一个条目。
  - `iteration`：对应的 IR，须有同名文件。
  - `status`：`planned`、`implemented` 或 `delivered`。`planned_requirements` 中只能是 `planned`。
  - `criterion`：可观察的行为，不写实现细节和测试数量。
  - `tests`：`tests/` 下的 `文件::测试函数`，函数须存在。参数化测试写函数名，所需用例须在其参数表里。
- 映射只记录追溯关系，不复制测试实现。测试入口存在不等于覆盖了要求：登记前核对断言是否检验了 `criterion` 所说的行为。

## 测试先行

- 改变行为时，先写能区分正确与错误行为的测试，并确认它在改动前失败。导入错误、收集错误和零用例不算失败用例。再做最小实现，复跑原测试和受影响的测试。
- 不靠放宽断言、修改期望值或跳过用例让测试通过。测试本身写错时，单独说明依据后修正。
- 测试分层：
  - `tests/unit`：单元测试与前端行为测试（Node.js 运行 `tests/frontend/*.cjs`）。
  - `tests/meta`：规约与文档一致性检查。
  - `tests/frontend/*.py`：真实浏览器验收，用 `scripts/check.py --suite ui` 运行。
  - `scripts/check.py --suite integration`：隔离的 HTTP 与十轮变序回归。
  - 根目录的 `test_all.py`、`test_ui*.py` 是需要本地服务的集成脚本，不在 CI 中运行。
- 提交前运行 `python scripts/check.py --suite unit`，需要先安装 `requirements-dev.txt`（含 pytest-xdist）。改了页面时再运行 `--suite ui`。
- Python 生产代码的语句与分支综合覆盖率不低于 99%，另有分层下限（DR-200）。测试中不调用外部模型服务。

## 规约检查一览

| 检查 | 位置 |
|---|---|
| DR 编号唯一、标题与文件名一致、DR-159 起连续 | `tests/meta/test_acceptance_traceability.py` |
| 实现交付状态的写法 | 同上 |
| 验收条目字段、状态取值、IR 引用、测试函数存在 | 同上 |
| DR-198 起每份 DR 有验收条目，`iteration` 覆盖到最新 IR | 同上 |
| 覆盖率下限不被调低 | `tests/meta/test_gates.py` |
| 公开文档不链接本地材料 | `tests/meta/test_repository_materials.py` |

## 跨项目引用

- DataMind 的 DR/IR 与平台**独立编号**（平台 DR-001…DR-011 描述引擎；DataMind DR-001… 描述本产品）。
- 引用平台决定时写全称（如「平台 DR-001 元模型」），不与本仓编号混用。
