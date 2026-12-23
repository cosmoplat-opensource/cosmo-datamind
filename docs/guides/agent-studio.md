# 用智能体工坊搭业务智能体

[English](agent-studio.en.md)

![选本体、勾选工具和文档、设定护栏，保存后得到 Claude Code 注册命令，再检索知识库看带出处的片段](../img/agent-studio-demo.gif)

智能体工坊把一个已建好的本体变成可以直接使用的业务智能体。搭建时做四个选择：

| 选择 | 内容 | 由谁强制 |
|---|---|---|
| 本体 | 智能体只在这个本体上查概念、指标和检查 SQL | 工具调用时由服务固定图谱参数，智能体传别的图谱也会被改回来 |
| 工具 | 从 DataMind 的 MCP 工具里勾选开放给智能体的部分 | MCP 服务只列出、只接受勾选的工具 |
| 知识库 | 勾选上传过的文档，并可加入本体概念（对象、属性、关系、指标） | 检索只在勾选的来源里进行，结果带出处 |
| 护栏 | 能否发起业务动作；给出 SQL 前是否必须通过执行前检查 | 动作开关决定动作工具是否开放；高风险动作始终进入人工审批 |

对外取数只用业务已确认（certified）的指标，这一条不能关闭。

## 搭建

1. 启动工作台，打开左侧「本体应用 → 智能体工坊」。
2. 点「新建」，填名称，选本体。
3. 勾选要开放的工具。只读工具默认全开；「可以发起动作」打开后才会开放 `list_actions`、`invoke_action`、`get_action_status`。
4. 在知识库里勾选文档。文档要先在「本体构建」页上传，文本类文件（Markdown、TXT、Excel 等）才会进入检索。
5. 在「补充要求」里写面向谁、回答风格等，会附在系统提示词末尾。
6. 保存。下方会生成系统提示词、`.mcp.json` 和 Claude Code 注册命令。

## 试用

- **检索知识库**：输入一句话，看会命中哪些片段。检索是词法的（BM25，中文按字二元组切分），不依赖向量模型，结果可复现。
- **试聊**：需要先在「引擎设置」里配好模型。智能体按系统提示词决定调用哪些工具，页面列出每一次调用的参数和结果。试聊中不会真正发起业务动作：`invoke_action` 只回显将要提交的参数。

## 在 MCP 客户端里使用

保存后页面给出一条注册命令，形如：

```bash
claude mcp add datamind-xxxxxxxx -e DATAMIND_URL=http://localhost:8092 -e DATAMIND_AGENT=agent_xxxxxxxxxxxx -- uvx --from 'cosmo-datamind-mcp>=1.2.0' cosmo-datamind-mcp
```

设置了 `DATAMIND_AGENT` 时，MCP 服务启动后向工作台读取该智能体的配置，只开放勾选的工具，并把图谱和知识库固定为该智能体的。读不到配置（工作台没启动、智能体已删除）时，服务不开放任何工具。修改智能体后，重启 MCP 客户端或服务让新配置生效。

「导出包」下载一个 zip，适合放进一个项目目录使用：

| 文件 | 用途 |
|---|---|
| `AGENTS.md` | 系统提示词，Codex、Cursor 等读取 |
| `CLAUDE.md` | 引用 `AGENTS.md`，Claude Code 读取 |
| `.mcp.json` | 项目级 MCP 配置，Claude Code 在该目录下自动发现 |
| `.cursor/mcp.json` | Cursor 的项目级 MCP 配置，内容与 `.mcp.json` 相同 |
| `.vscode/mcp.json` | VS Code 的项目级 MCP 配置，顶层键是 `servers` |
| `agent.json` | 智能体配置 |
| `README.md` | Codex CLI 等客户端的配置写法 |

## 知识库检索工具

`datamind` 服务新增 `search_docs` 工具。不设 `DATAMIND_AGENT` 时，它检索全部上传文档和指定本体的概念；设置后只检索该智能体勾选的来源。

## 接口

| 方法与路径 | 作用 |
|---|---|
| `GET /api/studio/agents` | 智能体列表和可选项 |
| `POST /api/studio/agents` | 新建（不带 `id`）或修改（带 `id`） |
| `GET /api/studio/agents/<id>/profile` | MCP 服务读取的工具白名单和图谱 |
| `GET /api/studio/agents/<id>/harness` | 系统提示词、MCP 配置、注册命令 |
| `GET /api/studio/agents/<id>/export` | 导出包 |
| `POST /api/studio/agents/<id>/run` | 试聊 |
| `POST /api/studio/agents/<id>/delete` | 删除 |
| `GET /api/knowledge/search?q=&agent=` | 知识库检索 |

设计取舍见 [DR-210](../../specs/decisions/DR-210-agent-studio.md)。
