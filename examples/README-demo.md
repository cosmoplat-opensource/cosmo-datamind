# 演示数据与本体文件

[快速入门](../QUICKSTART.md)与制造运营演示使用两份不同的数据。复算时先核对数据库文件、业务日期和筛选条件。

| 使用场景 | 数据来源 | 核对内容 |
| --- | --- | --- |
| 快速入门 | [建表脚本](sample_db.sql) | 创建 6 张表。按订单月份核算 613 笔订单的销售收入、毛利和毛利率。 |
| 制造运营演示 | `examples/demo_metrics.db` | 108 张业务表合计 309,353 行。可核对订单、交付、物料消耗、质量检验、设备运行和财务记录。 |

行数按 SQLite 中的业务表逐表求和，包含维表、事实表和汇总表，不含内部表和视图。同一笔业务可以同时出现在明细和汇总中，不能用总行数表示订单数或交易量。

## 运行与复核

在仓库根目录按[安装说明](../INSTALL.md)准备环境。以下命令先检查业务数据，再用临时目录中的本体和示例记录启动服务。试用过程中新增的会话和编辑不会写回仓库自带的 `workdir`。

```bash
python scripts/demo108_checks.py examples/demo_metrics.db
demo_dir="$(mktemp -d)"
cp -R workdir "$demo_dir/workdir"
DATAMIND_WORKDIR="$demo_dir/workdir" DATAMIND_DB="$PWD/examples/demo_metrics.db" python server.py
```

打开[本地工作台](http://127.0.0.1:8092)。结束试用时，按 Ctrl+C 停止前台服务。需要保留编辑结果时，请保存本次使用的临时工作目录。

[数据生成脚本](../scripts/build_demo_108_db.py)按业务过程生成模拟数据。[检查脚本](../scripts/demo108_checks.py)核对外键引用、单据关联、金额和日期等。`failed` 为空表示该脚本列出的检查均已通过。另可按[字段治理操作示例](../docs/guides/governance-review.md)复算全部订单与已交付订单的差额。

## 本体文件清单

下表列出 `workdir/` 随仓提供的 18 份构建结果。对象数和关系数取自各文件保存的列表。关系数包含不同审核状态的记录，不能作为已核实的连接条件数。实际参与查询的表和连接以结果中的 SQL 为准。

| 文件 | 对象数 | 关系数 |
| --- | ---: | ---: |
| `built_01fd30.json` | 8 | 0 |
| `built_04f7b1.json` | 1 | 0 |
| `built_05c8d1.json` | 49 | 0 |
| `built_198e50.json` | 115 | 267 |
| `built_1f2ee6.json` | 9 | 10 |
| `built_2510b2.json` | 22 | 16 |
| `built_2d74f0.json` | 108 | 265 |
| `built_564f1f.json` | 1 | 0 |
| `built_7e80b6.json` | 108 | 122 |
| `built_8c3354.json` | 16 | 13 |
| `built_9c3fd1.json` | 19 | 16 |
| `built_a3d790.json` | 108 | 119 |
| `built_a50793.json` | 8 | 0 |
| `built_ba33bb.json` | 19 | 24 |
| `built_bd2fec.json` | 10 | 9 |
| `built_be59bc.json` | 109 | 124 |
| `built_f450b6.json` | 23 | 23 |
| `built_qsdemo.json` | 6 | 6 |

`demo_ir.json` 和 `app_ontology_ir.json` 分别保存演示本体和应用本体，不计入上表。`edits_demo.json` 与 `edits_built_1f2ee6.json` 保存对象别名的编辑示例。复核历史图谱时，先检查原来绑定的表和字段是否仍然存在。能打开一个构建结果，不代表当前数据库可以重现当时的查询。

## 历史记录与本地配置

- `ont_chats.json`、`action_log.json`、`qa_feedback.json` 和 `ont_usage.json` 保存历史会话、动作记录、问答反馈和使用统计。`eval_results.json` 与 `skill_compare.json` 是历史评测和技能对比记录。部分记录来自旧版数据库，不宜据此判断当前数据或模型性能。
- `ont_rules.json`、`qa_skills.json` 和 `action_types.json` 提供规则、问数技能与动作类型示例。内置的[本体构建技能](../skills_seed/ontology-semi-auto/SKILL.md)可在没有上游本体引擎时使用。
- 服务地址、访问凭据和上传文件由部署人员在本机管理。演示时使用新的工作目录或示例副本，避免覆盖已有的会话和编辑。

## 测试与验收

按[开发与测试](../docs/guide/README.md#开发与测试)运行检查。结果按本次检出的版本和实际环境统计。未安装上游本体引擎时，依赖该引擎的用例会列为条件跳过。检查点的统计方法见[架构说明](../ARCHITECTURE.md)。
