# skills · 智能体如何使用 DataMind

本目录写给接入 DataMind 的智能体和集成方：该读哪个 skill、哪件事归哪个 skill、哪些内容以哪里为准。维护本仓库代码的约定见 [CONTRIBUTING.md](../CONTRIBUTING.md)，不放进 skill。

每个 skill 一个目录。`skills_seed/` 里的是构建流程注入给模型的建模方法，不是给使用方智能体读的。

## 读哪个 skill

- [datamind-setup](datamind-setup/SKILL.md)：启动 DataMind、接入 MCP 服务、用 `check_readiness` 证明就绪、排查连接问题。还没跑起来时从这里开始。
- [datamind-query](datamind-query/SKILL.md)：经由本体问数、看指标规则、检查自己写的 SQL、核验结果，需要时提议业务动作并跟踪。已经就绪时从这里开始。
- [datamind-ontology-build](datamind-ontology-build/SKILL.md)：发起并跟踪本体构建、读验收结论、整理需要人评审的内容。

## 哪件事归哪个 skill

| 用户要做的事 | 负责的 skill |
| --- | --- |
| 安装、启动、接入 MCP、配置模型端点、证明就绪 | datamind-setup |
| 问数、解释指标口径、检查 SQL、核验结果 | datamind-query |
| 提议业务动作、跟踪审批 | datamind-query |
| 新建或迭代本体、读验收结论、整理评审清单 | datamind-ontology-build |
| 确认关系、确认指标、审批动作 | 只能由人在 DataMind 界面完成，智能体没有对应工具 |

完整的流程是：启动并证明就绪 → 构建本体 → 人评审关系、确认指标 → 问数并核验 → 需要时提议动作，由人审批。缺少哪一步，就如实说缺什么，不要编出一个操作来代替。

## 以哪里为准

skill 只写流程、顺序和陷阱，不当第二份工具目录，也不当第二份安装说明。

| 内容 | 以哪里为准 | skill 怎么做 |
| --- | --- | --- |
| 安装与启动命令 | [INSTALL.md](../INSTALL.md)、[README](../README.md) | 引用，不另写安装脚本 |
| MCP 工具列表与参数 | MCP 握手返回的工具列表（源码 `mcp_action_server.py`、`mcp_build_server.py`） | 按顺序使用，不抄工具表；不一致时以握手为准 |
| 调用顺序 | MCP 握手返回的 `instructions` | skill 与之保持一致 |
| 状态的含义（verified、asserted、candidate、certified） | 服务端返回的状态字段 | 转述时不混用 |

`tests/meta/test_agent_skills.py` 会核对 skill、本文件和接入文档里提到的工具、接口、环境变量、文件和链接都真实存在。每个 skill 的 `contract.yaml` 写明工作流程的输入输出、状态、关卡、必须拒绝的情形和交接对象；`evals.json` 是用来检验 skill 的题目，包括拒绝类的题和应当交给别的 skill 的题。
