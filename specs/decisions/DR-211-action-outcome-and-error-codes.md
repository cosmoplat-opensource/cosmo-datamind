# DR-211 · 动作结论统一给出，MCP 用到的接口报错带稳定代码

状态：accepted。日期：2026-12-20。
实现交付状态：implemented。

## 上下文

[#23](https://github.com/cosmoplat-opensource/cosmo-datamind/issues/23) 要给 MCP 工具加英文输出。方案提醒“只保存了决策记录”“已写回”“结果未知”三种情况译文不能混。核对后发现中文本身就没对齐：

- 同一个 `executed` 状态，后端说“已执行”，MCP 说“已登记”，页面说“已形成记录”。
- 页面提示只看 `execution_mode`，不看 `real_writeback`：执行器回执说没写回时，页面仍提示“已由执行器执行”。
- MCP 调用的接口里，报错大多只有一句中文，没有 `code`。智能体只能解析中文来判断错误类型，MCP 层也无法按语言给出提示。

## 决定

1. `srv_actions.action_outcome(record)` 由动作记录推导结论 `{status, mode, writeback, retry_safe, next}`：
   - `writeback`：`written` / `not_written` / `unknown`。待审批和已驳回的记录没有调用过执行器，一定是 `not_written`；已发出调用、尚无回执的一定是 `unknown`；其余按 `real_writeback`，不是布尔值时为 `unknown`。
   - `retry_safe`：只有 `failed` 且确定 `not_written` 时为真。
   - `next`：`await_approval` / `check_later` / `reconcile` / `retry` / `none`。结果未知的记录，以及失败但无法确定是否写回的记录，都要由人核对。
2. `POST /api/action/invoke`、`approve`、`resolve` 的响应和 `GET /api/action/log` 的每条记录都带 `outcome`。
3. MCP 的 `invoke_action`、`get_action_status` 第一行是固定格式的结论：`结论:status=…(…) · writeback=…(…) · retry_safe=… · next=…(…)`。代码供智能体判断，括号内是给人看的说法。MCP 包不能导入服务端模块，服务端没有返回 `outcome`（1.1.5 及更早）时，由 `_outcome_fallback` 按同一规则推导；服务端返回的 `outcome` 字段不合法时，同样改为自己推导。
4. 页面的动作中心（提示、状态标签、统计、筛选）都按 `outcome` 显示，并显示是否写回；CSV 导出增加“写回业务系统”一列。状态、写回和下一步的说法放进界面词典的 `action.*` 词条，中英文都有。MCP 的中文说法与词典一致。
5. MCP 用到的接口所在文件（`bp_actions`、`bp_metrics`、`bp_semantic`、`bp_agents`，以及 `server.py` 中的 `metric_quick`、`_resolve_metric`、`_execute_metric`、`ont_check`），报错都带稳定的 `code`（小写字母、数字和下划线）。`mcp_transport.request_json` 把代码附在报错文字后面，例如 `指标不存在 [metric_not_found]`，同时放在 `UpstreamError.code` 上；格式不合规范的代码不附加。

## 后果

- 中文说法改了几处：`executed` 统一为“已完成”，另有“已写回 / 未写回 / 是否写回未知”说明；`failed` 为“未成功”；列表统计里的“待人批 / 已登记”改为“待审批 / 已完成”。
- #23 做英文输出时，只需翻译固定代码，词典里已有对应英文。
- 其余接口的报错暂不要求带代码，由单测限定在上面这些文件和函数里；以后扩大范围时放宽测试里的清单即可。
- MCP 工具还没有返回 `structuredContent`，智能体仍从结论行读取代码。结构化返回另行处理。

验收见 [ACT-OUT-01 至 ACT-OUT-03](../acceptance.json) 和 [动作结论测试](../../tests/unit/test_action_outcome.py)。
