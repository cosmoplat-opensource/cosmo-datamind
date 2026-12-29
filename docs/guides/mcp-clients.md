# 在各个 MCP 客户端里接入 DataMind

[English](mcp-clients.en.md)

DataMind 提供两个 MCP 服务，都在 PyPI 包 [`cosmo-datamind-mcp`](https://pypi.org/project/cosmo-datamind-mcp/) 里，用 [uv](https://docs.astral.sh/uv/) 的 `uvx` 运行，不需要克隆仓库：

| 服务 | 命令 | 用途 |
|---|---|---|
| `datamind` | `uvx cosmo-datamind-mcp` | 查业务概念和指标、执行前检查 SQL、提交和跟踪动作 |
| `datamind-build` | `uvx --from cosmo-datamind-mcp cosmo-datamind-build-mcp` | 发起本体构建、跟踪进度、查看质量和待复核项 |

两个服务都通过 HTTP 调用正在运行的 DataMind 工作台，先用 [Docker 或源码](../../README.md#用起来)把工作台启动起来。工作台不在 `http://localhost:8092` 时，在客户端配置里给服务加环境变量 `DATAMIND_URL`。

**先试用再部署**：从 1.2.0 起，没有设置地址、本机也没有运行工作台时，`datamind` 会用随包附带的 108 张表合成制造企业库回答，不需要 Docker 和模型密钥。每次回答都注明是示例数据，写入的内容放在临时目录，退出后删除。设置了 `DATAMIND_URL` 却连不上时照常报错，不会换成示例数据。`datamind-build` 需要正在运行的工作台。

**英文输出**：设置 `DATAMIND_MCP_LANG=en` 后，工具说明和固定文字改为英文，业务名称、SQL、状态码和服务端报错保留原文。`datamind` 从 1.2.1 起支持，`datamind-build` 从 1.2.6 起支持。

确认安装是否成功：

```bash
uvx cosmo-datamind-mcp --version
uvx cosmo-datamind-mcp --help
```

## Claude Code

```bash
claude mcp add --scope user datamind -- uvx cosmo-datamind-mcp
claude mcp add --scope user datamind-build -- uvx --from cosmo-datamind-mcp cosmo-datamind-build-mcp
```

`--scope user` 表示在所有项目里可用；去掉它则只对当前项目生效。指定工作台地址：`claude mcp add --scope user -e DATAMIND_URL=http://10.0.0.5:8092 datamind -- uvx cosmo-datamind-mcp`。带真实工具输出的演练见[在 Claude Code 里通过 MCP 使用 DataMind](mcp-claude-code.md)。

## Claude Desktop

编辑配置文件（macOS 为 `~/Library/Application Support/Claude/claude_desktop_config.json`，Windows 为 `%APPDATA%\Claude\claude_desktop_config.json`），然后重启 Claude Desktop：

```json
{
  "mcpServers": {
    "datamind": {
      "command": "uvx",
      "args": ["cosmo-datamind-mcp"]
    },
    "datamind-build": {
      "command": "uvx",
      "args": ["--from", "cosmo-datamind-mcp", "cosmo-datamind-build-mcp"]
    }
  }
}
```

## Cursor

点击 [![添加到 Cursor](https://img.shields.io/badge/Cursor-Add_Server-000000?style=flat-square)](https://cursor.com/en/install-mcp?name=datamind&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyJjb3Ntby1kYXRhbWluZC1tY3AiXX0%3D) 一键添加 `datamind`。也可以手动写入 `~/.cursor/mcp.json`（全局）或项目里的 `.cursor/mcp.json`，内容与上面 Claude Desktop 的相同。

## VS Code

点击 [![在 VS Code 中安装](https://img.shields.io/badge/VS_Code-Install_Server-0098FF?style=flat-square)](https://insiders.vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522datamind%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522cosmo-datamind-mcp%2522%255D%257D) 一键添加 `datamind`。手动配置时写入项目里的 `.vscode/mcp.json`，注意顶层键是 `servers`：

```json
{
  "servers": {
    "datamind": {
      "type": "stdio",
      "command": "uvx",
      "args": ["cosmo-datamind-mcp"]
    },
    "datamind-build": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "cosmo-datamind-mcp", "cosmo-datamind-build-mcp"]
    }
  }
}
```

## Codex CLI

写入 `~/.codex/config.toml`：

```toml
[mcp_servers.datamind]
command = "uvx"
args = ["cosmo-datamind-mcp"]

[mcp_servers.datamind-build]
command = "uvx"
args = ["--from", "cosmo-datamind-mcp", "cosmo-datamind-build-mcp"]
```

需要指定工作台地址时，在对应段落下加 `env = { DATAMIND_URL = "http://10.0.0.5:8092" }`。

## 其他客户端

支持 stdio 传输的客户端都可以接入：命令填 `uvx`，参数填 `cosmo-datamind-mcp`；构建服务的参数是 `--from cosmo-datamind-mcp cosmo-datamind-build-mcp`。

## 常见问题

- **客户端提示找不到 `uvx`**：桌面应用可能读不到终端里的 `PATH`。在终端运行 `which uvx`，把配置里的 `uvx` 换成它输出的完整路径。
- **工具返回 `DataMind 服务不可达`**：工作台没有启动，或 `DATAMIND_URL` 写错了。浏览器打开该地址能看到工作台才算正常。
- **想固定版本**：把 `cosmo-datamind-mcp` 换成 `cosmo-datamind-mcp==1.2.6`。
- **智能体能不能直接批准动作或认证指标**：不能。工具只能提议和读取，批准和认证只能由人在界面上完成，高风险动作进入人工审批队列。

- **只给智能体开放部分工具**：在工作台的智能体工坊里搭一个智能体，注册时加上环境变量 `DATAMIND_AGENT`，服务就只开放它勾选的工具，见[用智能体工坊搭业务智能体](agent-studio.md)。

更多问题见[常见问题](faq.md)。
