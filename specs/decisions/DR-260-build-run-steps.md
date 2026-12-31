# DR-260 · 本体构建与关系裁决按步骤拆分

状态：proposed。日期：2026-12-31。
实现交付状态：implemented。

关联：[DR-259](DR-259-server-route-blueprints.md)，验收见 [BUILD-SPLIT-01](../acceptance.json)。

## 上下文

- 对话式构建写在 `build_inquire` 一个约 600 行的函数里，关系裁决写在 `_adjudicate_ir` 一个约 570 行的函数里。各步骤共用几十个局部变量，改一步时难以判断影响到哪里。
- 两个函数决定构建出的图谱内容，拆分不能改变结果。

## 决定

1. 构建流程放进 `srv_build.py`。`BuildRequest` 是校验过的请求；`BuildRun` 的每个步骤是一个方法，按 `STEPS` 的顺序执行，中间结果是对象的属性。
2. 某一步失败时先发出 `error` 事件，再结束整个流程，后面的步骤不执行。
3. 关系裁决放进 `relation_adjudication.py`。每条关系依次尝试单列键、角色键、复合键和类别作用域键。取值比对函数放进 `key_values.py`。
4. 补齐提议、并入已有本体、码表关系和构建记录等整理函数放进 `build_assembly.py`，`srv_build.py` 直接导入。
5. 裁决模块不依赖 Web 层和智能体引擎。语义复审要调用大模型，由调用方以函数传入；不传时记为未复审。
6. `server.py` 保留请求校验、作业登记和 `_adjudicate_ir` 的入口。
7. 判据、阈值、步骤名和提示文字都不改。

## 验证方法

- 用一批结构不同的数据库，让新旧代码处理相同的模型提议，逐字比较裁决输出。
- 用固定回复代替大模型，跑新建、二次比较、继续构建、限定表范围、离线降级、并行冲突和各类报错，比较事件流和写出的图谱文件。

## 后果

- 新增步骤时写一个方法并加入 `STEPS`，步骤名同时登记到 `docs/pipelines/ontology_build.yaml`。
- 测试替换裁决用到的函数时，对象是 `relation_adjudication` 或 `key_values`，不再是 `server`。
