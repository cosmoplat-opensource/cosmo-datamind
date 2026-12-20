# DR-213 · 给使用方智能体的 skills，并自动核对 skill 和接入文档里提到的东西

状态：accepted。日期：2026-12-21。
实现交付状态：implemented。

## 上下文

`skills_seed/` 里的六个 skill 都是构建流程注入给模型的建模方法。接入 DataMind 的外部智能体没有可读的使用说明，只能从工具名和描述去猜：先做什么、哪些状态能当结论、什么情况必须拒绝。

[NVIDIA/auto-ontology](https://github.com/NVIDIA/auto-ontology) 的做法有三点值得借鉴：

- **按使用者角色分 skill。** 分为部署、建模与发布、问数与核验三个，并写明各类事情归哪个 skill、内容以哪里为准。
- **每个 skill 带契约和评测题。** 契约写明输入输出、状态、关卡、必须拒绝的情形和交接对象。评测题里很大一部分是拒绝类的题。
- **用测试核对 skill 的说法。** 他们的 `check_skill_claims.py` 从 skill 文本里抽出接口、工具名、环境变量、路径和链接，逐一和代码核对。

我们这边也出过同样的问题：接入指南和 PyPI 包 README 的工具表漏了 `search_docs`，直到 DR-212 才发现。

## 决定

1. 新增 `skills/` 目录，与 `skills_seed/` 分开，放三个 skill：
   - `datamind-setup`：启动、接入 MCP、用 `check_readiness` 证明就绪、排查连接。
   - `datamind-query`：问数与核验，包括提议动作和跟踪审批。
   - `datamind-ontology-build`：发起和跟踪构建、读验收结论、整理人审清单。

   每个 skill 有三个文件：
   - `SKILL.md`：front matter 写明用于什么、不用于什么，以及不用于的情况交给哪个 skill。正文只写顺序和陷阱，不抄工具表，工具以 MCP 握手为准。
   - `contract.yaml`：工作流程的输入输出、必填字段、状态、关卡、必须拒绝的情形（`fail_closed_when`）、交接对象。
   - `evals.json`：至少 8 道题。其中至少 2 道应当交给别的 skill 或不调用工具；本 skill 的题里至少 3 道是拒绝类的题，断言以“不”开头。
2. 给使用方的索引放在 `skills/README.md`：读哪个 skill、哪件事归哪个 skill、哪些内容以哪里为准。根目录的 `AGENTS.md` 已在 `.gitignore` 里留给维护者本地使用，这里不占用。
3. `tests/meta/test_agent_skills.py` 核对 skill 文件、索引和接入文档：
   - 形似工具名的词都是真实的工具。动作结论的 `next` 代码和契约里的流程名除外。
   - 接入文档里列某个 MCP 服务的工具表，要列全；写明“等 / and more”的行只要求列出的都存在。
   - 提到的 `/api/...` 接口在 Flask 路由表里存在；提到的 `DATAMIND_*` 环境变量有代码读取；提到的 MCP 命令是打包声明的入口。
   - 反引号里的仓库文件和命令存在，相对链接能打开。
   - front matter、契约和评测题符合上面的形状。
4. 智能体工坊的导出包在智能体开放了任一问数工具时，带上 `.claude/skills/datamind-query/`（`SKILL.md` 和 `contract.yaml`），Claude Code 在项目里自动加载。指向仓库的相对链接改为 GitHub 地址。

## 备选

- 把 skill 写进 `skills_seed/`：那里的内容会被注入构建流程的提示词，用途不同，混在一起会污染构建。
- 在根目录放 `AGENTS.md`：与维护者的本地文件冲突，拉代码时会覆盖或报错。
- 让模型自动评测 skill：需要调用外部模型和付费评测，不放进 CI。评测题先作为人工和后续评测的依据。

## 后果

- 评测题目前只校验形状，没有自动运行。以后接入评测时，可以对比装与不装 skill 的表现。
- 新增或改名工具时，要同步更新 skill 和接入文档，否则元测试失败。

验收见 [SKILL-01 至 SKILL-04](../acceptance.json)、[skill 核对测试](../../tests/meta/test_agent_skills.py)，以及[使用方索引](../../skills/README.md)。
