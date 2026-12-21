# DR-199 · 流式接口支持精确作答；被截断的候选结果单独计票

状态：accepted。日期：2026-12-16。
实现交付状态：implemented。
关联：部分取代 [DR-079](DR-079-bird-comparison-exact-answer-and-key-names.md) 第 1 项中「流式接口暂不支持该选项」，以及 [DR-081](DR-081-candidate-vote-and-hybrid.md) 第 1 项的接口范围和分组规则；两份记录的其余内容和实验数字不变。

## 上下文

DR-079 规定精确作答（`answer_style: "exact"`）只在同步接口 `/api/chat` 提供，流式接口 `/api/chat/stream` 不支持。DR-081 在同步接口上增加了多路候选（`candidates: k`，k ≤ 3）与按执行结果投票。界面问数走流式接口，因此用不到这两项。

DR-081 按结果行分组投票时，直接比较各候选返回的行。查询结果超过行数上限或单元格长度上限时，返回的只是完整结果的一部分；两路候选返回的前若干行相同，不能说明它们的完整结果相同，却会被计为同一组而得到多数票。

本记录描述 2026-12-15 提交（e4900db）中 `server.py` 的行为变更。DR-079、DR-081 原文保留，不回改。

## 决定

- 同步接口与流式接口共用同一入口 `_requested_chat` 处理精确作答：`candidates` 的校验（1 至 3 的整数，仅在精确作答时生效）、候选执行、投票和响应格式一致。
- 流式接口收到 `answer_style: "exact"` 时，等候选选择完成后再发送事件，顺序为各执行步骤（`step`）、选中候选的结果（`result`）、最终答复（`done`）。落选候选的 SQL 和结果不作为 `result` 事件发送。参数无效或执行出错时发送 `error` 事件；流式调用的运行记录在出现 `error` 事件时记为 error。
- 候选结果带有行数截断或单元格截断标记（`truncated`、`truncated_cells`）时，该候选单独成组，不与其他候选合并计票。
- `candidate_vote` 步骤的说明按实际取得结果的候选数计，写明结果组数、所选结果的票数，最高票数相同时注明。
- 流式精确作答等待期间每 4 秒发送一条 `status` 事件；总时限 320 秒，超时发送 `error` 事件。超时或客户端断开时置位本次问数的取消信号：后台线程（含多路候选线程）在下一次模型调用前后和查询执行中检查该信号并停止，不再在无人接收结果时继续调用模型或执行查询。

以下内容在本次变更前已是代码行为，DR-081 的文字未写全，这里一并记下，不属于本次变更：分组时忽略列名和行序，保留重复行的数量、布尔类型和整数精度，浮点数统一到 6 位小数；最高票并列且选择函数未返回有效下标时取并列组中的第一组；空结果组不与有数据的组比票数（DR-098）。

## 后果

- 精确作答在流式接口上没有逐步推送：候选全部执行完才开始发事件，等待时间与同步接口相同。
- 被截断的结果各自成组，三路候选都被截断时每组一票，按并列规则选择；这种情况下投票不提供额外的一致性依据。
- DR-081 的开发集和测试集数字是在同步接口、变更前的分组规则下取得的。本次变更后没有重跑对比实验，本记录不提供新的准确率数字。

## 复核入口

`tests/unit/test_qa_vote.py::test_partial_rows_do_not_form_a_false_majority`；`tests/unit/test_qa_response_paths.py` 中的 `test_exact_stream_emits_only_selected_results` 与 `test_exact_candidate_errors_match_across_transports`。超时与取消：`tests/unit/test_qa_review_fixes_1216.py` 中的 `test_exact_stream_timeout_stops_the_background_work_at_the_next_model_call_or_query` 与 `test_a_cancelled_question_does_not_start_or_finish_a_query`。
