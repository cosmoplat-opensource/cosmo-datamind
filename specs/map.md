# COSMO DataMind 设计与验收索引

本文按编号列出设计决策（DR）、迭代记录（IR）和验收依据。早期记录中的页面名称、模型配置和测试结果只适用于当时的版本。当前功能与验证方法见[项目首页](../README.md)、[系统架构](../ARCHITECTURE.md)和[开发与测试](../docs/guide/README.md#开发与测试)。

## 系统范围

工作台根据数据库结构、字段取值和业务资料构建本体，提供关系复核、指标查询和字段质量检查。源库通过只读连接访问。未配置相应解析器时，二进制附件只登记来源。

上游本体引擎是可选组件，通过 `DATAMIND_ENGINE_DIR` 指定。引擎与本仓库分别维护设计记录，引用时应注明所属项目。

## 数据治理与取数口径

[字段标准、质量检查和血缘](../docs/guides/field-governance.md)覆盖问数、动作和建模时的适用范围。路由总数为 235，历史版本的计数见下文。

[DR-197 本体术语与关系复核](decisions/DR-197-ontology-terminology.md) ／ [IR-058 验收与复现](iterations/IR-058-ontology-terminology.md)

[DR-196 本体版本与指标复算](decisions/DR-196-ontology-contracts.md) ／ [IR-057 验收与复现](iterations/IR-057-ontology-contracts.md)

[DR-195 字段治理及关系分类](decisions/DR-195-field-governance.md) ／ [IR-056 验收与复现](iterations/IR-056-field-governance.md)

## 机器人构建与应用交互

[DR-172](decisions/DR-172-application-guidance-and-return-navigation.md) 与 [IR-033](iterations/IR-033-application-guidance-and-return-navigation.md)：应用检查提示、统一完善入口、浏览器后退与操作恢复。AGN-01～AGN-04。

[DR-171](decisions/DR-171-robotics-workflow-continuity.md) 与 [IR-032](iterations/IR-032-robotics-workflow-continuity.md)：任务检查入口、集中知识确认、紧凑设计画布、完成导航与自动执行适配。RUX-01～RUX-06。

## 测试执行与隔离

[DR-168 · 独立测试数据与有界并行验证](decisions/DR-168-isolated-test-seeds-and-bounded-parallel-checks.md)：复用真实构建准备产物，保存和读取仍完整校验；独立资产与运行身份；有界进程及完整覆盖率汇总。PERF-T01～T04。

## 开发约定(DR-066)
- 需求 → 测试映射 `specs/acceptance.json`;有效行规则 `specs/models/valid_rows_rules.json`;场景回归基准 `tests/scenarios`(`scripts/scenario_bench.py`);构建步骤说明 `docs/pipelines/ontology_build.yaml`。

## 关键契约
- **数据执行**:侧栏选择已登记的 SQLite 来源，总览、目录、问数、指标与可视化沿用该来源；SQL 和可视化可显式覆盖。`DATAMIND_DB` 为默认库。防写由 `mode=ro`、`sql_is_readonly` 与单句执行共同实现。SPARQL 在当前本体的本地 rdflib RDF 图(IR→Turtle)执行。见 DR-001、DR-095。
- **建模算法**:行业/本体标准（均可不选，参照或强约束）+ CQ/技能正文 → LLM 提议对象、事件、关系和候选键 → 数据验证(取值重叠≥60%∧父键唯一∧命名有据∧方向正确→verified,其余保留 candidate)→ 所选参照的候选注释/缺口检查 → 图结构/证据/定义/CQ 验收；LLM 离线时由 quick_build 使用同一后处理和验收规则。见 [DR-002](decisions/DR-002-multimodal-llm-anti-hallucination-build.md)、[DR-050](decisions/DR-050-executable-ontology-build-gate.md) 与 [DR-052](decisions/DR-052-build-industry-and-standard-references.md)。
- **引擎**:运行时经 `agent_runtime`(CLAW_DRIVER 选 hermes/claude-code/openclaw),多引擎依次降级;**对外统一中性名**(智能引擎/备选/经典),不暴露底层库名,见 [DR-003](decisions/DR-003-runtime-neutral-naming.md)。
- **深度问数**:SSE 流式执行记录 + 渐进出图,缓存键含上传指纹,离线时降级为模板,见 [DR-004](decisions/DR-004-deep-qa-sse.md)。
- **前端**:对齐 iiot-platform/design-system 设计 token(#4A5FF3/#409EFF、圆角 4px、PingFang);**工业级去 emoji**(accent bar + 单色 SVG + 状态点),见 [DR-005](decisions/DR-005-frontend-design-system.md)。
- **安全**:只读 SQL、全局 CSRF 校验、图谱键路径穿越校验、命令白名单、SPARQL 禁 SERVICE/FROM 外链,见 [DR-006](decisions/DR-006-security-model.md)。
- **寻址**:18 个子页经 `#<page>` hash 直接寻址 + 深链,见 [DR-007](decisions/DR-007-url-hash-routing.md)。

## 机器人交互式本体图谱

当前仅接入机器人本体的设计阶段可视化与固定版本浏览。数据本体主图、构建结果预览、问数高亮、证据状态、详情和评审维持现有实现，不安排后续自动接入。

- [DR-166 · 机器人交互式本体图谱与构建可视化](decisions/DR-166-interactive-ontology-graph-visualization.md)：方案已采纳；2026-11-19 范围和命名修订实现交付状态：delivered。
- [IR-031 · 机器人交互式本体图谱与构建可视化](iterations/IR-031-robotics-interactive-ontology-graph-visualization.md)：delivered。2026-11-17 的原交付记录覆盖 17 个全量阶段；2026-11-19 的命名修订仅做定向回归。
- [DR-167 · 交互式本体图谱边界与公开材料](decisions/DR-167-interactive-graph-limits-and-publication-boundary.md)：仅适用于机器人设计和版本浏览，保留预算、超时、只读及发布边界；STV-H01～H05 本次交付状态为 delivered。
- 需求与测试登记于 `acceptance.json`；已移除数据本体接入的计划验收，不删除现有数据本体测试。

## 机器人双路径构建（2026-11-10，已确认方案）

- [DR-152 · 机器人本体统一入口与模型／离线双路径](decisions/DR-152-robotics-dual-build.md)：accepted；必须上传双 XML，有模型走新 TBox/ABox 方案，无模型保留旧 UR 离线构建；模型错误不静默降级，设计候选与应用资格分开。
- [IR-024 · 机器人本体模型辅助与离线双路径构建](iterations/IR-024-robotics-dual-build.md)：delivered（2026-11-11 用户确认）：双路径、完整 JSON/OWL、设计修订和应用准入已交付；T10 全量 13 阶段通过，1988 单元通过、覆盖率 85.0%，真实模型运行已核验。

## 当前机器人集成方向（2026-11-05）

- [DR-148 · 简洁的本体构建到行为树生成流程](decisions/DR-148-minimal-robotics-task-workflow.md)：用户已确认先打通主流程，默认只显示当前版本；参数、映射和必要适配在 DataMind 按当前任务缺口补齐，高级维护暂缓。
- [IR-020 · 基础版任务流程](iterations/IR-020-minimal-robotics-task-workflow.md)：delivered（2026-11-18 维护者确认，代码已经 PR #1 合入，见 DR-159）。

## 索引

设计记录说明技术选型、适用范围和已知限制。迭代记录保留各次交付的验收依据。早期记录中的环境、数据规模和测试结果仅适用于当时的版本。当前接口和执行命令见[架构说明](../ARCHITECTURE.md)和[项目测试说明](../docs/guide/README.md#开发与测试)。

### 设计决定

- [DR-216 · 漂移检测覆盖指标，引用失效的已认证指标可撤回为候选](decisions/DR-216-drift-withdraws-metric-trust.md)（accepted；implemented）
- [DR-218 · 同名枢纽键按归属放行、声明外键改用数据核对、矛盾证据只隔离单条关系](decisions/DR-218-relation-recall.md)（proposed）
- [DR-219 · 构建时给列补候选业务含义，查询修正线索与事实一致，一对一关联不算扇出](decisions/DR-219-column-meaning.md)（proposed）
- [DR-220 · 问数选表按整词匹配并按预算补齐，缺数据时如实说明，只在需要时让模型改写查询](decisions/DR-220-qa-table-recall.md)（proposed）
- [DR-221 · 联表按列来源与行唯一性推导，作答前后双向核对数据依据，同词根的表列结构相近才归并](decisions/DR-221-qa-evidence-inference.md)（proposed）
- [DR-231 · 拦截前按数据核对重复计数，标准差和方差写明口径](decisions/DR-231-evidence-based-gate.md)（proposed，补充 DR-055、DR-217、DR-221）
- [DR-235 · 被拦下的查询带着数据核对结果去修改](decisions/DR-235-repair-with-data.md)（proposed，补充 DR-069、DR-217、DR-221、DR-231）
- [DR-230 · 组织一次提问的上下文时，逐列读取共用一个只读连接](decisions/DR-230-shared-column-reads.md)（proposed）
- [DR-229 · 查不到数据时，不改成别的名称或别的数来作答](decisions/DR-229-fragment-of-other-names.md)（proposed，修订 DR-224 第 2、5 条）
- [DR-224 · 识别存成文本的数值，空结果逐列说明并重新核对，查询准备失败时转述原因](decisions/DR-224-qa-text-numbers-and-empty-results.md)（proposed）
- [DR-227 · 抽样库记录每张表是否取全，裁决以记录为准，用到没取全的表时答案先说明范围](decisions/DR-227-sample-coverage.md)（accepted；delivered）
- [DR-223 · 没有部署时，MCP 包用附带的示例数据回答](decisions/DR-223-mcp-sample-data.md)（proposed）
- [DR-217 · 连接键运行时核验、意图核对按数据关联放行、问题长度可配置](decisions/DR-217-runtime-join-verification.md)（proposed）
- [DR-215 · 子键是子表自己的主键时，不凭取值重合认定外键](decisions/DR-215-own-key-coincidence.md)（accepted；implemented）
- [DR-214 · 问数提交前后的确定性核对：问题写明的要求、常量答案、空结果的过滤条件、最接近的名称](decisions/DR-214-qa-submit-checks.md)（accepted；implemented）
- [DR-213 · 给使用方智能体的 skills，并自动核对 skill 和接入文档里提到的东西](decisions/DR-213-consumer-agent-skills.md)（accepted；implemented）
- [DR-212 · MCP 握手说明调用顺序，新增就绪检查，取数结果标明截断](decisions/DR-212-mcp-instructions-and-readiness.md)（accepted；implemented）
- [DR-211 · 动作结论统一给出，MCP 用到的接口报错带稳定代码](decisions/DR-211-action-outcome-and-error-codes.md)（accepted；implemented）
- [DR-210 · 智能体工坊：用本体、MCP 工具白名单、知识库检索和护栏搭业务智能体](decisions/DR-210-agent-studio.md)（accepted；implemented）
- [DR-209 · MCP 命令行在启动服务前显示版本和帮助](decisions/DR-209-mcp-cli-info.md)（accepted；implemented）
- [DR-208 · 文档站：现有文档发布到 GitHub Pages，带站点地图供搜索引擎收录](decisions/DR-208-docs-site.md)（accepted；implemented）
- [DR-207 · 界面中英文切换：先覆盖顶栏、菜单、总览和深度问数页](decisions/DR-207-ui-english-toggle.md)（accepted；implemented）
- [DR-206 · 降低首次试用门槛：直接拉镜像、MCP 一行安装、在线演示](decisions/DR-206-mcp-package-and-registry.md)（accepted；implemented）
- [DR-205 · 首次试用的观感：追问不算失败、图表留出坐标轴、随仓数据只留示例](decisions/DR-205-first-run-polish.md)（accepted；implemented）
- [DR-204 · 口径确认：可选口径与统计范围改由本体登记，取代产品线专用流程](decisions/DR-204-metric-choice.md)（accepted；implemented；取代 DR-195 中的分产品线流程）
- [DR-203 · 跨表维度：按关联对象分组或排名改由本体关系和指标契约编译](decisions/DR-203-contract-dimensions.md)（accepted；implemented）
- [DR-202 · 组合指标契约：快速入门的月度毛利率改由登记公式计算](decisions/DR-202-composite-metric-contracts.md)（accepted；implemented；取代 DR-195 中的月度固定 SQL）
- [DR-201 · 口径核对、首页趋势、质量检查与离线模板改由本体登记的指标契约驱动](decisions/DR-201-contract-driven-measure-checks.md)（accepted；implemented；部分取代 DR-022、DR-076 中分层对账的写法）
- [DR-200 · CI 静态检查独立成任务、分组内并行、分层覆盖率下限贴近实测](decisions/DR-200-ci-static-job-in-shard-parallelism-and-layer-floors.md)（accepted；implemented；部分取代 DR-106、DR-168）
- [DR-199 · 流式接口支持精确作答；被截断的候选结果单独计票](decisions/DR-199-streaming-exact-answers-and-partial-candidates.md)（accepted；implemented；部分取代 DR-079、DR-081）
- [DR-198 · 部署环境指定的端点凭据在界面只读](decisions/DR-198-deployment-specified-endpoint-credentials.md)（accepted；implemented；部分取代 DR-096）
- [DR-195 · 字段标准、适用范围和关系分类](decisions/DR-195-field-governance.md)
- [DR-194 · 公开文档不以本地文件作为证据](decisions/DR-194-local-evidence-citations.md)
- [DR-193 · 决策记录交付状态只写状态值](decisions/DR-193-decision-status-format.md)
- [DR-192 · 交互式图谱空白查找不选中对象](decisions/DR-192-graph-blank-search.md)
- [DR-191 · 固定版本图谱的条件读取与分块完整性校验](decisions/DR-191-fixed-graph-revalidation.md)
- [DR-190 · 交互式图谱布局在同屏上限内的计算量](decisions/DR-190-graph-layout-work-bound.md)
- [DR-189 · 设计页读取失败后的有限重试与手动重新读取](decisions/DR-189-design-read-recovery.md)
- [DR-188 · 读取设计时图谱故障按展示提示处理](decisions/DR-188-design-graph-read-degradation.md)
- [DR-187 · 页面响应归属与请求时限](decisions/DR-187-metric-selection-and-view-request-deadlines.md)
- [DR-186 · 指标图谱响应与浏览器构建任务归属](decisions/DR-186-browser-acceptance-request-ownership.md)
- [DR-185 · 密集图谱布局期间保持交互响应](decisions/DR-185-interactive-graph-responsive-layout.md)
- [DR-184 · 图谱浏览器用例的证据与测试结果](decisions/DR-184-graph-browser-evidence.md)
- [DR-183 · 首次打开超出同屏上限的机器人图谱](decisions/DR-183-initial-graph-class-scope.md)
- [DR-182 · 离线固定版本图谱只规范化一次](decisions/DR-182-offline-graph-canonicalization.md)
- [DR-181 · 从固定版本图谱进入任务时保留模式](decisions/DR-181-fixed-graph-task-mode.md)
- [DR-180 · 图谱模型源码的文件结尾](decisions/DR-180-graph-model-file-ending.md)
- [DR-179 · 公开规约中的版本与验证记录](decisions/DR-179-public-verification-records.md)
- [DR-178 · 历史设计修订的只读操作](decisions/DR-178-design-history-read-only.md)
- [DR-177 · 设计操作回执与图谱显示](decisions/DR-177-design-operation-receipt.md)
- [DR-176 · 回收站本体的固定版本图谱访问](decisions/DR-176-fixed-version-graph-lifecycle.md)
- [DR-175 · 按最终任务配置校验与生成](decisions/DR-175-task-configuration-validation-scope.md)
- [DR-174 · 单一本体完善入口与生成结果提示](decisions/DR-174-single-repair-entry-and-generation-feedback.md)
- [DR-173 · 任务补齐的明确反馈与完善方式说明](decisions/DR-173-task-completion-feedback.md)
- [DR-172 · 应用检查的易懂提示与返回导航](decisions/DR-172-application-guidance-and-return-navigation.md)
- [DR-171 · 机器人构建、修订与任务准备的连续交互](decisions/DR-171-robotics-workflow-continuity.md)
- [DR-170 · 机器人交互式本体图谱命名与视图契约](decisions/DR-170-interactive-ontology-graph-naming-and-view-contract.md)
- [DR-169 · master 修复与交互式本体图谱功能兼容集成](decisions/DR-169-master-and-interactive-ontology-graph-integration.md)
- [DR-168 · 独立测试数据与有界并行验证](decisions/DR-168-isolated-test-seeds-and-bounded-parallel-checks.md)
- [DR-167 · 交互式本体图谱边界与公开材料](decisions/DR-167-interactive-graph-limits-and-publication-boundary.md)
- [DR-166 · 机器人交互式本体图谱与构建可视化](decisions/DR-166-interactive-ontology-graph-visualization.md)
- [DR-165 · 数据源归属、动作回执与前端选择](decisions/DR-165-master-workflow-receipts.md)
- [DR-164 · 数值表示、状态切换与界面状态如实](decisions/DR-164-representation-and-state-fidelity.md)
- [DR-163 · 经 JDBC 桥接实连 HiveServer2](decisions/DR-163-hiveserver2-jdbc-bridge.md)
- [DR-162 · 业务名称落到确定的实体](decisions/DR-162-business-name-identity.md)
- [DR-161 · 显示范围、提交范围与保存范围一致](decisions/DR-161-result-scope-integrity.md)
- [DR-160 · 产品仓库与本地开发材料边界](decisions/DR-160-product-repository-material-boundary.md)
- [DR-159 · PR #1 合入后的审查与修复](decisions/DR-159-pr1-review-fixes.md)
- [DR-158 · master 与机器人本体功能的兼容集成](decisions/DR-158-master-development-integration.md)
- [DR-157 · 本体删除恢复与历史保留](decisions/DR-157-ontology-asset-lifecycle.md)
- [DR-156 · 深度问数应用契约兼容](decisions/DR-156-deepqa-application-compatibility.md)
- [DR-155 · 本体详情与应用修复体验](decisions/DR-155-ontology-detail-experience.md)
- [DR-154 · 机器人应用检查与可追溯补全](decisions/DR-154-robotics-application-adaptation.md)
- [DR-153 · 应用契约注册与分层检查](decisions/DR-153-application-contract-registry.md)
- [DR-152 · 机器人本体统一入口与模型／离线双路径](decisions/DR-152-robotics-dual-build.md)
- [DR-151 · 本体应用中的行为树任务](decisions/DR-151-robotics-task-application.md)
- [DR-150 · 机器人本体关系图与行为树视图](decisions/DR-150-robotics-readonly-graph-views.md)
- [DR-149 · 离线候选生成与可读版本](decisions/DR-149-offline-candidates-and-readable-versions.md)
- [DR-148 · 先交付简洁的本体构建到行为树生成流程](decisions/DR-148-minimal-robotics-task-workflow.md)
- [DR-147 · 跨工程契约对齐与渐进迁移验证](decisions/DR-147-robotics-migration-and-compatibility-validation.md)
- [DR-146 · 持久化运行、会话隔离与工件追溯](decisions/DR-146-persistent-build-runs-and-artifact-manifests.md)
- [DR-145 · 渐进领域接入与本体全流程 UI](decisions/DR-145-local-domain-registration-and-application-ui.md)
- [DR-144 · 受约束任务解析与版本化行为树应用](decisions/DR-144-behavior-tree-compilation-as-ontology-application.md)
- [DR-143 · 参数依据、适配证据与分层准入](decisions/DR-143-parameter-contracts-calibration-and-readiness.md)
- [DR-142 · 机器人本体自动构建、增量编辑与发布契约](decisions/DR-142-robotics-source-recipes-and-reverse-build.md)
- [DR-141 · 统一本体资产、版本与领域权威载荷](decisions/DR-141-unified-domain-semantic-graph.md)
- [DR-140 · 构建放弃等待后停止模型调用；本体修改前后的配对回放；数据接地的移植偏差与对比基准重测](decisions/DR-140-cancel-and-paired-replay.md)
- [DR-139 · DR-133 至 DR-138 的复查修正](decisions/DR-139-review-of-dr133-138.md)
- [DR-138 · 概念重提与多次回放](decisions/DR-138-concept-repair-and-repeated-replay.md)
- [DR-137 · 反馈的回放验证](decisions/DR-137-feedback-replay.md)
- [DR-136 · 名称不透明库的数据接地](decisions/DR-136-data-grounding-for-opaque-schemas.md)
- [DR-135 · 算术见证与多级表头](decisions/DR-135-arithmetic-witness-and-multilevel-headers.md)
- [DR-134 · 对外的 SQL 本体检查接口；问数评测的统一比对规则、配对区间与候选上限](decisions/DR-134-check-api-and-evaluation-statistics.md)
- [DR-133 · 校验改用语法解析，没有本体时如实提示，教程重跑](decisions/DR-133-sql-parser-no-ontology-tutorial.md)
- [DR-132 · 同名别名不能绕过校验，界面可访问性，用语统一](decisions/DR-132-shadowed-aliases-accessibility-terms.md)
- [DR-131 · 重复计数检查按查询块判断，界面的失败态与转义，文档与当前界面对齐](decisions/DR-131-fanout-per-block-ui-failures-docs.md)
- [DR-130 · 两张子表互相放大、指标的汇总方式、查数结果三态、实际取数日期](decisions/DR-130-join-multiplication-query-states-data-date.md)
- [DR-129 · 发布重新验收、读数前校验范围、无回执的服务端错误、列名匹配、候选可用键盘选](decisions/DR-129-recheck-on-publish-scope-receipts-columns.md)
- [DR-128 · 数值匹配：检查符号、显式单位和所属行](decisions/DR-128-value-match-sign-unit-row.md)
- [DR-127 · 推演的参数必须唯一确定](decisions/DR-127-what-if-parameters-must-be-unique.md)
- [DR-126 · 追踪按路线指定的角色取关系](decisions/DR-126-trace-follows-route-roles.md)
- [DR-125 · 问数推演只做只读试算；动作按回执确定结果](decisions/DR-125-read-only-simulation-and-action-receipts.md)
- [DR-124 · 发布绑定内容修订，撤回即停用，并行的继续构建不互相覆盖](decisions/DR-124-release-bound-to-revision.md)
- [DR-123 · 固定词表认不出时由模型辅助分型](decisions/DR-123-model-assisted-question-typing.md)
- [DR-122 · 答案的结果记录与同源数字核对](decisions/DR-122-answer-record-and-number-check.md)
- [DR-121 · 工艺路线可以直接用于追踪](decisions/DR-121-route-as-trace-main-line.md)
- [DR-120 · 可执行动作与问数推演](decisions/DR-120-executable-actions-and-what-if.md)
- [DR-119 · 问数使用决策层](decisions/DR-119-qa-uses-the-decision-layer.md)
- [DR-118 · 从决策倒推的构建方法作为内置技能](decisions/DR-118-decision-driven-build-skill.md)
- [DR-117 · 工艺路线层与决策层进入主线](decisions/DR-117-process-route-and-decision-layer.md)
- [DR-116 · 按方向核验的工艺类验收问题](decisions/DR-116-directed-acceptance-questions.md)
- [DR-115 · 正式问数只取用有资格的图谱](decisions/DR-115-release-state-for-formal-qa.md)
- [DR-114 · 关系的身份带上角色](decisions/DR-114-relation-identity-includes-role.md)
- [DR-113 · 随仓示例本体的关系证据检查](decisions/DR-113-shipped-graphs-meet-the-evidence-rule.md)
- [DR-112 · 探索性测试查出的界面缺陷](decisions/DR-112-ui-fixes-from-exploratory-testing.md)
- [DR-111 · 探索性测试查出的后端缺陷](decisions/DR-111-api-robustness-from-exploratory-testing.md)
- [DR-110 · ATH 适配层加固](decisions/DR-110-ath-adapter-hardening.md)
- [DR-109 · 去掉四个页面和 12 条已被取代的接口](decisions/DR-109-prune-pages-routes-and-unused-modules.md)
- [DR-108 · 去掉五个只读或演示性质的页面和一条无调用方的路由](decisions/DR-108-remove-read-only-and-demo-pages.md)
- [DR-107 · 评审台展示证据、列出分流移出的关系、支持批量评审](decisions/DR-107-review-workbench-evidence-and-batch.md)
- [DR-106 · 覆盖率与类型检查的门槛覆盖路由层](decisions/DR-106-gates-cover-route-layer.md)
- [DR-105 · 构建页凭作业号接续，可取消](decisions/DR-105-build-page-resumes-jobs.md)
- [DR-104 · ATH：令牌限定数据来源、深度问数范围、请求号贯通](decisions/DR-104-ath-source-binding-qa-scope-audit-link.md)
- [DR-103 · 构建作业落盘、可取消，发起方留痕](decisions/DR-103-durable-cancellable-build-jobs.md)
- [DR-102 · ATH 适配层进入产品仓库](decisions/DR-102-ath-adapter-in-repo.md)
- [DR-101 · 构建作业由服务端持有，连接只是订阅者](decisions/DR-101-server-held-build-jobs.md)
- [DR-100 · 孤儿记录与抽样证据不再直接认定为 verified；导出 IRI 保留中文名](decisions/DR-100-orphans-samples-and-iris.md)
- [DR-099 · 证据强度补漏：单值子键、指标的独立参照、指标 id、否决模式回流](decisions/DR-099-evidence-strength.md)
- [DR-098 · 问数校验补漏：连接写法、范围、不存在的列、降级与投票](decisions/DR-098-qa-gate-hardening.md)
- [DR-097 · 人审结论在继续构建中保留，回放失败留痕](decisions/DR-097-human-review-survives-rebuild.md)
- [DR-096 · 已保存的端点凭据只发往已保存的端点](decisions/DR-096-endpoint-credentials-stay-with-their-endpoint.md)
- [DR-095 · 多数据库上下文与可视化切换](decisions/DR-095-multi-database-context-and-visualization.md)
- [DR-094 · 保持正常功能的代码清理与重启配置检查](decisions/DR-094-behavior-preserving-code-cleanup.md)
- [DR-093 · 将本体研究能力纳入产品，保留证据边界](decisions/DR-093-research-semantic-capabilities.md)
- [DR-082 · 精确作答只返回所问名称、明细表优先;双向与工业库重复实验](decisions/DR-082-exact-answer-names-and-detail-tables.md)
- [DR-081 · 精确作答的多路候选投票;本体约束校验作为智能体工具;跨方法投票](decisions/DR-081-candidate-vote-and-hybrid.md)
- [DR-080 · 问数先探查再作答、按结果核对、角色键与取值出处](decisions/DR-080-qa-probe-verify-and-role-keys.md)
- [DR-079 · 与 EvoOntology 对比实验:精确作答、驼峰与复数表名、带角色前缀的键名](decisions/DR-079-bird-comparison-exact-answer-and-key-names.md)
- [DR-078 · 界面与文档用语规范、问数关系图与输入栏排版](decisions/DR-078-terminology-and-figure-legibility.md)
- [DR-077 · 库内数据字典进入构建取证、字段注释否决冲突关系、问数上下文与意图核对修正](decisions/DR-077-in-db-dictionary-and-comment-veto.md)
- [DR-076 · 演示库按业务过程仿真重建:108 表基础库与 200 表验证库 v3](decisions/DR-076-process-simulated-demo-databases.md)
- [DR-075 · 200 表合成验证库生成器 v2:业务链派生、如实登记底库缺陷与生成后语义校验](decisions/DR-075-contract-200-generator-v2.md)
- [DR-074 · 200 表合成验证库评估:星型模型键名、字段注释证据与几类误判](decisions/DR-074-contract-200-synthetic-db-evaluation.md)
- [DR-073 · 候选关系分流、问数选表修正与澄清、抽样截断标记与独立评审](decisions/DR-073-candidate-triage-and-independent-judging.md)
- [DR-072 · 全库评估与修正:注释接入、类型无关的取值比对、按取值补提与实例表识别](decisions/DR-072-whole-dataset-evaluation.md)
- [DR-071 · 全量分轮与留出评估:键匹配排序、同名概念消歧与方向反证](decisions/DR-071-full-scale-holdout-evaluation.md)
- [DR-070 · 孤儿记录、类别作用域编码、码表关系、取值形态与对象类型](decisions/DR-070-orphans-scoped-codes-codebooks-kinds.md)
- [DR-069 · 真实模型评估暴露的构建缺口:跨轮键匹配、多态引用与问数维度核对](decisions/DR-069-build-agent-real-model-gaps.md)
- [DR-068 · 逻辑删除的「未删除」取值按实际数据记录](decisions/DR-068-observed-live-markers.md)
- [DR-067 · 场景回归基准:两种数据形态端到端比对标准答案](decisions/DR-067-scenario-regression-benchmark.md)
- [DR-066 · 开发范式取舍:哪些对本项目有用、哪些不用](decisions/DR-066-ai-era-development-paradigms.md)
- [DR-065 · 两种场景逐环节走通:代码契约、有效行四规则、按来源库问数](decisions/DR-065-end-to-end-parity-code-contracts-and-scoped-keys.md)
- [DR-064 · 统一两种场景的半自动构建方法:概念层线索、场景画像与技能分层](decisions/DR-064-unified-method-across-scenarios.md)
- [DR-063 · 构建后自动复核,问数时套用清洗规则](decisions/DR-063-auto-cross-check-and-qa-cleaning.md)
- [DR-062 · 把流水线流程沉淀为技能:多通道交叉复核与数据清洗](decisions/DR-062-cross-check-and-cleaning-as-skills.md)
- [DR-061 · 能源与碳排放领域技能,以及「一表一对象」建模方式的复核](decisions/DR-061-energy-carbon-skill-and-modeling-review.md)
- [DR-060 · 构建前预处理:外部库只读抽样、构建体检与分轮构建](decisions/DR-060-build-preflight-sampling-and-rounds.md)
- [DR-059 · 长文证据分块检索、跨轮关系入图、无数据取证与能源/碳排放行业参照](decisions/DR-059-long-document-evidence-and-energy-carbon-reference.md)
- [DR-058 · 构建能力对外 MCP 化与 LLM 回复解析单一事实源](decisions/DR-058-build-mcp-and-llm-json.md)
- [DR-057 · 常驻部署与真实链路验收](decisions/DR-057-persistent-deployment-and-live-validation.md)
- [DR-056 · 完整取证、状态新鲜度与隔离验收](decisions/DR-056-evidence-integrity-and-isolated-validation.md)
- [DR-055 · 扇出关卡、概念画像与 OSI 风格导出](decisions/DR-055-fanout-gate-concept-profile-osi-export.md)
- [DR-054 · 指标契约、指标反解与指标生命周期](decisions/DR-054-metric-contract-and-lifecycle.md)
- [DR-053 · 技能元数据的单一解析器、MCP 协议协商与图谱列表缓存](decisions/DR-053-metadata-single-source-and-graph-cache.md)
- [DR-052 · 半自动构建的行业参照与本体标准配置](decisions/DR-052-build-industry-and-standard-references.md)
- [DR-051 · 内置技能可改写与可删除](decisions/DR-051-editable-builtin-skills.md)
- [DR-050 · 半自动本体构建的统一证据契约、技能输入与确定性验收检查](decisions/DR-050-executable-ontology-build-gate.md)
- [DR-049 · 本体的关系型投影与问数流程说明](decisions/DR-049-relational-projection-and-explicit-pipeline.md)
- [DR-048 · HTTP 慢速攻击缓解](decisions/DR-048-slow-http-dos-mitigation.md)
- [DR-047 · 侧边栏信息架构与字号层级](decisions/DR-047-sidebar-ia-and-type-scale.md)
- [DR-046 · 确定性模块的隔离单测](decisions/DR-046-deterministic-module-unit-tests.md)
- [DR-045 · 工程校验与 TDD 基础设施](decisions/DR-045-engineering-harness-and-tdd.md)
- [DR-044 · JSON store 持久化抽象](decisions/DR-044-json-store-abstraction.md)
- [DR-043 · 单体路由蓝图化](decisions/DR-043-blueprint-modularization.md)
- [DR-040 · 定义质量评分](decisions/DR-040-definition-quality-eval.md)
- [DR-039 · 外键关系识别的离线评测](decisions/DR-039-hallucination-eval-harness.md)
- [DR-038 · 基数自适应 θ:基准增益、真实数据回归、不接入](decisions/DR-038-cardinality-adaptive-threshold.md)
- [DR-037 · 方向感知裁决;否决「朴素强门槛翻转」](decisions/DR-037-direction-aware-adjudication.md)
- [DR-036 · 自引用与角色键发现](decisions/DR-036-self-referential-and-role-keys.md)
- [DR-035 · 单一裁决核 dao_core](decisions/DR-035-unified-adjudication-core.md)
- [DR-034 · 中文召回改反向匹配;算子按中文名定位](decisions/DR-034-chinese-recall-and-op-targeting.md)
- [DR-033 · 选中图谱对问数范围的影响](decisions/DR-033-selected-ontology-as-anchor.md)
- [DR-032 · 问数候选表与实际用表的展示](decisions/DR-032-qa-anchor-visualization.md)
- [DR-031 · 本体变更兼容性与模块划分](decisions/DR-031-compat-and-modularization.md)
- [DR-030 · 本体图谱的结构检查](decisions/DR-030-ontology-health-check.md)
- [DR-029 · OpenAI 兼容运行时与回归隔离](decisions/DR-029-openai-compat-runtime-and-test-isolation.md)
- [DR-028 · 业务规则求值与决策依据](decisions/DR-028-rules-and-decision-layer.md)
- [DR-027 · 业务别名与图谱变更记录](decisions/DR-027-business-aliases-and-change-audit.md)
- [DR-026 · 查询对象核对与使用统计](decisions/DR-026-doubleblind-intent-and-usage.md)
- [DR-025 · 数据源结构变更与业务路径核对](decisions/DR-025-drift-and-penetration-chain.md)
- [DR-024 · 按能力问题检查本体的结构覆盖情况](decisions/DR-024-competency-questions-driven-build.md)
- [DR-023 · 业务术语、取值范围与关系复核](decisions/DR-023-epistemic-stability.md)
- [DR-022 技能生态五项](decisions/DR-022-skill-ecosystem.md)
- [DR-021 构建技能管理](decisions/DR-021-skill-management.md)
- [DR-020 动作层产品化](decisions/DR-020-action-productization.md)
- [DR-019 深度问数十项升级](decisions/DR-019-deepqa-upgrade.md)
- [DR-018 跨环节实时一致性:所有读方统一走「含编辑回放的 IR」](decisions/DR-018-realtime-consistency.md)
- [DR-017 引擎设置:运行时 / 模型 / API Key 实时切换](decisions/DR-017-engine-settings.md)
- [DR-016 动作层 MCP server:invoke_action 唯一写工具,审批语义留在服务端](decisions/DR-016-mcp-action-server.md)
- [DR-015 动作层:Palantir ActionType 范式落地](decisions/DR-015-palantir-actions.md)
- [DR-014 语义罗盘三补:关系进问数 · 反馈回流队列 · 最小根因诊断](decisions/DR-014-ontology-in-the-loop.md)
- [DR-013 人机协同关系人审](decisions/DR-013-human-review-relations.md)
- [DR-012 · SPARQL 健壮性:线程安全 + 诚实报错 + 合法默认示例](decisions/DR-012-sparql-robustness.md)
- [DR-011 · 泛化裁决 v2:研究成果反哺](decisions/DR-011-generalized-adjudication.md)
- [DR-010 · IOF/BFO 本体工程对齐](decisions/DR-010-iof-bfo-alignment.md)
- [DR-009 · 本体对象:id 用英文名、显示用中文名](decisions/DR-009-object-cn-display.md)
- [DR-008 · 数据源与连接模型](decisions/DR-008-datasource-connection-model.md)
- [DR-007 · URL hash 子页寻址](decisions/DR-007-url-hash-routing.md)
- [DR-006 · 安全模型](decisions/DR-006-security-model.md)
- [DR-005 · 前端对齐 iiot-platform 设计系统 + 工业级视觉](decisions/DR-005-frontend-design-system.md)
- [DR-004 · 深度问数:SSE 流式执行 + 数据源限定 + 缓存 + 兜底](decisions/DR-004-deep-qa-sse.md)
- [DR-003 · 多引擎运行时抽象 + 对外中性命名 + 限流兜底](decisions/DR-003-runtime-neutral-naming.md)
- [DR-002 · 多模态 LLM 本体自动构建 + 真实数据反幻觉取证](decisions/DR-002-multimodal-llm-anti-hallucination-build.md)
- [DR-001 · 本地只读执行](decisions/DR-001-local-readonly-execution.md)

### 迭代记录

- [IR-056 · 字段治理与查询核对](iterations/IR-056-field-governance.md)
- [IR-055 · 公开文档不以本地文件作为证据](iterations/IR-055-local-evidence-citations.md)
- [IR-054 · 决策记录交付状态只写状态值](iterations/IR-054-decision-status-format.md)
- [IR-053 · 交互式图谱空白查找不选中对象](iterations/IR-053-graph-blank-search.md)
- [IR-052 · 固定版本图谱的条件读取与分块完整性校验](iterations/IR-052-fixed-graph-revalidation.md)
- [IR-051 · 交互式图谱布局在同屏上限内的计算量](iterations/IR-051-graph-layout-work-bound.md)
- [IR-050 · 设计页读取失败后的有限重试与手动重新读取](iterations/IR-050-design-read-recovery.md)
- [IR-049 · 读取设计时图谱故障按展示提示处理](iterations/IR-049-design-graph-read-degradation.md)
- [IR-048 · 页面响应归属与请求时限](iterations/IR-048-metric-selection-and-view-request-deadlines.md)
- [IR-047 · 指标图谱切换与浏览器构建、设计夹具](iterations/IR-047-browser-acceptance-request-ownership.md)
- [IR-046 · 密集图谱的布局与点击响应](iterations/IR-046-interactive-graph-responsive-layout.md)
- [IR-045 · 图谱浏览器测试证据](iterations/IR-045-graph-browser-evidence.md)
- [IR-044 · 从首次超限的图谱选择类别](iterations/IR-044-initial-graph-class-scope.md)
- [IR-043 · 离线固定版本图谱的读取与规模检查](iterations/IR-043-offline-graph-canonicalization.md)
- [IR-042 · 固定版本图谱的任务模式](iterations/IR-042-fixed-graph-task-mode.md)
- [IR-041 · 图谱模型源码的文件结尾](iterations/IR-041-graph-model-file-ending.md)
- [IR-040 · 公开验证记录的材料边界](iterations/IR-040-public-verification-records.md)
- [IR-039 · 历史设计修订的写操作保护](iterations/IR-039-design-history-read-only.md)
- [IR-038 · 图谱故障时的设计操作回执](iterations/IR-038-design-operation-receipt.md)
- [IR-037 · 固定版本图谱的历史读取](iterations/IR-037-fixed-version-graph-lifecycle.md)
- [IR-036 · 最终任务配置校验](iterations/IR-036-task-configuration-validation-scope.md)
- [IR-035 · 单一完善入口与生成错误反馈](iterations/IR-035-single-repair-entry-and-generation-feedback.md)
- [IR-034 · 任务补齐反馈与完善方式说明](iterations/IR-034-task-completion-feedback.md)
- [IR-033 · 应用检查提示、统一入口与后退恢复](iterations/IR-033-application-guidance-and-return-navigation.md)
- [IR-032 · 机器人构建与行为树应用交互修复](iterations/IR-032-robotics-workflow-continuity.md)
- [IR-031 · 机器人交互式本体图谱与构建可视化](iterations/IR-031-robotics-interactive-ontology-graph-visualization.md)
- [IR-030 · master 与机器人功能的兼容集成](iterations/IR-030-master-development-integration.md)
- [IR-029 · 本体删除恢复与历史保留](iterations/IR-029-ontology-asset-lifecycle.md)
- [IR-028 · 深度问数应用契约兼容](iterations/IR-028-deepqa-application-compatibility.md)
- [IR-027 · 本体详情与应用修复体验](iterations/IR-027-ontology-detail-experience.md)
- [IR-026 · 机器人应用检查与可追溯补全](iterations/IR-026-robotics-application-adaptation.md)
- [IR-025 · 应用契约注册与分层检查](iterations/IR-025-application-contract-registry.md)
- [IR-024 · 机器人本体模型辅助与离线双路径构建](iterations/IR-024-robotics-dual-build.md)
- [IR-023 · 行为树生成应用与历史记录](iterations/IR-023-robotics-task-application.md)
- [IR-022 · 机器人本体关系图与行为树视图](iterations/IR-022-robotics-readonly-graph-views.md)
- [IR-021 · 简化适配步骤与版本展示](iterations/IR-021-offline-candidates-and-readable-versions.md)
- [IR-020 · 基础版：构建本体到行为树生成](iterations/IR-020-minimal-robotics-task-workflow.md)
- [IR-019 · 第四阶段：机器人知识维护、重建合并与评审发布](iterations/IR-019-robotics-knowledge-review-and-publication.md)
- [IR-018 · 第三阶段：机器人本体构建 API 与平台 UI](iterations/IR-018-robotics-build-api-and-ui.md)
- [IR-017 · 第二阶段：本体资产、不可变版本与持久化运行基础](iterations/IR-017-ontology-assets-and-persistent-runs.md)
- [IR-016 · 第一阶段：机器人包边界与构建消费契约贯通](iterations/IR-016-robotics-contract-integration.md)
- [IR-015 · 实际部署与前后端验收](iterations/IR-015-live-deployment-acceptance.md)
- [IR-014 · 本体构建、后端安全、交互恢复与 SDD/TDD 验收](iterations/IR-014-evidence-security-ui-validation.md)
- [IR-013 · 标准资产本地化与目录加载恢复](iterations/IR-013-reference-assets-and-loader-recovery.md)
- [IR-012 · 恢复行业参照与本体标准构建配置](iterations/IR-012-build-reference-profiles.md)
- [IR-011 · 单体路由蓝图化](iterations/IR-011-blueprint-modularization.md)
- [IR-009 · 外键关系识别与概念定义质量评测](iterations/IR-009-eval-and-definition-quality.md)
- [IR-008 · 裁决核收敛与算法强化](iterations/IR-008-adjudication-core-convergence.md)
- [IR-007 · 工程校验与 TDD 基础设施](iterations/IR-007-tdd-foundation.md)
- [IR-006 · IOF/BFO 语义工程层](iterations/IR-006-iof-bfo-semantic-layer.md)
- [IR-005 · 安全加固 + 工业化 + 复审收敛](iterations/IR-005-hardening-and-review.md)
- [IR-004 · 数据连接 + 数据可视化模块](iterations/IR-004-connection-and-viz.md)
- [IR-003 · 本体构建问询台](iterations/IR-003-ontology-build-console.md)
- [IR-002 · 深度问数对齐平台 chat-bi](iterations/IR-002-deep-qa-chatbi.md)
- [IR-001 · DataMind 基座](iterations/IR-001-foundation.md)

## 数据源与验收依据

- [可选上游引擎的接入方式](../README.md#两种运行方式)说明了如何设置 `DATAMIND_ENGINE_DIR`。
- `DATAMIND_DB` 指定只读业务库。`examples/demo_metrics.db` 是 108 张表的示例库。按[快速入门](../QUICKSTART.md)执行 `examples/sample_db.sql` 会创建另一份含 6 张表的数据库。
- [验收映射](acceptance.json)关联业务要求与测试用例。运行 `python scripts/check.py --suite all` 可复核当前版本。
- [文档计数检查](../tests/meta/test_doc_consistency.py)按源码统计 235 个路由声明和 547 个集成检查点。实际执行次数与条件跳过情况以测试报告为准。

## 应用契约与资产体验优化草案 2026-11-12

总方案，IR-025 T03 核心及全量回归已通过；IR-025 已于 2026-11-12 用户确认 delivered。
T01 应用契约基础 v1：已冻结；T02 RED 评审。

- [DR-153 应用契约注册与分层检查](decisions/DR-153-application-contract-registry.md) ／ [IR-025](iterations/IR-025-application-contract-registry.md)：delivered（2026-11-12 用户确认）。
- [DR-154 机器人应用检查与可追溯补全](decisions/DR-154-robotics-application-adaptation.md) ／ [IR-026](iterations/IR-026-robotics-application-adaptation.md)：T01 规约 已冻结，T05 集成 GREEN 的 57 项已审测试及全量 13 段通过，70 项核心仍绿；T06 真实副本验收 及全量 13 段已通过（2333 passed／5 可选跳过，覆盖率 86.1%），自动匹配与人工例外已纳入，2026-11-13 用户要求提交代码，确认 delivered。
- [DR-155 本体详情与应用修复体验](decisions/DR-155-ontology-detail-experience.md) ／ [IR-027](iterations/IR-027-ontology-detail-experience.md)：delivered，T03 GREEN 及全量回归已通过；T04 集成 RED 已于 2026-11-16 获继续指令，T05 GREEN 已实现直达任务对话、只读历史与修复入口及历史读取锁冲突修复，14 段全量回归通过；T06 真实副本技术验证 20 项通过，已于 2026-11-16 获用户确认交付。
- [DR-156 深度问数应用契约兼容](decisions/DR-156-deepqa-application-compatibility.md) ／ [IR-028](iterations/IR-028-deepqa-application-compatibility.md)：delivered；2026-11-16 用户确认后完成 T06，原句计数与实际 SQL 说明修复、8 道真实模型基线、48 组协议／模式复放和完整浏览器验收通过；最终全量 14 段完整退出 0。详见 T06 验收。
- [DR-157 本体删除恢复与历史保留](decisions/DR-157-ontology-asset-lifecycle.md) ／ [IR-029](iterations/IR-029-ontology-asset-lifecycle.md)：delivered（2026-11-17 用户明确确认整个 IR 最终验收）；删除／恢复及精简 UI 完成，工作副本和浏览器验证通过，该阶段全量检查 14 段退出 0。详见 T06 验收。

IR-025 的 T06 公共服务、HTTP、最小 UI 与生成守卫于 2026-11-12 经用户确认交付。

IR-029 于 2026-11-17 按用户反馈精简删除／恢复弹窗及回收站卡片；87 项相关检查和隔离浏览器验证通过，原全量报告为精简前代码，现已刷新全量并完成交付。见 UI 精简记录。

## 产品仓库材料边界

[DR-160 · 产品仓库与本地开发材料边界](decisions/DR-160-product-repository-material-boundary.md)：保留决策与迭代；指定开发中间材料及契约草案仅保留本地副本。

## master 与交互式本体图谱兼容集成

[DR-169 · master 修复与交互式本体图谱功能兼容集成](decisions/DR-169-master-and-interactive-ontology-graph-integration.md)：保留两边功能；master 编号保持，交互式本体图谱相关记录使用 DR-166、DR-167、DR-168，DR-160 保持不变；MERGE-GRAPH-01 本次交付状态为 delivered。

## 交互式本体图谱统一命名

[DR-170 · 交互式本体图谱命名与视图契约](decisions/DR-170-interactive-ontology-graph-naming-and-view-contract.md)：模块、只读接口、页面参数及验收入口统一使用功能名称；GRAPH-NAME-01 本次交付状态为 delivered。

## 任务补齐反馈

[DR-173 · 任务补齐的明确反馈与完善方式说明](decisions/DR-173-task-completion-feedback.md) ／ [IR-034](iterations/IR-034-task-completion-feedback.md)：保存反馈 TCF-02；入口验收 TCF-01 当前范围见下方 DR-174 / IR-035。

## 单一完善入口与生成提示

[DR-174 · 单一本体完善入口与生成结果提示](decisions/DR-174-single-repair-entry-and-generation-feedback.md) ／ [IR-035](iterations/IR-035-single-repair-entry-and-generation-feedback.md)：TCF-01；GEN-FEEDBACK-01 当前任务范围见下方 DR-175 / IR-036。

## 最终任务配置范围

[DR-175 · 按最终任务配置校验与生成](decisions/DR-175-task-configuration-validation-scope.md) ／ [IR-036](iterations/IR-036-task-configuration-validation-scope.md)：CFG-SCOPE-01、GEN-FEEDBACK-01。

## 读取设计时的图谱故障

[DR-188 读取降级](decisions/DR-188-design-graph-read-degradation.md) ／ [IR-049 验收与复现](iterations/IR-049-design-graph-read-degradation.md) ／ [DESIGN-RECEIPT-02 验收映射](acceptance.json)。

## 设计页读取失败恢复

[DR-189 有限重试与手动重新读取](decisions/DR-189-design-read-recovery.md) ／ [IR-050 验收与复现](iterations/IR-050-design-read-recovery.md) ／ [DESIGN-POLL-01 验收映射](acceptance.json)。

## 交互式图谱布局计算量

[DR-190 网格剪枝与标签复用](decisions/DR-190-graph-layout-work-bound.md) ／ [IR-051 验收与复现](iterations/IR-051-graph-layout-work-bound.md) ／ [GRAPH-LAYOUT-01 验收映射](acceptance.json)。

## 固定版本图谱的条件读取

[DR-191 ETag 与分块核对](decisions/DR-191-fixed-graph-revalidation.md) ／ [IR-052 验收与复现](iterations/IR-052-fixed-graph-revalidation.md) ／ [GRAPH-CACHE-01 验收映射](acceptance.json)。

## 交互式图谱空白查找

[DR-192 空白查找提示](decisions/DR-192-graph-blank-search.md) ／ [IR-053 验收与复现](iterations/IR-053-graph-blank-search.md) ／ [GRAPH-SEARCH-01 验收映射](acceptance.json)。

## 决策记录交付状态格式

[DR-193 交付状态只写状态值](decisions/DR-193-decision-status-format.md) ／ [IR-054 验收与复现](iterations/IR-054-decision-status-format.md) ／ [DR-STATUS-01 验收映射](acceptance.json)。

## 公开文档的本地证据引用

[DR-194 不以本地文件作为证据](decisions/DR-194-local-evidence-citations.md) ／ [IR-055 验收与复现](iterations/IR-055-local-evidence-citations.md) ／ [REPO-EVIDENCE-01 验收映射](acceptance.json)。

## 概念画像的英文字段标签

[DR-222 概念画像支持英文字段标签](decisions/DR-222-profile-labels.md) ／ [PROFILE-LANG-01 验收映射](acceptance.json)。

[DR-225 MCP 动作工具可选英文提示](decisions/DR-225-mcp-language.md) ／ [MCP-LANG-01 验收映射](acceptance.json)。

[DR-226 内置示例数据提供英文版本](decisions/DR-226-english-sample.md) ／ [SAMPLE-EN-01～04 验收映射](acceptance.json)。

[DR-228 PostgreSQL 源库的只读抽样](decisions/DR-228-postgres-sampling.md) ／ [PG-SAMPLE-01～04 验收映射](acceptance.json)。

## 问数评测的逐题变化、健康检查与输入台账

[DR-232 评测结论可以引用的条件与依据](decisions/DR-232-evaluation-changes-health-ledger.md)（proposed；implemented） ／ [QA-EVAL-03～05 验收映射](acceptance.json)。

## 筛选条件未能读入的指标

[DR-233 人工确认前不参与问数](decisions/DR-233-unread-where-stays-unconfirmed.md)（proposed；implemented） ／ [MET-WHERE-01～03 验收映射](acceptance.json)。

[DR-245 历史 SQL 里的 IN 和 IS NULL 读成过滤条件](decisions/DR-245-read-in-and-null.md)（proposed；implemented） ／ [MET-WHERE-04、05 验收映射](acceptance.json)。

## 浏览器试用与反馈入口

[DR-234 在浏览器里试用，并提供接自己数据库的反馈入口](decisions/DR-234-trial-and-feedback-entry.md)（proposed；implemented） ／ [TRIAL-01～03 验收映射](acceptance.json)。

## 英文运行日志与结果下载

[DR-236 英文提问时运行日志用英文，问数结果可以下载](decisions/DR-236-english-run-log.md)（proposed；implemented） ／ [LOG-EN-01、QA-CSV-01、UI-I18N-02 验收映射](acceptance.json)。

## 主库名称

[DR-237 主库是使用者自己的文件时，名称写明文件名](decisions/DR-237-main-database-name.md)（proposed；implemented） ／ [SRC-NAME-01 验收映射](acceptance.json)。

## 构建服务英文输出

[DR-238 构建服务的 MCP 工具支持英文](decisions/DR-238-build-mcp-english.md)（proposed；implemented） ／ [MCP-LANG-02 验收映射](acceptance.json)。

## Ossie 语义模型导入

[DR-239 导入 Apache Ossie 语义模型](decisions/DR-239-ossie-import.md)（proposed；implemented） ／ [OSI-IMPORT-01 验收映射](acceptance.json)。

## RDF/OWL 导出与图谱画布

[DR-240 RDF/OWL 导出与图谱画布保持一致](decisions/DR-240-owl-graph-alignment.md)（proposed；implemented） ／ [OWL-VIEW-01 验收映射](acceptance.json)。

## 评测中的拒答

[DR-241 评测单独计算拒答，并支持自有题集](decisions/DR-241-eval-refusal.md)（proposed；implemented） ／ [EVAL-REFUSE-01 验收映射](acceptance.json)。

## 问数质量

[DR-242 问数质量页，以及从没答成的提问里找别名](decisions/DR-242-answer-quality.md)（proposed；implemented） ／ [QA-HEALTH-01 验收映射](acceptance.json)。

## 从问数结果发起动作

[DR-243 从问数结果选中对象发起动作，发起前核对状态](decisions/DR-243-result-actions.md)（proposed；implemented） ／ [RESULT-ACTION-01 验收映射](acceptance.json)。

## 源库全表查询

[DR-244 本地没有取全时，到 PostgreSQL 源库全表上查询和核对](decisions/DR-244-full-table-source.md)（proposed；implemented） ／ [SOURCE-FULL-01 验收映射](acceptance.json)。

## 英文快速入门与图谱页

[DR-246 英文快速入门与图谱页](decisions/DR-246-english-quickstart.md)（proposed；implemented） ／ [EN-START-01、UI-I18N-03 验收映射](acceptance.json)。

## Excel 建表

[DR-247 上传的 Excel 按工作表建表](decisions/DR-247-excel-tables.md)（proposed；implemented） ／ [UPLOAD-EXCEL-01 验收映射](acceptance.json)。

## 一条 SQL 算出多项指标

[DR-248 各项与自己的那一列比较](decisions/DR-248-own-column.md)（proposed；implemented） ／ [MET-COLUMN-01、02 验收映射](acceptance.json)。

## 简易版

[DR-249 简易版与专业版](decisions/DR-249-simple-mode.md)（proposed；implemented） ／ [SIMPLE-01 验收映射](acceptance.json)。

## 智能体的本体上下文

[DR-250 智能体拿到问题涉及的本体内容](decisions/DR-250-agent-context.md)（proposed；implemented） ／ [AGENT-CTX-01 验收映射](acceptance.json)。

## 等待构建与上传库范围（DR-251）

[DR-251 等待构建不空转，别人上传表格不让提问作废](decisions/DR-251-wait-and-upload-scope.md)（proposed；implemented） ／ [WAIT-SCOPE-01 验收映射](acceptance.json)。

## 智能体取数

[DR-252 本体对话和根因诊断查询实际数据](decisions/DR-252-agent-live-data.md)（proposed；implemented） ／ [AGENT-DATA-01 验收映射](acceptance.json)。

## 首页与导航

[DR-253 首页、导航和统一的页面样式](decisions/DR-253-home-and-navigation.md)（proposed；implemented） ／ [HOME-01 验收映射](acceptance.json)。

## 评测实际问数

[DR-254 评测实际问数，可以用自己的题](decisions/DR-254-evaluate-real-answers.md)（proposed；implemented） ／ [EVAL-REAL-01 验收映射](acceptance.json)。

## 页面内容取自当前数据

[DR-255 页面内容取自当前数据，不预设表名](decisions/DR-255-pages-follow-current-data.md)（proposed；implemented） ／ [PAGE-DATA-01 验收映射](acceptance.json)。

## 评审、可视化与设置页面

[DR-256 评审、可视化、数据质量等页面更新并提供英文](decisions/DR-256-review-charts-settings-pages.md)（proposed；implemented） ／ [PAGE-LANG-01 验收映射](acceptance.json)。

## 本体构建页面

[DR-257 本体构建页面整理并提供英文](decisions/DR-257-build-page.md)（proposed；implemented） ／ [BUILD-PAGE-01 验收映射](acceptance.json)。

## 页面脚本拆分

[DR-258 页面脚本从 index.html 拆成模块](decisions/DR-258-ui-page-scripts.md)（proposed；implemented） ／ [UI-SPLIT-01 验收映射](acceptance.json)。

## 后端路由拆分

[DR-259 server.py 的路由按功能拆成独立文件](decisions/DR-259-server-route-blueprints.md)（proposed；implemented） ／ [SERVER-SPLIT-01 验收映射](acceptance.json)。

## 构建流程拆分

[DR-260 本体构建与关系裁决按步骤拆分](decisions/DR-260-build-run-steps.md)（proposed；implemented） ／ [BUILD-SPLIT-01 验收映射](acceptance.json)。

## 页面状态与查询页

[DR-261 页面在没有本体、没读到数据时说明下一步](decisions/DR-261-page-states-and-query-pages.md)（proposed；implemented） ／ [UI-STATE-01 验收映射](acceptance.json)。

## 静态文件压缩

[DR-262 静态文件压缩并协商缓存](decisions/DR-262-static-compression.md)（proposed；implemented） ／ [UI-LOAD-01 验收映射](acceptance.json)。

## 评测题类型

[DR-263 自带评测题标出类型，成绩按类型查看](decisions/DR-263-evaluation-question-types.md)（proposed；implemented） ／ [QA-EVAL-TYPE-01 验收映射](acceptance.json)。

## 逐页矩阵检查

[DR-264 逐页矩阵检查收进界面检查](decisions/DR-264-page-sweep.md)（proposed；implemented） ／ [UI-SWEEP-01 验收映射](acceptance.json)。

## 答案工具与指标预警

[DR-265 答案工具与指标预警](decisions/DR-265-answer-tools-and-metric-alerts.md)（proposed；implemented） ／ [ANSWER-TOOLS-01 验收映射](acceptance.json)。

## 服务端提示的英文

[DR-266 服务端提示的英文](decisions/DR-266-english-server-messages.md)（proposed；implemented） ／ [SERVER-MESSAGES-01 验收映射](acceptance.json)。

## 过期成绩的说明与第一条预警

[DR-267 过期成绩的说明与第一条预警](decisions/DR-267-stale-results-and-first-alert.md)（proposed；implemented） ／ [STALE-RESULTS-01 验收映射](acceptance.json)。

## 没有接入模型时的本地回答

[DR-268 没有接入模型时的本地回答](decisions/DR-268-local-answers.md)（proposed；implemented） ／ [LOCAL-ANSWERS-01 验收映射](acceptance.json)。

## 同比、环比和两期比较

[DR-269 同比、环比和两期比较](decisions/DR-269-period-change.md)（proposed；implemented） ／ [PERIOD-CHANGE-01 验收映射](acceptance.json)。

## 不用模型的评测

[DR-270 不用模型的评测与取数范围核对](decisions/DR-270-free-evaluation.md)（proposed；implemented） ／ [FREE-EVAL-01 验收映射](acceptance.json)。

## 按所问单位回答

[DR-271 按所问单位回答与只问一个](decisions/DR-271-units-and-single-answers.md)（proposed；implemented） ／ [UNITS-01 验收映射](acceptance.json)。

## 不用模型的查询计划

[DR-272 不用模型的查询计划单独成模块](decisions/DR-272-local-plan-module.md)（proposed；implemented） ／ [LOCAL-PLAN-01 验收映射](acceptance.json)。
