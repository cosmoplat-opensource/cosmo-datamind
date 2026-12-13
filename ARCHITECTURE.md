# COSMO DataMind 系统架构

[设计决策与迭代记录](specs/map.md)按编号列出各模块的设计依据。[开发与测试](docs/guide/README.md#开发与测试)说明如何在隔离环境中运行检查。

## 1. 分层与职责

| 层次 | 实现 | 职责 |
| --- | --- | --- |
| 工作台 | `ui/index.html`、`ui/modules/`、`ui/styles/` | 页面导航、数据源选择、图谱交互和图表展示。业务对象图使用 G6，机器人交互图使用 SVG，问数图表使用 ECharts。 |
| HTTP 服务 | `server.py`、`bp_*.py`、`asset_lifecycle.py` | Flask 应用和蓝图提供 207 个路由声明。开发环境默认使用 8092 端口，生产入口为 `wsgi.py`。 |
| 共享服务 | `srv_context.py`、`srv_engine.py`、`srv_actions.py` | 管理工作目录、只读连接、运行时、模型配置和动作参数。 |
| 业务模块 | 本体构建、问数、数据治理、应用契约及领域模块 | 分别处理关系验证、取数范围、指标口径、字段检查、版本兼容与动作执行条件。 |
| 存储 | SQLite、工作目录中的版本文件和运行记录 | 源数据通过只读连接访问。治理记录、本体编辑、应用运行状态分别保存，按数据源和版本关联。 |

路由数量按[源码检查](tests/meta/test_doc_consistency.py)统计。可访问的接口受部署配置和可选组件影响。

## 2. 核心数据流

### 2.1 本体构建

构建任务读取数据源、能力问题（CQ）、行业参照、选定的建模方法以及业务资料。选用本地标准时，`standard_assets` 读取固定版本的 RDF 或 XSD 文件并记录内容指纹。模型可提议对象、关系和连接键。语义复核发现的疑点进入人工评审。

`dao_core` 根据连接键、引用完整性、父键唯一性和命名依据核实关系。系统再按所选标准添加参照注释。选用 BFO 或 IOF 时，`ontology_grounding` 核对映射的标识符、定义域和值域。`build_quality` 检查图结构、关系证据、对象定义、标准映射和能力问题。参照模式下的缺项列入待审清单，违反强约束的项目会导致验收不通过。详见[构建流程](docs/pipelines/ontology_build.yaml)。

### 2.2 表间关系验证

声明外键需要检查是否存在找不到父记录的子键。缺少声明外键时，可根据键名、表名及实际取值提出候选。父键优先选取主键。复合键按列的组合检查唯一性和引用关系。自动搜索限定为 2 至 4 列，调用方可显式提供更宽的候选键。

销售订单和生产订单都可能使用 `order_id`。即使两列取值重叠，也要核对两端标识的业务对象和订单粒度。人工确认与数据验证分别记录。

### 2.3 问数和执行检查

问数请求先核对本体版本、数据源与所选表，再决定能否使用已有结果。查询计划可以来自已登记的计算规则、已保存查询、模型或内置模板。重用查询时仍需按本次请求核对 SQL。

`_checked_plan_sql` 校验单条只读查询、实际用表、连接条件和聚合风险，并核对业务域、指标口径、追溯依据与字段质量。查询执行后，结果记录区分规划候选和实际用表。毛利率等有明确计算定义的问法还需核实分母、字段和所问范围。详见[问数流程](docs/pipelines/deep_qa.yaml)。

### 2.4 字段治理与加工血缘

规则按来源库和字段登记。业务定义、技术口径、适用范围、审核记录和版本状态共同决定当前生效的规则。生成本体时，可将已发布的数据产品、指标和文档关联到对象，作为建模依据。业务关系、治理标注、加工血缘和规则约束分别展示。字段加工依赖用于追查输入及评估变更影响，不能据此推定业务对象之间可以直接联表。

### 2.5 模块清单

下表列出主要模块及相关设计记录。系统级编排位于 `server.py`，HTTP 接口分布在主应用和各蓝图中。

| 模块 | 职责 | DR |
|---|---|---|
| `sqlite_evidence.py` | 完整单列/元组集合的 SQL 聚合取证，记录匹配数、去重数与全表唯一性；调用者负责快照和超时 | DR-056 |
| `dao_core.py` | 关系验证的集中实现:重叠/唯一度/命名校验/角色键/方向测试/自适应 θ,三态 `classify` | DR-035…038 |
| `quick_build.py` | 只依据数据建本体,关系验证调用 `dao_core`(compat 规则) | DR-011/035 |
| `hallucination_eval.py` | 错误关系控制评测:在带标签的基准上计算精确率、召回率和错误关系漏出率(可选用模型评判) | DR-039 |
| `definition_eval.py` | 定义质量评分:属加种差/非循环/反例 + 参考重叠(LLM-judge 可选) | DR-040 |
| `build_quality.py` | 确定性验收检查：图结构 + verified 证据契约 + 定义 + 上层关系映射 + CQ，输出 pass/review/fail | DR-050 |
| `build_references.py` | 行业/本体标准目录、配置归一、提示片段、整图候选注释与参照/强约束质量报告 | DR-052 |
| `standard_assets.py` | 固定版本本地标准 RDF/XSD 的清单、离线解析、内容指纹与提示上下文；资产在 `ontology/standards/` | DR-052 |
| `ontology_grounding.py` | BFO/IOF 官方关系 IRI、定义域和值域检查；无法确认时保留本地对象属性 | DR-010/050 |
| `skill_registry.py` | 本仓/上游技能合并发现,列表/查看/执行/prompt 正文消费的单一注册表;`front_matter` 是技能元数据的唯一解析器(摘要只从 `---` 围栏内取) | DR-050/053 |
| `store.py` | JSON 持久化抽象:原子写/坏档恢复/schema 校验/迁移/每路径锁 | DR-044 |
| `ir_relational.py` | IR→关系型语义层投影(只读派生物;OWL 之外的消费出口,证据随行、状态不提升) | DR-049 |
| `srv_context.py` | 共享上下文:路径、`ro_connect`、`sql_is_readonly`、`_atomic_json`、写锁、`confine` 路径限定 | DR-043 |
| `database_scope.py` | 已登记 SQLite 来源解析、本体来源路径匹配；请求级数据库上下文由 server.py 管理 | DR-095 |
| `ir_shape.py` | IR 形状兼容规则集中定义:`rels`(links/relations 双形状)、`obj_names`(对象可指代名超集)与 `strip_cn_suffix/name_variants`(中文表名后缀剥离,指代延续/根因诊断/画像检索共用) | DR-035/055 |
| `key_links.py` | 按键名补提关系候选:跨轮连接已有对象、关联表、多态引用;只提候选,是否成立由数据验证决定 | DR-069 |
| `build_prep.py` | 构建前检查:数据源概况、建模规律识别(无外键/软删除/多态引用/审计列/分表)、资料覆盖与漂移、能源/碳排放参照建议、枢纽优先的分轮计划;只读不调模型 | DR-060 |
| `ext_sample.py` | 外部 MySQL/Doris 只读抽样到本地 SQLite:语句白名单 + 只读会话 + 超时;保留表/字段注释(`_dm_*`),多库合并加前缀 | DR-060 |
| `doc_chunks.py` | 长文证据分块与检索:按标题结构分块(带出处),先按本轮表名锚定、再按诉求 BM25 检索,受文档预算约束 | DR-059 |
| `content_quality.py` | 生成内容的确定性净化:信息载体误判纠正(ice 优先)与正例证据可定位性检查,只读不改写历史 | DR-052 |
| `srv_engine.py` | 引擎共享层:运行时缓存、引擎配置读写/应用、引擎回复语义 | DR-043/017 |
| `bp_governance.py`、`data_governance.py` | 字段标准、质量规则、版本审核与预警 | DR-195 |
| `governance_model.py`、`governance_reports.py`、`governance_worker.py` | 术语消歧、图谱标注、变更影响和定时复查 | DR-195 |
| `query_evidence.py` | 查询结构、字段血缘、指标适用范围与跨表追溯 | DR-195 |
| `monthly_metrics.py`、`sales_by_line.py` | 月度指标、产品线汇总及计算完整性判定 | DR-195 |
| `bp_engine.py` | 引擎设置 blueprint(5 路由;仅路由,共享态在 `srv_engine`) | DR-043 |
| `srv_actions.py` | 动作共享层:注册表/日志读取、参数 schema 校验 | DR-043/020 |
| `bp_actions.py` | 动作类型/发起/审批 blueprint(8 路由;目录函数由主应用注入) | DR-043/020 |
| `cq_check.py` | 验收问题(CQ)核验:本体能否回答业务问题;跨对象的关系路径是否连通 | DR-024/025 |
| `drift_check.py` | 概念漂移:本体与数据源是否仍然一致(表/列/主键/关系四类) | DR-025 |
| `intent_check.py` | 核对问题涉及的业务对象和 SQL 实际引用的表，识别对象遗漏和查询范围偏差 | DR-026 |
| `usage_stat.py` | 本体使用度埋点(只读旁路,不记录问句原文) | DR-026 |
| `rule_engine.py` | 业务规则 + 确定性推理,每条结论带 trace;冲突只报告,不自动裁定 | DR-028 |
| `health_check.py` | 图结构检查：悬空/自反/状态矛盾(阻断问题)+ 孤岛/枢纽/重复边(待复核信号) | DR-030 |
| `compat_check.py` | 向后兼容:结构 diff + **下游影响**(命中哪些规则/动作/技能) | DR-031 |
| `module_split.py` | 模块化建议(按领域连通分量 / 按数仓分层),只建议不落盘 | DR-031 |
| `openai_runtime.py` | OpenAI 兼容驱动(GLM/DeepSeek/Qwen/vLLM),空内容判失败不回传空串 | DR-029 |
| `mcp_action_server.py` | 对外 MCP:发起动作是唯一写工具,审批不开放;另有只读语义工具(概念检索/指标计算规则/按 certified 指标取数);协议版本按规范协商,工具带 `annotations` 行为提示 | DR-015/053/055 |
| `mcp_build_server.py` | 对外 MCP(构建):发起构建是唯一写工具,verified/asserted/certified 与删除不开放;start_build 立即返回作业 id,SSE 必须有 done 才算完成(DR-056 同规);验收复跑与人工审核队列只读 | DR-058/016 |
| `llm_json.py` | LLM 回复 JSON 抽取的集中定义:字符串感知配平扫描+最小修复(尾逗号/非有限值),本体提议形状契约与剔除计数 | DR-058 |
| `metric_contract.py` | **指标契约**:确定性编译 SQL、目录核对、只读执行、与参照比对;`verified` 只来自「可执行∧与参照一致」,`certified` 只能由人工确认 | DR-054 |
| `metric_mining.py` | 指标反解:历史 SQL / 指标定义表 / 已保存的 SQL / 参考基准 → 带来源的候选与参照;含 JOIN 不猜计算规则 | DR-054 |
| `metric_pipeline.py` | 反解→归一→核验→并入 IR 的编排;`readjudicate` 复用已存参照重跑 | DR-054 |
| `ontology_decision.py` | 工艺路线层与决策层:工艺路线、约束(硬/软、单位、目的、例外、依据)、点亮矩阵、审计;路线由验收检查按方向核验 | DR-117 |
| `qa_decision.py` | 问数使用决策层:约束与规则按锚定对象带入、未接入属性拦截、业务词解析、问题分型;判定、解释、追踪、异常汇总的确定性求解;推演(调用配置了执行器的动作);固定词表认不出时由模型在图谱声明的选项里选;依据卡 | DR-119/120/123 |
| `answer_record.py` | 答案的结果记录:结果编号、图谱与发布状态;数值匹配:文字说明里的数字到查询结果里找对应的数值,看符号、单位、所属行和列名,对不上的提示以表格为准 | DR-122、DR-128、DR-129 |
| `qa_query_status.py` | 查数结果的状态:取到数据、空、失败三种分开;空结果核对所读表的行数;每个结果给出实际取数截至的日期 | DR-130 |
| `sql_structure.py` | SELECT 语句的结构解析:按作用域取出表、别名、连接条件(含 USING / NATURAL JOIN)和聚合调用,供本体约束校验使用;只解析不求值,解析不了时由调用方退回正则做法 | DR-133 |
| `qa_eval_stats.py` | 问数评测的统一比对规则(结果集严格一致与列容忍两种口径)、按题配对的 95% 区间、候选上限统计 | DR-134 |
| `arithmetic_witness.py` | 算术见证:同一行里一列等于另外两列的和、差、积、商,逐行成立时记为证据;核验派生公式,问数时提示模型 | DR-135 |
| `header_parse.py` | 上传 CSV 的多级表头:识别 2~3 行表头并展开为一行列名;上层是期间时另给长表 | DR-135 |
| `data_grounding.py` | 名称不透明库的数据接地:取值画像、口径说明里的用语 → 列(数据核验)、按取值反查、按画像起候选名(理由须在数据里找到) | DR-136 |
| `feedback_replay.py` | 反馈的回放验证:反馈时保存答案的数据摘要,回放后比对数据是否一致 | DR-137 |
| `ontology_release.py` | 发布状态判定:已发布 / 草案 / 不可用于正式问数 | DR-115 |
| `bp_decision.py` | 工艺路线层与决策层 blueprint(9 路由:约束、路线、点亮矩阵、审计) | DR-117 |
| `bp_metrics.py` | 指标契约 blueprint(3 路由:契约/维度/人工确认计算规则/重跑核验);不提供直接置 verified 的途径 | DR-054 |
| `concept_profile.py` | 概念画像:对象的名称/定义/属性/强关系邻居/指标确定性聚合 + 可回放关键词检索(名称按 `ir_shape` 的中文表名后缀变体匹配) | DR-055 |
| `osi_export.py` | Apache Ossie(原 OSI)语义模型与本体 YAML 出口:形状按 `ontology/standards/ossie/` 快照的官方 schema,状态与证据走 `custom_extensions`;自带确定性发射器,`validate()` 用官方 schema 校验 | DR-055 |
| `bp_semantic.py` | 画像检索与 OSI 导出 blueprint(2 路由) | DR-055 |
| `translate_cn.py` | 术语中文化(离线词典,无网络依赖) | — |
| `action_ontology.py` | 把已登记的动作类型投影为本体 IR 中的节点;只表示系统里登记了这个动作及其对象/表绑定 | DR-015/050 |
| `build_cleaning.py` | 交叉复核与清洗规则的接入:构建后运行复核技能,问数时把清洗规则变成只读连接上的临时视图,不改源库 | DR-063 |
| `code_contracts.py` | 从上传的代码与文档读出连接契约和码表契约(SQL 的 JOIN ON、按字典编码取值等);只读,不执行代码 | DR-065 |
| `concept_hints.py` | 概念层线索:表族(多张表是同一概念)、类别子集(一张表装多种概念)、软删除与版本重复两类有效行规律;确定性识别 | DR-064 |
| `data_catalog.py` | 库内字段文档与名称—取值型数据目录的只读读取 | DR-093 |
| `declared_fk.py` | SQLite 声明外键的取证,模型构建与离线构建共用 | DR-093 |
| `workload_concepts.py` | 由业务问题提出概念、绑定和取数建议,并用可回放的数据检查核对;结果保持候选状态 | DR-093 |
| `relation_triage.py` | 候选关系分流:依据已记录的验证证据分为自动排除、暂缓和待审,待审项按证据强弱排序 | DR-073 |
| `ontology_domain.py` | 有效行规则的集中定义,验收与问数共用 `specs/models/valid_rows_rules.json` | DR-066 |
| `observability.py` | 构建与问数的结构化追踪和指标;问句、SQL 等敏感内容只记指纹 | DR-066 |
| `srv_hardening.py` | 开发服务器的慢速请求缓解:请求头时限、正文最低速率、并发上限 | DR-048 |

## 3. 接口和存储约定

| 关注点 | 统一点 | 位置 |
|---|---|---|
| 只读取数 | `ro_connect(path)` 按只读模式打开数据库，文件缺失时返回错误 | `srv_context.py` |
| 本体写入前检查 | `_open_writable(key)` 图谱必填(缺→400,不默认 demo)+ → (ir, wp, err) | server.py,enrich/reground/maturity 共用 |
| 原子写 | `_atomic_json` + `_WRITE_LOCK` 串行化 | 使用该函数的 JSON 文件 |
| 路径校验 | `_bad_gkey` / `_ir_write_path`(拒绝只读源与路径穿越) | 全部图谱键入口 |
| 上层关系映射 | `ontology_grounding.normalize`(官方 IRI + 定义域/值域检查) | `ontology_grounding.py` |
| 构建参照配置 | `build_references.normalize/apply_profile/evaluate`；显式 none 不回填 BFO/IOF | `build_references.py` |
| 本地标准资产 | `standard_assets.status/prompt_context/trace`；只读清单文件，不跟随 import 联网 | `standard_assets.py`, `ontology/standards/` |
| kind→上层类别 | `KIND_DEFAULTS`(含 ice=InformationContentEntity) | `ontology_grounding.py` |
| 数据源连接 | `build_connect` 按 path/dsn 幂等登记,避免重复登记 | server.py |
| 数据库切换 | `X-DataMind-Source` 解析注册来源；本体按物理来源匹配；统计缓存和来源相关记录分开；前端 `database-scope.js` 管理选择、请求与草稿 | DR-095 |
| 图谱选择器 | `graphOptions(gs,label)` 分组 optgroup(精选/场景/构建) | ui,图谱/工作台/元数据覆盖三处共用 |
| 指标状态呈现 | `MST{状态→[tag 类,中文]}` + `mstTag()`,指标中心/计算规则卡/即时问数共用;人工操作只有业务确认/停用/撤回 | ui,DR-054 |
| 前端 kind 规范 | `KIND{c,n}` 颜色+中文,全站图例/配色/标签引用 | ui,`KCOL/KNM` |
| 关系状态边样式 | `EST{c,w,d,n}` 集中定义(G6 图谱 + 锚定子图 SVG 共用),`estDash()` 转 SVG 虚线 | ui,两处共用一套配色 |
| 前端助手 | `$`/`esc`/`jsAttr`/`J` 显式挂 window | ui,防内联处理器作用域隐患 |
| 嵌入页高度 | 全局 `iframe{height:70vh}` 默认 + 内联 `calc(100vh-178px)` 为准(去 `!important` 覆盖) | ui,3 处嵌入页 |
| 数据格子显示 | `cell(v)` 去浮点表示噪声(6 处预览/结果共用) | ui,显示层不改原始/导出 |
| 技能元数据 | `skill_registry.front_matter` 只认 `---` 围栏内标量键;列表/覆盖件/保存软校验共用一份判定 | `skill_registry.py`,取代此前三处不一致的正则 |
| 读缓存失效 | `_stat_sig(*paths)` 文件指纹(mtime_ns+size,缺文件记 `(p,0,-1)`);不用 TTL,改完即刻生效 | server.py,`/api/graphs` 与表清单 |
| 前端文本 | 使用 `innerHTML` 时，通过 `esc()` 转义用户输入和模型输出(DR-006) | 全站 |

## 4. 数据访问与部署

- 开发服务限制并发数、请求头读取时间和正文读取速率。生产部署采用 Gunicorn，可由 Nginx 设置连接和请求超时。部署参数见[安装部署](INSTALL.md#生产部署)。
- 对源库的查询使用只读连接。系统在执行前校验语句类型和读表范围，对图谱写入使用独立路径校验和写锁。
- 应用级请求检查覆盖各蓝图。图谱编辑、动作调用和外部连接分别检查目标、参数及配置。SPARQL 查询限制外部数据访问。
- 单机工作台默认面向单用户。部署到共享环境前，应按[安全说明](SECURITY.md)配置访问控制并保护工作目录中的凭据。

## 5. 测试与验收检查

| 检查 | 命令 | 核对内容 |
| --- | --- | --- |
| 单元与前端行为 | `python scripts/check.py --suite unit` | Python 测试、前端行为、类型、静态检查及语句和分支覆盖率。 |
| HTTP 集成 | `python scripts/check.py --suite integration` | 在临时环境启动服务，运行接口检查和十轮变序回归。 |
| 浏览器 | `python scripts/check.py --suite ui` | 使用 Playwright 操作工作台，检查桌面与窄屏下的交互、状态恢复和结果展示。 |

`test_all.py` 共设 546 个集成检查点，包括 540 处直接检查和 6 处依赖上游本体引擎的检查。计数时排除函数定义和 `chk_engine()` 内部对 `chk()` 的调用。实际执行次数受分支、可选运行时和数据影响。报告分别列出通过、失败和条件跳过的项目。比如缺少上游引擎时，相关编辑操作、引擎配置和上游本体可用性检查会列为条件跳过。

覆盖率按实际执行的代码统计。全仓、核心模块、路由层和字段治理模块有各自的范围。图谱的元数据覆盖率另行统计，反映定义、反例和标准映射等信息是否登记。RDF 解析与 SHACL 校验也各有独立结果。仓库未内置 OWL DL 推理器。

## 6. 已知限制

- 本体约束检查结合本地 SELECT 解析器、SQLGlot 和 SQLite 读表记录。局部语法分析失败时会记录 `qa.sql_parse_fallback`。无法确定范围或缺少必需证据的查询可能被拒绝。
- 字段血缘限于可解析且已登记的查询。业务含义、跨系统映射和未登记的加工步骤需要另行核实。
- 语义复核需要可用的模型服务。未执行的复核不能计入验证通过项。
- 外部数据库联调依赖相应驱动、连接和授权。[外部数据库测试](tests/field/README.md)与本地 SQLite 回归分开运行。

## 7. 复核与复现

运行 `python scripts/check.py --suite all` 可在临时目录中启动隔离服务并保存各项日志和退出码。复核时应同时记录代码版本、依赖、数据源和选用的运行时。

- 关系验证检查完整取值范围。声明的复合外键按约束顺序验证，存在孤立子键时保留为候选。
- 指标主查询和参照查询使用同一只读快照，按分组维度核对结果。新验证结果可以改变原有机器验证状态，人工确认单独保留。
- 构建事件流以完成事件确认结果。连接中断后，可按作业标识查询服务端状态。
