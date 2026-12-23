## Model Mapping

- `world.depot.waybill` 是 IFMM 的提单主档，承载项目、主/分提单标识、运输节点、预计/实际到港日期，以及箱、箱单、文件和作业单快捷关系。
- 提单是进口业务的重要关联对象，但不是所有 IFMM 业务的必经入口。换单作业单必须关联提单；清关作业单可以关联提单，也可以是 `waybill_id=False` 的独立清关单。
- 集装箱：`world.depot.waybill.container`；箱单：`world.depot.waybill.packing.list`；提单文件：`world.depot.waybill.other.docs`。
- 提单上的 `handover_id`、`clearance_id` 是快捷 Many2one 字段；完整作业单集合分别用 `handover_lines`、`clearance_lines` 或作业单的 `waybill_id` 搜索。快捷字段不代表一提单仅有一张清关单或换单单。

## Relation Mapping

```text
world.depot.waybill
├── container_ids → world.depot.waybill.container
│   └── packing_list_ids → world.depot.waybill.packing.list
├── packing_list_ids → world.depot.waybill.packing.list
├── other_docs_ids → world.depot.waybill.other.docs
├── handover_lines → operation.order.handover (waybill_id 必填)
└── clearance_lines → operation.order.clearance (waybill_id 可空)

operation.order.clearance (waybill_id = False)
└── 是合法的独立清关入口；不会通过提单反向查到
```

箱单既可从提单 `packing_list_ids` 访问，也可从集装箱 `packing_list_ids` 访问；应按任务选用一种查询路径并按明细记录去重，不要把两条关系各统计一次。

## 核心字段与类型

### `world.depot.waybill`

| 字段 | 类型 / 关系 | 备注 |
|---|---|---|
| `billno` | Char | IFMM 系统提单档案编号 |
| `project` | Many2one → `project.project` | required |
| `active` | Boolean | 有效档案标记 |
| `bl_number`, `hbl_number`, `obl_number` | Char | 主提单、分提单、正本提单号码；不可互换 |
| `document_number`, `reference_number` | Char | 外部单据/参考标识 |
| `state` | Selection | `new`, `confirm`, `done`, `cancel` |
| `eta`, `ata` | Date | 预计、实际到港日 |
| `voyage_no` | Char | 航次 |
| `shipping`, `shipper`, `consignee`, `notify_party`, `terminal_port`, `terminal_a` | Many2one → `res.partner` | 运输方、发货人、收货人、通知方、港口/码头角色 |
| `release_received`, `custom_clearance` | Boolean | 提单放货/清关派生标记；`custom_clearance` 不是账款状态 |
| `other_docs_ids` | One2many → `world.depot.waybill.other.docs` | 文件行 |
| `container_ids` | One2many → `world.depot.waybill.container` | 集装箱行 |
| `packing_list_ids` | One2many → `world.depot.waybill.packing.list` | 箱单行 |
| `quotation_id` | Many2one → `charge.quotation` | 报价关联 |
| `quotation_effective_date` | Date | 报价日期 |
| `container_qty` | Integer, compute | 基于箱关系计算 |
| `handover_id`, `clearance_id` | Many2one → 对应作业单 | 快捷字段 |
| `handover_lines`, `clearance_lines` | One2many → 对应作业单 | 完整关联集合 |
| `handover_status`, `clearance_status` | Selection, related | 对应快捷作业单状态 |
| `handover_receivable_state`, `clearance_receivable_state` | Selection, related | 作业应收确认状态 |
| `handover_payable_state`, `clearance_payable_state` | Selection, compute | 作业单应付流程摘要 |
| `handover_invoice_lines`, `clearance_invoice_lines` | One2many, related | 上层供应商票据/付款流程行 |
| `handover_charge_lines`, `clearance_charge_lines` | One2many, related | 作业应收行 |
| `customs_status`, `portbase_tracking_id`, `portbase_visit_status`, `portbase_sync_message` | Char | Portbase 扩展字段 |
| `portbase_last_sync_time` | Datetime | 最近同步时刻 |
| `creation_method` | Selection | `manual`, `portbase` |
| `arrival_confirm_user_id` | Many2one → `res.users` | 到港确认人 |
| `arrival_confirm_time` | Datetime | 系统登记到港动作的时间；不是 `ata` |
| `is_arrived`, `is_waybill_overdue` | Boolean, compute | 到港/逾期计算标志 |
| `arrival_overdue_reason` | Selection | `carrier_reason`, `internal_reason`, `other` |
| `arrival_overdue_result` | Selection | `contact_carrier`, `backfill_ata`, `assigned_followup`, `other` |
| `arrival_overdue_reason_note`, `arrival_overdue_result_note` | Text | 逾期说明与处理结果 |

### 从属模型

| Model | 重要字段（类型；关系） | Selection |
|---|---|---|
| `world.depot.waybill.container` | `container_number` Char required; `container_type` Selection; `weight`, `volume`, `pallets`, `quantity` Float; `seal_number`, `mode`, `temperature`, `humidity` Char; `loading_date`, `unloading_date`, `drop_off_date` Date; `unloading_location`, `drop_off_location` Many2one → `res.partner`; `waybill_id` Many2one → waybill; `packing_list_ids` One2many → packing list; Portbase tracking/status/time fields | `20GP`, `40GP`, `40HQ`, `40HC`, `45HQ`, `OT`, `FR`, `RF` |
| `world.depot.waybill.packing.list` | `container_number` Char; `product_id` Many2one → `product.product`; `adr` Boolean; `un_number` Char; `pallets`, `quantity`, `total_weight`, `total_volume` Float; `uom_id` Many2one → `uom.uom`; `total_packages` Integer; `waybill_id`, `container_id` Many2one | 无静态 Selection |
| `world.depot.waybill.other.docs` | `description` Text; `file` Binary; `filename` Char; `waybill_id` Many2one → waybill | `bill_doc_type`: `bl`, `other` |

箱的 `portbase_release_valid_until`、`portbase_gate_out_time` 是 Datetime；`inbound_order_id` 是 waybill container 上的 Many2one 扩展。本阶段只在需要区分该关联时读取，不把库存入库单作为提单替代对象。

## 状态、日期与查询粒度

- 提单 `state` 的源码值为 `new`、`confirm`、`done`、`cancel`。确认、撤销确认和取消存在动作约束；不要自行用当前状态推断所有历史节点均已发生。
- `eta`、`ata` 均为 Date。`arrival_confirm_time` 是记录确认操作的 Datetime，不能替代 `ata`。
- `custom_clearance` 由有效根清关单及提单集装箱覆盖情况计算，是清关业务派生标志，不代表已开票或已付款。
- 查询提单上的作业单时，换单按 `waybill_id` 反查；清关也须纳入 `waybill_id=False` 的独立清关记录（这部分不能经提单反查）。
- 箱数以 container 行或系统计算的 `container_qty` 为口径；Packing List 行数、箱单数量、托盘数、货物件数各为不同粒度。

## 跨 Mapping 复用

- 换单、清关主子单与应收/应付字段：参照 `mapping.ifmm_operations` (`ifmm_operations.md`)。
- 应收金额行：参照 `mapping.ifmm_receivables` (`ifmm_receivables.md`)。
- 应付发票与会计付款链：参照 `mapping.ifmm_payables` (`ifmm_payables.md`)。
- 项目与联系人字段可继续复用现有 `mapping.project`、`mapping.contact`。
