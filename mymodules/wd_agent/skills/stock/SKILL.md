# Stock Business Skill

## 1. 适用范围与字段属性

用户查询当前库存、仓库、库位、托盘、批次/序列号、货主或库存产品时，按用户要求选择记录粒度和模型。本文以当前 Odoo Registry 与仓库源码为依据；不同安装模块或字段权限可能改变可用字段，工具调用前仍需以当前用户可读元数据为准。

下表属性记号：`S`=Registry 中存储字段；`Q`=ORM 可用于 Domain 搜索（存储字段或带搜索方法）；`O`=可用作 ORM 排序字段；`I`=有数据库索引。`R` 表示非存储 related 字段；`C` 表示 computed 字段。One2many/Many2many 即使可用于关系 Domain，也不是 SQL 排序列。直接 Many2one 排序遵循关联模型的 `_order`，不表示可以按任意关联属性排序。

## 2. 六个核心模型字段

### 2.1 `stock.quant`：库存快照

每条记录是一个产品变体在库位、批次、Package、货主等维度上的库存 Quant。

| 字段 | 类型 / 关系 | Registry 属性 | 业务含义 |
|---|---|---|---|
| `product_id` | Many2one → `product.product` | S/Q/O/I | Quant 对应的产品变体/SKU；必填。 |
| `product_tmpl_id` | Many2one → `product.template` | R/Q/O | 经 `product_id.product_tmpl_id` 到模板；不是 Quant 的产品粒度。 |
| `product_uom_id` | Many2one → `uom.uom` | R/Q/O | 产品默认计量单位。 |
| `product_categ_id` | Many2one → `product.category` | R/Q/O | 经产品模板取得的产品类别。 |
| `location_id` | Many2one → `stock.location` | S/Q/O/I | Quant 实际归属库位；必填。 |
| `warehouse_id` | Many2one → `stock.warehouse` | R/Q/O | 经 `location_id.warehouse_id` 得到；库位不能归属仓库时可为空。 |
| `lot_id` | Many2one → `stock.lot` | S/Q/O/I | 批次或序列号维度，可为空。 |
| `package_id` | Many2one → `stock.quant.package` | S/Q/O/I | 当前系统中的托盘维度，可为空。 |
| `owner_id` | Many2one → `res.partner` | S/Q/O/I（部分索引） | Quant 的库存货主联系人；不自动等于项目档案货主。 |
| `company_id` | Many2one → `res.company` | R/Q/O | 经库位得到的公司。 |
| `quantity` | Float | S/Q/O | 现存数量，使用产品默认计量单位。 |
| `reserved_quantity` | Float | S/Q/O | 已预留数量，同样使用产品默认计量单位。 |
| `available_quantity` | Float | C；不可 Q/O | 计算值 `quantity - reserved_quantity`。当前 Registry 中非存储且无搜索方法，不能把它作为 Domain 或排序字段。 |
| `in_date` | Datetime | S/Q/O | Odoo Quant 的 Incoming Date；不能与订单计划到货日、业务实际入库日或托盘生命周期起点混为一谈。 |
| `tracking` | Selection | R/Q/O | 经产品得到的跟踪方式：`none`、`lot` 或 `serial`。 |
| `on_hand` | Boolean | C/Q，不可 O | 非存储字段，有 Odoo 搜索方法；它不是可任意排序的持久字段。 |
| `inventory_date` | Date | S/Q/O | 盘点计划日期，存储计算字段。 |
| `last_count_date` | Date | C；不可 Q/O | 当前 Registry 中为非存储计算字段且无搜索方法。 |

### 2.2 `stock.quant.package`：托盘

在 BeeSmart 当前系统中，**Odoo Package 就是业务托盘**。每条记录代表一个托盘容器；托盘所含产品、批次、数量及当前位置由关联 Quant 表达，一个托盘可以有多个 Quant。

| 字段 | 类型 / 关系 | Registry 属性 | 业务含义 |
|---|---|---|---|
| `name` | Char | S/Q/O/I（trigram） | Odoo Package Reference；在本系统作为系统托盘编号/显示编号。其生成方式随入库流程而异，源码未定义统一格式或全局唯一约束。 |
| `barcode` | Char | S/Q/O/I（唯一约束） | 托盘扫描条码，与 `name`、原托盘号是不同标识。当前扩展在创建时若未提供条码会生成 8 位大写十六进制字符串，并以 SQL 约束保证条码唯一。 |
| `original_pallet_no` | Char | S/Q/O/I | 入库来源托盘编号字段。已知填充路径会从订单托盘行的 `pallet_no` 复制；未知托盘结构路径可能把系统生成的编号同时写入此字段，因此不能一概解释为供应商原始标签。 |
| `billno` | Char | S/Q/O | 来源入库单号副本；入库建包流程从入库订单复制。 |
| `reference` | Char | S/Q/O | 来源订单的货主参考号副本；不等同系统订单号。 |
| `cntr_no` | Char | S/Q/O | 来源订单的集装箱号副本。 |
| `inbound_order_id` | Many2one → `world.depot.inbound.order` | S/Q/O/I | 来源入库订单链接，可沿订单取得项目、项目货主和类别；旧包或其他创建路径可能未填。 |
| `actual_inbound_pallet_id` | Many2one → `world.depot.inbound.order.actual.pallet` | S/Q/O/I | 实际入库托盘绑定记录链接；该记录自身再关联 Package。 |
| `quant_ids` | One2many → `stock.quant` | S/Q，不可 O | 托盘内非零现存或预留数量的 Quant 集合。 |
| `package_type_id` | Many2one → `stock.package.type` | S/Q/O/I | Odoo 包装类型配置。 |
| `package_use` | Selection | S/Q/O | Odoo 容器使用方式：`disposable` 或 `reusable`；这是可复用性设置，不改变本系统“Package 即托盘”的业务称呼。 |
| `location_id` | Many2one → `stock.location` | S/Q/O/I，存储计算 | 计算时取第一个正数 Quant 的位置；若托盘库存分散在多个库位，该字段不是完整位置列表，具体位置以各 Quant 的 `location_id` 为准。 |
| `company_id` | Many2one → `res.company` | S/Q/O/I，存储计算 | 根据包内 Quant 公司信息计算。 |
| `owner_id` | Many2one → `res.partner` | C/Q，不可 O | 由包内 Quant 计算；仅当 Quant 货主一致时才得到统一货主，并有自定义搜索方法。 |
| `shipping_weight` | Float | S/Q/O | Package 运送重量，不等同产品净重合计。 |
| `pack_date` | Date | S/Q/O | Odoo Package Pack Date，不等同收货/入库日期。 |
| `valid_sscc` | Boolean | C；不可 Q/O | 计算 Package 名称是否符合 SSCC 编码格式。 |
| `lifecycle_state` | Selection | S/Q/O/I | 自定义值 `active`、`consumed`、`closed`；生命周期状态，详见第 4 节。 |
| `lifecycle_start_datetime` | Datetime | S/Q/O/I | 自定义托盘生命周期开始时间，详见第 4 节。 |
| `consumed_datetime` | Datetime | S/Q/O/I | 自定义托盘被耗尽/离开内部库存的时间，详见第 4 节。 |

### 2.3 `stock.location`：库位

| 字段 | 类型 / 关系 | Registry 属性 | 业务含义 |
|---|---|---|---|
| `name` | Char | S/Q/O | 当前层级库位名称。 |
| `complete_name` | Char | S/Q/O，存储递归计算 | 含父级路径的完整库位名。 |
| `usage` | Selection | S/Q/O/I | `supplier`、`view`、`internal`、`customer`、`inventory`、`production`、`transit`。决定位置的仓储语义。 |
| `location_id` | Many2one → `stock.location` | S/Q/O/I | 父库位。 |
| `child_ids` | One2many → `stock.location` | S/Q，不可 O | 子库位。 |
| `parent_path` | Char | S/Q/O/I | Odoo 父级路径结构，支持层级查找。 |
| `company_id` | Many2one → `res.company` | S/Q/O/I | 所属公司；可按配置留空共享。 |
| `quant_ids` | One2many → `stock.quant` | S/Q，不可 O | 该库位上的 Quant 集合。 |
| `warehouse_view_ids` | One2many → `stock.warehouse` | S/Q，不可 O | 以此位置作为仓库视图位置的仓库。 |
| `warehouse_id` | Many2one → `stock.warehouse` | S/Q/O，存储计算 | 由库位层级计算的所属仓库。 |
| `active` | Boolean | S/Q/O | 库位启用状态；Odoo 默认 `active_test` 可能隐藏归档记录。 |
| `is_bonded` | Boolean | S/Q/O | BeeSmart 扩展的 Bonded Warehouse 标记，默认 False。Quant 没有独立保税标志；按保税位置查询时经 `quant.location_id.is_bonded` 关联。 |
| `location_type` | Many2one → `stock.location.type` | S/Q/O | BeeSmart 附加库位类型；类型表仅定义 `code`、`name`、`description`，具体分类值来自配置记录，源码没有固定枚举含义。 |

`usage='view'` 是用于层级汇总的虚拟节点，不能直接存货。统计子库位时不要把父级汇总节点与子库位 Quant 重复相加。

### 2.4 `stock.lot`：批次 / 序列号

| 字段 | 类型 / 关系 | Registry 属性 | 业务含义 |
|---|---|---|---|
| `name` | Char | S/Q/O/I（trigram） | 批次号或序列号标识。具体生成格式随产品跟踪和入库流程而异。 |
| `ref` | Char | S/Q/O | 批次/序列号内部参考号。 |
| `product_id` | Many2one → `product.product` | S/Q/O/I | 批次/序列号所属产品变体；必填。 |
| `product_uom_id` | Many2one → `uom.uom` | R/Q/O | 产品默认单位。 |
| `quant_ids` | One2many → `stock.quant` | S/Q，不可 O | 该批次/序列号的库存明细。 |
| `product_qty` | Float | C/Q，不可 O | 跨相关 Quant 计算的在手数量，带搜索方法；不保留库位、托盘等 Quant 粒度。 |
| `location_id` | Many2one → `stock.location` | S/Q/O，存储计算 | 单一位置摘要；批次若分布于多个库位可能为空，精确位置查 Quant。 |
| `company_id` | Many2one → `res.company` | S/Q/O/I，存储计算 | 批次公司。 |
| `bill_of_lading` | Char | S/Q/O | BeeSmart 扩展提单号。Picking 完成处理会尝试从 Picking 头复制；仅在 Lot 的提单号和 Container Number 都为空时执行，且 Picking 有值才写入。 |
| `cntrno` | Char | S/Q/O | BeeSmart 扩展集装箱号；填充规则同上。 |
| `expiration_date` | Datetime | S/Q/O，存储计算 | 启用产品有效期时，批次/序列号的到期时间；产品有效期启用且 Lot 尚无值时由产品模板保质期计算。 |
| `use_date` | Datetime | S/Q/O，存储计算 | Best Before，商品开始劣化但尚未到危险期限的时间。 |
| `removal_date` | Datetime | S/Q/O，存储计算 | 建议从库存移出的时间；Odoo FEFO 可按此字段执行移除策略。 |
| `alert_date` | Datetime | S/Q/O，存储计算 | 有效期提醒日期。后三个日期按产品模板的相应提前天数由 `expiration_date` 计算/更新。 |

这些有效期字段由已安装的 `product_expiry` 扩展提供。它们描述 Lot，不是托盘生命周期或库存货龄。

### 2.5 `product.product`：产品变体

| 字段 | 类型 / 关系 | Registry 属性 | 业务含义 |
|---|---|---|---|
| `name` | Char | R/Q/O | 变体显示名，related 到模板名称。 |
| `default_code` | Char | S/Q/O/I | 产品内部编码/SKU。 |
| `code` | Char | C；不可 Q/O | 计算的 Reference 字段，不是库存主查询的默认编码字段。 |
| `barcode` | Char | S/Q/O/I（非空索引） | 产品识别条码。 |
| `active` | Boolean | S/Q/O | 变体启用状态。 |
| `product_tmpl_id` | Many2one → `product.template` | S/Q/O/I | 所属模板；必填。 |
| `categ_id` | Many2one → `product.category` | R/Q/O | 模板产品类别。 |
| `uom_id` | Many2one → `uom.uom` | R/Q/O | 默认单位。 |
| `tracking` | Selection | R/Q/O | `none`、`lot`、`serial` 跟踪方式。 |
| `is_storable` | Boolean | R/Q/O | 模板是否为可库存产品。 |
| `weight` / `volume` | Float | S/Q/O | 产品变体重量、体积。 |

### 2.6 `product.template`：产品模板

| 字段 | 类型 / 关系 | Registry 属性 | 业务含义 |
|---|---|---|---|
| `name` | Char | S/Q/O/I（trigram） | 模板名称。 |
| `active` | Boolean | S/Q/O | 模板启用状态。 |
| `categ_id` | Many2one → `product.category` | S/Q/O | 模板产品类别。 |
| `default_code` | Char | S/Q/O，存储计算 | 模板内部参考；具体库存 SKU 仍应使用变体的 `default_code`。 |
| `barcode` | Char | C/Q，不可 O | 由变体条码计算/搜索的模板条码；非存储。 |
| `uom_id` | Many2one → `uom.uom` | S/Q/O | 默认库存单位。 |
| `tracking` | Selection | S/Q/O，存储计算 | 模板跟踪方式：无、批次或序列号。 |
| `is_storable` | Boolean | S/Q/O，存储计算 | 是否为可库存商品。 |
| `product_variant_ids` | One2many → `product.product` | S/Q，不可 O | 模板下的所有变体。 |
| `product_variant_id` | Many2one → `product.product` | C；不可 Q/O | 计算得到的首个变体，不代表模板下唯一变体。 |
| `product_variant_count` | Integer | C；不可 Q/O | 变体数量计算值。 |
| `weight` / `volume` | Float | S/Q/O，存储计算 | 模板重量和体积；变体也有自身字段。 |

## 3. BeeSmart 项目、货主、产品与库存关系

- BeeSmart 项目档案的 `project.project.owner` 是 `res.partner` 联系人。入库、出库和调拨业务单的 `owner` 来源于该项目 Owner；业务查询所说的“项目货主/客户联系人”应沿项目 Owner 关系取得。
- 项目 `category` 关联 `product.category`。入库订单的 `project_category_id` 关联 `project.category`；入库托盘产品行选择 `product.product`，源码用产品 `categ_id` 与项目类别形成选择 Domain。类别是产品分类/订单选品条件，不足以证明某产品只属于一个项目。
- `stock.quant.product_id` 关联 `product.product` 变体；Quant 本身没有 `project_id`。不能仅凭产品类别、产品编码或 `stock.quant.owner_id` 推断项目归属。
- 入库订单 `project` 为必填 Many2one，关联 `stock_picking_id`；Picking 通过 `inbound_order_id` 回链入库订单。出库订单 `project` 为必填，分别有 `picking_PICK`、`picking_Out`；Picking 通过 `outbound_order_id` 回链。当前 Registry 也有 `stock.picking.project_id`。因此按项目追溯库存作业应优先用现有 Project/Order/Picking 关系，而不是猜测。
- `stock.quant.package.inbound_order_id` 和 `actual_inbound_pallet_id` 可为部分托盘提供入库来源、项目及货主路径；如果这些来源关系为空，不能仅由 Quant 的产品或货主补造项目关系。
- `stock.quant.owner_id` 是独立 `res.partner` 库存货主。它与 `project.project.owner` 可能相同，但模型没有自动 related 关系，只有记录数据/业务规则明确建立时才可视为一致。

## 4. 托盘编号、生命周期、入库日期与货龄

### 4.1 托盘及编号

- 当前系统中 `stock.quant.package` 是实体托盘；`stock.quant.package.name` 是 Odoo Package Reference，也是库存界面及仓库流程使用的系统托盘编号。入库建包源码会按订单参考号、容器号、托盘序号等生成名称；未知托盘结构流程会按订单参考/单号及 Package 生成托盘编号。格式取决于项目的 Package Generation Mode 和具体入库路径，没有一个适用于所有历史数据的统一生成格式。
- 订单模型 `world.depot.inbound.order.product.pallet_no` 是订单托盘行上的业务编号；`pallets` 是该订单行表示的托盘数量。它与实际库存 Package 是不同模型/粒度。
- `world.depot.inbound.order.actual.pallet` 是实际入库托盘绑定记录，字段包括 `inbound_order_id`、`package_id`、`pallet_no`、`state`、产品行和序列号行。源码约束每个实际托盘 Package 只能绑定一条实际托盘记录；`pallet_no` 在同一入库订单内唯一。
- Package 上的 `original_pallet_no` 在已知结构建包流程中从订单托盘行复制；未知结构创建流程会把生成的托盘编号写入该字段。因此它是来源/原始业务托盘号栏位，具体内容须看创建路径，不保证是供应商标签。
- `barcode` 是扫描用系统条码，`name` 是托盘业务显示编号，`original_pallet_no` 是来源编号字段；不要将三者互换。
- Package 的 `billno`、`reference`、`cntr_no` 是创建时从来源入库订单复制的单号、货主参考号、集装箱号副本，不代表当前 Quant 的项目或货主字段。

### 4.2 生命周期与货龄

- 托盘生命周期字段在 `stock.quant.package` 上，不在 `stock.quant` 上。`lifecycle_state` 的 Registry 选项是 `active`、`consumed`、`closed`。
- 当前 Picking 完成钩子处理入库/出库作业：若托盘在内部库位仍有正数 Quant，设为 `active`；首次完成入库且起始时间为空时，将 `lifecycle_start_datetime` 设为 Picking `date_done`（无值时退到当前时间）；若之前为 active 且内部正数 Quant 已清空，则设为 `consumed` 并记录 `consumed_datetime`。`closed` 会跳过该钩子更新；源码未定义可通用于所有任务的 closed 业务原因，不要自行解释。
- `lifecycle_start_datetime` 只在尚为空时写入，通用钩子不会在重新变为 active 时重置。因此对可复用 Package，不能未经核实就把它当作当前这一轮周转的起始时间。一个历史回填 cron 明确按单一项目名称筛选，旧数据的字段覆盖不保证所有项目一致。
- `stock.quant.package` 没有 `age_days` 字段。现有库存历史报表会从 Stock Move Line 重建托盘在库区间，并按报表截止日或耗尽日减首次入库日、首尾日均计入（`+1`）计算报表货龄。这是报表口径，不是通用持久字段；用户未指定“截止日”“实际入库日期口径”时，不应自行声称某个货龄值是系统标准。

### 4.3 入库日期不可互换

| 字段 | 来源及含义 |
|---|---|
| `world.depot.inbound.order.date` | 订单日期。 |
| `a_date` | 计划到货/入库作业日期，不是实际到货日期。 |
| `i_date` | 入库单实际操作日期；Picking 完成处理在 `date_done` 有值时写入。 |
| `i_datetime` | 入库单实际时间字段；定时更新逻辑按 `scheduled_date` 选取关联的首张非取消 Picking，并在其 `date_done` 有值时写入。该逻辑没有同时写 `i_date`；源码中两字段分别赋值，不应假定始终同步。 |
| `actual_inbound_date` / `actual_inbound_datetime` | 自定义业务日期/时间。已确认订单在项目 `stock_report_date_mode='business'` 时可通过确认向导录入；日期由输入 Datetime 按用户时区转换得到。 |
| `stock.quant.in_date` | Odoo Quant 自身的 Incoming Date，不是订单的 `a_date`、手工业务日期或托盘生命周期字段。 |
| `stock.quant.package.lifecycle_start_datetime` | 托盘生命周期开始字段；由托盘库存/完成 Picking 流程维护，来源口径与订单业务日期不同。 |

项目的 `stock_report_date_mode` 选择 `validation`（Picking Validation Time）或 `business`（Order Business Date）；日期报表应先查项目配置并遵循具体报表路径，不能把所有日期列合并为一个“入库日期”。

## 5. 批次、保质期、保税与库位类型

- `stock.lot.name` 是批次/序列号标识，`product_id` 是对应变体，`quant_ids` 才包含该 Lot 的位置和托盘库存粒度。`product_qty` 是 Lot 级数量摘要；`location_id` 仅为单位置摘要，分布在多位置时可能为空。
- BeeSmart 的 `stock.lot.bill_of_lading`、`cntrno` 分别是提单号、集装箱号。Picking 完成时的扩展代码尝试从 Picking 头复制；Lot 两字段都为空才进入写入逻辑。产品批次创建流程各异，不能假定每个 Lot 都有这两项。
- `expiration_date`、`use_date`、`removal_date`、`alert_date` 由已安装 `product_expiry` 提供。有效期启用且到期时间缺失时，`expiration_date` 可按产品模板保质期生成；其余日期依据模板上的提前天数计算。过期日、最佳使用日、移出日和提醒日含义不同。
- 保税标记位于 `stock.location.is_bonded`，不是 `stock.quant` 字段。库存查询经 `quant.location_id.is_bonded` 判断库位标记；该标记说明库位配置，不能自动证明每个货品的海关监管状态。
- `stock.location.location_type` 关联 `stock.location.type` 配置。源码只定义 `code`、`name`、`description`，具体类型名称及业务定义来自当前配置数据，不应猜测。

## 6. Agent 查询与 View Generator 边界

- Business Mapping 已明确目标模型时直接使用；只为当前任务缺少的字段/关联调用 `describe_model`。
- 当前库存和托盘库存明细优先以 `stock.quant` 为主模型，保留产品、库位、Lot、Package、Owner 和数量粒度。只有用户要产品集合时才按变体去重；不要默认合并 Quant。
- `search_records(result_mode="local")` 在 Odoo 本地按当前用户权限查询完整 ORM 结果，不会把完整数据行/ID 列表发送给模型。未提供 `columns`（或使用 `result_field` 投影）时返回内存 Recordset 引用，使用 `create_recordset_view(result_refs=[...])` 在本地合并同模型结果；`result_field` 会投影到关联模型并改变结果粒度，仅在用户目标确实是该关联模型时采用。提供 `columns` 时返回持久化 Local Data Workspace 数据集引用，使用 `create_dataset_view(result_ref=...)`。直接业务模型使用 `create_model_view`。Recordset 引用与数据集引用不互换。
- View Generator 的 `fields` 经目标模型 `fields_get(allfields=...)` 校验，并逐个写成 `<field name="..."><...>` List View 节点。因此列表列必须是目标模型 Registry 中的直接字段名。Many2one 字段可作为列显示关联记录的 display name；不能把 `product_id.default_code`、`location_id.complete_name` 等任意点分路径当作独立列。目标模型若有直接 related 字段（例如 Quant 的 `warehouse_id`）则可单独展示；否则只能改变视图目标模型/记录粒度或说明限制。
- Domain 由当前用户下的 Odoo ORM `search()` 执行，关系 Domain 可使用 ORM 支持的字段路径，并受 Odoo 可读字段、权限和记录规则约束。
- Order 会先由 Generator 正规化，再通过 `model.search(domain, limit=1, order=...)` 实际交给 Odoo ORM 校验，并写入 List View 的 `default_order`。Generator 的正则允许点号不代表任意 `many2one.field` 排序都有效；Odoo ORM 对直接 Many2one 按关联模型 `_order` 排序，非存储 related 只有在 ORM 能经关系链映射到 SQL 字段时才可排序。非存储计算字段（如当前 `available_quantity`、`on_hand`、`product_qty`）不可因此推断为可排序。排序字段也不会自动成为可见列；需使用本模型可排序字段并保留明确方向。
- 创建视图后由 Odoo List View 负责分页、排序和展示。当前工具不提供通用的本地分组/聚合结果引擎；不要假定 `result_ref` 会自动生成跨模型库存统计。

## 7. 源码依据

- Odoo 核心及 Registry：`odoo/addons/stock/models/stock_quant.py`、`stock_location.py`、`stock_lot.py`、`odoo/addons/product/models/product_product.py`、`product_template.py`、`odoo/addons/product_expiry/models/production_lot.py`。
- BeeSmart 关系及配置：`addons/wd_project_profile/models/project_project.py`、`addons/worlddepot/models/inbound_order.py`、`outbound_order.py`、`transfer_order.py`、`my_stock.py`、`inbound_order_create_piking.py`、`addons/stock_barcode_lite/models/stock_quant_package.py`、`inbound_unknown_pallet.py`、`inbound_order.py`、`stock_picking_inherit.py`、`stock_move_line_history_summary.py`、`addons/worlddepot/models/my_location.py`、`location_type.py`。
- Agent 工具：`BeeSmart Agent/wd_agent/models/agent_runtime.py`、`models/view_generator.py`、`models/view_generator_utils.py`。
