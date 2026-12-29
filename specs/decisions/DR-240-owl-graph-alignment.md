# DR-240 · RDF/OWL 导出与图谱画布保持一致

状态：proposed。日期：2026-12-29。
实现交付状态：implemented。

关联：沿用 [DR-100](DR-100-orphans-samples-and-iris.md) 的标识规则，验收见 [OWL-VIEW-01](../acceptance.json)。

## 背景

画布和 RDF/OWL 导出都由 `ir_to_graph` 读取同一份图谱，互不转换。逐项比对后发现，导出缺少连接键、基数和角色，并在几种命名和类型下写错内容。

## 决定

1. 可用关系导出 `dm:childKey`、`dm:parentKey`、`dm:cardinality`、`dm:businessRole`，没有登记的不写。候选关系仍只写入 `dm:relationEvidence`，记录中也带连接键。
2. 未确认的候选对象标注 `dm:candidate true`。
3. 图节点与原始对象按顺序对应，不再按名称查找。对象名称与另一个对象的标识相同时，表和字段不会写错；标识为数字或缺失时，关系和字段不会丢失。
4. 字段标识与某个对象相同时改用双下划线。其他标识不变。
5. 字段类型沿用 `osi_export` 的识别规则，PostgreSQL、MySQL 等数据库的写法不再一律当作字符串。
6. 含汉字的文字才标注 `@zh`。
7. 去掉 XML 不允许的控制字符，避免 RDF/XML 文件无法读取。

## 后果

- 按 `"orders"@zh` 这类写法查询英文名称的 SPARQL 需要去掉语言标签。
- 画布显示候选关系，OWL 对象属性只包含可用关系，因此两边的关系数可以不同。
