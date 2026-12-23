# Project Business Skill

## 1. 适用范围

当用户查询 BeeSmart 项目档案、项目货主、项目产品类别、作业仓库/类型、项目相关入库/出库/调拨单，或需要沿项目关系理解库存归属时，使用本 Skill。主档模型是 Odoo `project.project` 加载的 BeeSmart 项目配置字段；不要把它与 Project Task、订单或库存 Quant 混为同一粒度。

本文重点依据 `addons/wd_project_profile/models/project_project.py` 和当前 Odoo Registry。任务字段权限仍受当前用户的 ACL、字段组和记录规则约束。

## 2. Project Profile 核心字段

| 字段 | 类型 / 关系 | Registry 属性 | 业务语义 |
|---|---|---|---|
| `name` | Char | 存储、可搜索、可排序、trigram 索引；必填 | 项目档案名称。源码只保证启用项目名称不区分大小写唯一；归档项目不受这条约束。 |
| `active` | Boolean | 存储、可搜索、可排序 | 项目档案启用状态；Odoo 默认 `active_test` 可能隐藏归档项目。 |
| `owner` | Many2one → `res.partner` | 存储、可搜索、可排序、索引 | 项目业务货主联系人。它是 BeeSmart 订单货主的来源。 |
| `category` | Many2one → `product.category` | 存储、可搜索、可排序、索引 | 项目关联的产品类别。用于项目产品选择范围；不是产品归属项目的唯一证明。 |
| `warehouse` | Many2one → `stock.warehouse` | 存储、可搜索、可排序 | 项目默认作业仓库；订单创建或项目变更流程会据项目配置作业仓库。 |
| `inbound_pick_type` | Many2one → `stock.picking.type` | 存储、可搜索、可排序 | 项目入库作业类型；源码 Domain 限定 `code='incoming'`。 |
| `outbound_pick_type` | Many2one → `stock.picking.type` | 存储、可搜索、可排序 | 项目出库作业类型；源码 Domain 允许 `outgoing` 或 `internal`。 |
| `package_generation_mode` | Selection | 存储、可搜索、可排序、索引 | `inbound`、`picking`、`none`：指定在入库订单阶段、生成 Picking 阶段建立 Package，或不生成。实际分支由订单创建代码执行。 |
| `pallet_structure_mode` | Selection | 存储、可搜索、可排序、索引 | `known`（已知托盘结构）或 `unknown`（未知托盘结构，需要实际托盘绑定流程）。源码约束 unknown 必须搭配 `package_generation_mode='inbound'`。 |
| `stock_report_date_mode` | Selection | 存储、可搜索、可排序、索引 | `validation` 使用 Picking 验收时间；`business` 使用订单业务日期的报表模式。该字段影响有相应实现的库存历史报表，不自动改写所有订单日期字段。 |
| `barcode_scan_mode` | Selection | 存储、可搜索、可排序、索引 | `native` 或 `custom`（Custom Barcode Lite）；Picking 相关扫描流程读取项目配置。 |
| `allowed_user_ids` | Many2many → `res.users` | 存储、可搜索；关联表，无直接 SQL 排序列 | 项目配置的 Allowed Users。部分 `wd_iffm` 业务模型的记录规则会引用此字段；不能把它解释为对所有项目、订单和库存模型统一生效的 ACL。 |
| `charge_of_pallet` | Boolean | 存储、可搜索、可排序 | 项目“是否收取托盘费用”配置；费用逻辑应以具体业务流程代码及单据字段为准。 |
| `is_check_origin_doc` | Boolean | 存储、可搜索、可排序 | 项目是否检查原始单据的配置标记。 |
| `inbound_cmr_template_file` / `outbound_cmr_template_file` | Binary | 存储 | 项目维护的入库/出库 CMR 模板文件；对应 `_file_name` 字段保存文件名。 |

`wd_charge_pricing` 还为 Project 添加 `quotation_id`、`vendor_cost_quotation_id` 和 `payment_company_id`；只有任务涉及报价、供应商成本报价或付款公司时才加载这些关系。

## 3. 业务关系与数据粒度

### 3.1 货主与联系人

- `project.project.owner` 是项目档案中的货主联系人（`res.partner`）。入库、出库、调拨订单的业务 `owner` 字段来自 `project.owner`；不要把送货收货联系人、承运商或联系人层级子公司替代为项目 Owner。
- `stock.quant.owner_id` 是独立的库存货主字段。模型没有将它 related 到 `project.owner`；只有记录关联或任务证据明确时才可认为二者一致。

### 3.2 项目类别与产品

- `project.project.category` 指向 `product.category`。入库、出库及调拨产品行的项目类别字段都关联项目类别；源码用 `product.product.categ_id = project_category_id` 的精确相等 Domain 限定产品，并未自动扩展为类别树的所有子类别。
- `product.product` 是库存 SKU/变体，`product.template` 是变体共同模板。库存 Quant 关联变体。产品属于项目类别不等于它只归属一个项目，不能只按 category 认定项目库存。

### 3.3 项目订单与仓库 Picking

- `world.depot.inbound.order.project`、`world.depot.outbound.order.project`、`world.depot.transfer.order.project` 都关联 `project.project`；订单上的 `owner` 取项目 Owner。
- 入库单有 `stock_picking_id`，Picking 反向有 `inbound_order_id`。
- 出库单有 `picking_PICK`（Picking 阶段）和 `picking_Out`（出库阶段）；Picking 反向有 `outbound_order_id`。当前 Registry 的 `stock.picking` 也有 `project_id`。
- 调拨单关联项目；Picking 反向有 `transfer_order_id`。
- 一个项目可关联多张订单和多个仓库作业，项目档案、业务订单、Picking 与库存 Quant 粒度不同。查某项目当前库存时，沿真实订单/Picking/Package 关系；不要把项目记录数、托盘数和 Quant 行数相加比较。
- 当前系统的 `stock.quant.package` 就是托盘。Quant 通过 `package_id` 关联托盘；托盘有 `inbound_order_id` 或 `actual_inbound_pallet_id` 时可取得入库项目来源。没有该来源链接时，不凭产品类别或 `owner_id` 猜测项目。

## 4. 项目配置如何影响仓储任务

- 作业仓库与 Picking Type 以项目的 `warehouse`、`inbound_pick_type`、`outbound_pick_type` 为配置来源；订单记录上的仓库/类型仍应按实际单据读取，不默认用当前项目配置覆盖历史单据值。
- `package_generation_mode` 和 `pallet_structure_mode` 共同决定系统何时建立托盘 Package、是否要求实际托盘产品绑定。`unknown` 结构依源码必须使用 `inbound` Package 生成方式。
- `stock_report_date_mode='business'` 时，部分业务流程允许确认实际入库业务日期，并在相应历史报表中采用订单业务日期；`validation` 则用 Picking 完成时间。用户问“实际入库日期”时先分清订单 `i_date`、`actual_inbound_date`、Picking `date_done` 和 Quant/托盘日期字段。
- `barcode_scan_mode='custom'` 时，Picking 的扫描处理采用 Custom Barcode Lite 路径；业务查询仍应按用户任务读取订单、Picking、Quant 和 Package 实际字段。
- `allowed_user_ids` 被部分 `wd_iffm` 模型记录规则用于行级过滤，也在相关数据导入逻辑中被检查。实际可读范围始终以当前用户的 Odoo ACL、记录规则和字段权限为准，不从字段名称推断越权或授权。

## 5. Agent 查询方式

- Business Mapping 已明确 Project 模型和关系时直接使用；仅当任务缺少相关字段信息时调用 `describe_model`。
- 先确定要查询的是项目档案、项目订单、仓库作业还是库存 Quant，再选主模型。项目 Owner 联系人从 `project.owner` 取；项目库存沿实际 Picking/Order/Package 关联。
- `search_records(result_mode="local")` 可将完整 ORM 结果留在 Odoo 本地。未提供 `columns`（或使用 `result_field` 投影）时返回内存 Recordset 引用，使用 `create_recordset_view(result_refs=[...])`；提供 `columns` 时返回持久化 Local Data Workspace 数据集引用，使用 `create_dataset_view(result_ref=...)`。直接业务模型使用 `create_model_view`。不将完整订单或库存明细传给模型。
- 动态 List View `fields` 需为目标模型可读的直接 Registry 字段。Many2one 可直接作为列显示关联记录；若需关联对象的某个独立属性，先确认目标模型存在直接 related 字段，不要把点分路径当作独立列。
- 查询和展示都使用当前用户权限。`allowed_user_ids` 不是绕过 ACL/record rule 的依据。

## 6. 源码依据

- 主依据：`addons/wd_project_profile/models/project_project.py`。
- 订单与 Picking 关系：`addons/worlddepot/models/inbound_order.py`、`outbound_order.py`、`transfer_order.py`、`my_stock.py`；仓库扫描配置：`addons/stock_barcode_lite/models/stock_picking_inherit.py`、`inbound_order.py`。
- Project 报价扩展：`addons/wd_charge_pricing/models/project_project.py`。
- `allowed_user_ids` 的部分权限使用：`addons/wd_iffm/security/security.xml`、`addons/wd_iffm/models/charge_pricing_models/project_project_inherit.py`。
