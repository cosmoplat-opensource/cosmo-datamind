# DR-212 · MCP 握手说明调用顺序，新增就绪检查，取数结果标明截断

状态：accepted。日期：2026-12-21。
实现交付状态：implemented。

## 上下文

对照 [NVIDIA/auto-ontology](https://github.com/NVIDIA/auto-ontology) 的 MCP 服务（`mcp/auto_ontology_mcp/`），我们缺四样东西：

- **调用顺序没人讲。** 工具描述只说各自做什么。他们在 `initialize` 里下发 `instructions`，说明先做什么、哪个工具最重、为什么没有浏览原始表的工具。我们的握手只有名称和版本。
- **环境问题被当成问题本身。** 本体能查、图谱看着正常，数据源却读不了时，`query_metric` 和 `check_sql` 要到调用时才失败；返回空时，智能体会以为自己没理解问题。他们用 `check_readiness` 把几项互不相关的事实合成一个结论。
- **截断不说。** `query_metric` 只列前 60 行，没有任何提示。服务端最多返回 500 行并给出 `truncated`，这个标记也没有转给智能体。智能体可能拿部分结果去排名或求总数。
- **接口改名后工具静默失效。** MCP 服务调用十几个后端接口，没有任何检查核对它们在服务端还存在。他们在接口消失时拒绝启动。

## 决定

1. `mcp_transport.serve` 接受 `instructions`，在 `initialize` 结果里返回；不提供时不出现该字段。
   - 动作服务按实际开放的工具生成说明（`mcp_action_server.instructions`），智能体模式下不提没开放的工具。
   - 说明的顺序是：就绪检查 → `search_concept` → `describe_metric` → `query_metric` 或 `check_sql` → `search_docs`；动作是 `list_actions` → `invoke_action` → `get_action_status`，并说明“按结论行的 next 行事”。最后说明这里没有浏览原始库表的工具，以及哪些工具只读。
   - 构建服务给固定说明：构建顺序、`start_build` 是唯一写操作且不要重复发起、状态只能由服务端证据或人授予。
2. 动作服务新增只读工具 `check_readiness(graph)`，依次探查 `/api/health`、`/api/db/check`、`/api/graphs`、`/api/metrics`，结果分三类：
   - **阻断**（blockers）：服务不可达（此时不再探查其余几项）；数据源读不了或没有表；图谱不存在、不属于当前数据源、无法读取或没有对象。每条都写明处理办法。
   - **无法核实**（unverified）：图谱列表或指标列表读取失败。
   - **限制**（limits）：没有 certified 指标，`query_metric` 用不了，但不妨碍其他工具。
   - `ready` 只在没有阻断、也没有无法核实项时为真：查不清楚的不报就绪。第一行固定为 `结论:ready=true|false`。未就绪时 `isError` 为真。
   - 智能体模式下图谱参数固定为该智能体的图谱。智能体工坊的工具目录同名加入 `check_readiness`（只读，默认开放），系统提示里加一条使用规则。
3. `query_metric` 的最后一行给出返回行数和 `truncated=true|false`。只列出了部分行、或服务端已截断时为真，并提醒不能据此给出排名、总数或“全部”类结论。
4. 新增单测：逐个调用两个服务的每个工具，记录请求的方法和路径，到 Flask 路由表里匹配，任何一个不存在都失败。MCP 进程本身连不到路由表，所以不做启动时检查：运行时的问题由就绪检查报出来，接口改名由这项测试拦住。
5. CI 的 Python 3.10 任务打出 wheel，装进仓库外的干净虚拟环境，通过两个入口核对工具列表与源码一致、握手带说明（`scripts/mcp_wheel_smoke.py`）。此前这项检查只在发版时运行。

## 备选

- 就绪信息做成后端新接口 `/api/ready`：MCP 包要兼容旧服务端，用已有接口组合就够了，不新增。
- 把截断后的行全部返回：智能体的上下文有限，60 行加明确标记比 500 行更合适。
- 启动时探查后端路由：MCP 服务可能先于 DataMind 启动，探查失败就拒绝启动会让客户端反复重连；改为单测加运行时就绪检查。

## 后果

- 结果仍是文本。结构化返回（`structuredContent`）见 [#75](https://github.com/cosmoplat-opensource/cosmo-datamind/issues/75)，就绪检查的字段已经按结构化的形状组织好。
- 文档里的工具表此前漏了 `search_docs`，本次补齐。手抄工具表的检查放在下一项决定里做。

验收见 [MCP-READY-01 至 MCP-READY-05](../acceptance.json) 和 [就绪检查测试](../../tests/unit/test_mcp_readiness.py)。
