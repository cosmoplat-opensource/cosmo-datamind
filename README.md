# COSMO DataMind

[![持续集成](https://github.com/cosmoplat-opensource/cosmo-datamind/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/cosmoplat-opensource/cosmo-datamind/actions/workflows/ci.yml?query=branch%3Amaster)
[![PyPI](https://img.shields.io/pypi/v/cosmo-datamind-mcp)](https://pypi.org/project/cosmo-datamind-mcp/)
[![Glama 收录](https://glama.ai/mcp/servers/cosmoplat-opensource/cosmo-datamind/badges/score.svg)](https://glama.ai/mcp/servers/cosmoplat-opensource/cosmo-datamind)

COSMO DataMind 是面向工业数据的开源本体建模与分析工作台。工作台记录订单、产品和产线等业务对象与源表、源字段的映射，以及业务关系和指标口径。业务人员用中文提问后，可以核对查询结果、实际执行的 SQL 和引用的数据表。

![问“2025 年各产品线的销售额和毛利率”，系统先追问用哪种毛利率、统计哪些订单，确认后给出各产品线的结果和执行的 SQL](docs/img/clarify-demo.gif)

**中文** · [English](README.en.md)

[文档站](https://cosmoplat-opensource.github.io/cosmo-datamind/) · [快速入门](QUICKSTART.md) · [文档目录](docs/guide/README.md) · [安装部署](INSTALL.md) · [入选与获奖记录](docs/awards/README.md) · [参与贡献](CONTRIBUTING.md)

[本体术语和指标口径](docs/guides/ontology-contracts.md) · [字段标准、质量检查与指标溯源](docs/guides/field-governance.md) · [治理台账与变更影响分析](docs/guides/governance-review.md)

## 在本机运行

在 macOS 或 Linux 上安装 Python 3.10 或更高版本，在终端执行以下命令。第一次试用可直接打开随仓库提供的制造运营示例库，无需配置模型密钥。

```bash
git clone https://github.com/cosmoplat-opensource/cosmo-datamind.git
cd cosmo-datamind
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python server.py
```

打开 [本地工作台](http://127.0.0.1:8092)，在“本体图谱”中选择对象查看绑定的数据表，点击连线查看连接键与验证依据。示例库含 108 张合成数据表，覆盖销售、采购、生产、质量和能耗等业务。本机后台运行可用 `./start.sh`，用 `./status.sh` 查看状态，`./stop.sh` 停止服务。向其他用户开放访问时，需在反向代理上配置身份认证和 TLS。[示例数据说明](examples/README-demo.md) · [部署指南](INSTALL.md) · [安全说明](SECURITY.md)

也可以直接用已发布的镜像运行，不用克隆仓库：`docker run --rm -p 127.0.0.1:8092:8092 ghcr.io/cosmoplat-opensource/cosmo-datamind:latest`。从源码构建见[部署指南](INSTALL.md#用-docker-运行)。

## 从六张表追溯一次毛利率变化

快速入门使用独立的六表制造业示例。订单表里有日期、金额和成本。按月汇总后，以“（订单金额合计 − 成本合计）÷ 订单金额合计”计算，2026 年 3 月毛利率为 **34.10%**，4 月为 **14.97%**，下降 **19.13 个百分点**。数据由脚本预置，可用只读 SQL 复算。[建表与数据脚本](examples/sample_db.sql) · [构建与问数步骤](QUICKSTART.md)

![六表示例的本体图谱。灰色实线表示已验证的表间关系，橙色虚线表示待复核的候选关系。](docs/img/01-ontology-graph.png)

六张示例表对应六个对象类型。六条关系中，四条通过数据验证，两条待复核。产品编号的范围为 101 至 105，产出记录编号的范围为 1 至 910。虽然每个产品编号都能匹配到同值的产出记录编号，二者却分别标识产品和产出记录，不能据此关联订单和生产批次。

从图谱进入“深度问数”，输入“按订单月份统计销售毛利率”，即可在未配置模型的情况下查看查询结果和 SQL。[模型配置与问数教程](docs/TUTORIAL-llm-build-qa.md)

## 主要功能

- **数据目录与本体构建。** 浏览表和字段，从数据库结构与取值推断对象关系。可引入业务文档和行业标准辅助建模，由业务人员复核候选关系、名称和定义。
- **指标与问数。** 定义指标的聚合、过滤条件与时间范围，编译并核验 SQL。问数时按所选本体检查取数范围、连接条件和重复计数风险，在答案中查看计算依据。
- **评审与维护。** 检查数据源变化，查看关系证据，记录人工判断，管理本体版本。可用同一组问题比较修改前后的查询结果。
- **标准与系统接入。** 导出 RDF、JSON-LD 等格式，通过 SPARQL 查询图谱。外部智能体可按授权发起构建、查询进度，或提交 SQL 获取执行前的检查结果，见 [在 Claude Code 里通过 MCP 使用 DataMind](docs/guides/mcp-claude-code.md)。MCP 服务已在 [Glama](https://glama.ai/mcp/servers/cosmoplat-opensource/cosmo-datamind) 收录，可在那里查看工具列表和质量评分。
- **领域应用。** 制造与能碳建模可选用领域技能。机器人示例从行为树 XML 和节点模型构建 OWL，根据任务生成候选行为树，供离线校验。

## 两种运行方式

本地模式可构建本体、浏览图谱、执行只读 SQL，并按内置模板查询结构匹配的数据。需要按其他业务问题生成 SQL 时，可在“引擎设置”中配置 OpenAI 兼容端点。也可通过 `DATAMIND_ENGINE_DIR` 接入兼容的上游本体引擎。[上游引擎配置](INSTALL.md#上游本体引擎可选) · [功能与接入文档](docs/guide/README.md)

## 软件入选与相关项目获奖

**2026 OSCAR“人工智能+软件”尖峰实践**入选项目为“COSMO DataMind：面向工业数据的本体智能体软件”，类别为“人工智能原生软件”，奖牌署名卡奥斯工业智能研究院（青岛）有限公司。

<a href="docs/img/awards/oscar_prize.jpeg"><img src="docs/img/awards/oscar_prize.jpeg" width="510" alt="COSMO DataMind 的 2026 OSCAR 尖峰实践奖牌，底座刻有中国信息通信研究院名称"></a>

卡奥斯工业智能研究院（青岛）有限公司参与的“面向高价值工业场景的智能体集群研发与应用”项目获 2026 年“数据要素×”大赛全国总决赛工业制造赛道二等奖。[获奖名单与现场照片](docs/awards/README.md)

<a name="测试"></a>

## 开发与许可

后端使用 Python 和 Flask，前端使用原生 JavaScript。欢迎提交 issue 和 PR，流程见[参与贡献](CONTRIBUTING.md)。提交代码前可用 `python scripts/check.py --suite unit` 执行单元测试、前端行为测试、HTTP 回归和静态检查。全库 Python 生产代码的语句与分支综合覆盖率须达到 99%。桌面和窄屏浏览器验收耗时较长，CI 中改为在 Actions 页手动触发（Run workflow），本地可单独运行。[开发与测试](docs/guide/README.md#开发与测试) · [系统架构](ARCHITECTURE.md) · [开发约定](specs/decisions/DR-066-ai-era-development-paradigms.md)

项目采用 Apache License 2.0。随仓分发的第三方组件及标准资源保留各自许可。[许可证](LICENSE) · [第三方署名](NOTICE) · [标准资源与许可](ontology/standards/README.md)
