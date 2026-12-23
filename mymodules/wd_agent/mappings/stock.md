## Model Mapping

- `stock.quant` 是按产品、库位、批次、包装和货主等维度保存的当前库存快照。
- `stock.move` 表示库存移动；`stock.move.line` 表示更细的作业明细；`stock.picking` 组织仓库操作。
- `stock.location`、`stock.warehouse`、`stock.lot`、`stock.quant.package` 分别表示库位、仓库、批次/序列和 Odoo 包装容器。

## Relation Mapping

- `stock.quant.product_id` → `product.product`；`location_id` → `stock.location`；`lot_id` → `stock.lot`；`package_id` → `stock.quant.package`；`owner_id` → `res.partner`。
- `stock.move.picking_id` → `stock.picking`；`product_id` → `product.product`；`move_line_ids` → 移动明细；move 与 move line 均关联源/目标 `stock.location`。
- `stock.move.line` 关联 `move_id`、`picking_id`、`product_id`、`lot_id`、源/目标库位、来源/结果包装、`owner_id` 和 `product_uom_id`。
- `stock.location` 的 `quant_ids` → `stock.quant`，并可经库位层级关联仓库；`stock.warehouse` 关联其库位和 Picking 类型。
- 本地 `stock.picking.inbound_order_id`、`outbound_order_id` → 对应业务根订单；本地 `stock.quant.package.inbound_order_id` → 入库订单。
- 本地 `stock.move.inbound_order_product_pallet_id`、`outbound_order_product_id`、`transfer_order_line_id` 是 Integer ID 值，不是 ORM 关系字段。

## Business Description

- 当前库存应按 `stock.quant` 快照理解；期间库存流量应从对应 moves 或 move lines、日期及执行状态理解，不能用当前快照倒推历史流量。
- 在同一产品默认计量单位下，Quant `available_quantity = quantity - reserved_quantity`；保留量、现存量和可用量是不同指标。统计范围是否包含特定库位类型由任务确定。
- Quant 数量按产品默认计量单位表达；Move line 数量依其操作计量单位。跨单位汇总前须确认换算口径。
- Odoo 包装容器、业务托盘行、订单托盘数和库存 Quant 是不同对象与粒度；库存 `owner_id` 也不自动等于项目 Owner 或订单收货方。

## Record Navigation Action Mapping

The following existing Window Action is navigation metadata for URLs only. It is a general stock-picking workspace; record access remains subject to current Odoo permissions.

```wd_agent_actions
[
  {"model": "stock.picking", "scenario": "stock picking records", "action_xmlid": "stock.action_picking_tree_all"}
]
```
