# Ontology terms, metric calculation and data exchange

[中文](ontology-contracts.md)

Examples use the Chinese sample data. Chinese table values, metric names and questions are kept as they appear in the product, with a translation next to them.

## From a business concept to a source column

"Order" can mean a sales order or a purchase order. Before modeling, settle the business area and the definition, then record the preferred term, its aliases and the concept identifier. Names help people search. Identifiers keep concepts with the same name apart. For the difference between a label and a concept, see [SKOS lexical labels](https://www.w3.org/TR/skos-reference/#labels).

| Check | Meaning | Sales order example |
| --- | --- | --- |
| Business concept and term entry | The concept says what is meant. The term entry records a name for it and where that name applies | The sales area can record "order" as an alias of "sales order". Questions across areas still need to be disambiguated |
| Object type and object instance | One type can have many distinguishable instances | Sales order is an object type. One sales order with its own order number is an instance of it |
| Attribute definition and attribute value | The definition sets the meaning, data type and unit. A value belongs to one instance | "Order amount" is measured in yuan. The amount of one order is its `amount` value |
| Mapping and row grain | The mapping links source tables and columns to objects. The row grain says what one row stands for | In the [six-table example](../../QUICKSTART.en.md) (Chinese), each row of `fact_sales_order` is one order. A database with order lines also needs the order number and line number |
| Aggregation grain and calculation rule | First decide what to group by, then define the numerator, the denominator and how missing values are handled | Monthly gross margin groups by order month and divides total gross profit by total order amount |

`kind` in the workbench separates objects, events, actions, assets, roles and information content entities by business use. The [entity categories in OWL 2](https://www.w3.org/TR/owl2-syntax/#Entities.2C_Literals.2C_and_Anonymous_Individuals) are classes, object properties, data properties, annotation properties, datatypes and named individuals. The two classifications serve different purposes. For example, the sales order type can map to a class, and the link between orders and customers can be an object property. A row in the source order table does not mean that the workbench has exported it as a named individual.

## Review business relations

Take work orders and operations. The first operation and the last operation can both point to the same operations table. When you review, check the source object, target object and role first, then the join condition, cardinality and value overlap. The endpoint `GET /api/ont/relation/<key>` finds a relation by `s`, `t` and `role`. Without a role, the system prefers the only relation that has no role. If several relations match and cannot be told apart, it returns HTTP 409.

On the review page, `verified` means the relation passed the data checks, `asserted` means a person confirmed it, and `candidate` means it is a proposal. If the business meaning is disputed or was rejected, the evidence stays readable, but the relation is not used for automatic joins. Relation review and the OWL assertions described below are recorded separately.

When you check a process route, check the direct relation, direction and role between each pair of neighboring operations. When you only check whether two objects are connected, intermediate objects are allowed and direction is ignored. For example, winding, drying and assembly are connected in sequence. This only shows that you can get from winding to assembly by way of drying. If the route says assembly follows winding directly, a direct relation between those two operations is also needed.

"供应商分类" (supplier category) in an acceptance question is matched by its full name. If the question mentions both "供应商" (supplier) and "供应商分类", both objects are checked. If several objects share an alias such as "供方" (vendor), write the unique identifier in the list of expected objects (`expect`) or in the route.

When you trace a work order, also check the relation role and the join columns on both sides. If only planned start and planned end are available, the page estimates progress from midnight of the reference date. If a start or end time is missing, the end is before the start, or the time zones cannot be compared, progress is shown as "无法判断" (cannot be determined). To confirm actual completion, you need the reporting records of the manufacturing execution system.

Agreement between two modeling runs is compared by source object, target object, business role and relation verb. The number of relations proposed in both runs is divided by the number proposed in at least one, which gives the Jaccard similarity. If both sets are empty, the API returns 0 by convention. "售达方" (sold-to party) and "送达方" (ship-to party) count separately, even when the objects and the verb are the same. The similarity does not change the verification status. When you drill down into a metric, you can check the join key of each business role.

## Check the terminology and assertion layers of the robotics ontology

"术语层" (terminology layer) of a fixed version lists classes, object properties and data properties. In "断言层" (assertion layer) you can filter named individuals by class and expand "查看全部断言" (show all assertions) to check the details of the current version. Filtering the list of individuals does not change the totals of the version.

| Count | How it is counted |
| --- | --- |
| Named individuals | Distinct IRIs. One individual can belong to several classes or only be declared as a named individual |
| Class assertions | Combinations of an individual and a class or class expression. A named individual declaration alone does not add to this count |
| Object property assertions | Explicit links between two known named individuals. Undeclared business predicates in old files are supported. Declared annotation properties, data properties and reserved vocabulary are excluded |
| Data property assertions | Literals attached by declared data properties. Empty strings and zero are kept, and language tags and datatypes are shown separately |

The picture comes from the [browser acceptance example](../../specs/iterations/IR-058-ontology-terminology.md) (Chinese). With "设备资源" (equipment resource) selected and "仅显示此类关联" (show only links of this class) turned on, the graph shows 7 nodes and 6 edges. The 25 under "技能调用" (skill call) is the number of individuals declared directly as instances of that class. The 363 named individuals at the bottom belong to the whole version.

![Graph around equipment resource. Camera, gripper and robot arm are its subclasses. A task or a skill call can be linked to an equipment resource through "uses equipment".](../img/robotics-interactive-ontology-graph-workspace.png)

The domain of "使用设备" (uses equipment) is the [union](https://www.w3.org/TR/owl2-syntax/#Union_of_Class_Expressions) of task and skill call, and its range is equipment resource. If a property had two separate [domain](https://www.w3.org/TR/rdf-schema/#ch_domain) statements, the subject would belong to both classes at once. Arrows in the graph describe the definition of a property. To see which device was actually used, check the assertions between individuals.

## Check what an answer was based on

The candidate list records the tables the system selected before it generated the query, and why. The result list contains the distinct tables referenced by the SQL, with explicit `JOIN` clauses counted separately. The two lists can differ. If the final SQL uses a table outside the candidates, the page marks that table. The graph counts object types. If one object type is bound to several tables, the number of highlighted objects and the number of tables can differ.

| Query | Tables counted in the result | Explicit `JOIN` count |
| --- | --- | ---: |
| `FROM orders a JOIN orders b ON a.id = b.parent_id` | `orders` | 1 |
| `FROM main.orders a JOIN up.orders b ON a.id = b.id` | `orders`, `up.orders` | 1 |
| `FROM orders o, customers c WHERE o.cust_id = c.id` | `orders`, `customers` | 0 |

The SQL fragments show how counting works. [Attached databases in SQLite](https://www.sqlite.org/lang_attach.html) can contain tables with the same name. DataMind marks the upload database with `up.` and leaves out `main.` for the main database.

With a [`WITH` clause](https://www.sqlite.org/lang_with.html), the common table expressions (CTEs) are followed from the main query. If a definition is referenced several times, its inner joins are counted once. Definitions that the main query does not use, comments and strings add no tables. The whole statement is still checked before it runs. This description reflects what the SQL refers to. To learn which pages the database actually read, look at its execution records.

If the final SQL is missing, part of a statement cannot be parsed, or an old record kept only part of the evidence, the page says that the number of tables and joins is not verified. A candidate table without records is not listed as unused.

## Check metric identifiers and versions

In the Metric center, select an ontology and tell metrics with the same name apart by source table and code. The details show the calculation rule, the recalculation evidence, the modeling basis and the current standard. If an old model did not store the field standard, the unit used at modeling time cannot be recovered from it.

API clients can read the `id` and `model_version` of metrics from `GET /api/metrics?graph=<graph key>`. When you request a definition, lineage or a quick result, pass the identifier as `name` and the version as `version`. For a human review, send `graph`, `metric`, `version`, `status` and `reviewer` to `POST /api/metric/status`. Existing clients can still query by a unique name. A version conflict or a duplicate identifier returns HTTP 409. Refresh and check the metric.

The human confirmation and the recalculation result are both kept. If a metric is suspended, fails to recalculate or differs from the reference, check the source columns, filters, grain and reference first. If a critical data element changes its unit, check whether the source data were converted, then rebuild the model with the valid standard. The system never relabels "元" (yuan) as "万元" (10,000 yuan) by itself.

When metrics are extracted from past SQL, a filter is not written into the calculation rule if the `WHERE` clause contains `IN`, `LIKE`, `BETWEEN`, `OR` or parentheses. The Metric center lists the conditions that were not read. Until the metric is confirmed, questions and quick queries do not use it. You confirm the calculation rule shown on the page. Confirming does not add the missing conditions.

## Define ratios and month-end balances

The two fragments below show the structure of one metric in `metric_layers`. The tables and columns come from test cases. Use the ones in your own data source.

### First-pass yield

```json
{
  "id": "FIRST_PASS_YIELD",
  "name": "First-pass yield",
  "table": "batches",
  "unit": "%",
  "measure": {"agg": "ratio", "col": "ok", "denominator": "inspected", "basis": "units at first inspection"}
}
```

The input table should count first inspections over one scope, without duplicates or re-inspections. The system divides the total of passed units by the total of inspected units after filtering. For two batches of 8/10 and 81/90, the result is 89/100. If the total of the denominator is zero or a count is missing, the result is empty. With the unit `%` the result is multiplied by 100. With the unit `1` the ratio is kept. The `basis` text alone does not prove that the input has no duplicates.

### Closing stock

```json
{
  "id": "STOCK_CLOSE",
  "name": "Closing stock",
  "table": "stock",
  "unit": "pcs",
  "time": {"col": "day", "grain": ["month"]},
  "measure": {"agg": "period_end", "col": "qty", "keys": ["warehouse"], "missing": "null"}
}
```

Dates are grouped by calendar month. The scope is the warehouses that have records in the month. Each warehouse must have exactly one snapshot on the last day of the month, and only then are the balances added up. If an object key is missing, the month-end snapshot is absent or duplicated, or the quantity is empty, the result of that group is empty. Without a time grouping, the last month in the data is used. A warehouse with no record in the whole month cannot be found from the snapshot table alone. Check the list of warehouses separately.

Quick calculation is suspended by default for old metrics that only provide a ratio per row or a balance column. To see the mean of the observations within a month, use `preview=mean`. The result column is labeled "观测均值" (mean of observations).

### Metrics composed of other metrics

```json
{
  "id": "quickstart.gross_margin",
  "name": "Gross margin",
  "layer": "composite",
  "unit": "%",
  "decimals": 2,
  "measure": {"agg": "formula"},
  "inputs": ["quickstart.sales", "quickstart.cost"],
  "formula": "(Sales - Cost) / Sales * 100"
}
```

`inputs` refers to base metrics by identifier or name. They must be registered on the same table and use the same time column and filters. `formula` is written with the names of those metrics and can contain only the four basic operations, parentheses and numbers. The system first aggregates each input per period, then applies the formula. If the denominator is zero, or an input is missing, textual or infinite in a period, the result of that period is empty. `decimals` sets the number of decimal places (0 to 6). When you build with `quick_build.py --metrics <file>`, the system checks that the tables and columns of each metric exist. For a complete file, see [examples/sample_metrics.json](../../examples/sample_metrics.json), where the names are in Chinese.

## Group by a related object

If a question says which object to group or rank by, such as "各客户的销售额排名" (rank customers by sales), the offline templates follow verified relations in the ontology from the source table of the metric to that object, over at most two joins. Only relations in which a foreign key of this table points to the primary key of the other table are used. Each record then belongs to at most one group, so totals are not counted twice. In these cases the system does not group and explains why:

- The object can only be reached through a one-to-many relation, so grouping by it would repeat rows.
- Several relations lead to the object, and it is unclear which one to use.
- The join key of the other table has duplicate values in the current database.
- The question also contains a time range or another filter.

Groups are formed by the join key and the name of the object together, so different objects with the same name are not merged. The name column shown in the result is the attribute marked as a name in the ontology. If there is none, a column whose name or Chinese label indicates a name is used. If there is still none, the join key is shown.

## Settle the definition before calculating

If one term has several calculations, give the metrics the same `family`. For example, actual gross margin and standard gross margin both carry `"family": "Gross margin"`. If users have to choose the scope, add `scopes`:

```json
"scopes": [
  {"name": "All orders", "synonyms": ["all"], "filters": []},
  {"name": "Delivered orders", "synonyms": ["delivered"], "filters": [{"col": "status", "op": "=", "value": "delivered"}]}
]
```

If a question only says "gross margin", or does not state the scope and the metric has no option with `"default": true`, the system lists the options and asks you to choose. Reply with the options in the same chat, for example "Delivered orders, actual gross margin". The system merges your choice into the previous question and calculates. If the reply contains anything other than the options, it is treated as a new question.

An option with `"default": true` is used without asking when the question does not state one. The result title and the calculation rule say so, for example "月度销售额（默认范围：全部订单）" (monthly sales, default scope: all orders). People who did not define the metric can see which scope the number covers.

## Tell missing values from known states

To find devices that are known not to be running, set `status != "运行"` (running). A value of "维护" (maintenance) matches. If the status is not provided, is `NULL` or is an empty string, an ordinary comparison does not fire. To find missing values, add a separate `missing` condition. Zero and boolean false both count as provided values. If a table lacks a column that the rule refers to, check the column mapping first.

## Import a semantic model from another tool

`osi_import.py` reads an [Apache Ossie](https://github.com/apache/ossie) semantic model and turns it into a DataMind graph file. Run it in the source directory. Its messages are in Chinese.

```bash
python osi_import.py model.json -o graph.json
```

Datasets become objects and fields become attributes. Relationships and metrics that aggregate one table are imported as candidates. Even if the file says that something is verified or confirmed, it has to be checked again on your database. Retired metrics and rejected relations keep that status.

If the file does not follow the Ossie format, repeats a name or refers to a dataset that does not exist, the command lists every error and writes no graph. Calculated fields, metrics across tables and primary keys with several columns have no counterpart. They are listed in the command output and in `import_notes` in the graph.

The input can be JSON or YAML exported by DataMind. Convert YAML from other tools to JSON first. When a DataMind export is imported again, objects, attributes, join keys and metric rules stay the same. There is no import page in the UI yet.

## Check exports and validation results

| Item | Where to read it | How to check it |
| --- | --- | --- |
| Tables and columns | `ont_object_table`, `ont_attribute` | An object with several tables stores one mapping per table. Use `bound_table` only if the binding is unique |
| Business relations | `ont_relation`, `ont_evidence`, `v_verified_join` | Check role and direction first, then the business review and the physical keys. Disputed and rejected relations keep only their evidence |
| Metrics | `ont_metric`, `v_consumable_metric` | Compare the human status, the executable SQL and the reason for suspension. An exported file reflects the status at export time and does not know about later changes to a standard |
| Semantic model | `custom_extensions` | If a single aggregate expression cannot represent month-end values per object, the reason is given in the extension |
| RDF | `owl:versionIRI`, `dm:sourceTable`, `dm:sourceColumn`, `dm:sourceDatatype` | Use the version identifier and the source columns to check an archive. Time values follow the [OWL 2 datatype map](https://www.w3.org/TR/owl2-syntax/#Time_Instants). A database DATE keeps its source type and has the range `rdfs:Literal`, so no unrecorded time of day is added |

The sample model `demo` keeps its original namespace. For other models the namespace contains the model key. Old files can be read as they are. When you upgrade an integration, check resource identifiers by source model, object and column first, then update the queries that depend on old IRIs. A copy of a model keeps the original model key, and its version is determined by the saved content.

The canvas and the RDF/OWL file are both generated from the same graph. Objects become `owl:Class`, fields become `owl:DatatypeProperty` and usable relations become `owl:ObjectProperty`, with `dm:childKey`, `dm:parentKey`, `dm:cardinality` and `dm:businessRole` for the join keys, cardinality and role. The canvas also shows candidate relations. The file records them only in `dm:relationEvidence`, so the two relation counts can differ. Candidate objects carry `dm:candidate`.

The page of a fixed version counts only explicit records and no inferred results. Names and definitions are shown separately. Anonymous class expressions that are not expanded and other annotations can be checked in the original OWL file.

A saved copy only means that the file was written. Follow the [SHACL validation report](https://www.w3.org/TR/shacl/#validation-report) and look at the number of targets and the individual results in `validation`. If there are no local classes, it returns `uncovered`. Shape validation checks only declared constraints and does not prove that a business definition is correct.
