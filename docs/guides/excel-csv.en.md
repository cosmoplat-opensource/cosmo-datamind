# Ask questions about Excel or CSV files

[中文](excel-csv.md)

You do not need a database to start. Upload an Excel workbook and DataMind makes one table per sheet and finds how the tables relate. Choose which column to calculate, then ask. You do not need a model key or a configuration file.

This guide uses [shop.xlsx](https://github.com/cosmoplat-opensource/cosmo-datamind/raw/master/examples/shop.xlsx) from the repository, a synthetic shop with three sheets: customers, products and orders. Excel tables and the simple version are available from version 1.2.8.

## 1. Start

```bash
docker run -d --pull always --name datamind -p 127.0.0.1:8092:8092 \
  -v datamind-workdir:/app/workdir -e DATAMIND_SAMPLE_LANG=en \
  ghcr.io/cosmoplat-opensource/cosmo-datamind:latest
```

Open the simple version at http://127.0.0.1:8092/simple?lang=en. Your file goes only to the server you just started and is stored in the `datamind-workdir` volume.

## 2. Upload and build the ontology

Click **Upload Excel or CSV** and choose `shop.xlsx`, or drop the file on the page. Then click **Build ontology**. DataMind works out what each table stands for and which columns connect them, and checks this against the data.

Click **View objects and connections** to see the graph and the two checked connections: `orders` to `customers` through `customer_id`, and `orders` to `products` through `product_id`. Later answers only use checked connections.

## 3. Choose what to calculate

Under **First, add a number to calculate**, choose:

- In `orders`, take `amount` and add it up
- Date column: `order_date`
- Only some rows (by `status`): tick `paid`, so refunds are left out
- Call it `Sales`

Click **Save and show** to see sales by month:

| Month | Sales |
| --- | ---: |
| 2026-01 | 82,874 |
| 2026-02 | 56,554.5 |
| 2026-03 | 67,639 |
| 2026-04 | 32,327.5 |
| 2026-05 | 38,962.5 |
| 2026-06 | 36,624.5 |

To recheck a figure in Excel, filter the `orders` sheet to `status` = `paid` and `order_date` in January 2026. The `amount` column adds up to 82,874.

## 4. Ask

Type `Top 5 customers by Sales`, or choose from the lists. Every answer says how it was calculated, which dates the data covers and which tables it used. You can view the SQL and download the table as CSV.

![An answer in the simple version: a bar chart and table of sales by customer, with the calculation below](../img/en-simple-mode.png)

- If a word is not in your data, the page says which one and lists what you can choose.
- When you upload the file again, the ontology and your numbers are kept. Numbers that no longer work, for example because a column was renamed, are listed by name. If there are new tables, click **Update** to add them to the ontology.

## The same steps in the full version

**Full version** at the top right opens the complete workbench, with the ontology graph, relationship review, composite metrics and data governance. Both versions use the same data, ontology and metrics, so work done in one shows up in the other. To do everything in the full version, follow the steps below. Its Build ontology page is still in Chinese, so the labels are given with a translation.

### Upload

Open Ontology > Build ontology, click **+ 上传资料** (upload files) and choose `shop.xlsx`. The source **上传数据库** (uploads) then shows 3 tables:

| Sheet | Table | Rows |
| --- | --- | ---: |
| `customers` | `shop_customers` | 6 |
| `products` | `shop_products` | 5 |
| `orders` | `shop_orders` | 240 |

Tables are named `file_sheet`. A workbook with one sheet uses the file name alone, and so does a CSV file.

### Build the ontology and check the relationships

1. Choose **上传数据库** (uploads) as the data source.
2. Name it `My shop`, describe the scope as "customers, products and orders", and click **构建** (build).
3. When it finishes, click **在本体图谱中查看** (view in the ontology graph).

A workbook does not say how its sheets relate. These two relationships are inferred from the values and verified:

| From | To | Join column |
| --- | --- | --- |
| `shop_orders` | `shop_customers` | `customer_id` |
| `shop_orders` | `shop_products` | `product_id` |

### Register a metric from a file

[shop_metrics.json](../../examples/shop_metrics.json) registers one metric: the total amount of paid orders by order date. Refunded orders are left out.

```bash
docker exec datamind python quick_build.py /app/workdir/uploads.db /app/workdir/built_shop.json \
  "My shop with metrics" --metrics examples/shop_metrics.json
```

Reload the page and choose the uploads database in the selector at the top left. On the Ontology graph page select `My shop with metrics`, click **Ask about this ontology** and type `Sales by month`. The result is the same as above.

For your own workbook, change the table, columns and filters in the metrics file and copy it into the container with `docker cp`. If a table or column name is wrong, the build stops and names the metric. To ask free-form questions without registering metrics, [add a model](own-database.en.md#2-add-a-model-optional).

## Preparing a workbook

- **Put column names in the first row**, each one different. Title rows above them are skipped, and merged headers of two or three rows are combined.
- **Keep one record per row.** A "Total" row at the bottom is read as an ordinary record, so delete it before uploading or sums will count it twice.
- **Use Excel's date format for dates.** They are stored as text like `2026-01-05` and can be grouped by month.
- **Format codes with leading zeros as text**, and `007` stays `007`.
- **Formulas use their saved results.** If a program exported the file and it was never calculated, open it in Excel and save it once.
- Hidden sheets are not read. Cells with errors such as `#N/A` are treated as empty.

To update the data, upload a file with the same name again and its tables are replaced. Deleting the file also deletes its tables.

## If something goes wrong

Upload messages are in Chinese.

- **An `.xls` file made no table**: the old format cannot be read. Save it as `.xlsx`.
- **列名重复或清洗后冲突**: two columns have the same name, or differ only in spaces or punctuation. Rename one.
- **文件名与另一资料的表名冲突**: another file already made a table with this name. Rename the file.
- **请求体过大**: the upload is over the size limit. Split the file, or use a [database](own-database.en.md).

Stuck? [Tell us where](https://github.com/cosmoplat-opensource/cosmo-datamind/issues/new?template=own_database.yml), with the error and the column names. Please do not post real data.
