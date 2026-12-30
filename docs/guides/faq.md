# 常见问题

[English](faq.en.md)

## 试用

**必须配置大模型吗？**
不必。不配置模型时可以构建本体、浏览图谱、执行只读 SQL，命中内置模板或已登记指标的问题照样能答，示例库上的毛利率查询就是这样答出来的。要按其他问题生成 SQL 时，再在“引擎设置”里配置 OpenAI 兼容端点，见[模型配置与问数教程](../TUTORIAL-llm-build-qa.md)。

**最快怎么试？**
装了 Docker 的话：`docker run --rm --pull always -p 127.0.0.1:8092:8092 ghcr.io/cosmoplat-opensource/cosmo-datamind:latest`，然后打开 http://127.0.0.1:8092 。镜像自带 108 张表的合成制造数据库。没有 Docker 时，可以[在 GitHub Codespaces 里打开](https://codespaces.new/cosmoplat-opensource/cosmo-datamind?quickstart=1)，不用在本机安装；也可以在智能体里试：接入 MCP 服务 `uvx cosmo-datamind-mcp`，没有运行工作台时它用同一套示例数据回答，见[在各个 MCP 客户端里接入 DataMind](mcp-clients.md)。想让构建结果在重建容器后还在，用仓库里的 `docker-compose.yml`：`docker compose up -d`。

**Windows 能用吗？**
没有在 Windows 上验证过源码运行，建议用 Docker Desktop 运行镜像。

## 数据

**能接哪些数据库？**
SQLite（默认，示例库就是 SQLite）、MySQL 和 Doris、PostgreSQL；装好 JDK 和 Hive JDBC 驱动后也能连 Hive 和 Spark Thrift Server，见[安装部署](../../INSTALL.md)。CSV、TSV 和 Excel 文件可以在界面上传，解析成表后使用（Excel 从 1.2.8 起），见[用 Excel 或 CSV 表格提问](excel-csv.md)。

**外部库的问数结果是全量数据吗？**
不一定。MySQL、Doris 和 PostgreSQL 要先只读抽样到本地，构建和问数都在这份本地数据上进行：不超过 5 万行的表全部取回，更大的表只取最新 2 万行。用到没有取全的表时，答案开头会注明「基于部分数据」以及本地和源库的大致行数，这时的合计、计数和排名不代表全量。表之间的关系也在这份本地数据上验证：涉及没有取全的表时，除源库声明了外键的以外，关系只作为候选，需要人工在源库核对后确认。旧版本生成的抽样库请重新抽样，并重新构建本体。

只从一个 PostgreSQL 连接抽样时，可以在“本体构建”页的抽样数据源上点“开启全表查询”。之后，用到没有取全的表时，系统先在本地检查查询，再到源库全表上执行，并用源库的结果作答；构建时，抽样上成立的关系也会到源库全表核对。查询只读，每条最多 15 秒，会给源库增加负担，所以默认关闭。写法不能保证在两种数据库里含义相同的查询、指标取数和按月汇总，仍用本地数据并注明基于部分数据。

**会改我的数据吗？**
不会。数据源以只读方式打开，问数执行的是只读 SQL。本体、上传的表、审计记录等写在工作目录（默认 `workdir/`）里。

**在 Docker 里怎么换成自己的 SQLite 库？**
挂载文件并设置 `DATAMIND_DB`：`-v /path/to/data.db:/data/data.db:ro -e DATAMIND_DB=/data/data.db`。用 `docker-compose.yml` 时，按文件里的注释取消挂载那一行。完整步骤见[接上自己的数据库](own-database.md)。

**构建的本体存在哪里，升级会丢吗？**
存在工作目录里。源码运行时升级前先备份 `workdir/`，步骤见[安装部署的“升级”](../../INSTALL.md#升级)。用 `docker-compose.yml` 时工作目录在卷 `datamind-workdir` 里，`docker compose pull && docker compose up -d` 升级不会丢。直接 `docker run --rm` 的容器删掉后数据随之消失。

## 部署

**能直接开放给同事用吗？**
工作台没有内置登录。对其他用户开放前，要放在配置了身份认证和 TLS 的反向代理后面，见[安装部署的“生产部署”](../../INSTALL.md#生产部署)和[安全说明](../../SECURITY.md)。

**用 IP 或域名访问时请求被拒**
服务默认只接受 `localhost` 和 `127.0.0.1` 作为 Host。用其他主机名访问时，设置 `DATAMIND_TRUSTED_HOSTS`，经反向代理对外时设置 `DATAMIND_PUBLIC_ORIGIN`。

**端口 8092 被占用**
用 `lsof -i :8092` 查出占用的进程，或用 `DATAMIND_PORT` 换端口；Docker 里改 `-p` 左边的端口即可。

**配了模型，`current_ready` 仍是 false**
看响应里的 `hint`。OpenAI 兼容端点需要同时提供 `DATAMIND_LLM_BASE` 和 `DATAMIND_LLM_KEY`，接口前缀以服务方文档为准，不含 `/chat/completions`。

**页面内容和刚做的修改对不上**
页面每 60 秒检查一次版本，发现服务端更新时提示刷新。长时间打开的标签页请手动刷新。

## 智能体（MCP）

**怎么接到 Claude Code、Cursor、VS Code 等客户端？**
见[在各个 MCP 客户端里接入 DataMind](mcp-clients.md)。

**工具返回 `DataMind 服务不可达`**
工作台没有启动，或 `DATAMIND_URL` 写错了。

**智能体能批准动作、认证指标吗？**
不能。MCP 工具只能提议和读取。关系的认证、指标的认定和动作的审批只来自可重放的数据证据或界面上的人，高风险动作进入人工审批队列。

## 参与

**想贡献代码从哪里开始？**
从标了 [good first issue](https://github.com/cosmoplat-opensource/cosmo-datamind/issues?q=is%3Aissue%20state%3Aopen%20label%3A%22good%20first%20issue%22) 的 issue 开始，提交流程见[参与贡献](../../CONTRIBUTING.md)。问题和建议请提 [GitHub issue](https://github.com/cosmoplat-opensource/cosmo-datamind/issues)。
