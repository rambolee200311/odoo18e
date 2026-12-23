## Model Mapping

- `res.partner` 是公司、个人、供应商、客户及地址共用的联系人模型；身份和业务角色由具体关联表达。

## Relation Mapping

- `res.partner.parent_id` → 上级联系人/公司；`child_ids` → 子联系人/地址；`commercial_partner_id` → 商业实体联系人。
- `project.project.owner` 与标准 `project.project.partner_id` 均指向 `res.partner`，但角色独立。
- `world.depot.inbound.order.owner` 是经 `project` 关联到 `project.project.owner` 的 related 关系。
- `world.depot.outbound.order.unload_company`、`delivery_company`、`delivery_partner_id` 分别表示收货/卸货方、配送公司、送货地址联系人。
- `stock.quant.owner_id` 与 `stock.move.line.owner_id` 指向 `res.partner`，表达库存或作业行的货主。
- `res.partner.source_project_id` → `project.project`，表示地址来源项目。

## Business Description

- 粒度是单条联系人记录；公司、子联系人、送货地址和商业实体可为不同记录，不因名称相近而自动合并或汇总。
- 业务归属按任务语义选择明确关系：项目 Owner、项目标准客户、库存 Owner、收货方和配送方不是同一角色。
- 联系人当前地址与出库单上保存的地址快照可能对应不同时间；历史单据地址应依据单据数据，当前地址应依据联系人记录。
- 按联系人计数与按商业实体计数口径不同；是否纳入子地址或子联系人由当前任务决定。
