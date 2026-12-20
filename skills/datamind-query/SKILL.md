---
name: datamind-query
description: 通过 DataMind 的 MCP 工具回答业务数据问题并核验结果：先确认环境就绪，把业务词对到本体对象，按指标的确认状态取数，自己写的 SQL 先检查，截断、空值和扇出不当作结论；需要时提议业务动作并跟踪审批。用于问数、解释指标口径、核对 SQL、跟踪动作；不用于部署接入（见 datamind-setup）或构建、评审本体（见 datamind-ontology-build）。
license: Apache-2.0
metadata:
  version: "0.1.0"
---

# DataMind 问数与核验

## 用途

让智能体经由 DataMind 的本体回答业务问题，并在给出数字之前核对它站不站得住。工作流程的输入、输出、状态、关卡和交接写在 [contract.yaml](contract.yaml)。

工具以 MCP 握手返回的工具列表为准（源码是 `mcp_action_server.py`）。本文件只写顺序和陷阱，不抄工具表；两者不一致时以握手为准。

## 前提

DataMind 已启动，`datamind` MCP 服务已接入。没有接入时先用 datamind-setup。

## 步骤

1. **先确认就绪。** 首次使用，或任何工具报不可达、查不到、返回空时，调用 `check_readiness`。
   - 第一行是 `ready=false` 时，按阻断项处理，不要换着问法重试。
   - 列为“无法核实”的项也不算就绪。
   - 列为“限制”的项（例如没有 certified 指标）只影响对应的工具。
2. **把业务词对到本体。** 用 `search_concept` 查问题里的名词，确认它对应哪个对象、哪张表、和哪些对象有已验证的关系。不要凭字面猜表名。
3. **写下问题的口径。** 在取数之前，把这几项说清楚：
   - 统计谁（人群或对象范围）；
   - 算什么、单位是什么；
   - 结果的粒度；
   - 分组和时间范围。
   
   问题里没说清、会改变结果的，先问用户。
4. **看指标规则。** 用 `describe_metric` 查计算规则和状态：
   - `certified` 由业务确认过，可以对外给数；
   - `verified` 和执行核验结果一致，但未经业务确认，只能注明后参考；
   - `candidate` 未核验，不能据此作答。
5. **取数。**
   - 有 certified 指标时用 `query_metric`。
   - 需要自己写 SQL 时，先交给 `check_sql`，不通过就按返回的原因改写后再检查。检查通过之前，不要把 SQL 当作可执行的答案。
6. **核验结果再作答。**
   - 看 `query_metric` 最后一行的 `truncated`：为 true 时，结果不完整，不能据此给排名、总数或“全部”类结论。
   - 空结果不等于 0。先用 `check_readiness` 排除环境问题，再说明是“查不到”还是“确实为零”。
   - 关联后的聚合有扇出风险时，`check_sql` 会拦下，不要绕过。
   - 作答时写明用到的对象、指标和它的状态，数字保留单位。
7. **需要文字依据时**（制度、口径说明），用 `search_docs`，引用时写明出处（文件和章节）。

## 提议业务动作

只在用户明确要求时发起，并先和用户确认参数和发起人。

1. 用 `list_actions` 查准动作 id 和参数名。
2. 用 `invoke_action` 发起。这是唯一的写操作，`operator` 必填。高风险动作会进入人工审批，智能体不能批准。
3. 用 `get_action_status` 跟踪。返回的第一行是结论，按其中的 `next` 行事：
   - `await_approval`：等人审批，可以提醒审批人；
   - `check_later`：稍后再查，不要重复发起；
   - `reconcile`：由人核对业务系统，不要重复发起；
   - `retry`：确定没办成也没写回，可以修正后重新发起；
   - `none`：已了结。
   
   是否写回业务系统以 `writeback` 为准；`executed` 只表示动作已办结。

## 限制

- 这里没有浏览原始库表的工具，问题经由本体回答。
- 不能确认指标（certified）、不能审批动作、不能改关系状态。这些只能由人在 DataMind 界面完成。
- 本体缺少问题需要的对象、关系或指标时，如实说明缺什么，转给 datamind-ontology-build，不要用相近的指标替代。

## 示例

- 问“上个月各产品线的产量”：`check_readiness` → `search_concept`（产品线、产量）→ `describe_metric`（产量）→ 若为 certified 则 `query_metric`，否则说明状态并给出 `describe_metric` 返回的规则，不给数字。
- 用户给了一段 SQL 要求执行：先 `check_sql`。不通过时转述原因并给出改写建议；这里不执行任意 SQL。

## 参考

- 接入与示例输出：[接入指南](../../docs/guides/mcp-claude-code.md)
- 指标状态与规则：[README](../../README.md)
