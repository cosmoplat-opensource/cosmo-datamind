# DR-259 · server.py 的路由按功能拆成独立文件

状态：proposed。日期：2026-12-31。
实现交付状态：implemented。

关联：[DR-258](DR-258-ui-page-scripts.md)，验收见 [SERVER-SPLIT-01](../acceptance.json)。

## 上下文

- `server.py` 近 1.5 万行，技能管理、数据连接、评测等互不相关的功能写在一起。
- 动作、指标、引擎设置等功能此前已经拆成 `bp_*.py`，做法可以沿用。

## 决定

1. 一次拆一个功能，放进 `bp_<功能>.py`。接口路径、参数、返回内容和错误码不变。
2. 新文件不导入 `server`。它需要的函数由 `server.py` 通过 `configure_<功能>()` 传入；`server.py` 里会在启动过程中被替换的函数，用 lambda 传入，调用时再取。
3. 只搬移代码，不在同一个改动里修改行为。拆分前后用相同的请求序列比较路由表和返回内容。
4. 拆出的文件加入类型检查和路由层覆盖率统计。
5. 函数搬到独立文件后，调用方直接导入；只有仍在 `server.py` 里的函数才由它传入。
6. `server.py` 只保留问数、请求检查和启动。问数流程另行处理。

## 已拆出

| 功能 | 文件 |
| --- | --- |
| 构建技能的查看、改写、删除、恢复、上传和对比 | `bp_skills.py` |
| 问数评测的题集、分组对照、判分和成绩 | `bp_eval.py` |
| 数据源的登记、抽样、移除、表清单、预览和 API 取数 | `bp_connections.py` |
| 连接清单、凭据和外部库只读查询 | `srv_connections.py` |
| API 数据源的地址核对与请求 | `srv_fetch.py` |
| 状态文件读写、错误文字、SQL 标识符 | `srv_state.py` |
| 本体构建接口：已建图谱、范围预览、发起构建、作业查询与取消、验收检查 | `bp_build.py` |
| 构建资料接口：上传文件建表、删除资料、构建前检查、默认值和参照标准 | `bp_build_inputs.py` |
| 数据与图谱总览接口：总览、数据表、图谱清单和图谱内容 | `bp_catalog.py` |
| 指标查看接口：指标清单、血缘和直接计算 | `bp_metric_view.py` |
| 本体注释接口：补全定义、重新接地、成熟度、元数据和重建 | `bp_ontology_annotate.py` |
| 本体对话接口：会话记录、智能体选择和流式回答 | `bp_ontology_chat.py` |
| 本体检查接口：结构漂移、规则、健康度、兼容性、模块划分、验收问题、使用情况、审计和完备度 | `bp_ontology_check.py` |
| 本体修改接口：审阅、应用修改、撤销和修改记录 | `bp_ontology_edit.py` |
| 本体副本接口：生成、另存、查看、删除和按格式导出 | `bp_ontology_forge.py` |
| 对象与关系的详情接口 | `bp_ontology_view.py` |
| 页面与静态文件 | `bp_pages.py` |
| 本体发布状态与构建记录接口 | `bp_release.py` |
| SPARQL 查询：在有时限的子进程里对导出的图谱执行只读查询 | `bp_sparql.py` |
| 术语、质量、路由清单和系统信息接口 | `bp_system.py` |
| 图表与看板接口 | `bp_viz.py` |
| 构建取证：读取上传的文档、代码与指标定义，汇总库表结构 | `build_evidence.py` |
| 按 SHACL 约束检查导出的本体 | `ontology_shacl.py` |
| 本体图谱导出为 Turtle：OWL 类与属性、SHACL 约束和 BFO/IOF 对齐 | `ontology_turtle.py` |
| 构建作业的登记、执行、落盘和续看 | `srv_build_jobs.py` |
| 构建中调用大模型的步骤：意图、对象与关系提议、语义复审、命名、业务概念和摘要 | `srv_build_proposals.py` |
| 图谱的人工修改：修改记录、按名称查找对象与关系、逐条应用和重放 | `srv_graph_edits.py` |
| 把图谱转成页面与导出用的节点和边 | `graph_view.py` |
| 图谱文件的读取：编号校验、原始快照与有效版本 | `srv_graph_store.py` |

## 后果

- Flask 的端点名多了 blueprint 前缀。按端点名判断的代码需要一并核对，本次拆出的接口没有这种用法。
- 同一个名字可能被几个模块导入。测试替换时用 `tests/patching.py` 的 `patch_everywhere`，把各处一起换掉。
