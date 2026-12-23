# Package Business Skill

## 1. 适用范围与证据边界

当用户任务涉及 Odoo Package、业务托盘、托盘条码、托盘产品/批次、当前库存、历史库存、托盘移动或货龄时，使用本 Skill。

在 BeeSmart 当前业务术语中，**`stock.quant.package` 就是实际托盘记录**。Package 是容器实体；它的产品、批次、数量及库位由 Quant 和库存移动明细表达。订单中的托盘组、订单托盘编号和实际仓库托盘不是同一个模型或数据粒度。

字段能力以实际 Odoo Registry 为准。本文的 Registry 检查使用 `odoo18e_llm`；本次重启后，`stock_barcode_lite`、`wd_barcode_lite_core`（18.0.1.0.0）、`blind_stock_count` 和 `marstek_stock_portal` 均已安装。`wd_barcode_lite_core` 与 `stock_barcode_lite` 都扩展 `stock.quant.package`，有效字段类型和属性以合并后的当前 Registry 为准；不同模块对同一字段设置的标签可能由 Registry 中实际生效的定义决定。新环境应按实际安装模块重新确认。

下表属性：`S`=数据库存储，`Q`=ORM Domain 可查询，`O`=可用于 ORM 排序，`I`=有索引。计算字段即使可显示，也不自动代表可搜索或排序；带自定义 `search` 方法的非存储字段标为 `Q`。

## 2. 托盘身份与编号

- `name` 是 Odoo Package Reference，也是仓库流程中使用的托盘显示编号。核心默认值取 `stock.quant.package` 序列，序列缺失时回退到 `Unknown Pack`；入库流程也会显式生成名称。因此名称格式取决于创建路径。
- `barcode` 是系统扫描条码，与 `name` 和来源托盘号是不同标识。已安装的 `stock_barcode_lite` 在创建时未传条码会生成 8 位大写十六进制条码，并声明数据库唯一约束。扫码通常按条码精确查找；部分旧接口也会退回按 `name` 查找。
- `original_pallet_no` 是来源托盘号字段，但具体值取决于建包流程：已知结构入库会复制订单托盘行的 `pallet_no`；未知结构生成实际托盘时会把系统生成的 `...-AUTO-<package id>` 编号写入该字段。因此不要未经记录来源确认就称它是供应商原始标签。
- Package `name` 在核心模型中是必填并建有 trigram 索引，但源码未声明唯一约束。查询有歧义时使用记录 ID 或明确关联，不假定 `name` 全局唯一。
- `world.depot.inbound.order.product.pallet_no` 是订单/托盘组上的业务托盘号；托盘组还可能有 `pallets` 数量。不能把托盘组数量直接当成 Package 记录数，也不能把订单的 `pallet_no` 自动当成仓库当前 `name`。

## 3. Package 与库存业务对象的关系

```text
stock.quant.package（实际托盘）
  ├── quant_ids → stock.quant
  │    ├── product_id → product.product
  │    ├── lot_id → stock.lot
  │    ├── location_id → stock.location
  │    └── owner_id → res.partner
  ├── inbound_order_id → world.depot.inbound.order（自定义来源链接）
  ├── actual_inbound_pallet_id → world.depot.inbound.order.actual.pallet
  └── stock.move.line.package_id / result_package_id
       ├── product_id、lot_id、quantity、date
       ├── location_id / location_dest_id
       └── picking_id → inbound_order_id / outbound_order_id
```

- `quant_ids` 是托盘当前库存内容关系；一个托盘可以含多个产品、批次、货主或库位维度的 Quant。不要假定一个 Package 只含一种产品或一个批次。
- `stock.move.line.package_id` 表示来源 Package，`result_package_id` 表示目标 Package。两者允许不同，也允许目标为空；它们是追踪整托移动、拆托、重装托盘及移出托盘的关键历史关系。
- `stock.quant.package` 没有直接的出库订单字段。出库来源应沿 `stock.move.line.package_id → picking_id.outbound_order_id`（或该 Picking 的 Move/业务关系）追溯；不能用 Package 当前的入库来源字段代替出库单据关系。
- `inbound_order_id` 是 Package 到入库根订单的自定义直接关系。已安装扩展还提供 `actual_inbound_pallet_id`，其记录有自己的 `inbound_order_id`、`package_id`、`pallet_no` 和状态 `draft`、`binding`、`ready`、`void`。这是实际入库托盘绑定状态，不等于 Package 生命周期状态。
- 入库建包路径会把来源入库单的 `billno`、`reference`、`cntr_no` 复制到 Package 的文本字段。它们是创建时记录的来源信息副本，不是 Package 当前 Owner、当前订单或当前库位的替代关系。
- 有些旧建包路径只创建 `name` 与 `package_use`，没有写入 `inbound_order_id`、`original_pallet_no` 或来源单号。空字段不证明托盘没有来源单据；可继续从已完成 Move Line 和 Picking 关系追溯。
- 产品和批次以 Quant/Move Line 为粒度；订单行和订单托盘组只是源业务记录。跨这些关系统计时应明确结果行粒度，避免把订单组托盘数、Package 数及产品数量混为一谈。

## 4. 关键字段与 Registry 能力

### 4.1 核心 Package 字段

| 字段 | 类型 / 关系 | Registry 能力 | 语义和使用注意 |
|---|---|---|---|
| `id` | Integer | S/Q/O | Package 主键；用于精确区分重复或相似编号。 |
| `name` | Char | S/Q/O/I（trigram） | 必填 Package Reference；默认序列值或 `Unknown Pack`，但入库路径常显式命名；模型默认 `_order = name`。 |
| `quant_ids` | One2many → `stock.quant` | Q；不适合作排序 | 核心关系 Domain 默认包含 `quantity != 0` 或 `reserved_quantity != 0` 的 Quant；这不等于所有行都是正数现货。 |
| `package_type_id` | Many2one → `stock.package.type` | S/Q/O/I | Package 类型配置。 |
| `package_use` | Selection | S/Q/O | `disposable` / `reusable`；默认 `disposable`。Odoo 对 reusable 描述为可清空后重新使用的容器；这不说明某个业务托盘一定会被再次周转。 |
| `location_id` | Many2one → `stock.location` | S/Q/O/I；存储计算 | 核心计算只取正数量 Quant 中的一个位置。托盘内容分布于多个库位时，此字段不是完整库位清单；精确位置查每条 Quant。 |
| `company_id` | Many2one → `res.company` | S/Q/O/I；存储计算 | 根据包内 Quant 公司信息计算；公司信息不一致时可能为空。 |
| `owner_id` | Many2one → `res.partner` | C/Q；非存储、带 search；不可排序 | 当包内 Quant 的 Owner 一致时由 Quant 计算，否则为空。它不是 Package 上独立存储的货主字段。 |
| `shipping_weight` | Float | S/Q/O | Package 运送重量；不要把它当作库存产品净重汇总。 |
| `pack_date` | Date | S/Q/O | Odoo Pack Date，默认创建日期；不是实际入库日期或生命周期起点。 |
| `valid_sscc` | Boolean | C；非存储、无 search | 根据 Package `name` 计算 SSCC 格式有效性；不能作为 Domain 或排序字段。 |
| `weight` | Float | C；非存储 | Odoo 计算字段；当前 Registry 无搜索方法，不能据此筛选或排序。 |

### 4.2 BeeSmart / 安装扩展字段

| 字段 | 类型 / 关系 | Registry 能力 | 语义和使用注意 |
|---|---|---|---|
| `barcode` | Char | S/Q/O/I；唯一约束 | 扫描条码。创建时如未给值，已安装的 `stock_barcode_lite` 自动生成 8 位大写十六进制值。 |
| `original_pallet_no` | Char | S/Q/O/I | 来源托盘编号字段；可被复制的订单编号，也可能是未知结构流程生成的系统编号。 |
| `billno` | Char | S/Q/O | 来源入库单号文本副本；无索引。需要当前订单时使用关系字段。 |
| `reference` | Char | S/Q/O | 入库来源的货主参考号副本；不是 Package 主键，也不保证全局唯一。 |
| `cntr_no` | Char | S/Q/O | 创建时复制的入库集装箱号；无索引。 |
| `inbound_order_id` | Many2one → `world.depot.inbound.order` | S/Q/O/I；只读，`ondelete=set null` | Package 创建时记录的来源入库订单。它不是所有历史入库事件的完整索引。 |
| `actual_inbound_pallet_id` | Many2one → `world.depot.inbound.order.actual.pallet` | S/Q/O/I；只读，`ondelete=restrict` | 实际入库托盘绑定记录。使用时按该记录自身状态区分有效绑定与 `void` 记录。 |
| `lifecycle_state` | Selection | S/Q/O/I；只读，无默认值 | `active`、`consumed`、`closed`。字段可能为空；定义和更新机制见第 6 节。 |
| `lifecycle_start_datetime` | Datetime | S/Q/O/I；只读 | 自定义托盘生命周期起始时间。通常在完成入库 Picking 时首次写入，重用时不会按周期重置。 |
| `consumed_datetime` | Datetime | S/Q/O/I；只读 | 生命周期钩子判定没有内部正数库存时写入的时间；不代表 Package 记录已删除。 |
| `blind_stock_count_generation_type` | Selection | S/Q/O/I；只读，默认 `normal` | `normal` / `batch_generated`，表示盲盘托盘生成方式；不是库存状态或 Package 生命周期。 |
| `container_no` | Char | C/Q；非存储、带 search；不可排序 | `marstek_stock_portal` 按最近相关入库 Move Line / Picking / 入库订单取得集装箱号，缺值时还可能按 Package `name` 拆分回退。是查询辅助字段，不等同 Package 的存储 `cntr_no`。 |
| `bl_no` | Char | C/Q；非存储、带 search；不可排序 | `marstek_stock_portal` 按相关入库 Move Line / Picking / 入库订单取得提单号。是查询辅助字段，不等同文本副本 `billno`。 |

直接存储的 Char、Datetime、Selection 和 Many2one 字段可用于 ORM Domain 与排序。非存储字段只有在 Registry 定义了 `search` 时才可查询；没有 `store` 或 `search` 时不要当成可筛选/排序字段。One2many 关系可用于关系筛选，但不能作为普通 SQL 排序列。Many2one 列显示的是关联记录显示名；当前 View Generator 不会将 `quant_ids.product_id.default_code` 这样的多层路径自动变成独立列。

## 5. 托盘来源和创建路径

- `stock_barcode_lite` 的通用入库 Picking 路径按项目 `package_generation_mode` 处理：`inbound` 模式复用入库托盘行已关联的 Package；`picking` 模式每个实际托盘创建 Package，并写入 `name`、`package_use=disposable`、`billno`、`reference`、`cntr_no`、`inbound_order_id` 和订单托盘行 `pallet_no` 到 `original_pallet_no`。
- Sunrise 实际托盘创建方法也会生成 Package，并写入来源单号、货主参考号、集装箱号、入库订单及来源托盘号；Package 与实际入库托盘记录相互关联。
- 未知托盘结构流程可以先生成实际托盘 Package，再创建 `world.depot.inbound.order.actual.pallet` 绑定记录；该流程会把生成的 `...-AUTO-<id>` 托盘编号写入 Package `name` 和 `original_pallet_no`。
- 旧 `worlddepot` 建 Picking 路径有创建仅包含 `name` 与 `package_use` 的 Package 的代码。不同历史记录可能缺少新字段，因此来源信息应优先沿实际 Move Line / Picking / Order 关系寻找。
- `wd_barcode_lite_core` 与 `stock_barcode_lite` 均已安装并扩展 Package 模型；本次重启后，Registry 中的 `barcode`、来源单据和生命周期字段均已加载。两套源码存在同名字段定义，展示标签和最终属性以当前合并 Registry 元数据为准。

## 6. 生命周期状态及时间写入机制

### 6.1 活动字段写入

`stock_barcode_lite/models/stock_picking_inherit.py` 在 `super().button_validate()` 成功后处理已完成的入库和出库 Picking：

1. 收集该 Picking Move Line 的 `package_id` 与 `result_package_id`。
2. 对 `lifecycle_state == closed` 的 Package 跳过生命周期更新。
3. 查询此 Package 是否有 `location_id.usage = internal` 且 `quantity > 0` 的 Quant。
4. 有内部正数 Quant 时，将状态置为 `active`。若该 Picking 是入库、且 `lifecycle_start_datetime` 为空，写入 Picking `date_done`；若该字段为空则用当前时间。
5. 没有内部正数 Quant 且原状态为 `active` 时，置为 `consumed`，并以 Picking `date_done` 或当前时间写入 `consumed_datetime`。

这个判断只看是否存在内部正数量 Quant，不要求托盘内容全部出库；因此部分出库后仍有内部库存时，状态保持/变为 `active`。代码也没有把转入非内部库位与物理销毁区分开，所以 `consumed` 只应理解为该钩子记录的“没有内部正数库存”，不能据此断言托盘已销毁或订单已全部交付。

### 6.2 状态与重用的边界

- `active` / `consumed` 是自定义库存生命周期标记，不是 `stock.quant.package` 的 `active` 归档字段；Package Registry 没有 `active` 布尔字段。
- 回到内部库存的 Package 会被设置为 `active`，但当前 Picking 钩子只在 `lifecycle_start_datetime` 为空时写起始时间，并不清除旧 `consumed_datetime`。对可复用 Package，状态与时间字段可能保留上个周转周期的信息，不能视为完整的多周期历史。
- `closed` 是 Selection 中的一个值，Picking 更新和回填方法会跳过它；在已审阅的 Package / Picking 生命周期代码中没有找到通用的进入 `closed` 状态写入条件。不要把 `closed` 解释成“已耗尽”“已归档”或“已删除”。
- `cron_backfill_sunrise_package_lifecycle` 方法只回填 Sunrise 项目的相关历史托盘，按已完成移动重建活动状态；源码目录中没有找到此方法的 `ir.cron` 定义，且当前 Registry 未发现以 `stock.quant.package` 为模型的排程。因此不要声称该回填任务当前会自动定时执行。
- 回填代码只补空的开始/耗尽时间，并按 `project.name = SUNRISE` 筛选；它不能证明其他项目或所有老 Package 的生命周期字段已完整回填。

### 6.3 托盘动作的记录语义

- **整托移动：** 原生 Package 可作为 Move Line 的来源和目标 Package。扫码及 Picking 流程会用 `package_id` / `result_package_id` 表示是否保留同一容器。位置发生内部转移时应从 Move Line 看实际库位路径；不能用生命周期日期代替移动时间。
- **拆托/部分出库：** Move Line 记录来源 `package_id`、产品/批次和本次 `quantity`；目标 Package 可以为空或为另一 Package。源码中的部分托盘出库会把 `result_package_id` 留空。因此剩余库存仍按 Quant 所属 Package 记录，不能以一条出库订单行推断整托耗尽。
- **重装/换托：** 当 `result_package_id` 与来源 Package 不同时，数量从来源容器转到目标容器。沿历史计算库存时必须同时扣减来源 Package、增加目标 Package；只按一侧会重复或漏算。
- **移位：** `package.location_id` 是计算摘要。原生通过写 Package 位置执行移动时，核心会为包内 Quant 生成库存移动；日常位置变化应以完成的 Move Line 和 Quant `location_id` 为据。内部位置间移动本身不会在生命周期钩子中重置 `lifecycle_start_datetime`。
- **解包：** 原生 `stock.quant.package.unpack()` 将包内 Quant 移出 Package 并触发 Quant 清理；该方法没有删除 Package 记录。解包后的量可能变成无 Package 库存，不能继续把它计为该 Package 当前库存。
- **耗尽：** 只有当前内部正数 Quant 已不存在且原状态为 `active` 时，完成 Picking 的生命周期钩子才标记 `consumed`。空 Package 记录仍可保留，也可能根据 `package_use` 或后续业务被重用。
- **关闭：** 目前没有通用源码转换规则；若任务特别要求闭托业务含义，需查对应业务流程或记录数据，不能从 `lifecycle_state='closed'` 单字段推导原因。

## 7. 当前库存、历史库存与货龄的数据来源

### 7.1 当前在库

- 当前库存事实以 `stock.quant` 为准。按 Package 查询时使用 `package_id`，并按用户所说“在库”限定库位（通常根据任务选择 `location_id.usage = internal`；如要计入 transit，应明确纳入）。
- Quant 的库存粒度至少包含产品、库位、批次、Package 和货主。查询现货一般使用 `quantity > 0`；若还需可用库存，另考虑 `reserved_quantity`，因为 `available_quantity = quantity - reserved_quantity`。数量单位是该产品默认库存计量单位。
- 同一个 Package 可有多条 Quant。用户要求“托盘及产品”时，通常保留 Package × 产品（必要时再细分批次/库位/Owner）粒度；不要仅按 Package 汇总后丢失产品或批次明细。
- Package `location_id` 只显示一个计算位置，内容分布多处时以 Quant 的位置集合为准；Package `owner_id` 只有包内 Quant Owner 一致时才计算出共同值。

### 7.2 截止日历史库存

- Odoo `stock.quant` 是当前快照，不是任意历史日期的托盘库存快照。历史截止日余额应从完整、已完成的 `stock.move.line` 事件按产品、批次、Package、Owner 和位置重建；涉及换托时同时处理来源 `package_id` 和目标 `result_package_id`，并区分内部、外部及盘点调整库位。
- 关键事件字段是 `state`、`date`、`quantity` / `quantity_product_uom`、`product_id`、`lot_id`、`package_id`、`result_package_id`、`location_id`、`location_dest_id`、`picking_id`。按 `date, id` 排序可稳定还原事件顺序；数量计算要保持各条 Move Line 对应的计量单位，不把不同单位的值直接相加。
- Package 自身没有完整历史余额字段；`quant_ids` 是当前关系，不代表历史关系。历史查询不能只用 `lifecycle_state` 或 `consumed_datetime` 反推所有历史数量。
- 已有 `stock.move.line.get_package_lifecycle_data()` 使用已完成 Move Line 重建 Package/产品/批次数量和生命周期事件。其日期口径依项目 `stock_report_date_mode`：validation 模式按 Move Line 时间并转成所用时区的日期；business 模式对入库使用入库订单 `actual_inbound_date`，对出库使用出库订单 `o_date`。business 日期缺失时，相关历史报表会报错，而不是用预计日期补造。不同报表可能采用不同参数和筛选范围，应按实际任务日期口径选择。
- 上述现有报表辅助方法内部使用 `sudo()` 读取 Move Line 等数据。Agent 查询必须通过当前用户授权的 ORM 工具执行，不调用会绕过用户权限的内部报表路径。

### 7.3 货龄起点

- `stock.quant.package.lifecycle_start_datetime` 是完成入库 Picking 后写入的操作生命周期时间，首次写入后不因普通内部移位重置；它不是完整历史表，也不保证代表业务日期模式下的客户入库日期。
- `stock.quant.in_date` 是 Quant 的 Incoming Date；`stock.quant.package.pack_date` 是 Package Pack Date；`stock.picking.date_done` 是操作验证时间；入库订单 `actual_inbound_date` 是业务日期。它们不能互换。
- 需要“截至某日货龄”时，从已完成历史移动重建该 Package 在指定口径下进入内部正库存的起点，并根据截止日重建当日仍在库数量。内部到内部的移位不应被当作新的首次入库；若同一 Package 清空后再次使用，应识别新的库存生命周期。
- 现有历史报表按 Package 的产品/批次数量事件判断从无正库存到有正库存的边界，并可使用项目业务日期设置。拆托/换托后如何继承来源托盘的货龄，审阅到的通用字段和生命周期钩子没有定义一条适用于所有流程的规则；不能擅自沿用原 Package 日期或把目标 Package 日期当作供应商到货日，应依据具体业务任务及可追溯事件说明口径。
- 入库当日是否计为第 1 天、时区、截止时间点以及年龄区间由用户任务决定。没有指定时，不把报表中的 `+1` 计日方法说成所有业务通用规则。

## 8. 查询与 List View 粒度建议

- 任务要查当前某个托盘装了什么、各产品/批次/库位有多少时，以 `stock.quant` 为主模型，保留 Quant 粒度；不要把 `stock.quant.package.location_id` 当成全部明细。
- 任务要查托盘编号、条码、来源订单或生命周期标记时，以 `stock.quant.package` 为主模型；需要产品明细时改用 Quant/Move Line 结果粒度或本地投影，不能把 One2many 的 `quant_ids` 当作 List View 中可展开的多列。
- 任务要查托盘从哪里入库、移到哪里、何时耗尽或经哪个出库订单时，以 `stock.move.line` 为历史事实主模型，并按 `picking_id` 关联业务单据。使用 `state='done'` 区分已完成移动；未完成、取消的作业不等同于库存已发生。
- 精确找扫描托盘优先用 `barcode = ...`；托盘编号使用 `name`；原来源托盘标识使用 `original_pallet_no`。用户说“条码”时不要默认改查 `name`。
- 直接业务模型视图使用 `create_model_view`；其列要求目标 Registry 模型上的直接字段名。Many2one 列可以显示关联记录名称；`quant_ids.*`、`package_id.name` 等任意关联路径不能自动成为独立 List 列。需要多层关联或计算列时使用现有本地结果投影/临时数据集能力，并通过 `create_dataset_view(result_ref=...)` 展示数据集；完整数据留在本地。若查询产生的是内存 Odoo Recordset 引用，则使用 `create_recordset_view(result_refs=[...])`。两类引用不可互换。
- 查询当前用户可读数据时使用授权 ORM 查询，不加 `sudo()`，不以字段存在推断用户具有访问权限。

## 9. 源码依据

- Odoo 核心：`odoo/addons/stock/models/stock_quant.py`（Package、Quant 关系、location/owner 计算、移动与解包）、`odoo/addons/stock/models/stock_move_line.py`（来源/目标 Package、数量、Quant 同步）。
- Package 字段扩展：`addons/wd_barcode_lite_core/models/stock_quant_package.py`、`addons/stock_barcode_lite/models/stock_quant_package.py`、`addons/blind_stock_count/models/stock_quant_package.py`、`addons/marstek_stock_portal/models/stock_quant_package_inherit.py`。
- 生命周期处理：`addons/wd_barcode_lite_core/models/stock_picking.py`、`addons/stock_barcode_lite/models/stock_picking_inherit.py`、`addons/stock_barcode_lite/models/stock_quant_package.py`。
- 来源建包与单据关系：`addons/stock_barcode_lite/models/inbound_order.py`、`inbound_order_generic_picking.py`、`inbound_unknown_pallet.py`、`addons/worlddepot/models/inbound_order_create_piking.py`、`addons/worlddepot/models/outbound_order_create_picking.py`。
- 历史库存/货龄：`addons/stock_barcode_lite/models/stock_move_line_history_summary.py`、`sunrise_stock_report.py`、`addons/stock_operation_portal/models/utils.py`、`addons/marstek_stock_portal/models/utils.py`。
- Registry：数据库 `odoo18e_llm` 中 `stock.quant.package`、`stock.quant`、`stock.move.line`、`stock.picking`、`world.depot.inbound.order.actual.pallet` 与 `world.depot.inbound.order` 字段元数据，以及安装模块状态。
