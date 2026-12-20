# DR-209 · MCP 命令行在启动服务前显示版本和帮助

状态：accepted。日期：2026-12-18。
实现交付状态：implemented。

## 上下文

在 [DR-206](DR-206-mcp-package-and-registry.md) 引入的两个命令后面加上 `--version` 或 `--help`，进程仍会等待标准输入。用户难以确认安装版本，也不知道如何把构建服务注册到 Claude Code。

## 决定

1. 两个入口在加载服务模块前读取命令行参数。单独传入 `--version` 时输出 `mcp_transport.__version__`，与 MCP 初始化响应共用版本号。
2. 单独传入 `--help` 时说明当前服务的用途、`DATAMIND_URL` 和注册命令。两个入口来自同一个包，构建服务须用 `uvx --from cosmo-datamind-mcp` 选择包内的另一个命令。
3. 两种查询都写入标准输出后直接返回，无需连接 DataMind。无参数启动仍沿用原有日志和标准输入输出协议，避免向 MCP 客户端发送额外文本。

验收见 [MCP-CLI-01](../acceptance.json) 和 [命令行入口测试](../../tests/unit/test_mcp_package.py)。
