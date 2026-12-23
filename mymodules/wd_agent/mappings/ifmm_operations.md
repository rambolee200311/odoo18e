## Model Mapping

- 换单主模型：`operation.order.handover`。该模型必须关联 `world.depot.waybill`；同模型通过 `parent_id` / `child_ids` 表示父子作业单。
- 清关主模型：`operation.order.clearance`。`waybill_id` 可为空，支持手工创建的独立清关单；父子层级用 `parent_id` / `child_lines`。
- 提单是重要关联对象，但不是 IFMM 所有业务的强制入口。特别是独立清关不能从提单树反查。
- 两类作业单分别通过 `charge_line_ids` 连接作业应收，`invoice_line_ids` 连接供应商票据/付款流程行，cost lines 连接应付发票明细。详见 receivables/payables Mapping。

## 关系与粒度

```text
world.depot.waybill
├── operation.order.handover (waybill_id required)
│   └── child_ids → operation.order.handover (parent_id)
│       ├── charge_line_ids → operation.order.handover.charge.line
│       └── invoice_line_ids → operation.order.handover.invoice.line
│           └── handover_cost_line_ids → operation.order.handover.cost.line
└── operation.order.clearance (waybill_id optional)
    └── child_lines → operation.order.clearance (parent_id)
        ├── clearance_container_ids / clearance_container_line_ids
        ├── charge_line_ids → operation.order.clearance.charge.line
        └── invoice_line_ids → operation.order.clearance.invoice.line
            └── cost_line_ids → operation.order.clearance.cost.line

operation.order.clearance (waybill_id = False)
└── 独立业务根；仍可拥有 child_lines、集装箱、应收及应付行
```

同一模型上的父单、子单是不同记录。统计作业单数时按明确要求限定根单 (`parent_id=False`)、子单或全量；聚合父子金额时必须避免先按所有记录汇总再把父单汇总值加一次。

## 字段与 Selection

以下列出与主子单、作业节点、费用和账款关联直接相关的源码字段；related 字段跟随所指字段类型/值域。

### `operation.order.handover`

| 字段 | 类型 / 关联 | 值域或含义 |
|---|---|---|
| `name` | Char required | 换单作业单号 |
| `waybill_id` | Many2one → `world.depot.waybill`, required | 换单不能独立于提单 |
| `bl_number`, `hbl_number`, `obl_number` | Char related | 提单号快照/显示关系 |
| `bl_release_type` | Selection | `original`, `telex`, `seawaybill`, `destination`, `third_party` |
| `state` | Selection required | `open`, `released`, `close`, `cancelled` |
| `receivable_state` | Selection required | `draft`, `confirmed` |
| `waybill_bill_number` | Char compute | 提单档案号 |
| `external_system_type` | Selection | `tms`, `oms`, `other` |
| `external_system_no` | Char; `sync_time` Datetime | 外部系统编号/同步时间 |
| `project_id` | Many2one → `project.project`, related | 来源于 waybill 项目 |
| `shipping_line_id`, `shipper`, `consignee`, `terminal_a` | Many2one → `res.partner`, related | 关联主体角色 |
| `voyage_no` | Char; `eta`, `ata` Date related | 航次、预计/实际到港日 |
| `do_no` | Char; `do_issue_datetime` Datetime | DO 号码/签发时间 |
| `expected_pickup_datetime`, `actual_pickup_datetime` | Datetime | 计划与实际提货时间 |
| `confirm_user_id`, `settle_user_id`, `receivable_confirm_user_id` | Many2one → `res.users` | 操作/确认人 |
| `confirm_time`, `settle_time`, `receivable_confirm_time` | Datetime | 对应动作时间 |
| `statement_period_id` | Many2one → `statement.period` | 客户账期关系 |
| `container_line_ids` | One2many, related → waybill container | 提单箱 |
| `invoice_line_ids` | One2many → handover invoice line | 供应商票据流程行 |
| `charge_line_ids` | One2many → handover charge line | 客户作业应收行 |
| `cost_line_ids` | One2many → handover cost line | 应付发票明细快捷/汇总关系 |
| `has_advance_invoice`, `has_unpaid_advance_invoice`, `all_advance_paid` | Boolean compute | 预付款摘要 |
| `payable_state` | Selection compute | `not_applied`, `paying`, `paid` |
| `currency_id` | Many2one → `res.currency`, related | waybill 报价币种；应收侧币种 |
| `amount_total_change` | Monetary compute; `manual_amount_total_change` Monetary | 作业应收计算摘要/手工字段 |
| `parent_id` | Many2one → handover; `child_ids` One2many → handover | 自关联父子单 |
| `extra_reason` | Selection | `customs_inspection`, `detention`, `split_container`, `clearance_exception`, `service_add`, `other` |
| `actual_datetime` | Datetime | 子作业/周期的实际时间字段 |
| `is_handover_overdue` | Boolean compute | 逾期标志 |
| `overdue_blocking_reason_id` | Many2one → `operation.blocking.reason` | 阻塞原因 |
| `overdue_handle_result` | Selection | `backfill_done`, `urge_customer`, `contact_ship_agent`, `resubmit_docs`, `other` |
| `overdue_reason_note`, `overdue_result_note`, `remark` | Text | 说明 |

另有 `container_qty` Integer related、`container_nums` Char compute、`attachment_line_ids` One2many、`overdue_blocking_reason_short_name` Char related、`extra_remark` Char。

### `operation.order.clearance`

| 字段 | 类型 / 关联 | 值域或含义 |
|---|---|---|
| `name` | Char required | 清关作业单号 |
| `waybill_id` | Many2one → `world.depot.waybill`, optional | False 表示独立清关 |
| `clearance_type` | Selection required | `general`, `bonded_in`, `bonded_out`, `t1_transit`, `t1_bonded` |
| `clearance_receipt_no` | Char | 清关回执号 |
| `customs_declaration_datetime` | Datetime | 报关时间 |
| `customs_release_datetime`, `inbound_release_datetime`, `outbound_release_datetime`, `t1_closed_datetime`, `t1_inbound_release_datetime` | Datetime | 各类型的完成节点字段 |
| `can_complete` | Boolean compute; `clearance_finish_datetime` Datetime compute | 按 `clearance_type` 选择完成节点 |
| `state` | Selection required | `open`, `clearanced`, `close`, `cancelled` |
| `receivable_state` | Selection required | `draft`, `confirmed` |
| `project_id` | Many2one → `project.project`, required | 独立清关亦有项目 |
| `quotation_id` | Many2one → `charge.quotation` | 报价关系 |
| `shipping_line_id`, `shipper`, `consignee`, `terminal_a` | Many2one → `res.partner` | 其中部分为 waybill related；waybill=False 时 related 可空 |
| `eta`, `ata` | Date related | 来源于 waybill；无 waybill 时为空 |
| `invoice_line_ids` | One2many → clearance invoice line | 供应商票据流程行 |
| `charge_line_ids` | One2many → clearance charge line | 作业应收行 |
| `cost_line_ids` | One2many → clearance cost line | 应付明细快捷/汇总关系 |
| `clearance_container_ids` | Many2many → waybill container | 清关选择的提单集装箱关系 |
| `clearance_container_line_ids` | One2many → clearance container line | 另一种清关箱行模型，不假定与 M2M 同步 |
| `container_line_ids` | One2many related → waybill container | 有提单时的全部提单箱 |
| `has_advance_invoice`, `has_unpaid_advance_invoice`, `all_advance_paid` | Boolean compute | 预付款摘要 |
| `payable_state` | Selection compute | `not_applied`, `paying`, `paid` |
| `currency_id` | Many2one → `res.currency`, related | `quotation_id.currency_id` |
| `amount_total_change` | Monetary compute; `manual_amount_total_change` Monetary | 作业应收计算摘要/手工字段 |
| `parent_id` | Many2one → clearance; `child_lines` One2many → clearance | 自关联父子单 |
| `extra_reason` | Selection | `customs_inspection`, `detention`, `split_container`, `clearance_exception`, `service_add`, `other` |
| `actual_datetime` | Datetime | 子作业/事件时间 |
| `is_clearance_overdue` | Boolean compute | 逾期标志 |
| `overdue_blocking_reason_id` | Many2one → `operation.blocking.reason` | 阻塞原因 |
| `overdue_handle_result` | Selection | `backfill_done`, `urge_customer_tax`, `follow_customs`, `follow_broker`, `other` |
| `overdue_reason_note`, `overdue_result_note`, `remark` | Text | 说明 |

另有 `waybill_bill_number` Char compute、`external_system_type` Selection (`tms`/`oms`/`other`)、`external_system_no` Char、`sync_time` Datetime、`statement_period_id` Many2one、`container_qty`/`hs_code_qty` Integer、`container_nums` Char compute、`attachment_line_ids` One2many、`reclearance_*` 字段。

### 重要从属模型

| Model | 主要字段与类型 | Selection / 说明 |
|---|---|---|
| `operation.order.handover.attachment.line` | `handover_id` Many2one required; `doc_type` Selection required; `name` Char; `file` Binary; `remark` Text; uploader Many2one; `upload_time` Datetime | `bl`, `poa`, `do`, `other` |
| `operation.order.clearance.attachment.line` | `clearance_id` Many2one required; `doc_type` Selection required; `name` Char; `file` Binary; `remark` Text; uploader Many2one; `upload_time` Datetime | `bl`, `poa`, `do`, `packing_list`, `customs_release`, `other` |
| `operation.order.clearance.container.line` | `clearance_id` Many2one; `container_number` Char; `container_type` Selection; `weight` Float | 箱型同 waybill container：`20GP`, `40GP`, `40HQ`, `40HC`, `45HQ`, `OT`, `FR`, `RF` |

## 状态、节点与期限

- Handover 主状态：`open → released → close`，另有 `cancelled`。应收状态 `draft/confirmed` 独立；应付 `payable_state` 是计算摘要。
- Handover `action_close` 的源码约束：需 released、应收行且应收 confirmed；根单需有 invoice line 且每行 `payment_state=paid`。子单若无 invoice line 不因这一项失败；如有则需全 paid。
- Handover release 在 DO 签发时间为空时写当前时间，并更新 waybill `release_received`。日期字段分别是 `do_issue_datetime`、`expected_pickup_datetime`、`actual_pickup_datetime` 和子单 `actual_datetime`。
- Handover 逾期：ATA 优先，否则 ETA，以该日期 23:59:59 加项目 `handover_available_days`（代码默认 3）；`do_issue_datetime or now >= deadline` 时标记，取消排除。默认天数的业务含义、子单单独考核与否未由源码确认。
- Clearance 主状态：`open → clearanced → close`，另有 `cancelled`。类型决定完成节点：`general→customs_release_datetime`; `bonded_in→inbound_release_datetime`; `bonded_out→outbound_release_datetime`; `t1_transit→t1_closed_datetime`; `t1_bonded→t1_inbound_release_datetime`。
- 完成清关需 open；有关联提单时 ATA 是必要条件；独立根清关要求 container。关闭还要求清关完成、应收行/确认；根单的 invoice lines 必须全 paid。源码中的主清关唯一约束未形成有效数据库约束，不能推广为全局不变量。
- Clearance 逾期：ATA 优先，否则 ETA，当日末加 `clearance_available_days`（代码默认 5）；完成日期/当前时刻用于计算，取消排除。工作台 helper 与记录计算对已完成但缺 finish date 的处理存在差异；最终报表须说明具体采用哪一字段/算法。
- Clearance 的 M2M `clearance_container_ids` 与 One2many `clearance_container_line_ids` 是不同存储路径；不要未经数据验证当作同一清单。

## 查询与去重

- 查全部清关时按 `operation.order.clearance` 搜索项目/状态等范围，不应仅从 `waybill.clearance_lines` 起查。
- 根单/子单按 `parent_id` 明确筛选；取消单是否纳入由用户任务决定。
- 作业单个数用主单记录数；应收/应付明细分别回连所属作业单，不能把主子单相同业务重复累计。
- 作业日期的字段语义随节点：清关用类型对应的放行/闭合 Datetime；换单用 DO/提货 Datetime。不要用 `actual_datetime`、`clearance_finish_datetime` 替代用户指定节点。

## 相关知识

- 提单字段与箱/箱单：`mapping.ifmm_waybill` (`ifmm_waybill.md`)。
- 应收费用字段、手工金额与统计：`mapping.ifmm_receivables` (`ifmm_receivables.md`)。
- 应付发票、供应商账单与付款：`mapping.ifmm_payables` (`ifmm_payables.md`)。
