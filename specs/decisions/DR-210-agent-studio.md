# DR-210 · 智能体工坊：用本体、MCP 工具白名单、知识库检索和护栏搭业务智能体

状态：accepted。日期：2026-12-20。
实现交付状态：implemented。

## 上下文

DataMind 已经通过 MCP 对外提供查概念、查指标、检查 SQL 和发起动作的工具（[DR-016](DR-016-mcp-action-server.md)、[DR-055](DR-055-fanout-gate-concept-profile-osi-export.md)、[DR-206](DR-206-mcp-package-and-registry.md)）。使用方要给某个业务角色配一个智能体时，仍需自己写系统提示词、挑工具、准备检索资料，并且无法限制客户端只用其中一部分工具。上传的文档已经按 `doc_chunks` 分块并用 BM25 检索，但只在构建本体时使用，智能体问答用不上。

## 决定

1. 新增智能体工坊。一个智能体是一份数据：绑定一个本体、开放的工具白名单、知识库来源（勾选的上传文档，可选本体概念画像）、护栏（是否可发起动作、给出 SQL 前是否必须检查）和补充要求。配置保存在工作目录的 `agents.json`，文件读不出时报错停下，不当作空列表覆盖。
2. 护栏由执行方强制，不只写在提示词里：
   - 工具白名单：工作台试聊在 `agent_studio.run` 里拦截；MCP 服务设置 `DATAMIND_AGENT` 后启动时读取 `/api/studio/agents/<id>/profile`，只列出、只接受白名单内的工具。读取失败时不开放任何工具。
   - 图谱：查概念、查指标、检查 SQL 的 `graph` 参数一律改成智能体绑定的本体；知识检索固定为该智能体的来源。
   - 动作：护栏为「不发起」时去掉全部动作工具；为「可发起」时同时开放查参数、发起和跟踪三个工具。高风险动作仍由服务端送人工审批，审批不暴露为工具。工作台试聊中的 `invoke_action` 只回显将提交的参数，不发起动作。
   - 对外取数只用 certified 指标，沿用 `query_metric` 的服务端拒绝，不可关闭。
3. 知识库检索复用 `doc_chunks` 的分块与 BM25，本体概念复用 `concept_profile` 的画像文本，结果带出处。MCP 服务新增 `search_docs` 工具，对应 `GET /api/knowledge/search`。
4. 工作台试聊复用现有智能引擎和 `mcp_action_server.call_tool`，工具请求在进程内发到同一组路由，与 MCP 客户端经 HTTP 得到的结果一致。模型按文本 JSON 协议回复工具调用或最终回答，最多 6 步。没有可用引擎时返回 503。
5. 导出包包含 `AGENTS.md`（系统提示词）、引用它的 `CLAUDE.md`、项目级 `.mcp.json`、`agent.json` 和说明。MCP 配置固定 `cosmo-datamind-mcp>=` 当前版本，旧版本不认识 `DATAMIND_AGENT`，会开放全部工具。MCP 包版本随之升到 1.1.5。
6. 路由放在 `bp_agents` 蓝图里，前缀用 `/api/studio/agents`，因为 `/api/agents` 已是技能与编排智能体列表。

## 后果

- 新增 9 个路由，路由总数 218。
- 白名单只约束经 DataMind MCP 服务的调用。使用方若在客户端另外注册未设 `DATAMIND_AGENT` 的服务，或直接调 HTTP 接口，不受白名单约束；人工审批和 certified 取数这两条由服务端强制，不受影响。
- 修改智能体后，已运行的 MCP 服务要重启才读到新配置。
- 检索是词法的，同义词和跨语言召回有限；向量检索可以以后叠加在同一份分块上。

验收见 [AGS-01 至 AGS-05](../acceptance.json) 和 [智能体工坊测试](../../tests/unit/test_agent_studio.py)。
