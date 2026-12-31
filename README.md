<div align="center">

# COSMO DataMind

**口径先登记，说不清先追问，答案附 SQL 和取数依据。**

**中文** · [English](README.en.md)

[![持续集成](https://github.com/cosmoplat-opensource/cosmo-datamind/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/cosmoplat-opensource/cosmo-datamind/actions/workflows/ci.yml?query=branch%3Amaster)
[![最新版本](https://img.shields.io/github/v/release/cosmoplat-opensource/cosmo-datamind?label=release)](docs/releases/README.md)
[![PyPI](https://img.shields.io/pypi/v/cosmo-datamind-mcp)](https://pypi.org/project/cosmo-datamind-mcp/)
[![许可证：Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Glama 收录](https://glama.ai/mcp/servers/cosmoplat-opensource/cosmo-datamind/badges/score.svg)](https://glama.ai/mcp/servers/cosmoplat-opensource/cosmo-datamind)

[**文档站**](https://cosmoplat-opensource.github.io/cosmo-datamind/) · [**快速入门**](QUICKSTART.md) · [**接自己的数据库**](docs/guides/own-database.md) · [**用 Excel 提问**](docs/guides/excel-csv.md) · [**MCP 服务**](docs/guides/mcp-clients.md) · [**已发布的版本**](docs/releases/README.md) · [**常见问题**](docs/guides/faq.md)

</div>

![问“2025 年各产品线的销售额和毛利率”，系统先追问用哪种毛利率、统计哪些订单，确认后给出各产品线的结果和执行的 SQL](docs/img/clarify-demo.gif)

**先试一下，不需要模型密钥**：[在浏览器里打开示例工作台](https://codespaces.new/cosmoplat-opensource/cosmo-datamind?quickstart=1)（需要 GitHub 账号） · [用 Docker 一条命令启动](#docker) · [在 Claude Code、Cursor 里试用](#在智能体里用mcp)

COSMO DataMind 是面向工业数据的开源本体建模与问数工作台。先把订单、产品、产线等业务对象对应到源表和字段，登记对象之间的关系和每个指标的算法；之后业务人员用中文或英文提问，答案里同时给出查询结果、实际执行的 SQL 和用到的数据表，数字可以复算。

提供网页工作台、Docker 镜像，以及供 Claude Code、Cursor、VS Code 等智能体调用的 MCP 服务。仓库自带 108 张表的合成制造数据库，不配置模型密钥也能试用。

## 和只让模型写 SQL 相比

| 情况 | 只让模型写 SQL | DataMind |
|---|---|---|
| 问“毛利率”，公司有几种算法 | 模型自己挑一种 | **先追问用哪种，按登记的口径算** |
| 一对多关联后再求和 | 数字可能被重复计算 | **执行前拦下，提示先按键汇总** |
| 想核对答案 | 只有一个数 | **附执行的 SQL、用到的表和选表理由** |
| 智能体想把关系标成已验证 | 取决于你给它的权限 | **只能提议，认证和审批只能由人完成** |
| 没有模型密钥 | 用不了 | **已登记的指标和模板问题照样能答** |

## 功能

**建模**

- 浏览数据目录，按库结构和字段取值推断对象之间的关系，每条关系附验证依据；候选关系、名称和定义由人复核
- 可接 SQLite、MySQL、Doris、PostgreSQL，以及 [CSV 和 Excel 文件](docs/guides/excel-csv.md)（Excel 需 1.2.8 或更高版本）。外部库在只读会话中抽样到本地，不写源库
- 可引入业务文档、历史 SQL 和行业标准辅助建模，也可导入 Apache Ossie 语义模型；导出 RDF、OWL、JSON-LD，用 SPARQL 查询图谱

**问数**

- 指标的聚合、过滤条件和时间字段登记一次，问到时按登记的口径编译 SQL
- 问题说得不清楚时先追问，比如用哪种毛利率、统计哪些订单，而不是自己挑一种
- 执行前按本体检查取数范围、连接条件和重复计数风险；一对多关联后再求和会被拦下，并提示先汇总
- 只抽样了一部分的 PostgreSQL 表，可以到源库全表上只读查询（默认关闭，见[教程](docs/guides/postgres.md)）

**核对与治理**

- 每个答案都能展开看执行的 SQL、选了哪些表、为什么选、怎么连接，结果可以下载为 CSV
- 问数质量页按天列出没答成的问题和原因；本体里没有的常见说法，由人确认后登记为别名
- 字段或口径要改时，先看哪些指标和数据产品依赖它；用同一组问题比较修改前后的结果
- 从问数结果里选几行[发起动作](docs/guides/result-actions.md)，高风险动作要人工审批；人工判断、本体版本和审批都有记录

**接入智能体**

- 两个 MCP 服务：智能体可以查概念和指标、执行前检查 SQL、检索带出处的文档、发起本体构建并查看进度
- 智能体工坊：选本体、勾选开放的工具、挂上文档、设定护栏，导出给 Claude Code、Cursor、VS Code 使用；限制由 MCP 服务执行，见[指南](docs/guides/agent-studio.md)
- 智能体只能提议和读取，不能批准：关系的认证、指标的认定和动作的审批，只来自可重放的数据证据或界面上的人

界面可以切换中英文，部分页面目前只有中文。制造、能碳和机器人领域有可选的建模技能。

![在智能体工坊里选本体、勾选工具和文档、设定护栏，保存后得到 Claude Code 注册命令，并检索知识库看到带出处的片段](docs/img/agent-studio-demo.gif)

## 用起来

| 你想 | 用这种方式 |
|---|---|
| 先看看是什么样子 | [在浏览器里试用](#在浏览器里试用)，不用安装 |
| 在本机或服务器上使用 | [Docker](#docker) |
| 使用主分支的最新功能，或参与开发 | [从源码运行](#从源码运行) |
| 让 Claude Code、Cursor 等智能体查数 | [在智能体里用（MCP）](#在智能体里用mcp) |

工作台启动后有两个入口，共用同一套后端、本体和数据：

- **简易版** [http://127.0.0.1:8092/simple](http://127.0.0.1:8092/simple)：适合第一次用。选数据或上传表格，一键构建本体，再输入或点选问题。需要 1.2.8 或更高版本，更早的镜像里没有这个页面
- **专业版** [http://127.0.0.1:8092](http://127.0.0.1:8092)：完整功能。在“本体图谱”里选一个对象查看绑定的数据表，点击连线查看连接键与验证依据，再到“深度问数”提问

### 在浏览器里试用

[![在 GitHub Codespaces 中打开](https://github.com/codespaces/badge.svg)](https://codespaces.new/cosmoplat-opensource/cosmo-datamind?quickstart=1)

不用在本机安装，登录 GitHub 后点上面的按钮创建环境。首次创建要安装依赖，完成后会打开示例工作台；浏览器拦下弹窗时，在“端口”标签页点 8092 的地址。用的是你自己的 Codespaces 免费额度，试完请在 [github.com/codespaces](https://github.com/codespaces) 删除。

### Docker

不用克隆仓库，一条命令：

```bash
docker run --rm --pull always -p 127.0.0.1:8092:8092 ghcr.io/cosmoplat-opensource/cosmo-datamind:latest
```

想让构建结果在重建容器后还在，用仓库里的 [docker-compose.yml](docker-compose.yml)：`docker compose up -d`。

从源码构建镜像见[部署指南](INSTALL.md#用-docker-运行)。

### 从源码运行

macOS 或 Linux，Python 3.10 或更高版本：

```bash
git clone https://github.com/cosmoplat-opensource/cosmo-datamind.git
cd cosmo-datamind
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python server.py
```

后台运行用 `./start.sh`，`./status.sh` 查看状态，`./stop.sh` 停止。[示例数据说明](examples/README-demo.md)

### 在智能体里用（MCP）

MCP（Model Context Protocol）是智能体调用外部工具的协议。把下面的配置加到客户端的 MCP 配置里，不启动工作台也能先试：本机没有运行工作台时，`datamind` 用随包附带的示例数据回答，并在每次回答里注明。要用自己的数据，先按上面任一方式启动工作台。

```json
{
  "mcpServers": {
    "datamind": {
      "command": "uvx",
      "args": ["cosmo-datamind-mcp"]
    }
  }
}
```

VS Code 或 Cursor 可一键添加：[![在 VS Code 中安装](https://img.shields.io/badge/VS_Code-Install_Server-0098FF?style=flat-square)](https://insiders.vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522datamind%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522cosmo-datamind-mcp%2522%255D%257D) [![添加到 Cursor](https://img.shields.io/badge/Cursor-Add_Server-000000?style=flat-square)](https://cursor.com/en/install-mcp?name=datamind&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyJjb3Ntby1kYXRhbWluZC1tY3AiXX0%3D)

Claude Code 用一条命令（`--scope user` 表示在所有项目里可用）：

```bash
claude mcp add --scope user datamind -- uvx cosmo-datamind-mcp
claude mcp add --scope user datamind-build -- uvx --from cosmo-datamind-mcp cosmo-datamind-build-mcp
```

工作台不在 `http://localhost:8092` 时设置环境变量 `DATAMIND_URL`；`DATAMIND_MCP_LANG=en` 把工具说明和提示换成英文。两个服务的工具：

- `datamind`：`check_readiness` 检查服务、数据源、本体和指标是否就绪，`search_concept` 查业务概念，`describe_metric` 和 `query_metric` 查看并计算已登记的指标，`check_sql` 在执行前检查 SQL，`search_docs` 检索上传文档和本体概念，`list_actions`、`invoke_action`、`get_action_status` 提交和跟踪动作，高风险动作进入人工审批
- `datamind-build`：`list_build_sources`、`list_build_skills` 查看可用的数据源和构建技能，`start_build`、`wait_build`、`get_build` 发起和跟踪本体构建，`get_quality`、`review_queue` 查看质量和待复核项，`list_built_graphs` 列出已建图谱

Claude Desktop、Codex 等其他客户端的配置见[在各个 MCP 客户端里接入 DataMind](docs/guides/mcp-clients.md)，带真实工具输出的演练见[在 Claude Code 里通过 MCP 使用 DataMind](docs/guides/mcp-claude-code.md)。

给智能体读的使用说明在 [skills/](skills/README.md)：部署接入、问数与核验、本体构建与评审三个 skill，写明调用顺序、哪些状态能当结论、什么情况必须拒绝。

想给某个业务角色配一个只开放部分工具、带专属知识库的智能体，用工作台里的智能体工坊，见[用智能体工坊搭业务智能体](docs/guides/agent-studio.md)。

## 示例

<div align="center">
<table width="100%">
  <tr>
    <td width="50%" valign="top">
      <strong>六张表的本体图谱</strong><br />
      <p>六个对象类型、六条关系。灰色实线是数据验证过的关系，橙色虚线是待复核的候选关系。</p>
      <img src="docs/img/01-ontology-graph.png" alt="六表示例的本体图谱，灰色实线是已验证的关系，橙色虚线是待复核的候选关系" width="400" />
    </td>
    <td width="50%" valign="top">
      <strong>问“按订单月份统计销售毛利率”</strong><br />
      <p>不配置模型也能答：命中已登记的指标，给出月度结果，可展开查看 SQL。2026 年 3 月 34.10%，4 月 14.97%。</p>
      <img src="docs/img/03-qa-result.png" alt="按订单月份统计的销售毛利率折线图，下方是数据概览和查看 SQL" width="400" />
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>这个答案用了哪些表</strong><br />
      <p>从问题到本体范围、候选表、结果 SQL 逐步展开：每张表为什么被选中，哪些候选表没用上，表之间怎么连接。</p>
      <img src="docs/img/04-anchor-chain.png" alt="取数依据：问题、本体范围、候选表和结果 SQL 四步，以及选表依据和表间连接" width="400" />
    </td>
    <td width="50%" valign="top">
      <strong>改字段之前先看影响</strong><br />
      <p>输入要变更的字段，列出依赖它们的已发布指标和数据产品，不修改表结构。</p>
      <img src="docs/img/governance-batch-impact.png" alt="批量变更影响分析：两个字段对应的下游指标和数据产品" width="400" />
    </td>
  </tr>
</table>
</div>

<details>
<summary>简易版：上传表格，构建本体，点选或输入问题</summary>

<img src="docs/img/simple-mode.png" alt="简易版页面：选好数据和本体后提问，结果下方写明计算方法、数据日期和用到的表" width="640" />

</details>

六表示例的建表脚本和数据在 [examples/sample_db.sql](examples/sample_db.sql)，构建和问数的完整步骤见[快速入门](QUICKSTART.md)。

## 已发布的版本

工作台和 MCP 服务一起发布，用同一个版本号。

| 内容 | 最新版本 | 获取方式 |
|---|---|---|
| 工作台 | [![GitHub 发布版本](https://img.shields.io/github/v/release/cosmoplat-opensource/cosmo-datamind?label=)](https://github.com/cosmoplat-opensource/cosmo-datamind/releases) | Docker 镜像 [`ghcr.io/cosmoplat-opensource/cosmo-datamind`](https://github.com/cosmoplat-opensource/cosmo-datamind/pkgs/container/cosmo-datamind) |
| MCP 服务 | [![PyPI 版本](https://img.shields.io/pypi/v/cosmo-datamind-mcp?label=)](https://pypi.org/project/cosmo-datamind-mcp/) | PyPI 包 [`cosmo-datamind-mcp`](https://pypi.org/project/cosmo-datamind-mcp/)，在 MCP 官方注册表中登记为 `io.github.cosmoplat-opensource/cosmo-datamind` |

每一版的主要变化、升级命令、已知问题，以及 MCP 各项能力从哪一版开始提供，见 **[已发布的版本](docs/releases/README.md)**。

## 要不要配置模型

不配置模型时，可以构建本体、浏览图谱、执行只读 SQL，命中内置模板或已登记指标的问题照样能答。需要按其他问题生成 SQL 时，在“引擎设置”里配置 OpenAI 兼容端点，模型生成的 SQL 同样要经过上面的检查。也可通过 `DATAMIND_ENGINE_DIR` 接入兼容的上游本体引擎。[上游引擎配置](INSTALL.md#上游本体引擎可选) · [功能与接入文档](docs/guide/README.md)

## 部署

| 方式 | 说明 |
|---|---|
| Docker | 上面的 `docker run`；镜像标签有 `latest`、主次版本号（如 `1.2`）和具体版本号，支持 amd64 与 arm64 |
| Docker Compose | `docker compose up -d`，工作目录存在卷里，升级用 `docker compose pull && docker compose up -d` |
| 源码 | 上面的步骤；`./start.sh` 后台运行 |
| 对其他用户开放 | 工作台没有内置登录，需放在配置了身份认证和 TLS 的反向代理后面，见[部署指南](INSTALL.md)和[安全说明](SECURITY.md) |

## 文档

| 主题 | 文档 |
|---|---|
| 入门 | [快速入门](QUICKSTART.md) · [配置模型并提问](docs/TUTORIAL-llm-build-qa.md) · [常见问题](docs/guides/faq.md) |
| 接数据 | [自己的数据库](docs/guides/own-database.md) · [PostgreSQL](docs/guides/postgres.md) · [Excel 和 CSV](docs/guides/excel-csv.md) |
| 智能体 | [各 MCP 客户端接入](docs/guides/mcp-clients.md) · [Claude Code 演练](docs/guides/mcp-claude-code.md) · [智能体工坊](docs/guides/agent-studio.md) |
| 口径与治理 | [本体术语和指标口径](docs/guides/ontology-contracts.md) · [字段标准、质量检查与指标溯源](docs/guides/field-governance.md) · [治理台账与变更影响分析](docs/guides/governance-review.md) |
| 部署与开发 | [安装部署](INSTALL.md) · [系统架构](ARCHITECTURE.md) · [文档目录](docs/guide/README.md) |

## 软件入选与相关项目获奖

**2026 OSCAR“人工智能+软件”尖峰实践**入选项目为“COSMO DataMind：面向工业数据的本体智能体软件”，类别为“人工智能原生软件”，奖牌署名卡奥斯工业智能研究院（青岛）有限公司。

<a href="docs/img/awards/oscar_prize.jpeg"><img src="docs/img/awards/oscar_prize.jpeg" width="510" alt="COSMO DataMind 的 2026 OSCAR 尖峰实践奖牌，底座刻有中国信息通信研究院名称"></a>

卡奥斯工业智能研究院（青岛）有限公司参与的“面向高价值工业场景的智能体集群研发与应用”项目获 2026 年“数据要素×”大赛全国总决赛工业制造赛道二等奖。[获奖名单与现场照片](docs/awards/README.md)

<a name="测试"></a>

## 参与和支持

- 接自己的数据库遇到问题，或者已经跑通想说说体验，[填这张表单](https://github.com/cosmoplat-opensource/cosmo-datamind/issues/new?template=own_database.yml)，不确定是不是 bug 也可以提
- 常见问题见 [FAQ](docs/guides/faq.md)；其他问题和建议提 [GitHub issue](https://github.com/cosmoplat-opensource/cosmo-datamind/issues)；想上手贡献，可以从标了 [good first issue](https://github.com/cosmoplat-opensource/cosmo-datamind/issues?q=is%3Aissue%20state%3Aopen%20label%3A%22good%20first%20issue%22) 的开始，流程见[参与贡献](CONTRIBUTING.md)
- 后端用 Python 和 Flask，前端是原生 JavaScript。提交前运行 `python scripts/check.py --suite unit`，包括静态检查、单元测试、前端行为测试和 HTTP 回归；Python 生产代码的语句与分支综合覆盖率须达到 99%。桌面和窄屏浏览器验收耗时较长，CI 中改为在 Actions 页手动触发。[开发与测试](docs/guide/README.md#开发与测试) · [系统架构](ARCHITECTURE.md) · [开发约定](specs/decisions/DR-066-ai-era-development-paradigms.md)
- 觉得有用，欢迎点个 Star

项目采用 Apache License 2.0。随仓分发的第三方组件及标准资源保留各自许可。[许可证](LICENSE) · [第三方署名](NOTICE) · [标准资源与许可](ontology/standards/README.md)

<div align="center">

[![Star History Chart](https://api.star-history.com/svg?repos=cosmoplat-opensource/cosmo-datamind&type=date&legend=top-left)](https://www.star-history.com/#cosmoplat-opensource/cosmo-datamind&type=date&legend=top-left)

</div>
