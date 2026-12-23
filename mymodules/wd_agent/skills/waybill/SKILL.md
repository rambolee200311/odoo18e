# IFMM 提单 Public Skill

## 适用范围

用于进口提单主档、主/分提单号、ETA/ATA、集装箱、箱单、运输文件，以及从提单可见的换单/清关关系查询。提单是重要关联对象，但不是每项 IFMM 业务的必经入口；特别是 `waybill_id=False` 的独立清关单必须按清关模型单独检索。

## 业务知识

- 主模型 `world.depot.waybill`；箱、箱单、文件分别为 `world.depot.waybill.container`、`world.depot.waybill.packing.list`、`world.depot.waybill.other.docs`。
- `bl_number`、`hbl_number`、`obl_number`、`billno`、`document_number` 和 `reference_number` 是不同编号，不互相替代。
- 提单 `state`：`new`、`confirm`、`done`、`cancel`。用户未要求时不要默认排除某个状态。
- `eta` 与 `ata` 是 Date；`arrival_confirm_time` 是系统登记动作的 Datetime，不是实际到港日字段。
- `custom_clearance` 是依据清关作业及箱覆盖情况得到的派生标志，不是账款/发票结清状态。
- 换单必须有 waybill；清关 waybill 可空。提单 `handover_id` / `clearance_id` 是快捷关联；需要完整关联数时按作业模型反查。

## 查询与统计

- 箱数统计按 container 记录或 `container_qty`，明确选一个层级。不能用箱单行数、托盘数、件数替代箱数。
- 箱单可从提单或箱访问；对相同 packing list 不因双路径重复统计。
- 需要列出所有清关作业单时，直接搜索 `operation.order.clearance` 并覆盖有提单与无提单记录；仅遍历提单关系会漏掉独立清关。
- 需要作业费用、票据或付款时，分别使用 `ifmm_receivables.md` / `ifmm_payables.md`，不从 `custom_clearance` 推导金额状态。

## Mapping

使用 `mapping.ifmm_waybill`，作业关系补充 `mapping.ifmm_operations`。项目和合作方主档可复用现有 `mapping.project`、`mapping.contact`。
