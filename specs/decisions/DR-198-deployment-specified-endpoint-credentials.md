# DR-198 · 部署环境指定的端点凭据在界面只读

状态：accepted。日期：2026-12-16。
实现交付状态：implemented。
关联：部分取代 [DR-096](DR-096-endpoint-credentials-stay-with-their-endpoint.md) 的第二条决定；DR-096 的其余条目不变。

## 上下文

DR-096 规定「环境变量优先」只对进程启动时已存在的变量成立，同时保留了一个例外：Key 可由界面保存的配置补位，即使 `DATAMIND_LLM_KEY` 在启动时已由部署方给出。这个例外留下两种情况：

1. 部署方指定了端点地址和 Key，界面仍可保存另一个 Key 并写入进程环境，部署方给出的 Key 被替换。
2. 本地配置文件里保存的 Key 属于另一个端点（此前在界面配置过别的服务商），启动时端点由部署环境指定，本地 Key 被发往部署方的端点。

各运行时自己的 Key 变量（`OPENAI_API_KEY` 等 `ENGINE_KEY_VARS`）此前不在启动快照内，界面可以覆盖或清除部署方注入的值。

本记录描述 2026-12-15 提交（e4900db）中 `srv_engine.py`、`bp_engine.py` 的行为变更。DR-096 原文保留，不回改。

## 决定

- 启动快照 `_ENV_LOCKED_AT_BOOT` 覆盖 `LLM_ENV` 的全部五项（端点、Key、模型、超时、回复上限）和 `ENGINE_KEY_VARS`。快照内的变量不被本地配置覆盖，也不被清除；Key 不再例外。
- `GET /api/engine/config` 的 `llm.env_locked` 包含 `key`，并新增 `locked_keys` 列出由部署环境指定的运行时 Key 变量。界面据此把对应输入项显示为只读。
- `POST /api/engine/config`：
  - 对快照内的字段提交与当前值不同的非空值，返回 400，不保存。
  - 提交快照内的运行时 Key 变量，返回 400。
  - Key 已由部署环境指定而端点地址与部署环境的地址不一致时，返回 400，要求在部署环境中同时设置端点地址和 Key。
  - 更换已保存的端点地址而请求中没有 Key 字段时，返回 400，要求同时提供新地址的 Key。同一端点只改模型等其他字段时，不带 Key 字段表示沿用已保存的 Key。
  - 端点地址为空时，已保存的 Key 一并移除。
  - `base`、`key`、`model` 须为字符串；超过长度上限（LLM 字段 400 字符，运行时 Key 200 字符）返回 400，不再截断后保存。
- 应用配置时（`_apply_engine_cfg`），本地保存的 Key 只在本地保存的端点地址与当前生效的端点地址一致（忽略末尾斜杠）时写入进程环境；不一致或本地未保存端点时不使用该 Key。
- 界面修改运行时 Key 变量后，先从进程环境移除该变量，再按保存后的配置重新应用。

## 后果

- 部署方通过环境变量给出 Key 的实例，升级后界面不能再替换该 Key；需要更换时改部署环境并重启。
- 本地配置中与部署端点不一致的 Key 不再生效。此前依赖「部署环境给端点、界面补 Key」的部署，升级后需要把 Key 一并放入部署环境，或不在部署环境中指定端点。
- 清除本地配置不改变部署环境指定的值。
- 超长的值由截断保存改为拒绝，调用方会收到 400。

## 复核入口

`tests/unit/test_engine_credentials.py` 中的 `test_locked_engine_configuration_and_key_rotation` 与 `test_config_edit_is_atomic_and_preserves_locked_endpoint`。本记录未新增实测数据。
