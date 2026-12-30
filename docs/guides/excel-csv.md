# 用 Excel 或 CSV 表格提问

[English](excel-csv.en.md)

手头只有表格文件时，不用先准备数据库。上传一份 Excel，DataMind 把每个工作表建成一张表，找出表之间的关系。选好要统计哪一列，就可以提问。全程不需要模型密钥，也不用写配置文件。

文中用仓库自带的 [shop.xlsx](https://github.com/cosmoplat-opensource/cosmo-datamind/raw/master/examples/shop.xlsx)，里面是合成的小店数据，有客户、商品和订单三个工作表。Excel 建表和简易版从 1.2.8 起提供。

## 1. 启动

```bash
docker run -d --pull always --name datamind -p 127.0.0.1:8092:8092 \
  -v datamind-workdir:/app/workdir \
  ghcr.io/cosmoplat-opensource/cosmo-datamind:latest
```

打开简易版 http://127.0.0.1:8092/simple 。文件只传到你自己启动的这个服务，保存在 `datamind-workdir` 卷里。

## 2. 上传，选要统计的数

点“上传 Excel 或 CSV”，选 `shop.xlsx`，也可以把文件拖进页面。上传后页面下方出现“先添加一个要统计的数”，依次选：

- 把 `orders` 里的 `amount` 加起来
- 日期看 `order_date`
- 只算一部分（按 `status` 选），勾选 `paid`，退款订单不算
- 叫它“销售额”

点“保存并查看”，得到每月的销售额：

| 月份 | 销售额 |
| --- | ---: |
| 2026-01 | 82,874 |
| 2026-02 | 56,554.5 |
| 2026-03 | 67,639 |
| 2026-04 | 32,327.5 |
| 2026-05 | 38,962.5 |
| 2026-06 | 36,624.5 |

用 Excel 复算：在 `orders` 表里筛选 `status` 为 `paid`、`order_date` 在 2026 年 1 月，`amount` 合计应为 82,874。

## 3. 提问

输入“销售额最高的前5个 customers”，或者在下拉框里点选。每个答案都写明怎么算的、数据从哪天到哪天，可以查看 SQL，也可以下载成 CSV。

![简易版的答案：销售额按客户排名的条形图和表格，下方是计算方法](../img/simple-mode.png)

- 问到表格里没有的词，页面会说明哪个词没有对上，并列出可以点选的内容。
- 点页面下方的“读到 3 张表，2 处对应关系”，可以看到 `orders` 与 `customers`、`products` 是用哪一列对上的。对应关系是从取值推断并核验的。
- 重新上传同名文件后，还能算的数会保留，算不了的会列出名称。

## 在专业版里做同样的事

右上角的“专业版”是完整的工作台，可以查看图谱、复核关系、登记组合指标和做数据治理。简易版里登记的数在专业版的指标中也能看到。不经过简易版时，步骤如下。

### 上传

打开“本体工程”的“本体构建”，点“+ 上传资料”，选 `shop.xlsx`。上传后“上传数据库”显示 3 张表：

| 工作表 | 表名 | 行数 |
| --- | --- | ---: |
| `customers` | `shop_customers` | 6 |
| `products` | `shop_products` | 5 |
| `orders` | `shop_orders` | 240 |

表名是“文件名_工作表名”。文件里只有一个工作表时，直接用文件名。CSV 文件一份对应一张表，同样用文件名。

### 建本体，核对关系

1. 数据源选“上传数据库”。
2. 名称填 `My shop`，建模范围写“客户、商品和订单”，点“构建”。
3. 建完点“在本体图谱中查看”。

表格里没有声明表之间的关系，下面两条是从取值推断并核验的：

| 来源 | 目标 | 连接字段 |
| --- | --- | --- |
| `shop_orders` | `shop_customers` | `customer_id` |
| `shop_orders` | `shop_products` | `product_id` |

### 用文件登记指标，提问

[shop_metrics.json](../../examples/shop_metrics.json) 登记了一个指标：已付款订单的金额合计，按下单日期统计，退款订单不算。

```bash
docker exec datamind python quick_build.py /app/workdir/uploads.db /app/workdir/built_shop.json \
  "My shop with metrics" --metrics examples/shop_metrics.json
```

刷新页面，左上角“当前数据库”选“上传数据库”，在“本体图谱”里选 `My shop with metrics`，点“基于此本体问数”，输入“按月统计销售额”，结果与上面相同。

换成自己的表格时，照着改 `metrics.json` 里的表名、列名和筛选条件，再用 `docker cp` 把文件放进容器。写错表名或列名，构建会停下并说明是哪个指标。想不登记指标直接提问，需要[配置模型](own-database.md#2-配置模型可选)。

## 表格怎么写才好识别

- **第一行是列名**，每列名称不同。上方有标题行时会自动跳过，两三行的合并表头会合成一行。
- **一行一条记录**。末尾的“合计”行会被当成一条普通记录，上传前请删掉，否则求和会重复。
- **日期用 Excel 的日期格式**，会存成 `2026-01-05` 这样的文本，可以按月统计。
- **编号有前导零时设成文本格式**，`007` 会原样保留。
- **公式取保存时的计算结果**。程序导出、没有计算过的文件，先用 Excel 打开并保存一次。
- 隐藏的工作表不会读取。`#N/A` 这类出错的单元格按空值处理。
- 指标定义表（有“指标名称”和“指标说明”或“计算逻辑”两列）和数据字典（有“表名”和“字段名”两列）不建表，构建时作为资料使用。

文件更新后，用同样的文件名再传一次，表会整体替换。删除资料时，由它建的表也会一起删除。

## 遇到问题

- **`.xls` 文件没有建表**：旧格式读不了，用 Excel 另存为 `.xlsx`。
- **提示“列名重复或清洗后冲突”**：两列同名，或只差空格、标点。改掉一个再传。
- **提示“文件名与另一资料的表名冲突”**：已经传过同名的表，换一个文件名。
- **提示“请求体过大”**：单次上传有大小限制，拆分文件，或改用[数据库](own-database.md)。

卡住了，欢迎[填这张表单](https://github.com/cosmoplat-opensource/cosmo-datamind/issues/new?template=own_database.yml)，附上报错和列名即可，不要贴真实数据。
