## Model Mapping

- `world.depot.inbound.order` 是入库业务根订单。
- `world.depot.inbound.order.product` 是订单父产品/托盘行；`world.depot.inbound.order.products.pallet` 是其托盘产品子行；`world.depot.inbound.order.product.serial.number` 是序列号行。
- `stock.picking`、`stock.move`、`stock.move.line` 表示仓库作业及移动记录，不是订单产品行。

## Relation Mapping

- 根订单 `project` → `project.project`；订单 `inbound_order_product_ids` → 父产品行，反向字段为父行 `inbound_order_id`。
- 父产品行 `inbound_order_product_pallet_ids` → 托盘产品子行，反向字段为子行 `inbound_order_product_id`；父产品行 `product_serial_number_ids` → 序列号行。
- 父行或托盘子行 `product_id` → `product.product`；父行的 `product_id` 可为空，产品身份可能只在子行。
- 根订单 `stock_picking_id` → `stock.picking`；扩展 `stock.picking.inbound_order_id` → 入库根订单。Picking 再关联 moves、move lines、库位、产品、批次和包装。
- 订单 `owner` 是项目 Owner 的 related 关系；订单自己的 `warehouse`、`pick_type` 与项目配置是不同关联。

## Business Description

- 数据粒度依次包括根订单、父产品/托盘行、托盘产品子行、序列号和仓库移动行。保持订单粒度时，子行应汇总回对应根订单。
- 源码计算父行 `quantity = Σ(托盘子行.quantity × 父行.pallets)`；父行 `weight_total = Σ(子行.weight × 子行.quantity × 父行.pallets)`。不要再把父行汇总值与子行展开量重复相加。
- 父行产品为空不代表订单无产品，托盘子行仍可能包含产品和每托数量。托盘数与产品件数是不同口径。
- 订单日期、计划到货日期、Picking 验证时间和库存当前状态是不同事实；日期、状态或订单类型范围由任务决定。

## Record Navigation Action Mapping

The following existing Window Actions are navigation metadata for URLs only. Choose the scenario that matches the record's project. Action IDs do not grant record access.

```wd_agent_actions
[
  {"model": "world.depot.inbound.order", "scenario": "non-SUNRISE inbound orders", "action_xmlid": "worlddepot.action_inbound_order"},
  {"model": "world.depot.inbound.order", "scenario": "SUNRISE inbound orders", "action_xmlid": "stock_barcode_lite.action_stock_barcode_lite_sunrise_inbound_order"}
]
```
