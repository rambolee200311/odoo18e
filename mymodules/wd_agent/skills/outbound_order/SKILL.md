# 出库订单 Business Skill

## 1. 适用范围

当用户任务涉及以下业务时，使用本 Skill：

- 出库订单查询；
- 出库订单产品明细查询；
- 客户出库产品集合查询；
- 出库数量及业务统计；
- 出库包装及包装内容查询；
- 收货方、送货地址及配送信息查询；
- 出库相关仓库作业及库存移动查询。

本 Skill 提供出库业务模型、字段语义、数据关系、业务口径及工具使用方法。

根据用户实际任务选择相关知识，不将本 Skill 中的示例条件作为默认业务筛选条件。

## 2. 业务模型与数据关系

### 2.1 出库根订单

主模型：`world.depot.outbound.order`

每条记录代表一个出库业务订单。

主要关联关系：

| 字段 | 关联模型 | 业务含义 |
|---|---|---|
| `project` | `project.project` | 所属业务项目 |
| `owner` | `res.partner` | 项目货主 |
| `warehouse` | `stock.warehouse` | 作业仓库 |
| `unload_company` | `res.partner` | 收货或卸货公司 |
| `delivery_company` | `res.partner` | 运输服务商 |
| `outbound_order_product_ids` | `world.depot.outbound.order.product` | 源订单产品明细 |
| `outbound_order_pack_ids` | `world.depot.outbound.order.pack.info` | 包装记录 |
| `picking_PICK` | `stock.picking` | 拣货作业单 |
| `picking_Out` | `stock.picking` | 出库作业单 |

根订单的 `owner` 关联至 `project.owner`，表示订单所属业务货主。

### 2.2 出库产品明细

模型：`world.depot.outbound.order.product`

每条记录代表源出库订单中的一条产品明细。

| 字段 | 业务含义 |
|---|---|
| `outbound_order_id` | 所属出库根订单 |
| `product_id` | 产品变体，关联 `product.product` |
| `quantity` | 订单产品数量 |
| `pallets` | 托盘数量 |

关系路径：

- 根订单 → `outbound_order_product_ids` → 产品明细；
- 产品明细 → `outbound_order_id` → 根订单；
- 产品明细 → `product_id` → 产品变体；
- 产品明细 → `outbound_order_id.project.owner` → 业务货主。

源订单产品明细是查询订单产品及订单产品数量的主要数据来源。

### 2.3 包装及包装内容

包装模型：`world.depot.outbound.order.pack.info`

包装内容模型：`world.depot.outbound.order.pack.product`

关系路径：

- 根订单 → `outbound_order_pack_ids` → 包装记录；
- 包装记录 → `pack_product_ids` → 包装内容行。

包装记录与源订单产品明细属于不同业务粒度。

包装内容表示产品的实际包装组织方式，不代表另一套独立的订单需求。

不得将源订单产品数量与包装内容数量直接相加。

### 2.4 仓库执行记录

相关模型：

- `stock.picking`
- `stock.move`
- `stock.move.line`

这些模型表示仓库执行过程中的不同层次。

根订单通过 `picking_PICK`、`picking_Out` 关联不同阶段的仓库作业单。

`stock.picking.outbound_order_id` 关联出库根订单。

`stock.move.outbound_order_product_id` 是自定义 Integer ID，而不是 Many2one 字段，不能将其作为 ORM 关系继续遍历。

订单可能早于仓库执行记录存在。因此，查询源订单及订单产品时，不应仅使用库存移动记录代替订单数据。

## 3. 出库根订单核心字段

### 3.1 订单基本信息

| 业务含义 | 技术字段 | 说明 |
|---|---|---|
| 出库订单号 | `billno` | 系统生成的订单编号，模型 `_rec_name` |
| 客户/货主 | `owner` | 项目 Owner |
| 项目 | `project` | 关联 `project.project` |
| 项目名称 | `project_name` | 项目名称关联字段 |
| 客户参考号 | `reference` | 货主提供的订单参考号 |
| 仓库 | `warehouse` | 作业仓库 |
| 订单类型 | `type` | 业务订单类型 |
| 订单状态 | `state` | 订单确认状态 |
| 作业状态 | `status` | 仓库作业进度 |

`billno` 是实际存储的订单编号，可直接用于展示、筛选及排序。

不要使用非存储字段 `display_name` 代替 `billno` 进行 SQL 排序。

### 3.2 日期及时间

| 业务含义 | 技术字段 | 说明 |
|---|---|---|
| 订单日期 | `date` | Order Date |
| 计划出库日期 | `p_date` | Planning Date |
| 出库日期 | `o_date` | Outbound Date |
| 实际出库时间 | `actual_outbound_datetime` | Actual Outbound Datetime |
| 装车/配送日期 | `load_date` | Loading/Delivery Date |
| 拣货确认时间 | `picking_PICK_date` | 拣货作业确认时间 |
| 出库作业确认时间 | `picking_Out_date` | 出库作业确认时间 |
| 订单确认时间 | `confirm_time_server` | 服务器记录的订单确认时间 |
| 配送指令时间 | `delivery_issuance_time` | Delivery Issue Time |

不同日期字段代表不同业务事实，不得相互替代。

当用户要求以订单日期为准时，使用 `date`。

当用户要求以实际出库时间为准时，使用对应的实际出库字段，并根据用户要求选择日期或时间粒度。

### 3.3 收货及配送信息

| 业务含义 | 技术字段 | 说明 |
|---|---|---|
| 收货公司 | `unload_company` | Unload Company/Recipient |
| 送货地址联系人 | `delivery_partner_id` | Delivery Address，关联联系人 |
| 运输服务商 | `delivery_company` | Delivery Company |
| 配送方式 | `delivery_method` | truck、pickup、parcel |
| 配送编号 | `delivery_number` | Delivery Number |
| 装车/提货/快递参考号 | `load_ref` | Loading/Pickup/Courier Reference |
| 送货街道 | `delivery_street` | 订单保存的送货街道 |
| 送货城市 | `delivery_city` | 订单保存的送货城市 |
| 送货邮编 | `delivery_zip` | 订单保存的送货邮编 |
| 送货国家 | `delivery_country_id` | 关联 `res.country` |
| 送货电话 | `delivery_phone` | 订单保存的送货电话 |
| 送货手机 | `delivery_mobile` | 订单保存的送货手机 |
| 送货邮箱 | `delivery_email` | 订单保存的送货邮箱 |
| 配送备注 | `delivery_remark` | Delivery Remark |
| 车牌号 | `plate_number` | Vehicle Plate Number |

`delivery_partner_id` 已在当前业务环境中验证可用。不同部署环境的扩展字段以实际模型元数据为准。

查询订单送货信息时，优先使用订单自身保存的地址字段。

不要使用货主、收货公司或运输服务商的主档地址替代订单保存的送货地址。

## 4. 业务语义与筛选规则

### 4.1 客户与货主归属

出库订单的业务客户由所属项目的 Owner 决定。

根订单可使用以下关系筛选客户：

- `owner.name`
- `project.owner.name`

出库产品明细可使用：

- `outbound_order_id.project.owner.name`

当用户提供客户名称时，可以直接使用上述关系路径进行 ORM Domain 查询，无需先查询联系人 ID 或项目 ID，除非任务需要进一步确定客户身份。

以下字段不能代替业务货主：

- 项目的 `partner_id`；
- 收货公司 `unload_company`；
- 送货地址联系人 `delivery_partner_id`；
- 运输服务商 `delivery_company`；
- 作业仓库 `warehouse`。

不要自动推断 `stock.quant.owner_id` 与订单项目 Owner 相同。

### 4.2 订单类型

字段：`type`

| 值 | 业务含义 |
|---|---|
| `outbound` | 正常出库订单 |
| `service` | 服务订单 |
| `transfer` | 转移订单 |

用户要求正常出库订单时，使用：

`('type', '=', 'outbound')`

根据用户实际要求确定是否包含服务订单和转移订单。

### 4.3 订单状态

字段：`state`

| 值 | 业务含义 |
|---|---|
| `new` | 新建 |
| `confirm` | 已确认 |
| `cancel` | 已取消 |

用户要求已确认订单时，使用：

`('state', '=', 'confirm')`

用户要求未取消订单时，使用：

`('state', '!=', 'cancel')`

已确认与未取消不是相同的业务范围。

### 4.4 仓库作业状态

字段：`status`

| 值 | 业务含义 |
|---|---|
| `planning` | 计划阶段 |
| `picking` | 拣货阶段 |
| `outbound` | 出库阶段 |

订单状态 `state` 与仓库作业状态 `status` 是不同的业务维度。

已确认订单不一定已经完成出库。

根据用户实际任务选择相应状态字段，不要将订单确认等同于仓库作业完成。

### 4.5 日期范围

根据用户指定的业务日期字段构建查询范围。

自然月查询优先采用：

- 大于等于该月第一天；
- 小于下个月第一天。

订单日期、计划日期、实际出库日期及订单确认时间必须分别处理。

### 4.6 排序

订单编号使用 `billno` 排序。

订单日期及订单号升序排列：

`date asc, billno asc`

根据用户要求选择其他排序字段及方向。

不要使用非存储字段进行 SQL 排序。

### 4.7 测试订单

基础出库订单模型没有通用的测试订单标记。

当用户明确要求排除测试订单时，应根据现有业务规则或模型扩展字段确定筛选条件。

没有明确依据时，不要仅凭订单参考号、名称或备注文本推断测试订单。

## 5. 产品及数量口径

### 5.1 源订单产品

查询订单产品时，使用：

`world.depot.outbound.order.product`

通过 `outbound_order_id` 关联根订单，使用根订单的客户、项目、日期、类型及状态进行筛选。

通过 `product_id` 获取产品身份及产品档案信息。

### 5.2 产品数量与托盘数量

- `quantity` 表示订单产品数量；
- `pallets` 表示托盘数量。

两者属于不同计量口径，不得混用。

统计订单产品数量时，使用源订单产品行的 `quantity`。

统计托盘数量时，根据用户指定的业务口径使用相应托盘字段。

### 5.3 包装数量

包装记录的 `count` 表示相同包装件数。

现有模型的 `total_quantity` 是包装内容行 `quantity` 的合计，不乘以 `count`。

应区分包装件数、包装内容数量、源订单产品数量和实际库存移动数量。

只有用户明确要求包装内容或包装统计时，才使用包装相关模型。

### 5.4 产品集合

产品身份以 `product.product` 变体记录为准。

当任务要求查询出现过的产品或客户产品集合时，按产品记录 ID 去重。

同一产品出现在多个订单或多条订单明细中，仍属于同一个产品。

当任务要求查询订单明细时，应保留订单明细粒度，不进行产品集合去重。

## 6. 查询策略与工具使用

### 6.1 优先使用已知业务知识

优先使用 Business Mapping 和本 Skill 已提供的模型、字段、关系及业务语义。

当现有知识足以完成任务时，直接组织工具参数并执行任务。

只有存在必要的字段、关系或模型信息缺失时，才调用 `describe_model` 或 `discover_models`。

不要重复探索已经明确的模型及字段，不要反复猜测技术字段名称。

### 6.2 单模型查询

当用户要求的筛选条件、展示字段和排序能够通过同一个业务模型表达时，直接调用 `create_model_view`。

提供：

- 目标 Model；
- Domain；
- Fields；
- Order；
- 与用户任务对应的视图名称。

不需要预先读取业务记录样本，不需要建立本地 `result_ref`，也不需要将业务数据传给大模型。

由 Odoo ORM 执行查询，由 Odoo 原生 List View 负责数据展示及分页。

### 6.3 关联模型查询

当任务涉及出库订单产品明细时，优先使用产品明细模型作为查询目标，通过 ORM 关系路径筛选根订单。

根据用户要求确定最终结果的数据粒度及目标模型。

能够通过现有模型及 Domain 表达的查询，不需要额外构造中间结果集。

当所需展示字段无法由当前模型直接提供时，根据现有工具能力选择可行的交付方式，不得虚构字段或声称已完成不支持的操作。

### 6.4 本地产品集合处理

当目标产品模型无法通过现有 ORM Domain 表达业务范围时，使用 `search_records` 的本地结果模式。

例如：

- 源模型：`world.depot.outbound.order.product`；
- Domain：根据用户任务筛选所属出库订单；
- `result_mode="local"`；
- `result_field="product_id"`。

完整查询结果保留在 Odoo 本地。

工具返回本次执行有效的 `result_ref`、目标模型及数量，不返回完整业务记录或 ID 列表。

### 6.5 多来源集合合并

当任务需要合并入库、出库、库存等多个来源的产品集合时：

1. 分别确定每个来源的业务范围。
2. 在各来源模型中执行本地查询。
3. 将各来源结果投影至相同的目标模型。
4. 将多个 Recordset `result_refs` 交给 `create_recordset_view`，同时提供目标 `model`、`domain`、`fields` 和 `order`。
5. 由 Runtime 在 Odoo 本地合并、按记录 ID 去重，并应用目标模型 Domain。

只有 `search_records(result_mode="local")` 未提供 `columns` 时，或使用 `result_field` 投影时，返回的才是当前任务内存中的 Odoo Recordset 引用；这类引用使用数组参数 `result_refs`，交给 `create_recordset_view`。使用 `columns` 生成的持久化 Local Data Workspace 数据集、以及 `transform_result` 或 `execute_local_script` 输出的数据集，使用单数 `result_ref`，交给 `create_dataset_view`。两类引用不能互换。

不得遗漏任何来源的客户归属及其他必要业务条件。

### 6.6 样本与完整数据

`search_records` 的 sample 模式用于必要的样本读取，最多向模型返回100条记录。

该限制是模型样本传输上限，不是 Odoo 本地查询上限。

需要完整集合时，使用 local 模式。

不要通过反复分页将完整业务数据集传给大模型。

### 6.7 统计与计算

根据用户要求确定：

- 业务数据来源；
- 数据粒度；
- 客户及项目范围；
- 日期范围；
- 数量口径；
- 分组及汇总维度。

使用现有工具实际支持的查询、集合处理及计算能力。

不要将集合去重等同于数量汇总。

不要声称已经执行未经实际工具调用完成的分组、汇总或统计。

## 7. 原生 List View 交付

根据用户要求选择目标模型、筛选条件、展示字段和排序。

单模型查询优先直接使用 `create_model_view`。

需要合并内存 Recordset 时使用 `create_recordset_view` 和有效的 `result_refs`；展示临时数据集时使用 `create_dataset_view` 和单个数据集 `result_ref`。

成功创建符合任务要求的 List View 后，直接向用户返回对应链接。

不要为了探索字段或尝试排序而创建无必要的试验视图。

如果工具明确返回字段或排序错误，应根据错误信息修正参数，不要重复提交相同的无效参数。

最终交付链接应对应实际选择的业务结果，而不是中间试验视图。

如果部分要求无法完成，应简洁说明未完成的内容及实际限制。

业务结果由用户查看和确认，不需要额外执行与用户任务无关的业务正确性核对。
