## Model Mapping

- `world.depot.outbound.order` 是出库业务根订单；`world.depot.outbound.order.product` 是订单产品行。
- `world.depot.outbound.order.pack.info` 是包装记录；`world.depot.outbound.order.pack.product` 是包装内容行；`world.depot.outbound.order.product.serial.number` 是序列号明细。
- `stock.picking`、`stock.move`、`stock.move.line` 是仓库执行对象，表示的阶段和粒度不同于订单行。

## Relation Mapping

- 根订单 `project` → `project.project`；`outbound_order_product_ids` → 产品行，反向 `outbound_order_id` → 根订单。
- 根订单 `outbound_order_pack_ids` → 包装记录；包装 `pack_product_ids` → 包装内容行；包装内容 `product_id` → `product.product`。
- 产品行 `product_id` → `product.product`；序列号可通过产品行的 `outbound_order_product_serial_numbers` 或根订单的同名关系访问，需按当前关系字段确定其归属。
- 根订单 `picking_PICK`、`picking_Out`、`whole_pallet_picking_id`、`partial_pallet_picking_id` 是不同 Picking 引用；`stock.picking.outbound_order_id` 关联出库根订单。
- `unload_company`、`delivery_company`、`delivery_partner_id` 分别关联收货/卸货方、配送公司和送货地址联系人；订单地址快照与联系人当前地址是不同数据。
- 订单 Owner 经项目关联；订单自己的仓库和操作类型仍是独立关联。

## Business Description

- 根订单、订单产品行、包装记录、包装内容、序列号、Picking 和 move line 是不同数据粒度。产品可同时出现在订单行与包装结构中，同一数量指标不要把两套表示直接相加。
- `quantity` 表示产品数量，`pallets` 表示托盘数。包装记录的 `count` 表示相同包装件数，而源码 `total_quantity` 为各包装内容 `quantity` 之和，不乘 `count`。
- Picking 的不同引用代表不同操作阶段，不能互相替代；订单日期、计划时间与实际完成时间也不是同一统计口径。
- 收货方、配送公司、项目 Owner、库存货主与送货地址各有业务角色；记录范围和日期、状态口径由任务决定。

## Record Navigation Action Mapping

The following existing Window Actions are navigation metadata for URLs only. Choose the scenario that matches the record's project. Action IDs do not grant record access.

```wd_agent_actions
[
  {"model": "world.depot.outbound.order", "scenario": "non-SUNRISE outbound orders", "action_xmlid": "worlddepot.action_outbound_order"},
  {"model": "world.depot.outbound.order", "scenario": "SUNRISE outbound orders", "action_xmlid": "stock_barcode_lite.action_stock_barcode_lite_sunrise_outbound_order"}
]
```
