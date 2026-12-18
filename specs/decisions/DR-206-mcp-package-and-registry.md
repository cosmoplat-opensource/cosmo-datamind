# DR-206 · MCP 服务单独发布到 PyPI 与 MCP 官方注册表

状态：proposed。日期：2026-12-18。
关联：
- MCP 服务本身见 `mcp_action_server.py`、`mcp_build_server.py` 与 `docs/guides/mcp-claude-code.md`。
- 容器镜像发布见 `.github/workflows/release-image.yml`。

## 上下文

接入 MCP 服务原先要克隆整个仓库，再把脚本的绝对路径填进客户端配置。MCP 客户端和目录（官方注册表、PulseMCP 等）普遍按 `uvx 包名` 或 `npx 包名` 安装，官方注册表也只收已发布到包仓库的服务。两个 MCP 服务只依赖标准库，只需随带 `mcp_transport.py` 与 `runtime_settings.py`。

## 决定

1. 新建 `packaging/mcp/`，打成 PyPI 包 `cosmo-datamind-mcp`，零依赖。
   - 两个入口：`cosmo-datamind-mcp`（动作层，7 个工具）、`cosmo-datamind-build-mcp`（构建）。
   - 源码仍只在仓库根目录维护，构建时由 hatchling 的 `force-include` 原样复制进 `cosmo_datamind_mcp/`；`cli.py` 把包目录放到 `sys.path` 最前面，沿用模块之间的顶层导入，不改服务代码。
   - 只发布 wheel。sdist 的 `force-include` 指向仓库外的路径，脱离仓库无法再构建。
2. 根目录新增 `server.json`，名称 `io.github.cosmoplat-opensource/cosmo-datamind`，包类型 `pypi`，环境变量只有可选的 `DATAMIND_URL`。包 README 中的 `mcp-name` 注释用于注册表核验包的归属。
3. 新增 `.github/workflows/publish-mcp.yml`：推送 `v*` 标签时由标签得出版本号，写入 `pyproject.toml` 与 `server.json`；构建 wheel 并安装冒烟（两个入口都能列出工具）；用 PyPI 可信发布上传；等 PyPI 上出现该版本后用 GitHub OIDC 登录注册表并发布。全程不用长期令牌。已有标签可用 `workflow_dispatch` 补发。
4. `tests/unit/test_mcp_package.py` 检查：入口函数、`sys.path` 处理、打包的模块只依赖标准库、`server.json` 与包名/版本/`mcp-name` 一致。

## 前置条件

首次发布前，需由 PyPI 账号持有人添加可信发布者：项目 `cosmo-datamind-mcp`，仓库 `cosmoplat-opensource/cosmo-datamind`，工作流 `publish-mcp.yml`，环境 `pypi`。

## 不在本次范围

- 不改 MCP 服务的工具、提示文字和协议实现。
- 不把 Web 服务本体打成 PyPI 包；Web 服务仍以源码或容器镜像运行。
