# Field standards, quality checks and metric lineage

[中文](field-governance.md)

The data governance pages are in Chinese. This guide gives their labels in Chinese with a translation. The numbers and questions refer to the Chinese sample data. The English sample has the same orders with translated names.

## Check the scope of the sample orders

Start the application as described in the [README](../../README.en.md), select the sample ontology of the manufacturing sample database, and enter these complete questions one at a time under Ask data. Install the dependencies from the `requirements.txt` of this version, which includes the SQL parser `sqlglot`.

| Question | Expected result |
| --- | --- |
| 按产品线看销售额和实际毛利率 (sales and actual gross margin by product line) | A request to settle the scope: all orders or delivered orders |
| 按产品线看全部订单销售额和实际毛利率 (the same, for all orders) | 4 product lines, 2,166,039,729.04 yuan in total |
| 按产品线看已交付订单销售额和实际毛利率 (the same, for delivered orders) | The same 4 product lines, 2,088,825,972.07 yuan in total |

The amounts belong to the bundled `examples/demo_metrics.db`. Sales in the two scopes differ by 77,213,756.97 yuan, from 152 undelivered and 3 returned orders. With other data, recalculate from the current database. Actual gross margin is the total actual gross profit of a product line divided by its total sales, times 100. If the gross profit or sales of a product line contain missing values, text or numbers outside the finite range, its margin is left empty and its sales are still listed. The margin is also empty when total sales are zero. Open the data preview, column quality and SQL sections of the answer to check it.

These answers come from what is registered in the sample ontology. No table name or phrasing is written into the program.

- Sales, actual gross margin and standard gross margin are registered as metric contracts. The last two belong to the same family, "毛利率" (gross margin).
- The order scope is registered as a list of scope options. Sales default to all orders. Gross margin has no default scope.
- The product line is reached through two verified many-to-one relations: order to product, and product to product line.

If a question names a family without saying which calculation, or leaves out a scope that has to be chosen, the system asks you to choose before it calculates. If the question also contains a filter that is not registered, the built-in query does not ignore it and answer anyway. The question goes to the model for planning, and the calculation rule is still checked. See [DR-204](../../specs/decisions/DR-204-metric-choice.md) (Chinese).

### A follow-up question with a year

Ask "2025 年各产品线的销售额和毛利率是多少？" (What are the sales and gross margin of each product line in 2025?). In the same chat, reply "已交付订单，实际毛利率" (delivered orders, actual gross margin). The program filters 2025 by order date and keeps 3,228 delivered orders worth 1,454,242,296.96 yuan. With all orders, one return is added and the total is 1,454,569,227.95 yuan. Standard gross margin uses the standard gross profit column of the orders table, and actual gross margin uses the actual one. The calculation card shows the columns and the formula that were used.

## Limit the scope of a modeling round

On the Build ontology page, select the data source. Open "建模表清单与注册动作" (tables to model and registered actions) and enter physical table names, separated by commas or line breaks. You can also write in the request "仅使用 fact_sales_order、dim_product、dim_product_line 这三张表" (use only these three tables). The page lists the table names it recognized. Check the list before you submit. If a table does not exist, the number of tables does not match or the two lists disagree, correct the request or the list first.

The list limits only the tables added in this round. When you continue a build, the objects and relations of the base ontology are kept, and new relations to those objects are allowed. Registered actions are not added by default. If you tick "加入已绑定本轮对象的注册动作" (add registered actions bound to the objects of this round), only actions that are enabled and have a matching object are added. An action in the graph describes configuration. It does not mean that an external business system ran it.

If you select the manufacturing references and ISA-95, the system matches candidate categories by object name, identifier and physical table name. "生产工单" (production work order) in the sample database matches the candidate category `WorkOrder`. A batch number or a yield column in a table does not prove that a production batch or a performance object was modeled. "产品线" (product line) is a group of products and is not a production line on the shop floor. Even if you select the action that starts a quality inspection, the industry reference still requires a separate quality inspection object.

Comments in the database and uploaded CSV or TSV dictionaries can provide names and descriptions for objects and columns. The physical table and column names in a dictionary must match the current data source. The recognized headers are "表名" (table name), "表中文名" (table label), "表说明" (table description), "字段名" (column name), "字段中文名" (column label) and "字段说明" (column description). Existing definitions come first, and database comments come before uploaded dictionaries. If two uploaded files describe a column differently, settle the definition first.

## Register field rules

1. Open Governance > Data quality, select `fact_sales_order` and `gross_profit_actual`, and click "查看字段画像" (show column profile). Check the total rows, missing rows, distinct values and value range. Null values, empty strings and text that contains only spaces, tabs or line breaks count as missing and are left out of the distinct values and the range. Candidates are produced locally by default. If you tick the model option, only statistics such as row count, distinct count and completeness are sent to the configured model.
2. Open "新建标准与规则" (new standard and rule) and enter the business name "实际毛利" (actual gross profit) and the owner. By default only the definition is registered. Choose "完整性" (completeness) to check for missing values. To limit the rule to some records, enter the scope column and its values, such as `status` equal to `delivered`. In the action list, select the actions that must respect this rule.
3. Enter the business area, business definition, technical rule and the source of the definition. You can add an excerpt from a document, such as "实际毛利，又称实际毛利额" (actual gross profit, also called actual gross profit amount). The system also proposes terms from concepts bound to this column in the ontology and from column aliases. After you save the draft, check the source of each candidate and tick only the terms you want.
4. Save the draft and run the check. The result can be not checked, passed, abnormal or failed to run. A record with only a definition does not count as a checked rule. A failed run blocks publishing. If the rule can run and already finds problems, publishing restricts the related queries and actions at once. Look at the impact first.
5. An ordinary standard can be published once a reviewer is entered. A critical data element goes through the steps in the next section first. Published versions can be found in the Glossary by Chinese name, column, business area, code, owner or reviewer.

### Register and review a critical data element

If a profiled column belongs to a primary key, is used by a confirmed metric or is bound to a term, the page shows "关键数据元候选" (critical data element candidate) with the reasons. Click it to use the suggested type and constraints. Your existing input is kept. If the primary key has several columns, the page does not assume that one column is unique. A candidate gets no code and is not published automatically.

Take `fact_sales_order.amount` in the sample database. The code can be `SALE.AMT`, the business area "销售" (sales), the type "金额" (amount) and the unit "元" (yuan). The version, business definition, basis of the standard and a constraint that can be checked are required. Choose a check that fits the data: numeric, date, text, enumeration, completeness, uniqueness, or lower and upper limits. Amounts and numbers can be integers or floating point. An enumeration needs the list of allowed values. Do not restrict an amount to non-negative values if returns can be negative.

- **Technical review**: In the saved draft, confirm the column mapping, calculation and filters, select suitable aliases and complete the technical review. A second person, the business reviewer, then checks the definition, scope, rule and aliases and publishes if everything agrees. If there is an effective date, publish on or after it. The system records the name or employee ID and the time. It is not connected to company accounts.
- **Revision**: Open a published version and click "创建修订" (create revision). Enter a version number that has not been used. If the column and the output columns are unchanged and there is no new script, the previous processing evidence is reused. The old version is retired when the new one is published. If the review fails or the draft is withdrawn, the version in force stays unchanged. The validity period is informative only.
- **Disambiguation**: If sales and production bind "单号" (order number) to different columns, the question "查单号" (look up the order number) first lists the business areas and source tables. Reply "生产" (production) in the same chat, or name the table in the first question. If one column of one table still has two value ranges, say which one you mean. The selected column and range are checked again at run time.

### Handle alerts and check again

Opening the quality page checks the current columns and updates the alerts that changed. "重新检查并记录" (check again and record) checks the published rules and keeps the result. For continuous checks, choose every 5 minutes, 15 minutes, hour or day for a database and click "保存计划" (save schedule). This is off by default. When the service runs through `server.py` or `wsgi.py`, a background task looks for due schedules about every 30 seconds. Schedules continue after you close the page and pause when the service stops. Open the page again to see the latest alerts.

| Situation | What the system does |
| --- | --- |
| Problems found, an empty rule scope, a changed column or a failed check | Publishing or checking again raises an alert inside the application, with the column, owner and downstream impact. Nothing is sent outside. |
| Claimed | Records who handles it, when, and a note. The restriction stays in force. |
| The source was fixed and the check passes | Closes the alert and allows the related questions and actions. A new problem raises a new alert. |
| Retired or replaced by a new version | Ends the alerts of the old rule and keeps the record, so it can be told apart from a recovery after a data fix. |

The last 30 check summaries of each rule are kept. The page lists all active alerts and the last 30 closed ones. For questions, the check starts from the columns the SQL actually reads. For actions, it starts from the columns bound explicitly. It then follows the registered processing chain upstream. Actions are checked both when they are submitted and when they are approved. A simple equality condition on one table can show that two scopes do not overlap. If this cannot be decided, the whole scope of the rule is checked. The source database is read-only, so the data owner has to fix problems in the source system.

To filter by check result, export problems or compare two versions, see [Governance register, version review and change impact](governance-review.en.md).

## Trace sources and impact

Paste a query under "附加文档与加工血缘" (documents and processing lineage) and choose "预览字段血缘" (preview column lineage). For example, use this script to register a metric for the amount of delivered orders.

```sql
SELECT SUM(s.amount) AS delivered_amount
FROM fact_sales_order AS s
WHERE s.status = 'delivered'
```

Click "提取口径草稿" (extract a draft definition) to copy the calculation and conditions of the selected output column into the empty technical rule and business definition. Simple aggregates can be described as a sum, count, mean, minimum or maximum. For a complex expression the formula is kept for checking and no business meaning is guessed. Add what is included, what is excluded and the unit. Text that is already there is kept. Check the draft again after you change the script.

The preview shows the output column `delivered_amount`, the calculation source `amount` and the filter column `status`. After publishing, select `fact_sales_order.status` and click "查看影响范围" (show impact) to find the registered assets, owners and actions. After a column is renamed or its type changes, check again. Only dependencies that are registered or can be parsed appear in the result.

Scripts are parsed and never run. A single SELECT, some non-recursive CTEs, CREATE AS SELECT and INSERT SELECT are supported. Expand the asterisk, give calculated columns unique aliases, and write ON and table aliases explicitly in queries over several tables. Expressions and conditions are stored in the work directory as business evidence, so do not paste credentials. Field rules and asset cards are kept apart by source path. The records are stored in `governance_*.sqlite` under `DATAMIND_WORKDIR`, and the source database stays read-only.

### Metric lineage and change impact

To check metric versions, ratios and month-end balances, see [Ontology terms, metric calculation and data exchange](ontology-contracts.en.md).

The lineage details in the Metric center list direct columns, upstream paths, calculation conditions and related standards. A derived metric that can be found uniquely by name or code is expanded further, listing the detail columns and upstream metrics level by level. If an input name is duplicated or not registered, you are asked to check it. For the reverse direction, select a source column on the Data quality page and click "查看影响范围". For example, along `raw.amt → stage.total → summary.amount → Sales` you can find the affected intermediate tables, report metrics, owners and bound actions. If several paths lead to the same item, one shortest path is shown.

### Views of the ontology graph

During a build, published physical tables, data products, metrics and knowledge documents that apply can serve as modeling evidence and are linked to object types through their columns. The workbench uses the six [business categories](ontology-contracts.en.md) object, event, action, asset, role and information content entity. Switch between these views in the relation menu of the Ontology graph page. Click a node, an edge or an entry in the relation list to see the latest published governance record of the current database.

| View | Questions it answers |
| --- | --- |
| Business logic (default) | Which objects are related? Does an object have a quality alert, and which columns have a standard? |
| Governance notes | Which standard or document defines this column? Which business area uses this alias? |
| Processing lineage | Which columns are used in the calculation, which decide filters and joins, and where does the result go? |
| Rule constraints | Which rule checks this column? Which action must be checked before it runs? |

Joins between tables need their own check of the business relation and the join key. Governance notes, processing lineage and rule constraints never permit a join.

### Questions about terms with the same name

Suppose "销售单号" (sales order number) in sales and "工单号" (work order number) in production are both published with the alias "单号". For "查单号" the system lists the business areas and their columns. Reply "生产" in the same chat, and the local query lists distinct work order numbers in order, at most 50 non-empty values. This list is only for looking up the values of one column. For a time range, an aggregate or an extra filter, ask with the matching metric.

## How the evaluation is counted

"检查参考表列覆盖率" (check coverage of reference tables and columns) runs on its own. For each question it checks whether three kinds of retrieval contain the tables and columns the reference query needs. The denominator is the number of questions. The numerator is the number of questions with all tables and columns present. The check does not call a model, and the coverage says nothing about the accuracy of answers.

"开始评测" (start evaluation) needs a working model. If a request produces no SQL during the evaluation, the page marks it "未执行" (not run). Click "查看未完成的评测" (show unfinished evaluations) for the reason. No score is calculated between the groups for that round, and the result of the last complete evaluation is kept.

After a complete evaluation, the page lists the questions that got better and worse next to the difference between groups. If more than 5% of a group did not run, the page says "本次结果不可引用" (do not cite this result) and shows only the numbers of each group without a difference. The model identifier, graph version, digest of the question file and start and end times of each evaluation are in the `ledger` returned by `GET /api/eval/results`.

Questions marked `refuse` in the question set ask for data that the database does not have. Saying that the data is missing counts as correct, and any result counts as wrong. Three rates are listed under each group's score: wrong answers, refusals of answerable questions, and refusals of questions that should be refused. A low rate of wrong answers can also come from refusing too much, so read it together with the second rate. Queries that failed to run are not counted as wrong answers.

To use your own questions, set the environment variable `DATAMIND_EVAL_SET` to the path of the question file and switch to the matching data source. The format is the same as `benchmark/qa_set.json`: each question has `id`, `q`, `gold_tables` and `gold_sql`, and the reference answer is computed from `gold_sql` during the run. For a question without data, write `refuse: true` and say in `why` what is missing.

Under Applications > QA evaluation you can compare three settings of the context. For a business reference question to count, the answer must follow the rule set for the question, and the data scope must agree with the reference query. The details show whether the result columns are complete, whether numeric differences are within the tolerance, whether the results are identical, and whether source tables, filters, joins and grouping agree. SQL that is written differently but means the same may need a person to check it. Simple count checks on other data sources only confirm that querying works.

The fixed query test has 8 questions, 4 of which also exclude returned orders. By the rule set for each question, all 8 answers are acceptable. Under the stricter comparison, 5 are identical to the reference. By source tables, filters and similar items, the data scope of 4 agrees with the reference query. These numbers verify the scoring program. No online model was called.

## Answer quality

Applications > Answer quality shows recent questions for the current database by day: how many were answered, partly answered, not answered, waiting for a definition or failed, why questions went unanswered, how long they took, and how many answers were reported as wrong. The figures come from the run records, so they survive a restart. Run records contain no question text and no SQL.

The same page lists words the ontology does not know. When a question goes unanswered, common words and names already in the ontology are removed and the remaining words are saved. A word is listed after it has been seen twice. Choose the object it refers to, enter who is confirming it, and click "Save as alias". The next question that uses the word will find the object. The change goes into the edit history of the ontology and can be undone. Chinese words may be cut in the wrong place, so read them before saving. For a word that does not refer to an object, click "Do not show again".

Only the words are saved, never the whole question. To turn this off, set the environment variable `DATAMIND_QA_TERMS` to `0`.

## Terms and scope

- DataMind registers key fields that need one identifier, definition and review as critical data elements (CDEs). A business term gives the business area and meaning of a concept. The technical rule records the source table, column, unit, calculation and conditions. Microsoft Purview uses the same term, see [critical data elements and terms in the Purview unified catalog](https://learn.microsoft.com/en-us/purview/unified-catalog).
- Column-level lineage records how output columns depend on input columns. Follow it upstream to find where a metric comes from, and downstream to assess a change. See [table-level and column-level lineage in DataWorks](https://help.aliyun.com/zh/dataworks/user-guide/view-lineages) (Chinese). DataMind covers only processing records that are registered in this database and can be parsed. External jobs that are not registered do not appear in the impact list.

## Verify locally

Install `requirements-dev.txt` and `requirements-ui.txt`, then run these commands in the project root. The governance page tests use Chromium. The full UI tests also need Firefox and WebKit, managed by the Playwright version in requirements-ui.txt.

```bash
python scripts/scenario_bench.py
python scripts/check.py --suite unit
python scripts/check.py --suite integration
python scripts/check.py --suite ui
```

[Design notes](../../specs/decisions/DR-195-field-governance.md) (Chinese) · [Requirements and tests](../../specs/acceptance.json) (Chinese)
