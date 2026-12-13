# DR-029 · OpenAI 兼容运行时与回归隔离

- **状态**　accepted
- **日期**　2026-08-02
- **关联**　[DR-003](DR-003-runtime-neutral-naming.md)、[DR-017](DR-017-engine-settings.md)、[DR-027](DR-027-business-aliases-and-change-audit.md)

## 接入方式

`openai_runtime.py` 向兼容 Chat Completions 的服务发起请求。配置项包括 `DATAMIND_LLM_BASE`、`DATAMIND_LLM_KEY` 和 `DATAMIND_LLM_MODEL`。通过 `CLAW_DRIVER=openai` 选择驱动。服务地址、可用模型和请求参数以所接入服务的配置为准。

登记配置、取得模型列表、收到有效的回复正文是三个独立结果。在线测试检查响应结构和正文，只有推理字段而无正文的响应不能交给后续步骤解析。仅保存配置不能证明服务可用。驱动按请求调用，连续问答所需的上下文由调用方提供。

## 测试数据隔离

`POST /api/ont/rebuild` 会清空指定图谱的草案。`test_all.py` 用示例本体副本建立回归专用图谱，在副本上验证重建等会清除编辑内容的操作。测试前检查服务是否已读到该图谱，结束后清理相关文件和规则。

需要核对编辑结果能否同步显示在总览、问数提示和评审页面的用例，须使用这些入口共同读取的数据。撤销操作以测试开始时的编辑栈深度为界，避免删除原有记录。上游引擎未安装时，依赖该引擎的检查单独标记为跳过。
