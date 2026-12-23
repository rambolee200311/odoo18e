# 入库订单 Business Skill

## 1. 适用范围

当用户任务涉及以下业务时，使用本 Skill：

- 入库订单查询；
- 入库托盘及产品明细查询；
- 客户入库产品集合查询；
- 入库数量、托盘数量及重量统计；
- 入库计划、到货及实际入库信息查询；
- 入库相关仓库作业及库存移动查询；
- 入库费用明细查询及统计；
- 入库业务单据及附件查询；
- 入库业务状态及外部系统同步状态查询。

本 Skill 提供入库业务模型、字段语义、数据关系、业务口径及工具使用方法。

根据用户实际任务选择相关知识，不将本 Skill 中的示例条件作为默认业务筛选条件。

## 2. 业务模型与数据关系

### 2.1 入库根订单

主模型：`world.depot.inbound.order`

每条记录代表一个入库业务订单。

| 字段 | 关联模型 | 业务含义 |
|---|---|---|
| `project` | `project.project` | 所属业务项目 |
| `owner` | `res.partner` | 项目货主 |
| `warehouse` | `stock.warehouse` | 作业仓库 |
| `project_category_id` | `product.category` | 项目产品类别 |
| `pick_type` | `stock.picking.type` | 入库作业类型 |
| `inbound_order_product_ids` | `world.depot.inbound.order.product` | 入库托盘组明细 |
| `stock_picking_id` | `stock.picking` | 关联入库作业单 |
| `inbound_order_doc_ids` | `world.depot.inbound.order.docs` | 入库业务文件 |
| `inbound_order_charge_ids` | `world.depot.inbound.order.charge` | 入库费用明细 |

根订单的 `owner` 关联至 `project.owner`，表示订单所属业务货主。

### 2.2 入库托盘组

模型：`world.depot.inbound.order.product`

每条记录代表一组具有相同产品组成的入库托盘，而不一定代表一个物理托盘或一种产品。

| 字段 | 业务含义 |
|---|---|
| `inbound_order_id` | 所属入库根订单 |
| `project` | 所属业务项目 |
| `project_name` | 项目名称 |
| `project_category_id` | 项目产品类别 |
| `pallet_type` | 托盘类型描述 |
| `pallet_no` | 托盘编号 |
| `pallets` | 该组托盘数量 |
| `product_id` | 父行产品字段，允许为空 |
| `product_description` | 根据托盘产品子行生成的产品描述 |
| `quantity` | 该托盘组的产品数量合计 |
| `weight_total` | 该托盘组的净重合计 |
| `inbound_order_product_pallet_ids` | 托盘产品子行 |
| `is_inbound_handling` | 是否计入入库操作 |
| `is_scanning` | 是否涉及扫描作业 |

父行的 `product_id` 可能为空。

父行没有 `product_id` 不代表该托盘组没有产品，应继续读取托盘产品子行。

`pallet_no` 是订单托盘组上的编号字段，不应自动等同于仓库实际库存 Package 的编号。

### 2.3 托盘产品明细

模型：`world.depot.inbound.order.products.pallet`

每条记录表示托盘组中单个托盘的一条产品组成明细。

| 字段 | 业务含义 |
|---|---|
| `inbound_order_product_id` | 所属入库托盘组 |
| `project` | 所属项目 |
| `project_name` | 项目名称 |
| `project_category_id` | 项目产品类别 |
| `product_id` | 产品变体，关联 `product.product` |
| `quantity` | 单个托盘上的该产品数量 |
| `weight` | 产品单位净重，kg |
| `weight_subtotal` | 单个托盘上的该产品净重小计 |
| `adr` | 是否为危险品 |
| `un_number` | 危险品 UN 编号 |
| `is_serial_tracked` | 是否按序列号跟踪 |
| `remark` | 产品明细备注 |

产品身份及产品数量应从托盘产品子行获取。

完整业务关系：

```text
world.depot.inbound.order
    └── inbound_order_product_ids
        world.depot.inbound.order.product
            └── inbound_order_product_pallet_ids
                world.depot.inbound.order.products.pallet
                    └── product_id
                        product.product
```

反向关系：

- 托盘组 → `inbound_order_id` → 根订单；
- 托盘产品子行 → `inbound_order_product_id` → 托盘组；
- 托盘产品子行 → `inbound_order_product_id.inbound_order_id` → 根订单；
- 托盘产品子行 → `product_id` → 产品变体。

### 2.4 仓库执行记录

相关模型：

- `stock.picking`
- `stock.move`
- `stock.move.line`
- `stock.quant.package`
- `stock.lot`

主要关系：

- 根订单通过 `stock_picking_id` 关联入库作业单；
- `stock.picking.inbound_order_id` 关联入库根订单；
- `stock.move.picking_id` 关联仓库作业单；
- `stock.move.line.move_id` 关联库存移动；
- `stock.move.line.result_package_id` 表示目标 Package；
- `stock.move.line.lot_id` 关联批次或序列号。

自定义字段 `stock.move.inbound_order_product_pallet_id` 是 Integer ID，不是 Many2one 关系，不能作为 ORM 关系继续遍历。

现有入库作业创建逻辑按产品汇总生成 Stock Move，再根据物理托盘及产品组成生成 Move Line。

因此，Stock Move、Move Line、Package 与源订单托盘组不一定一一对应。

查询源订单及订单产品时，不应仅使用库存移动记录代替订单数据。

## 3. 入库根订单核心字段

### 3.1 订单基本信息

| 业务含义 | 技术字段 | 说明 |
|---|---|---|
| 入库订单号 | `billno` | 系统生成的订单编号，模型 `_rec_name` |
| 客户/货主 | `owner` | 项目 Owner |
| 项目 | `project` | 关联 `project.project` |
| 项目名称 | `project_name` | 项目名称关联字段 |
| 项目产品类别 | `project_category_id` | 关联项目产品类别 |
| 客户参考号 | `reference` | 货主提供的订单参考号 |
| 仓库 | `warehouse` | 作业仓库 |
| 入库作业类型 | `pick_type` | Picking Type |
| 订单类型 | `type` | 业务订单类型 |
| 订单状态 | `state` | 订单确认状态 |
| 作业状态 | `status` | 仓库作业进度 |
| 保税仓标记 | `is_bonded` | Bonded Warehouse |
| 危险品标记 | `is_adr` | ADR |
| 逐件扫描序列号 | `is_scan_sn` | 是否逐件扫描 SN |
| 备注 | `remark` | Remark |
| 其他备注 | `remark1` | Remark 1 |

`billno` 是实际存储的订单编号，可直接用于展示、查询和排序。

不要使用非存储字段 `display_name` 代替 `billno` 进行 SQL 排序。

`reference` 是客户参考号，不是系统入库订单号。

现有源码对同一项目内未取消订单的 `reference` 实施唯一性检查，但不能将 `reference` 视为跨项目全局唯一编号。

### 3.2 日期及时间

| 业务含义 | 技术字段 | 说明 |
|---|---|---|
| 订单日期 | `date` | Order Date |
| 到货日期/计划入库日期 | `a_date` | Arrival Date，计划入库作业日期 |
| 实际入库日期 | `i_date` | Inbound Date |
| 实际入库时间 | `i_datetime` | Inbound Datetime |
| 订单确认人 | `confirm_user_id` | Confirmed By |
| 订单确认时间 | `confirm_time_server` | 服务器记录的确认时间 |
| 用户时区确认时间 | `confirm_time_user_tz` | 用户时区的确认时间 |

不同日期字段代表不同业务事实。

- 以订单日期为准时，使用 `date`。
- 查询 Arrival Date 时，使用根订单的 `a_date`。
- 查询实际入库日期时，使用 `i_date`。
- 查询实际入库时间时，使用 `i_datetime`。
- 查询订单确认时间时，使用相应确认时间字段。

`a_date` 的业务语义是计划到货或计划入库作业日期，不能将其直接认定为货物实际到达时间。

当前源码没有明确提供独立的实际到货时间字段。如果用户明确要求实际到货时间，应根据当前模型扩展及业务记录确定数据来源。

现有日期更新方法会将关联 Picking 的 `date_done` 写入 `i_datetime`，但该方法没有同时写入 `i_date`。不要假定两个字段始终同步或都有值。

当根订单已有用户要求的日期字段时，直接使用根订单字段，不需要为了展示日期而查询关联 Picking。

### 3.3 运输及单据信息

| 业务含义 | 技术字段 | 说明 |
|---|---|---|
| 提单号 | `bl_no` | Bill of Lading |
| 集装箱号 | `cntr_no` | Container No |
| 发票号 | `invoice_no` | Invoice No |
| 入库作业单 | `stock_picking_id` | 关联 Stock Picking |
| 入库文件 | `inbound_order_doc_ids` | 入库文件明细 |

集装箱号、提单号、客户参考号和入库订单号是不同的业务标识。

不能未经确认将其中任何一个字段作为其他字段的替代值。

### 3.4 数量及重量

| 业务含义 | 技术字段 | 说明 |
|---|---|---|
| 入库操作托盘数 | `pallets` | 根据参与入库操作的托盘组汇总 |
| 扫描数量 | `scanning_quantity` | Scanning Quantity |
| 净重合计 | `weight_total` | 根据参与入库操作的托盘组汇总 |
| 手工录入净重 | `weight_total_input` | Total Net Weight Input |

根订单的 `pallets` 和 `weight_total` 在现有计算逻辑中仅汇总 `is_inbound_handling=True` 的托盘组。

因此，根订单的托盘数不一定等于全部源订单托盘组的托盘数。

应根据用户要求区分：

- 全部订单托盘数量；
- 参与入库操作的托盘数量；
- 实际仓库 Package 数量；
- 产品数量；
- 净重及手工录入重量。

不要自动推断 `scanning_quantity` 等于订单产品总数量。

## 4. 业务语义与筛选规则

### 4.1 客户与货主归属

入库订单的业务客户由所属项目的 Owner 决定。

根订单可通过以下关系筛选客户：

- `project.owner.name`
- `owner.name`

托盘组可使用：

- `inbound_order_id.project.owner.name`

托盘产品子行可使用：

- `inbound_order_product_id.inbound_order_id.project.owner.name`

当用户提供客户名称时，可以直接使用上述关系路径进行 ORM Domain 查询，无需先查询联系人 ID 或项目 ID，除非任务需要进一步确定客户身份。

以下信息不能代替业务货主：

- 项目的 `partner_id`；
- 产品类别；
- 作业仓库；
- 收货方；
- 产品名称或产品编码中的客户标识。

不要自动推断 `stock.quant.owner_id` 与订单项目 Owner 相同。

### 4.2 订单类型

字段：`type`

| 值 | 业务含义 |
|---|---|
| `inbound` | 正常入库订单 |
| `service` | 服务订单 |
| `transfer` | 转移订单 |

用户要求正常入库订单时，使用：

`('type', '=', 'inbound')`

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
| `arrive` | 已到货 |
| `inbound` | 入库阶段 |

订单状态 `state` 与仓库作业状态 `status` 是不同的业务维度。

已确认订单不代表货物已经到达仓库，也不代表已经完成入库。

当用户要求实际完成的仓库入库作业时，应根据任务使用相应的作业状态、实际入库日期或已完成的 Picking 数据。

### 4.5 日期范围

根据用户指定的业务日期字段构建查询范围。

自然月查询优先采用：

- 大于等于该月第一天；
- 小于下个月第一天。

订单日期、计划到货日期、实际入库日期及订单确认时间必须分别处理。

对于 Datetime 字段，应考虑用户要求的业务时区。

### 4.6 排序

订单编号使用 `billno` 排序。

订单日期及订单号升序排列：

`date asc, billno asc`

根据用户要求选择其他排序字段及方向。

不要使用非存储字段进行 SQL 排序。

### 4.7 保税业务

`is_bonded=True` 表示订单具有保税仓标记。

该字段不能单独证明货物当前海关状态、海关放行状态或 T1 关闭状态。

涉及海关业务时，应使用实际海关业务模型及相关 Business Skill。

### 4.8 测试订单

基础入库订单模型没有通用的测试订单标记。

当用户明确要求排除测试订单时，应根据现有业务规则或模型扩展字段确定筛选条件。

没有明确依据时，不要仅凭订单参考号、名称或备注文本推断测试订单。

## 5. 产品、托盘及数量口径

### 5.1 源订单产品

查询入库订单产品时，应使用三级业务模型：

1. 入库根订单；
2. 入库托盘组；
3. 托盘产品子行。

实际产品身份从托盘产品子行的 `product_id` 获取。

不能因为父行 `product_id` 为空而排除该托盘组或订单。

### 5.2 单托产品数量与实际订单数量

托盘产品子行的 `quantity` 表示单个托盘上的产品数量。

父行的 `pallets` 表示具有相同产品组成的托盘数量。

某一产品子行对应的订单产品数量：

`子行.quantity × 父行.pallets`

例如，某托盘组包含10个相同托盘，每个托盘有以下产品组成：

| 产品 | 托盘组 `pallets`（托盘数） | 托盘产品子行 `quantity`（单托数量） | 实际订单数量 |
|---|---:|---:|---:|
| A | 10 | 20 | 200 |
| B | 10 | 5 | 50 |

逐条产品明细计算：`实际订单数量 = 托盘组.pallets × 托盘产品子行.quantity`。

因此，产品 A 的订单数量为200件，产品 B 为50件；托盘组总产品数量为250件，托盘数为10托。计算时应按每条托盘产品子行分别乘以其父托盘组的 `pallets`，不能把单托 `quantity` 直接作为订单总数。

不能将子行的单托数量直接作为订单产品总数量。

### 5.3 托盘组产品总数量

父行 `quantity` 是存储的计算字段。

计算公式：

`SUM(子行.quantity × 父行.pallets)`

父行可能包含多种产品，因此父行 `quantity` 不能直接归属于某一个产品。

统计某一产品的入库订单数量时，应按产品子行分别计算，再按产品及用户指定维度汇总。

不要将父行汇总量与子行展开量相加。

### 5.4 产品净重

子行的 `weight` 来源于 `product_id.weight`，表示单位产品净重。

子行 `weight_subtotal` 的计算公式：

`quantity × weight`

该值表示单个托盘上的该产品净重。

该产品在整个托盘组中的净重：

`quantity × weight × 父行.pallets`

父行 `weight_total` 的计算公式：

`SUM(子行.quantity × 子行.weight × 父行.pallets)`

根订单 `weight_total` 仅汇总参与入库操作的托盘组净重。

### 5.5 托盘数量统计

统计全部订单托盘数量时，应在父托盘组粒度汇总 `pallets`。

统计参与入库操作的托盘数量时，应使用 `is_inbound_handling=True` 的托盘组。

混托情况下，一个托盘组可能包含多条产品子行。

不能在产品子行展开后直接累加重复出现的父行托盘数，否则会重复计算托盘数量。

按产品统计涉及的托盘数与统计物理托盘总数是不同的业务指标。

### 5.6 产品集合

产品身份以 `product.product` 变体记录为准。

当任务要求查询出现过的产品或客户产品集合时，按产品记录 ID 去重。

不要按产品名称、条形码或订单行数量去重。

当任务要求查询订单产品明细时，应保留产品明细粒度，不进行产品集合去重。

### 5.7 产品档案信息

通过托盘产品子行的 `product_id` 关联产品档案。

常用产品字段：

| 业务含义 | 技术字段 |
|---|---|
| 产品编码 | `default_code` |
| 产品名称 | `name` |
| 产品类别 | `categ_id` |
| 计量单位 | `uom_id` |
| 条形码 | `barcode` |
| 单位重量 | `weight` |
| 体积 | `volume` |
| HS Code | `hs_code` |

产品计量单位及其他档案信息应来自实际关联产品。

扩展字段以当前模型元数据为准。

## 6. 入库仓库作业与实际库存

### 6.1 入库作业创建

现有入库作业创建逻辑从源订单托盘组及托盘产品子行获取产品需求。

按照产品 ID 汇总：

`SUM(子行.quantity × 父行.pallets)`

同一产品可以来自多个托盘组，创建 Stock Move 时会合并产品需求数量。

因此，Stock Move 数量不能用于推断源订单产品明细行数。

### 6.2 物理托盘与 Package

现有作业创建逻辑根据父行 `pallets` 展开物理托盘，并生成相应 Package。

Package 编号由客户参考号、集装箱号及顺序号组成。

是否将 Package 关联到入库 Move Line 的 `result_package_id`，取决于项目的 `charge_of_pallet` 配置。

不能假定所有客户的入库记录都具有有效的 Package 关联。

不能将订单托盘组数量、已创建 Package 数量及当前在库 Package 数量直接等同。

### 6.3 库存移动数量

应区分：

- 源订单产品数量；
- Stock Move 计划需求数量；
- Move Line 作业数量；
- 已完成入库数量；
- 当前库存数量。

用户要求订单数量时，使用源订单产品数据。

用户要求实际完成入库数量时，使用实际仓库执行记录，并确定相应完成状态。

用户要求当前库存时，使用库存模型及对应库存 Business Skill。

不要使用源订单数量代替当前库存。

### 6.4 批次及序列号

产品批次及序列号跟踪方式由产品档案的 `tracking` 字段决定。

实际仓库执行记录通过 Move Line 的 `lot_id` 关联批次或序列号。

订单上的序列号明细与仓库实际扫描记录可能属于不同业务阶段。

根据用户要求选择相应数据来源。

## 7. 入库汇总及派生模型

### 7.1 入库订单汇总模型

模型：`world.depot.inbound.order.summary`

该模型是根据源入库订单、托盘组及托盘产品明细生成的派生汇总表。

主要字段：

| 字段 | 业务含义 |
|---|---|
| `order_id` | 入库根订单 |
| `project` | 项目 |
| `project_name` | 项目名称 |
| `type` | 订单类型 |
| `state` | 订单状态 |
| `a_date` | 到货/计划入库日期 |
| `i_date` | 实际入库日期 |
| `i_datetime` | 实际入库时间 |
| `reference` | 客户参考号 |
| `bl_no` | 提单号 |
| `cntr_no` | 集装箱号 |
| `pallet_id` | 源订单托盘组 |
| `pallets` | 汇总表中的托盘数 |
| `mixed` | 是否包含多条托盘产品明细 |
| `product_id` | 产品变体 |
| `product_name` | 产品名称 |
| `default_code` | 产品编码 |
| `barcode` | 条形码 |
| `quantity` | 单托产品数量 |
| `qty_subtotal` | 产品数量小计 |
| `stock_picking_id` | 关联入库作业单 |

### 7.2 汇总模型的特殊规则

现有汇总表具有以下特征：

- 通过 `rebuild_summary` 按需重建；
- 重建时删除原有汇总记录；
- 重建范围排除已取消订单，但不限定为已确认订单；
- 无托盘或无产品的订单可能产生占位记录；
- 缺少产品关联的子行可能被跳过；
- 同一托盘组的托盘数量仅记录在第一条展开产品行，其余行记录为0；
- `qty_subtotal` 按 `(pallets or 1) × quantity` 生成；
- 部分订单字段通过 Related Field 读取，其他字段为重建时保存的数据。

因此，汇总表不是实时、完整的源业务记录。

不能仅凭汇总表存在就认定其数据已经刷新。

按产品筛选汇总表后直接累加 `pallets`，可能遗漏其他产品行所承载的托盘数量。

当任务要求当前准确的源订单数据时，优先使用源订单三级模型。

只有任务明确适用汇总表，且其数据范围和刷新状态满足要求时，才使用该模型。

### 7.3 入库订单产品展开模型

模型：`world.depot.inbound.order.product.details`

该模型用于展示单个入库订单的展开产品明细。

主要字段包括：

- `inbound_order_id`
- `bl_no`
- `cntr_no`
- `pallet_id`
- `pallets`
- `mixed`
- `product_id`
- `product_name`
- `default_code`
- `barcode`
- `quantity`
- `qty_subtotal`

该模型由 `view_inbound_order_product_details` 按需生成，生成前会删除对应订单的旧展开记录。

它不是持续维护的源订单产品明细表。

不要将其直接作为跨订单、跨月份产品统计的权威数据来源。

不要为了普通查询而主动调用会删除或重建业务派生记录的方法。

## 8. 入库费用

### 8.1 根订单费用字段

| 业务含义 | 技术字段 |
|---|---|
| 港至仓运输费 | `inbound_trucking_charge` |
| 港口附加费用 | `inbound_terminal_surcharge` |
| 港口附加费用备注 | `inbound_terminal_surcharge_remark` |
| 入库操作费 | `inbound_handling_charge` |
| 系统及文件管理费 | `inbound_system_file_charge` |
| 危险品申报费 | `inbound_DGD_charge` |
| 扫描费用 | `inbound_scanning_charge` |

这些字段表示根订单保存的费用数据。

不要自动推断其与费用明细模型完全一致。

### 8.2 托盘组费用字段

模型：`world.depot.inbound.order.product`

| 字段 | 业务含义 |
|---|---|
| `is_inbound_handling` | 是否涉及入库操作 |
| `inbound_handling_price` | 入库操作单价 |
| `inbound_handling_unit` | 计费单位，pallet 或 piece |
| `inbound_handling_charge` | 入库操作费用 |
| `is_scanning` | 是否涉及扫描 |
| `inbound_scanning_price` | 扫描单价 |
| `inbound_scanning_charge` | 扫描费用 |

托盘组费用、根订单费用及独立费用明细可能属于不同计费结构。

不能未经确认直接相加。

### 8.3 独立费用明细

模型：`world.depot.inbound.order.charge`

每条记录代表一项入库订单费用。

| 字段 | 业务含义 |
|---|---|
| `inbound_order_id` | 所属入库订单 |
| `charge_item_id` | 费用项目 |
| `quantity` | 计费数量 |
| `charge_unit_name` | 费用项目关联的计费单位名称 |
| `charge_unit_id` | 订单选择的计费单位 |
| `unit_price` | 费用单价 |
| `amount` | 费用金额 |
| `currency_id` | 币种 |
| `description` | 费用说明 |

关联模型：

- `world.depot.charge.item`
- `world.depot.charge.unit`
- `res.currency`

费用金额 `amount` 是存储计算字段。

计算公式：

`amount = quantity × unit_price`

### 8.4 费用查询与统计

查询独立费用明细时，优先使用 `world.depot.inbound.order.charge`。

通过 `inbound_order_id` 关联根订单，并按客户、项目、日期、类型及状态进行筛选。

费用统计应区分：

- 费用项目；
- 计费数量；
- 计费单位；
- 单价；
- 金额；
- 币种。

不同币种金额不能未经换算直接合计。

不能将根订单费用、托盘组费用和独立费用明细默认视为三套独立费用进行累加。

订单费用记录也不能直接等同于已经确认的应收账款、应付账款或已开票金额。

## 9. 入库业务文件

模型：`world.depot.inbound.order.docs`

| 字段 | 业务含义 |
|---|---|
| `inbound_order_id` | 所属入库订单 |
| `doc_type` | 文件类型 |
| `description` | 文件说明 |
| `filename` | 文件名称 |
| `file` | 文件内容 |

文件类型：

| 值 | 业务含义 |
|---|---|
| `origin` | 原始业务文件 |
| `cmr` | CMR 文件 |
| `sn_details` | 序列号明细文件 |
| `other` | 其他文件 |

原始业务文件可能同时生成关联根订单的 `ir.attachment` 记录。

文件明细与附件可能表示同一份业务文件，不应直接累加为独立文件数量。

普通文件列表查询优先读取文件名称、类型、说明及关联订单。

只有任务明确需要文件内容时，才读取 Binary 字段或附件内容。

## 10. 外部系统同步状态

现有入库订单包含 Hoymiles 专用状态同步扩展。

### 10.1 订单确认状态同步

| 字段 | 业务含义 |
|---|---|
| `set_status_to_confirmed` | 订单确认状态同步标记 |
| `set_status_to_confirmed_time` | 同步处理记录时间 |
| `status_to_confirmed_error_msg` | 同步错误信息 |

该同步使用订单确认时间及订单业务标识向外部系统发送确认状态。

### 10.2 入库结果同步

| 字段 | 业务含义 |
|---|---|
| `set_inbound_result_sync` | 入库结果同步标记 |
| `set_inbound_result_sync_time` | 同步处理记录时间 |
| `inbound_result_sync_error_msg` | 同步错误信息 |

现有入库结果同步从关联 Picking 及 Stock Move 获取入库结果数据。

同步时间字段可能在失败处理时更新，不能仅凭同步时间存在认定同步成功。

### 10.3 同步状态使用规则

应区分：

- 本地订单确认状态；
- 本地仓库作业状态；
- 外部系统确认状态同步标记；
- 外部系统入库结果同步标记。

外部同步成功不代表当前库存仍然存在。

同步标记为 False 也不一定代表本地业务没有完成。

这些字段属于客户专用扩展，不应自动作为所有客户的通用业务状态。

查询同步情况时，只读取相关状态、时间及错误信息，不主动触发外部 API 同步。

## 11. 查询策略与工具使用

### 11.1 优先使用已知业务知识

优先使用 Business Mapping 和本 Skill 已提供的模型、字段、关系及业务语义。

当现有知识足以完成任务时，直接组织工具参数并执行任务。

只有存在必要的字段、关系或模型信息缺失时，才调用 `describe_model` 或 `discover_models`。

不要重复探索已经明确的模型及字段，不要反复猜测技术字段名称。

### 11.2 单模型查询

当用户要求的筛选条件、展示字段和排序能够通过同一个业务模型表达时，直接调用 `create_model_view`。

提供：

- 目标 Model；
- Domain；
- Fields；
- Order；
- 与用户任务对应的视图名称。

不需要预先读取业务记录样本，不需要建立本地 `result_ref`，也不需要将业务数据传给大模型。

例如，查询入库订单基本信息时，可直接使用根订单的：

`billno, owner, project, reference, date, a_date, i_date, state`

根据用户实际要求选择字段。

由 Odoo ORM 执行查询，由 Odoo 原生 List View 负责数据展示及分页。

### 11.3 关联模型查询

当任务涉及托盘组时，优先使用：

`world.depot.inbound.order.product`

当任务涉及实际订单产品明细时，优先使用：

`world.depot.inbound.order.products.pallet`

通过 ORM 关系路径筛选所属根订单。

当任务要求展示产品总数量时，应使用子行数量与父行托盘数的计算口径。

不能因为原生 List View 可以展示子行 `quantity`，就将其作为已经计算完成的订单产品总数量。

当用户要求的展示字段或计算结果无法由当前模型直接提供时，根据现有工具能力选择可行的交付方式。

不得虚构字段或声称已经完成不支持的计算。

### 11.4 本地产品集合处理

当目标产品模型无法通过现有 ORM Domain 表达业务范围时，使用 `search_records` 的本地结果模式。

例如：

- 源模型：`world.depot.inbound.order.products.pallet`；
- Domain：根据用户任务筛选所属入库订单；
- `result_mode="local"`；
- `result_field="product_id"`。

完整查询结果保留在 Odoo 本地。

工具返回本次执行有效的 `result_ref`、目标模型及数量，不返回完整业务记录或 ID 列表。

### 11.5 多来源集合合并

当任务需要合并入库、出库、库存等多个来源的产品集合时：

1. 分别确定每个来源的业务范围。
2. 在各来源模型中执行本地查询。
3. 将各来源结果投影至相同的目标模型。
4. 将多个 Recordset `result_refs` 交给 `create_recordset_view`，同时提供目标 `model`、`domain`、`fields` 和 `order`。
5. 由 Runtime 在 Odoo 本地合并、按记录 ID 去重，并应用目标模型 Domain。

只有 `search_records(result_mode="local")` 未提供 `columns` 时，或使用 `result_field` 投影时，返回的才是当前任务内存中的 Odoo Recordset 引用；这类引用使用数组参数 `result_refs`，交给 `create_recordset_view`。使用 `columns` 生成的持久化 Local Data Workspace 数据集、以及 `transform_result` 或 `execute_local_script` 输出的数据集，使用单数 `result_ref`，交给 `create_dataset_view`。两类引用不能互换。

不得遗漏任何来源的客户归属及其他必要业务条件。

### 11.6 样本与完整数据

`search_records` 的 sample 模式用于必要的样本读取，最多向模型返回100条记录。

该限制是模型样本传输上限，不是 Odoo 本地查询上限。

需要完整集合时，使用 local 模式。

不要通过反复分页将完整业务数据集传给大模型。

### 11.7 统计与计算

根据用户要求确定：

- 业务数据来源；
- 数据粒度；
- 客户及项目范围；
- 日期范围；
- 产品及托盘数量口径；
- 重量及费用口径；
- 分组及汇总维度。

使用现有工具实际支持的查询、集合处理及计算能力。

产品集合去重不等于产品数量汇总。

托盘产品子行的数量不等于订单产品总数量。

不要声称已经执行未经实际工具调用完成的计算、分组、汇总或统计。

## 12. 原生 List View 交付

根据用户要求选择目标模型、筛选条件、展示字段和排序。

单模型查询优先直接使用 `create_model_view`。

需要合并内存 Recordset 时使用 `create_recordset_view` 和有效的 `result_refs`；展示临时数据集时使用 `create_dataset_view` 和单个数据集 `result_ref`。

成功创建符合任务要求的 List View 后，直接向用户返回对应链接。

不要为了探索字段或尝试排序而创建无必要的试验视图。

如果工具明确返回字段或排序错误，应根据错误信息修正参数，不要重复提交相同的无效参数。

最终交付链接应对应实际选择的业务结果，而不是中间试验视图。

如果部分要求无法完成，应简洁说明未完成的内容及实际限制。

业务结果由用户查看和确认，不需要额外执行与用户任务无关的业务正确性核对。
