# DR-206 · 降低首次试用门槛：直接拉镜像、MCP 一行安装、在线演示

状态：accepted。日期：2026-12-18。
实现交付状态：implemented。
关联：
- MCP 服务本身见 `mcp_action_server.py`、`mcp_build_server.py` 与 `docs/guides/mcp-claude-code.md`。
- 容器镜像发布见 `.github/workflows/release-image.yml`。

## 上下文

v1.1.1 起镜像已公开发布，但 README 和 INSTALL 仍要求先克隆再本地构建。

接入 MCP 服务原先要克隆整个仓库，再把脚本的绝对路径填进客户端配置。MCP 客户端和目录（官方注册表、PulseMCP 等）普遍按 `uvx 包名` 或 `npx 包名` 安装，官方注册表也只收已发布到包仓库的服务。两个 MCP 服务只依赖标准库，只需随带 `mcp_transport.py` 与 `runtime_settings.py`。

## 决定

0. README、README.en、INSTALL 首推 `docker run ... ghcr.io/cosmoplat-opensource/cosmo-datamind:latest`，源码构建保留为备选。
1. 新建 `packaging/mcp/`，打成 PyPI 包 `cosmo-datamind-mcp`，零依赖。
   - 两个入口：`cosmo-datamind-mcp`（动作层，7 个工具）、`cosmo-datamind-build-mcp`（构建）。
   - 源码仍只在仓库根目录维护，构建时由 hatchling 的 `force-include` 原样复制进 `cosmo_datamind_mcp/`；`cli.py` 把包目录放到 `sys.path` 最前面，沿用模块之间的顶层导入，不改服务代码。
   - 只发布 wheel。sdist 的 `force-include` 指向仓库外的路径，脱离仓库无法再构建。
2. 根目录新增 `server.json`，名称 `io.github.cosmoplat-opensource/cosmo-datamind`，包类型 `pypi`，环境变量只有可选的 `DATAMIND_URL`。包 README 中的 `mcp-name` 注释用于注册表核验包的归属。
3. 新增 `.github/workflows/publish-mcp.yml`：推送 `v*` 标签时由标签得出版本号，写入 `pyproject.toml` 与 `server.json`；构建 wheel 并安装冒烟（两个入口都能列出工具）；用 PyPI 可信发布上传；等 PyPI 上出现该版本后用 GitHub OIDC 登录注册表并发布。全程不用长期令牌。已有标签可用 `workflow_dispatch` 补发。
4. `tests/unit/test_mcp_package.py` 检查：入口函数、`sys.path` 处理、打包的模块只依赖标准库、`server.json` 与包名/版本/`mcp-name` 一致。

5. 托管在线演示。
   - 新增可选配置 `DATAMIND_FRAME_ANCESTORS`：空格或逗号分隔的 https 源，只接受确切主机名，不含路径、通配符或凭据。设置后 CSP 为 `frame-ancestors 'self' <源>`，并且不再发 `X-Frame-Options`（它无法列出外站，会把允许的嵌入方也挡掉）。缺省为空，行为与原来相同：只允许同源嵌入。
   - `deploy/huggingface/` 提供 Docker Space 模板：基于已发布镜像，允许 `https://huggingface.co` 嵌入，对外源取自 HF 运行时注入的 `SPACE_HOST`，打开 `DATAMIND_BLOCK_INTERNAL_FETCH`，请求体上限 5 MiB，workdir 对任意 uid 可写。演示没有身份认证，重启复原，说明里写明不要上传真实数据、不要配置模型密钥。

## 前置条件

首次发布前，需由 PyPI 账号持有人添加可信发布者：项目 `cosmo-datamind-mcp`，仓库 `cosmoplat-opensource/cosmo-datamind`，工作流 `publish-mcp.yml`，环境 `pypi`。

## 不在本次范围

- 不改 MCP 服务的工具、提示文字和协议实现。
- 不把 Web 服务本体打成 PyPI 包；Web 服务仍以源码或容器镜像运行。
- 不为公开演示加只读模式或访问频率限制；演示依赖 HF 的容器隔离和重启复原。
