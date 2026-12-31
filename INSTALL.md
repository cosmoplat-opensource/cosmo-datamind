# 安装部署

本文介绍安装、后台运行和反向代理配置。试用随仓数据库或生成六表示例，请从[项目首页](README.md)或[快速入门](QUICKSTART.md)开始。

## 环境要求

| 项 | 要求 | 说明 |
|---|---|---|
| Python | 3.10 及以上 | 版本要求见 `pyproject.toml` |
| 操作系统 | macOS / Linux | 未在 Windows 上验证 |
| 磁盘 | 按实际数据量预留 | 包括虚拟环境、上传库、构建产物和运行日志。运行界面测试还需下载浏览器。 |
| 可选 | playwright | 仅运行 UI 自动化测试时需要 |
| 网络 | 可选 | 安装依赖和访问远端数据库、模型等服务时需要网络。本地示例可离线运行。 |

`sqlite3` 命令行工具用于导入示例库,不是必需的;也可以直接使用已有的 SQLite 文件。

## 安装

```bash
git clone https://github.com/cosmoplat-opensource/cosmo-datamind.git
cd cosmo-datamind
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

`requirements.txt` 列出 Python 依赖，外部数据源还可能需要单独安装驱动:

| 档位 | 组件 | 缺失后果 |
|---|---|---|
| 核心 | flask、requests、gunicorn、sqlglot | 服务或生产 WSGI 入口无法启动 |
| 语义层 | rdflib、pyshacl、jsonschema | 影响 RDF 处理、SHACL 校验或机器人建模结果校验。缺少 pyshacl 时，系统会标明已跳过的校验 |
| 按需 | openpyxl、pymysql、psycopg2-binary | 仅在上传 xlsx、实连 MySQL/Doris/PostgreSQL 时需要 |
| 按需 | cryptography | 加密保存外部库的连接凭据;未安装时凭据以明文保存(仅属主可读)并告警 |
| 按需 | JDK 11+、Hive JDBC 驱动(standalone jar) | 仅在实连 Hive 或 Spark Thrift Server 时需要;设 `DATAMIND_HIVE_JDBC_CLASSPATH` 指向驱动,`java` 不在 PATH 时设 `DATAMIND_JAVA`。查询经 `drivers/HiveJdbcBridge.java` 执行,表清单只读 JDBC 元数据 |

字段血缘和指标口径核对依赖 SQL 解析结果。`requirements.txt` 固定了 sqlglot 的版本，其他依赖按需指定版本下限。开发和测试环境请使用固定直接依赖版本的 `requirements-dev.txt`。

## 配置

`python server.py` 和直接运行的 Gunicorn 从进程环境读取配置。本机后台脚本 `./start.sh` 还会读取仓库根目录的 `.env`。需要自定义时，可复制[常用配置示例](.env.example)。文件内的赋值覆盖同名环境变量，包括空值。命令行的 `--host` 和 `--port` 优先于文件。含空格或 `#` 的值要加引号，脚本不会展开 `$PWD` 等变量。

### 数据源与工作目录

以下路径均以仓库根目录为基准，也可使用绝对路径。**升级前请核对数据源。** 原先依赖仓库上一级目录中 `demo_metrics.db` 的部署，需显式设置 `DATAMIND_DB` 指向原库。曾按启动目录填写相对路径的部署，也需核对解析后的路径。

| 变量 | 作用 | 缺省行为 |
|---|---|---|
| `DATAMIND_DB` | 只读 SQLite 数据源 | 默认使用 `examples/demo_metrics.db`。显式指定的库不可读时，后台脚本拒绝启动，前台服务的数据库检查接口报告错误 |
| `DATAMIND_SAMPLE_LANG` | 内置示例数据的语言，`zh` 或 `en` | 默认 `zh`。只在使用随附示例库时生效 |
| `DATAMIND_EVAL_SET` | 问数评测使用的自有题集文件 | 示例库使用自带题集，其他库使用在评测页添加的题，没有时按表生成计数题 |
| `DATAMIND_QA_TERMS` | 记录没答成的提问里本体没有的词，只存词不存问题 | 默认开启；设为 `0` 关闭 |
| `DATAMIND_WORKDIR` | 保存本体、上传库、引擎配置和审计记录 | 默认使用 `workdir`。正式部署建议设置独立的可写目录 |
| `DATAMIND_OUTPUTS_DIR` | 成果库目录 | 默认使用 `../outputs` |
| `DATAMIND_ROBOTICS_ENABLED` | 机器人构建与应用功能开关 | 默认开启；设为 `0` 或 `false` 可关闭，修改后重启服务 |

### 接入模型服务（可选）

| 变量 | 说明 |
|---|---|
| `DATAMIND_LLM_BASE` | OpenAI 兼容端点的接口前缀，不含 `/chat/completions` |
| `DATAMIND_LLM_KEY` | API Key |
| `DATAMIND_LLM_MODEL` | 模型名 |
| `CLAW_DRIVER` | 设为 `openai` 表示优先使用上述端点 |
| `DATAMIND_LLM_TIMEOUT` | 生成 SQL 计划的请求超时，默认 180 秒，最低 10 秒 |
| `DATAMIND_LLM_MAX_TOKENS` | 单次回复上限，默认 16384 |

六表示例的本体构建和月度毛利率查询可离线执行。需要模型生成分析计划时，为 OpenAI 兼容驱动提供端点地址和密钥，建议同时指定账号可用的模型名。界面操作见[模型配置与问数核对](docs/TUTORIAL-llm-build-qa.md)。

仅凭返回字数无法判断超时或截断。请求超时需核对响应时间和超时设置。服务返回 `finish_reason=length` 时，再检查回复上限和模型限制。

### 服务参数

| 变量 | 默认 | 说明 |
|---|---|---|
| `DATAMIND_HOST` | `127.0.0.1` | 本机后台脚本只接受 `127.0.0.1` 或 `localhost` |
| `DATAMIND_PORT` | `8092` | 监听端口，取值为 1 至 65535 |
| `DATAMIND_ENGINE_DIR` | 上一级目录的 `ontology-engine` | 上游本体引擎目录,可选,见下文 |

## 启动

前台开发和本机后台部署任选一种。同一端口只能由一个服务监听。

```bash
python server.py           # 前台开发
```

本机后台脚本使用仓库内的 `.venv`，Gunicorn 日志位于 `.deploy/`。

```bash
./start.sh
./status.sh
```

修改配置后运行 `.venv/bin/python scripts/service.py restart`。如果初次启动时指定了 `--port` 或 `--env-file`，重启时请传入相同参数。停止服务用 `./stop.sh`。

## 用 Docker 运行

镜像默认打开随仓提供的制造运营示例库。可以直接拉取已发布的镜像（amd64 与 arm64）：

```bash
docker run --rm --pull always -p 127.0.0.1:8092:8092 ghcr.io/cosmoplat-opensource/cosmo-datamind:latest
```

固定版本时把 `latest` 换成版本号，如 `1.2.7`。从源码构建时，请在干净的克隆目录中执行，以免把本机 `workdir/` 中的运行数据打进镜像：

```bash
docker build -t cosmo-datamind .
docker run --rm -p 127.0.0.1:8092:8092 cosmo-datamind
```

- 需要在重建容器后保留本体、上传的表和审计记录时，用仓库根目录的 `docker-compose.yml`：`docker compose up -d`，工作目录保存在卷 `datamind-workdir` 中，升级用 `docker compose pull && docker compose up -d`。
- 需要英文示例数据时加 `-e DATAMIND_SAMPLE_LANG=en`（1.2.1 起）。英文示例与中文示例行数和数值相同，存放在工作目录的 `sample_en/`，两种语言的修改互不影响。换用自己的库时不生效。
- 换用自己的 SQLite 库时，挂载文件并设置 `DATAMIND_DB`，例如 `-v /path/to/data.db:/data/data.db:ro -e DATAMIND_DB=/data/data.db`。
- 配置模型端点、外部数据库等，用 `-e` 或 `--env-file` 传入与 `.env.example` 相同的变量。不要把 `.env` 复制进镜像。
- 容器内监听所有网卡，访问范围由 `-p` 的映射地址决定。服务只接受 `localhost` 与 `127.0.0.1` 作为 Host；用其他域名访问时，设置 `DATAMIND_TRUSTED_HOSTS` 或 `DATAMIND_PUBLIC_ORIGIN`，并按下文“生产部署”配置身份认证和 TLS。
- 托管演示需要被外站页面嵌入时（如 Hugging Face Spaces），设置 `DATAMIND_FRAME_ANCESTORS=https://huggingface.co`；模板见 `deploy/huggingface/`。
- 推送 `v` 开头的标签后，CI 会把镜像发布到 `ghcr.io/cosmoplat-opensource/cosmo-datamind`，标签为版本号、主次版本号和 `latest`。

## 部署后自检

```bash
curl -s http://127.0.0.1:8092/api/db/check
curl -s http://127.0.0.1:8092/api/overview
curl -s http://127.0.0.1:8092/api/ont/runtimes
```

先核对 `db` 和 `tables`。随仓制造运营示例库有 108 张业务表。再查看本体规模及运行时状态。`current_ready` 仅表示当前驱动已注册。如需验证模型地址、密钥和访问权限，请在“引擎设置”中点击“测试连接”。

### 隔离回归测试

从 Git 工作区执行下列命令。检查脚本从当前提交读取示例文件，在临时目录启动独立服务。测试会改动本体、技能等记录，避免将测试脚本直接指向日常使用的服务。

```bash
python -m pip install -r requirements-dev.txt -r requirements-ui.txt
python scripts/check.py --suite integration
python -m playwright install chromium firefox webkit
python scripts/check.py --suite ui
```

若设置了 `PLAYWRIGHT_BROWSERS_PATH`，安装和运行时应指向同一目录。需要使用指定版本的本机浏览器时，可设置 `DATAMIND_BROWSER_EXECUTABLE` 为其可执行文件的完整路径。

`test_all.py` 源码中设有 547 个集成检查点。运行时按数据和可用组件选择分支，实测通过数与跳过数见 `.check-results/` 中的日志。单独执行客户端脚本时，`DATAMIND_URL` 可指定目标服务。请确保测试进程与服务使用同一份示例库和工作目录。

## 生产部署

内置 Flask 开发服务器仅供本地使用。生产环境使用仓库内的专用 WSGI 入口和受测配置：

```bash
gunicorn -c gunicorn.conf.py wsgi:application
```

`gunicorn.conf.py` 固定 `workers=1`：应用含进程内状态（问数缓存、运行时实例、作业表、写锁），
多 worker 会导致状态不一致。`gthread` 以默认 8 个有界线程提供并发；API 数据源若指向本服务
自身，单线程同步 worker 会等待自己而超时。长构建与 SSE 的 worker 超时默认为 1800 秒，可通过
`DATAMIND_GUNICORN_THREADS` 与 `DATAMIND_GUNICORN_TIMEOUT` 在受限范围内调整。
若需横向扩展,应在反向代理层做会话保持,或将状态外置——后者尚未实现。

`DATAMIND_GUNICORN_MAX_REQUESTS` 默认为 `0`，即不按请求数回收 worker。构建、评测等后台任务
运行在 worker 进程内，worker 被回收时这些任务会立刻中断；只有确认没有长任务在跑的部署才
应设为正数（例如 `5000`，配合 `DATAMIND_GUNICORN_MAX_REQUESTS_JITTER`）。

`DATAMIND_HOST` 为 IPv6 地址时可直接写 `::1`，配置会自动补上方括号。监听地址不是本机
（如 `0.0.0.0`）时，Gunicorn 启动日志会给出一条警告：本服务的接口没有身份认证，必须放在
带身份认证的反向代理之后。

Nginx 示例见 [`deploy/nginx/cosmo-datamind.conf`](deploy/nginx/cosmo-datamind.conf)：它把 Gunicorn
留在 `127.0.0.1:8092`，保留原始 Host/转发头，关闭代理缓冲以支持 SSE，并把上传上限对齐为
25 MiB。模板不包含证书和认证配置；上线前必须补上 TLS 和身份认证。**本服务自身不含用户
体系**,请勿在无鉴权的情况下暴露到公网,详见 [SECURITY.md](SECURITY.md)。

## 上游本体引擎（可选）

一个独立的外部组件,提供多智能体运行时抽象(`engine/agent_runtime.py`)与
会话式构建技能(`web/skills_seed/`)。**不随本仓发布。**

```bash
export DATAMIND_ENGINE_DIR=/path/to/ontology-engine
```

接入后可以使用会话式本体构建、上游引擎自带的构建技能,以及 `hermes`、`claude-code`、`openclaw` 等运行时。

不配置上游引擎时，仍可用仓库内置的 OpenAI 兼容驱动调用模型，也可在本地从数据构建本体。可在 `/api/ont/runtimes` 查看运行时状态。

### 关于 OpenClaw

系统调用的是本机已安装的 `openclaw` 命令行,会话文件保存在 `~/.openclaw/` 下。
OpenClaw 连接哪个网关（`wss://…` 与 Token）在 OpenClaw 客户端内配置,
本服务不直接连接网关。配置顺序:先在 OpenClaw 里确认网关可用,
再设置 `DATAMIND_ENGINE_DIR` 与 `CLAW_DRIVER=openclaw`。

## 数据与产物的存放位置

| 路径 | 内容 | 是否可删 |
|---|---|---|
| `workdir/*.json` | 本体 IR、编辑日志、动作记录、评测结果 | 删除即丢失构建成果 |
| `workdir/uploads.db` | 上传文件解析后的表 | 可删,重新上传即可 |
| `.deploy/access.log`、`.deploy/error.log` | `./start.sh` 启动的 Gunicorn 的日志 | 可删 |
| `workdir/qa_skills.json` | 保存的问数技能 | 可删,已保存的 SQL 不再复用 |

数据源(`DATAMIND_DB`)以只读方式打开,系统不会写入其中。

标准格式导出(TTL / JSON-LD / RDF-XML)直接返回给浏览器下载,不在服务端保存。

## 升级

先检查 `git status`，停止本机服务，备份工作目录和本地配置。仓库跟踪了 `workdir/` 下的部分示例文件，若修改过这些文件，应在更新前保存改动。更新前请一并核对上文的数据源路径。

```bash
git pull --ff-only
.venv/bin/python -m pip install -r requirements.txt
./start.sh
./status.sh
```

## 常见问题

**端口被占用**。用 `lsof -i :8092` 查出占用进程，或修改 `DATAMIND_PORT`。

**数据库检查失败**。核对 `DATAMIND_DB` 指向的文件、读取权限和 SQLite 格式。后台服务已运行时，`./status.sh` 可查看启动时配置的路径。

**`current_ready` 为 false**。检查响应中的 `hint`。使用 OpenAI 兼容端点时，需同时提供 `DATAMIND_LLM_BASE` 和 `DATAMIND_LLM_KEY`。接口前缀以服务方文档为准，省略 `/chat/completions`。

**页面内容与刚做的修改不一致**。页面每 60 秒检查一次版本，发现服务端文件已更新时提示刷新。
长时间打开的标签页请手动刷新。
