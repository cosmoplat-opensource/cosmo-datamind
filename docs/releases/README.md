# 已发布的版本

**中文** · [English](README.en.md) · [返回项目首页](../../README.md)

COSMO DataMind 的工作台和 MCP 服务一起发布，用同一个版本号。这一页列出各发布渠道、每个版本的主要变化和已知问题。

当前版本：**1.2.7**（2026-12-30）。

## 发布渠道

| 内容 | 渠道 | 名称 | 安装或获取 |
|---|---|---|---|
| 工作台（网页与接口） | [GitHub 容器镜像](https://github.com/cosmoplat-opensource/cosmo-datamind/pkgs/container/cosmo-datamind) | `ghcr.io/cosmoplat-opensource/cosmo-datamind` | `docker pull ghcr.io/cosmoplat-opensource/cosmo-datamind:1.2.7` |
| 工作台源码 | [GitHub Releases](https://github.com/cosmoplat-opensource/cosmo-datamind/releases) | 标签 `v1.2.7` | `git clone --branch v1.2.7 https://github.com/cosmoplat-opensource/cosmo-datamind.git` |
| MCP 服务 | [PyPI](https://pypi.org/project/cosmo-datamind-mcp/) | `cosmo-datamind-mcp` | `uvx cosmo-datamind-mcp@1.2.7 --version` |
| MCP 服务登记 | [MCP 官方注册表](https://registry.modelcontextprotocol.io/v0/servers?search=cosmo-datamind) | `io.github.cosmoplat-opensource/cosmo-datamind` | 由支持注册表的客户端读取，指向上面的 PyPI 包 |

镜像支持 amd64 和 arm64。标签有三种：具体版本（`1.2.7`）、主次版本（`1.2`，指向该系列最新一版）和 `latest`。生产环境请固定到具体版本。

## MCP 服务

一个 PyPI 包里有两个 MCP 服务，需要 Python 3.10 或更高版本，通过标准输入输出与客户端通信，再用 HTTP 访问工作台。

| 命令 | 用途 | 工具 |
|---|---|---|
| `cosmo-datamind-mcp` | 查概念和指标、检查 SQL、检索文档、提交动作 | `check_readiness`、`search_concept`、`describe_metric`、`query_metric`、`check_sql`、`search_docs`、`list_actions`、`invoke_action`、`get_action_status` |
| `cosmo-datamind-build-mcp` | 发起和跟踪本体构建，查看质量与待复核项 | `list_build_sources`、`list_build_skills`、`list_built_graphs`、`start_build`、`get_build`、`wait_build`、`get_quality`、`review_queue` |

各项能力从哪一版开始提供：

| 能力 | 起始版本 |
|---|---|
| 从 PyPI 安装，在 MCP 官方注册表登记 | 1.1.2 |
| `--version` 和 `--help` | 1.1.4 |
| `search_docs`；用 `DATAMIND_AGENT` 只开放某个智能体允许的工具 | 1.1.5 |
| `check_readiness`；没有运行工作台时用附带的示例数据回答 | 1.2.0 |
| 动作与查询工具支持英文（`DATAMIND_MCP_LANG=en`） | 1.2.1 |
| 构建工具支持英文 | 1.2.6 |

客户端配置见[在各个 MCP 客户端里接入 DataMind](../guides/mcp-clients.md)。

## 查看版本与升级

```bash
# MCP 服务：查看版本，或强制取最新版
uvx cosmo-datamind-mcp --version
uvx --refresh cosmo-datamind-mcp@latest --version

# 工作台：docker run 方式
docker run --rm --pull always -p 127.0.0.1:8092:8092 ghcr.io/cosmoplat-opensource/cosmo-datamind:latest

# 工作台：Docker Compose 方式，工作目录在卷里，升级后保留
docker compose pull && docker compose up -d
```

工作台和 MCP 服务请用同一个版本。要在客户端里固定 MCP 版本，把配置中的 `cosmo-datamind-mcp` 写成 `cosmo-datamind-mcp==1.2.7`。升级前请备份工作目录。

## 版本列表

日期是 GitHub 发布时间（UTC）。版本号链接到完整的发布说明。

| 版本 | 日期 | 镜像 | MCP 包 | 主要变化 |
|---|---|:---:|:---:|---|
| [1.2.7](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.7) | 2026-12-30 | ✓ | ✓ | 英文快速入门和英文图谱页；从历史 SQL 整理指标时读入 `IN` 和 `IS NULL` 条件 |
| [1.2.6](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.6) | 2026-12-29 | ✓ | ✓ | 问数质量页；从问数结果发起动作；到 PostgreSQL 源库全表上查询；导入 Apache Ossie 语义模型；答案下载为 CSV |
| [1.2.5](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.5) | 2026-12-28 | ✓ | ✓ | 修复英文示例在镜像里无法启动；数据目录页支持英文 |
| [1.2.4](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.4) | 2026-12-28 | ✓ | ✓ | 在 GitHub Codespaces 里试用；被拦下的查询先核对数据再修改；智能体工坊可以复制智能体 |
| [1.2.3](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.3) | 2026-12-27 | ✓ | ✓ | 查不到数据时不换成别的名称或数值；表很多的库提问更快 |
| [1.2.2](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.2) | 2026-12-26 | ✓ | ✓ | 答案注明采用的默认统计范围；PostgreSQL 完整教程 |
| [1.2.1](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.1) | 2026-12-24 | ✓ | ✓ | 支持 PostgreSQL 源库；英文示例数据；数据没有取全时在答案里说明 |
| [1.2.0](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.2.0) | 2026-12-23 | ✓ | ✓ | MCP 服务附带示例数据，不部署也能试用；接入自己数据库的教程；指标漂移检测 |
| [1.1.5](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.1.5) | 2026-12-20 | ✓ | ✓ | 智能体工坊；文档检索工具 |
| [1.1.4](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.1.4) | 2026-12-18 | ✓ | ✓ | 重复计数检查更准；Docker Compose；文档站 |
| [1.1.3](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.1.3) | 2026-12-18 | ✓ | ✓ | 界面中英文切换；MCP 服务报告真实版本号 |
| [1.1.2](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.1.2) | 2026-12-18 | ✓ | ✓ | MCP 服务首次发布到 PyPI 和 MCP 官方注册表 |
| [1.1.1](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.1.1) | 2026-12-18 | ✓ | — | 追问不再显示为失败；整理随仓示例数据 |
| [1.1.0](https://github.com/cosmoplat-opensource/cosmo-datamind/releases/tag/v1.1.0) | 2026-12-17 | ✓ | — | 首次提供镜像；指标契约与追问；字段标准、质量检查和加工血缘 |

更早的 `V1.0`（2026-09-28）只有源码标签，没有镜像和 MCP 包。

## 已知问题

| 受影响的版本 | 问题 | 处理办法 |
|---|---|---|
| 1.2.7 及更早 | 上传的 Excel 只作为资料存档，不会变成可以查询的表 | 把工作表另存为 CSV 再上传；主分支已支持，随 1.2.8 发布 |
| 1.2.7 及更早 | MCP 工具 `wait_build` 等待时会不停请求工作台，构建时间长时可能报“服务不可达” | 改用 `get_build` 隔一段时间查询；主分支已修复，随 1.2.8 发布 |
| 1.2.2 至 1.2.4 | 镜像加 `-e DATAMIND_SAMPLE_LANG=en` 后无法启动 | 升级到 1.2.5 或更高版本 |

## 尚未发布

以下内容已在主分支，随下一版 1.2.8 发布。想提前使用，请[从源码运行](../../README.md#从源码运行)：

- 没有接入模型时可以按“万元”“亿元”提问；“哪个月最高”只给出一个结果
- 评测增加“本地规则”一组，不用模型、不产生费用；取数范围按数据核对，写法不同但取同一批记录的不再标为待核对
- 没有接入模型时也能回答同比、环比和两个期间的比较
- 没有接入模型时能直接回答更多常规问题：半年、季度、排名，以及“某省客户的销售额”“某条产线的产量”这类按取值筛选的问题
- 题集在评测之后有改动时，成绩页会说明；还没有指标预警时给出可直接修改的示例
- 机器人本体的详情页和图形视图改为英文
- 英文界面里，操作失败的原因、问数反馈、报告导出和图谱对象详情改为英文
- 指标预警：给指标设定条件，按最近一个完整月份检查，触发后按维度拆开看变化来自哪里
- 问数答案可以切换图表类型、存到看板，并给出同一指标按其他维度继续看的问题
- 含有待核对关系的本体可以在简易版打开；字段类型不对时，接口返回 400 并写明是哪个字段
- 还没有本体、没有表或读取失败时，页面说明原因并给出下一步；示例问题取自当前本体的指标
- SQL 工作台列出数据源里的表，点表名预览，结果可以导出 CSV；SPARQL 页可以选本体；指标中心可以查找和按状态筛选；数据连接、SQL 工作台和 SPARQL 页提供英文
- 页面文件压缩传输，没有变化时不重新下载
- 自带评测题增加到 32 题，成绩按问题类型列出
- 本体构建页提供英文界面，可选输入收在“更多设置”里，构建完成后直接显示结果并可以马上提问；技能可以自带英文摘要
- 本体评审、本体库、元数据覆盖、术语管理、数据质量、数据可视化和引擎设置提供英文界面；元数据覆盖列出没有标准映射的关系，本体库显示对象数和关系数
- “查看 SQL”里可以复制查询语句
- 问数评测可以检查实际问数的回答，支持添加自己的题、多行答案和历次成绩
- SQL 工作台、数据可视化和 SPARQL 查询按当前数据给出起始语句，本体对话用文字列出每次修改，数据目录按实际的表名前缀筛选
- 首页列出待处理事项、最近的提问和近 7 天问数，可以直接提问；侧栏导航合并为五组
- 简易版页面 `/simple`：上传表格、一键构建本体、输入或点选提问，与专业版共用后端
- 上传的 Excel 按工作表建成可以查询的表
- 别人上传表格时，不读上传数据的提问不再被中断
- 本体对话和根因诊断可以查询实际数据，页面列出查询语句和结果
- 本体对话和根因诊断能拿到问题涉及的全部对象，答案说明使用提问的语言
