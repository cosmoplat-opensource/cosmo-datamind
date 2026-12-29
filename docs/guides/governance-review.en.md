# Governance register, version review and change impact

[中文](governance-review.md)

This example works on a copy of the manufacturing sample database and reviews two business definitions that both use the order amount. Sales filters orders by delivery status. Finance looks at all orders. The owners, reviewers and thresholds below only demonstrate the approval process. Row counts and amounts come from `examples/demo_metrics.db` in the repository.

The data governance pages are in Chinese, so labels are given in Chinese with a translation.

## One order below the sample limit

Open Governance > Data quality and prepare three records as described in [Register field rules](field-governance.en.md#register-field-rules). Work in a separate test directory, because publishing a rule that finds problems restricts the related queries and actions.

| Record | Business area and scope | Check | Version status |
| --- | --- | --- | --- |
| Amount of delivered orders, alias "交付单金额" (delivery amount) | Sales, `status = 'delivered'` | Lower limit of 50,000 yuan per order | v1, published |
| Amount of all orders, alias "订单金额" (order amount) | Finance, all orders | Definition only | Published |
| Amount of delivered orders, same scope as v1 | Sales, `status = 'delivered'` | Lower limit of 0 yuan per order | v2, waiting for review |

All three records are bound to `fact_sales_order.amount`. The order amount metric adds up its scope, and the field rule checks each order. Use this query to verify the check result for each status independently.

```sql
SELECT status, COUNT(*) AS orders,
       MIN(amount) AS lowest_amount,
       SUM(CASE WHEN amount < 50000 THEN 1 ELSE 0 END) AS below_50000,
       SUM(CASE WHEN amount < 0 THEN 1 ELSE 0 END) AS negative
FROM fact_sales_order
GROUP BY status
ORDER BY status;
```

| Status | Orders | Lowest amount (yuan) | Below 50,000 yuan | Negative |
| --- | ---: | ---: | ---: | ---: |
| delivered | 4,576 | 44,914.47 | 1 | 0 |
| returned | 3 | 174,292.24 | 0 | 0 |
| undelivered | 152 | 47,062.55 | 1 | 0 |

There is one order below 50,000 yuan among the delivered orders and one among the undelivered orders. v1 checks only delivered orders, so it reports one. An amount below the sample threshold does not show that the order was entered incorrectly. Check the original order, currency, discount and the basis of the standard first, then decide whether to correct the data or revise the rule.

## Export the register by owner or check result

Open "治理台账与导出" (governance register and export), enter "交付单金额", select the business area "销售" (sales) and the check result "异常" (abnormal), and click "筛选" (filter). Only v1 of the three records matches. Click "导出筛选结果 CSV" (export filtered results as CSV) to get one row per version. The export contains the business definition, rule, review information, and the number and type of problems. It does not contain individual orders.

![Filtered by the sales area, the alias and the abnormal result, 1 of 3 records matches.](../img/governance-register.png)

The register of the current data source is read again before the export. A review, a retirement or another check can change the result even if the number of records stays the same. If you see "台账已更新" (the register was updated), refresh the page and apply the same filters again. The file can contain internal definitions and names of people. Handle it according to its permitted use.

### How to read the number of problems

Each rule counts rows within its own scope. Different rules can refer to the same order, so do not add up the problems of several rules as the number of problem orders.

| Type | How it is counted |
| --- | --- |
| Missing | Null values, empty strings and text that contains only spaces, tabs or line breaks |
| Wrong type, invalid date | Checks the storage type of values that are present. A number must be a finite integer or floating-point number. A date must correspond to a valid calendar date |
| Below the lower limit, above the upper limit, not an allowed value | Checks values of the right type against the limits or the list. A value equal to a limit is valid |
| Duplicate | Among valid values that are present, a value that appears three times counts as two duplicates |

If the scope contains no records, "未检查" (not checked) is shown. Records with "仅登记定义" (definition only) are left out of the pass rate. A changed source column or a timeout shows "执行失败" (failed to run). Check the data source and the column binding first.

## Compare versions and terms with the same name

Reset the filters and click "创建修订" (create revision) on v1. Change the version to v2 and the lower limit to 0, and keep the business scope. Enter "已交付订单金额（别名：订单金额）" (amount of delivered orders, alias: order amount) as the document excerpt and save the draft. Open "版本与影响范围" (versions and impact) of v2 and check the threshold, review status, alias candidates and related records.

![Both versions checked 4,576 rows. v1 has a lower limit of 50,000 yuan and 1 row below it. v2 has a lower limit of 0 yuan, no problems, and is waiting for review.](../img/governance-version-comparison.png)

After saving, v2 is waiting for review, and the same data show no problem under the new limit. v1 is still in force, and its alert still has to be handled. The comparison uses the last saved check of each version, so the check time, data scope and source data can differ. If the data were updated in between, check both versions on the same data before you conclude that only the threshold made the difference.

Finance already uses "订单金额" for all orders. The same alias proposed by sales is not confirmed yet. You can keep the clearer "交付单金额". If both areas need "订单金额", settle the business area, conditions and alias before publishing. A critical data element also needs a technical review and a business review.

## Check the downstream dependencies of two columns at once

Under "批量变更影响分析" (impact of several changes), enter one column per line and click "查看下游依赖" (show downstream dependencies).

```text
fact_sales_order.amount
fact_sales_order.status
```

![The amount column affects both definitions. The status column affects only delivered orders.](../img/governance-batch-impact.png)

The amount column is used by both definitions, and the status column only filters delivered orders. Both paths lead to the amount of delivered orders, which is counted once. v2 is still a draft and is not counted as a separate downstream record.

You can check up to 50 columns at a time. The system follows the published records of the current data source and the metric dependencies in the ontology, and keeps one shortest path from each source column to each downstream item. If no registered dependency is found, also check external jobs and the report catalog. This operation is read-only. It changes no source table and runs no action.

## API and reproduction

| Request | Returns |
| --- | --- |
| `GET /api/governance?view=register` | Filters by `q`, `domain`, `owner`, `state`, `outcome` and `asset_type`, and returns record identifiers and counts by type. With `download=csv`, the export is in the `csv` field of the JSON |
| `GET /api/governance?view=review&id=<record id>` | Versions, changes, conflicts with the same name, added and removed actions, and impact |
| `POST /api/governance` | Send `{"op":"impact","fields":["fact_sales_order.amount","fact_sales_order.status"]}`. Returns affected columns, downstream records, related actions and columns without a known dependency |

Install the development and browser test dependencies, then run these commands in the repository root. The browser test creates its records in a temporary directory and removes the copy at the end.

```bash
python -m pytest -q tests/unit/test_governance_register.py
python -m playwright install chromium
DATAMIND_PROOF_DIR="$(mktemp -d)" python tests/frontend/governance-register.py
```

For the full acceptance run, use `python scripts/check.py --suite unit`. The whole repository, the deterministic modules and the routes are counted separately. `coverage-governance` adds up statement and branch coverage of eight modules, including field governance, lineage, orders and monthly metrics, with a minimum of 99%. It only shows whether tests reached the code. Business results still have to be compared with the original data and an independent calculation.
