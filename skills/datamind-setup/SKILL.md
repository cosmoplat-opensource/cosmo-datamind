---
name: datamind-setup
description: 启动 DataMind、把它的两个 MCP 服务接入智能体客户端，并用 check_readiness 证明环境可以回答问题；排查服务不可达、数据源读不了、图谱缺失、智能体模式没有开放工具等问题。用于安装部署、接入 MCP、配置模型端点、排查连接；不用于问数（见 datamind-query）或构建本体（见 datamind-ontology-build）。
license: Apache-2.0
metadata:
  version: "0.1.0"
---

# DataMind 部署接入

## 用途

把 DataMind 跑起来，接入 MCP 客户端，并拿到 `ready=true` 的就绪结论。工作流程的输入、输出、状态、关卡和交接写在 [contract.yaml](contract.yaml)。

安装命令以 [INSTALL.md](../../INSTALL.md) 和 [README](../../README.md) 为准，本文件只写顺序和陷阱，不另写一套安装脚本。

## 步骤

1. **启动 DataMind**（默认端口 8092），二选一：
   - **Docker**：`docker run --rm --pull always -p 127.0.0.1:8092:8092 ghcr.io/cosmoplat-opensource/cosmo-datamind:latest`。镜像自带 108 张表的合成制造数据库。
   - **源码**：按 INSTALL.md 安装依赖后运行 `./start.sh`；查看状态用 `./status.sh`，停止用 `./stop.sh`。
   
   启动前先问用户端口是否已被占用，不要停掉别人的服务。
2. **接入 MCP 服务。** 两个服务都只用 Python 标准库，通过 HTTP 调用正在运行的 DataMind。
   - `datamind`：问数、检查 SQL、动作。Claude Code 用 `claude mcp add --scope user datamind -- uvx cosmo-datamind-mcp`。
   - `datamind-build`：构建本体。Claude Code 用 `claude mcp add --scope user datamind-build -- uvx --from cosmo-datamind-mcp cosmo-datamind-build-mcp`。
   - DataMind 不在 `http://localhost:8092` 时，用环境变量 `DATAMIND_URL` 传地址。也可以分别设置 `DATAMIND_HOST` 和 `DATAMIND_PORT`。
3. **证明就绪。** 让客户端调用 `check_readiness`。
   - 第一行是 `ready=true` 才算接入完成。
   - 阻断项按附带的处理办法逐条处理。
   - “无法核实”的项说明探查本身失败，先查服务日志。
4. **按需配置模型。** 不配置模型也能用：命中已登记指标或内置模板的问题照样能答，SQL 检查和纯数据驱动的构建也都可以用。
   - 需要让模型按其他问题生成 SQL、或在构建时由模型提议对象时，在“引擎设置”里配置 OpenAI 兼容端点。
   - 也可以用环境变量 `DATAMIND_LLM_BASE`、`DATAMIND_LLM_KEY`、`DATAMIND_LLM_MODEL` 配置。
   - 密钥由用户自己填写，不要写进仓库、对话或日志。

## 智能体模式

智能体工坊导出的配置会设置 `DATAMIND_AGENT`。这时：
- 只开放该智能体勾选的工具，图谱固定为它的图谱；
- 启动时读不到智能体配置，就一个工具都不开放（失败即关闭）。

排查时先确认 DataMind 在运行、智能体 id 正确，然后重启 MCP 服务。

## 排查

| 现象 | 先查什么 |
| --- | --- |
| 报“DataMind 服务不可达” | 服务是否启动；`DATAMIND_URL` 是否指向它 |
| 数据源读不了或没有表 | 当前数据源的文件是否存在、有无读权限；是否切到了空的数据源 |
| 图谱不存在 | 图谱键是否属于当前数据源；是否需要先构建 |
| 智能体模式下没有任何工具 | `DATAMIND_AGENT` 是否正确；DataMind 是否在运行 |
| 返回的不是 JSON | `DATAMIND_URL` 可能指向了别的服务 |

## 限制

- 这里不改服务端配置文件，也不替用户填写密钥或密码。
- 不停止不是自己启动的进程。

## 参考

- [安装说明](../../INSTALL.md)
- [接入指南](../../docs/guides/mcp-claude-code.md)
- [智能体工坊](../../docs/guides/agent-studio.md)
