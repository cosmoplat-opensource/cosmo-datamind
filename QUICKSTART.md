# 快速入门

本例用六张合成数据表回答一个问题，2026 年 4 月的销售毛利率比 3 月下降了多少？按订单月份汇总后，3 月为 **34.10%**，4 月为 **14.97%**，下降 **19.13 个百分点**。从建库到核对 SQL 均可在本机完成，无需配置模型服务。

[项目首页](README.md)介绍的是随仓提供的制造运营示例库。本例另建一个 SQLite 数据库，表结构和订单范围均有差异。两套示例的金额不能直接比较。

## 1. 安装

在 macOS 或 Linux 上安装 Python 3.10 或更高版本及 `sqlite3` 命令行工具，进入终端执行以下命令。

```bash
git clone https://github.com/cosmoplat-opensource/cosmo-datamind.git
cd cosmo-datamind
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

已有本地仓库时，在仓库根目录激活虚拟环境。部署方式和可选依赖见[安装部署](INSTALL.md)。

## 2. 生成示例数据库

[建表脚本](examples/sample_db.sql)会删除并重建同名表。以下命令为本次试用创建独立目录，避免覆盖已有数据库。在同一个终端中完成第 2 至第 4 步。

```bash
export DATAMIND_WORKDIR="$(mktemp -d)"
export DATAMIND_DB="$DATAMIND_WORKDIR/demo.db"
sqlite3 -bail "$DATAMIND_DB" < examples/sample_db.sql
```

六张表共 2,265 行。订单和生产记录覆盖 2025 年 12 月至 2026 年 5 月。

| 表名 | 每行记录的内容 | 行数 |
| --- | --- | ---: |
| `dim_customer` | 一个客户 | 5 |
| `dim_product` | 一种产品 | 5 |
| `dim_production_line` | 一条生产线 | 4 |
| `fact_sales_order` | 一笔销售订单 | 613 |
| `fact_production_output` | 一笔生产产出记录 | 910 |
| `dws_production_daily` | 一条生产线一天的实际产量和产出合格率 | 728 |

## 3. 构建本体并启动服务

```bash
python quick_build.py "$DATAMIND_DB" "$DATAMIND_WORKDIR/built_myfirst.json" 我的第一张本体
python server.py
```

打开[本地工作台](http://127.0.0.1:8092)，进入“本体图谱”，选择“我的第一张本体”。本次构建得到 6 个对象类型和 6 条关系。点击连线可以查看关联字段和验证依据。

样例表没有提供这 6 个对象类型的业务定义。对导出的 OWL 文件执行项目的 [SHACL 检查](docs/guides/ontology-contracts.md)时，报告会列出 6 项缺失的定义。表名和字段名可用于定位数据，业务含义仍需由数据负责人确认。

![六表示例图谱。四条灰色实线表示已验证关系，两条橙色虚线表示候选关系。](docs/img/01-ontology-graph.png)

| 关系状态 | 来源表 | 目标表 | 连接字段 |
| --- | --- | --- | --- |
| 已验证 | 销售订单 | 客户 | 两表的 `cust_id` |
| 已验证 | 销售订单 | 产品 | 两表的 `prod_id` |
| 已验证 | 生产产出 | 生产线 | 两表的 `line_id` |
| 已验证 | 生产日报 | 生产线 | 两表的 `line_id` |
| 候选 | 产品、销售订单各一条 | 生产产出 | `prod_id` 与 `output_id` |

本例未声明外键。产品编号 `prod_id` 的取值都能在产出记录编号 `output_id` 中找到，但两个编号分别标识产品和产出记录。把它们直接连接，会把订单错误地归到某笔产出记录上。核对订单对应的实际生产批次还需要订单与批次之间的分配记录。

## 4. 提问并核对结果

点击“基于此本体问数”，确认输入框上方显示“我的第一张本体”，输入“按订单月份统计销售毛利率”，然后点击“发送”。

![问数页已选中六表示例本体，输入框中是按订单月份统计销售毛利率的问句。](docs/img/02-pick-ontology.png)

本例用订单金额作为销售收入。每月的毛利率等于当月毛利合计除以当月订单金额合计，按百分比显示。订单表没有实际毛利字段，因此用订单金额减去成本计算毛利。这里采用月度合计数，直接平均逐笔订单的毛利率会改变不同金额订单的权重。

![月度销售毛利率折线图。2026 年 3 月为 34.10%，4 月为 14.97%，5 月为 14.71%。](docs/img/03-qa-result.png)

| 订单月份 | 订单数 | 销售收入（万元） | 毛利（万元） | 毛利率 |
| --- | ---: | ---: | ---: | ---: |
| 2025-12 | 110 | 258.89 | 89.07 | 34.40% |
| 2026-01 | 104 | 281.21 | 95.19 | 33.85% |
| 2026-02 | 93 | 214.73 | 74.13 | 34.52% |
| 2026-03 | 104 | 212.59 | 72.48 | 34.10% |
| 2026-04 | 94 | 251.09 | 37.58 | 14.97% |
| 2026-05 | 108 | 234.55 | 34.50 | 14.71% |

按未舍入的金额计算，3 月至 4 月销售收入增加了约 38.51 万元，成本从约 140.10 万元上升至 213.51 万元。成本增幅超过收入增幅，当月毛利减少。要进一步区分采购价格、用料或产品结构的影响，需要相应的明细数据。

在结果下方展开“查看 SQL”可检查实际执行的语句。以下只读查询用于独立复算，额外列出订单数，先用元汇总，再换算成万元。毛利率按未舍入的金额计算。

```sql
WITH monthly AS (
  SELECT substr(order_date, 1, 7) AS month,
         count(*) AS orders,
         CASE WHEN min(typeof(amount) IN ('integer', 'real')
                       AND amount BETWEEN -1.7976931348623157e308 AND 1.7976931348623157e308)
              THEN sum(amount) END AS revenue,
         CASE WHEN min(typeof(cost) IN ('integer', 'real')
                       AND cost BETWEEN -1.7976931348623157e308 AND 1.7976931348623157e308)
              THEN sum(cost) END AS costs
  FROM fact_sales_order
  GROUP BY substr(order_date, 1, 7)
)
SELECT month, orders,
       round(revenue / 10000.0, 2) AS revenue_wan,
       round((revenue - costs) / 10000.0, 2) AS profit_wan,
       round(100.0 * (revenue - costs) / nullif(revenue, 0), 2) AS gross_margin_pct
FROM monthly
ORDER BY month;
```

当月有订单金额缺失、包含文本或数值无效时，收入、毛利和毛利率均留空。仅成本无效时仍可显示收入。收入合计为零时，毛利率留空。某月没有订单时，查询不产生该月的记录。

## 5. 核对查询使用的表

点击“查看约束说明”。本体有 6 个对象类型、6 条关系。系统选出 6 张候选表和 4 条可用于查询的连接关系。最终 SQL 只读取 `fact_sales_order`，没有执行表连接。

![约束说明列出六张候选表、四条可选连接关系和一张实际用表。](docs/img/04-anchor-chain.png)

点击“在图谱中定位”。浅黄色粗边框标出销售订单表对应的对象。图中保留其他对象类型和连线，便于核对候选连接路径。

![图谱中的销售订单对象有浅黄色背景和粗边框，其余五张表未被本次 SQL 引用。](docs/img/05-graph-highlight.png)

在指定本体的严格校验模式下，跨表连接需要已验证或人工确认的连接依据。兼容模式允许同名等值键通过初步检查，仍会核对适用范围、复合键和重复计数风险。两端字段同名并不能证明业务含义相同。[问数执行流程](docs/pipelines/deep_qa.yaml)

## 常见问题

| 现象 | 核对方法 |
| --- | --- |
| 图谱列表里没有“我的第一张本体” | 核对服务与构建命令使用的工作目录。换终端后需重新指定同一工作目录和数据库。 |
| 页面提示使用备用查询计划 | 未取得引擎生成的计划时，系统尝试匹配内置模板。核对问句、日期范围、实际用表和 SQL。 |
| 无法按客户或区域计算毛利率 | 本例模板按订单月份汇总。其他分组需另写只读 SQL，或接入模型后检查生成的查询。 |
| 需要按产品线区分全部订单和已交付订单 | 改用[制造运营示例库](docs/guides/field-governance.md)。六表示例缺少订单状态和产品线维表。 |

## 未配置模型时的可用功能

安装依赖后，可在本地构建本体、查看图谱、运行只读 SQL 和执行支持的内置查询。自有数据库的表结构和统计条件必须与相应模板匹配。接入模型时，查询仍受本体范围、读表权限和已发布规则约束。[模型配置与问数教程](docs/TUTORIAL-llm-build-qa.md)

## 接入上游引擎（可选）

本例不依赖上游本体引擎。需要扩展会话式构建或使用其他运行时时，按[部署说明](INSTALL.md#上游本体引擎可选)配置 `DATAMIND_ENGINE_DIR`。完成试用后，按 Ctrl+C 停止前台服务。示例库和本体文件位于本次创建的临时目录，需长期保留时请另行保存。

[返回项目首页](README.md) · [功能与接入文档](docs/guide/README.md) · [设计决策与验收记录](specs/map.md)
