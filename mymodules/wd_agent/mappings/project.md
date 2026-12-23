## Model Mapping

- `project.project` 表示 BeeSmart 业务项目及其运营配置；标准客户关系、Analytic Account 与本地 Owner、仓库配置各自独立。

## Relation Mapping

- `project.project.partner_id` → 标准客户/联系人；`account_id` → `account.analytic.account`。
- 本地扩展 `owner` → `res.partner`；`category` → `product.category`；`warehouse` → `stock.warehouse`；`inbound_pick_type`、`outbound_pick_type` → `stock.picking.type`。
- `allowed_user_ids` → `res.users`，表示项目允许用户关系。
- `world.depot.inbound.order.project` 与 `world.depot.outbound.order.project` → `project.project`；各订单的 `owner` 可为项目 Owner 的 related 投影，订单自身的仓库和操作类型仍是独立关系。
- `stock.warehouse` 可关联库位与操作类型；项目配置的具体关系按任务需要继续动态发现。

## Business Description

- 粒度是一条项目记录。订单属于其显式 `project` 关联的项目；名称相似本身不构成归属关系。
- 项目 Owner 与标准客户 `partner_id` 不等同；仓库、产品类别和 Picking 类型是项目配置，不应自动当作订单过滤条件。
- `stock_report_date_mode` 区分按订单业务日期与按 Picking 验证时间解释报表日期。业务日期、计划日期和实际操作时间是不同口径。
- 托盘结构、包装生成及报告模板等项目配置描述处理方式；只有任务涉及相应含义时才采用。
