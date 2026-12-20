# DR-215 · 子键是子表自己的主键时，不凭取值重合认定外键

状态：accepted。日期：2026-12-21。
实现交付状态：implemented。

## 上下文

对照 [NVIDIA/auto-ontology](https://github.com/NVIDIA/auto-ontology) 的外键判断，先做了量化，用户看过结果后确认按下面的规则修改。

NVIDIA 的两道判断：

- **密集键巧合闸**：目标键占了外键取值区间的 90% 以上，且两边列名没有共同的词时，不凭取值认定。
- **平移偶然基线**：整数值平移 ±1 至 ±5 后再比含入率，真实含入率要达到平移后最高值的 3 倍。这一条用来补救含入率不到门槛的候选。

在示例库（108 张表）上，用当前构建代码重建，282 条关系中已认定 111 条，结果如下：

- 密集键巧合闸只命中 1 条。
- 平移偶然基线对所有高含入率的整数键都判“未胜过”，不能用来拒绝；用来补救时命中 0 条。
- 子键在本表唯一的已认定边有 10 条：
  - 子键是本表声明主键的 2 条，都是误判：`fact_incident_inv.inv_id`（事故调查编号）→ `fact_inventory.inventory_id`，以及 → `fact_invoice.invoice_id`。两边都从 1 编号，列名缩写 `inv` 又能对上 inventory 和 invoice。
  - 其余 8 条的子键不是主键，是一对一引用（如 `dim_factory.bu_id → dim_business_unit.bu_id`）或声明外键，都成立。
- 旧种子 `workdir/built_2d74f0.json` 里还有 7 条同名主键对主键的边，如 `fact_safety_plan.plan_id → fact_production_plan.plan_id`。当前构建已经按“两侧均为独立同名主键”送审，这条规则只覆盖同名的情况。
- 对抗基准里的低基数同名巧合（`orders.level → storage_bins.level`），两道判断都拦不住，这里也不处理。

## 决定

1. **新增 `dao_core.own_key_coincidence(child_col, child_pk)`。** 子键就是子表自己声明的单列主键时，取值重合说明不了引用关系。
2. **`quick_build` 原有的“两侧均为独立同名主键”判断扩展到不同名的情况。** 命中时关系改为 candidate，证据的 `identity_conflict` 写明“子键是本表自己的主键”。
3. **模型提议后的取证（`_adjudicate_ir`）也用同一个判断。** 子表声明了单列主键、子键就是它时，不升为 verified，说明原因后交人工判断。
4. **例外：** 声明外键与代码契约不经过这道判断。
5. **不按表名认扩展表。** 试过“子表名以父表名加下划线开头即为扩展表”的例外，结果 `fact_payment_out.payment_id → fact_payment.payment_id` 被误升为 verified：`fact_payment_out` 是付款单，与 `fact_payment` 各自编号。所以一对一的扩展表也送审，由人工确认或声明外键。
6. **不采用 NVIDIA 的两道判断。** 理由见上文的量化结果。

## 后果

- 示例库重建后已认定关系从 111 条降为 109 条，只有上述 2 条改为 candidate，其余 280 条状态不变。
- 已入库的旧种子图谱不重新生成。重新构建时按新规则判断。
- 真实的扩展表（子表主键同时引用父表主键）要人工确认，或在数据库里声明外键。

验收见 [BUILD-OWNKEY-01 至 BUILD-OWNKEY-03](../acceptance.json) 和 [测试](../../tests/unit/test_own_key_coincidence.py)。
