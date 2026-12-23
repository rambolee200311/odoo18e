## Model Mapping

本 Mapping 区分四种粒度：

1. IFMM 应付发票费用明细：`operation.order.handover.cost.line` / `operation.order.clearance.cost.line`；
2. IFMM 上层供应商票据及付款流程记录：`operation.order.handover.invoice.line` / `operation.order.clearance.invoice.line`；
3. 会计供应商账单：`account.move` 且 `move_type='in_invoice'`；
4. 实际付款记录：Odoo 标准 `account.payment`。

本阶段业务定义中的“应付发票”是 cost line；上层 invoice line 记录供应商票据编号/日期/附件和付款申请流程，`account.move` 是会计凭证，`account.payment` 是付款记录。不要把这些称为同一个模型或金额粒度。

## Relation Mapping

```text
operation.order.handover / operation.order.clearance
└── invoice_line_ids (One2many)
    └── *invoice.line (供应商/发票日期/币种/流程状态)
        ├── handover_cost_line_ids / cost_line_ids (One2many)
        │   └── *cost.line (IFMM 应付发票明细)
        ├── vendor_invoice_id → account.move (可选供应商账单)
        │   ├── move_type = in_invoice; state = posted 才是已过账供应商账单
        │   └── matched_payment_ids → account.payment (标准核销结果；需有核销关系)
        └── payment_id → account.payment (字段存在，但当前源码未赋值)

account.payment
├── move_id → account.move (付款自身的会计分录)
├── reconciled_bill_ids → account.move (标准反向核销关系，Registry 为非存储字段)
└── bill move lines ↔ account.partial.reconcile ↔ payment move lines
```

`account.move.handover_id` / `clearance_id` 指向作业单粒度，不能代替 invoice line 的 `vendor_invoice_id`。一个 move 到多个上层流程行在字段结构上可成立；不要依靠 `ref` 字符串拆分或按作业单 ID推断唯一发票行。

## IFMM 字段与 Selection

### 上层票据/付款流程行

| Model / 字段 | 类型 / 关系 | Selection / 说明 |
|---|---|---|
| `operation.order.handover.invoice.line.handover_id` | Many2one → handover | 父作业 |
| `.shipping_line_id` | Many2one → `res.partner` | 船公司/供应商角色 |
| `.vendor_invoice_id` | Many2one → `account.move` | 关联会计凭证 |
| `.invoice_date` | Date required | 供应商票据日期 |
| `.currency_id` | Many2one → `res.currency` required | 本行币种 |
| `.amount_total` | Monetary compute | 所属成本行合计 |
| `.payment_state` | Selection required | `draft`, `paying`, `paid`, `customer_paid` |
| `.vendor_invoice_num` | Char | 供应商票号 |
| `.vendor_invoice_attachment_ids`, `.bank_proof_attachment_ids` | Many2many → `ir.attachment` | 供应商发票/银行水单附件 |
| `.paid_user_id` | Many2one → `res.users`; `.paid_time` Datetime | IFMM 同步登记的付款人/时间 |
| `.handover_cost_line_ids` | One2many → handover cost line | 应付明细 |
| `.apply_user_id` | Many2one → `res.users`; `.apply_datetime` Datetime | 付款申请人/时间 |
| `.payment_journal_id` | Many2one → `account.journal` | 申请所选付款日记账 |
| `.payment_id` | Many2one → `account.payment` | 字段声明存在；源码未见写入点，实际值须查记录 |
| `.payment_company_id`, `.receipt_company_id` | Many2one → `res.partner` | 付款/收款公司角色，不等于 vendor_partner |

| Model / 字段 | 类型 / 关系 | Selection / 说明 |
|---|---|---|
| `operation.order.clearance.invoice.line.clearance_id` | Many2one → clearance | 父作业 |
| `.customs_broker_id`, `.vendor_partner_id` | Many2one → `res.partner` | 报关行；vendor_partner related to clearance shipping line |
| `.vendor_invoice_id` | Many2one → `account.move` | 关联供应商账单 |
| `.invoice_date` | Date required; `.currency_id` Many2one required | 票据日期/币种 |
| `.amount_total` | Monetary compute | 所属成本行合计 |
| `.payment_mode` | Selection required | `advance`, `customer_pay` |
| `.payment_state` | Selection required | `draft`, `paying`, `paid`（无 `customer_paid`） |
| `.vendor_invoice_num` | Char; invoice/proof attachments Many2many → `ir.attachment` | 票据号与附件 |
| `.paid_user_id` | Many2one → `res.users`; `.paid_time` Datetime | IFMM 同步登记 |
| `.cost_line_ids` | One2many → clearance cost line | 应付明细 |
| `.apply_user_id` | Many2one → `res.users`; `.apply_datetime` Datetime | 申请操作 |
| `.payment_journal_id` | Many2one → `account.journal`; `.payment_id` Many2one → `account.payment` | 日记账/付款外键 |
| `.payment_company_id`, `.receipt_company_id` | Many2one → `res.partner` | 两类公司角色 |

### 应付发票明细

| Model / 字段 | 类型 / 关系 | Selection / 说明 |
|---|---|---|
| `operation.order.handover.cost.line.handover_invoice_line_id` | Many2one → handover invoice line | 明细上层发票行 |
| `.handover_id` | Many2one related → handover | 通过上层行回连作业单 |
| `.charge_type` | Selection required | `quotation`, `manual` |
| `.cost_nature` | Selection | `at cost`, `real cost` |
| `.currency_id` | Many2one related → `res.currency` | 上层票据币种 |
| `.charge_item_id` | Many2one → `world.depot.charge.item`; `.unit_id` related → `world.depot.charge.unit` | 项目/单位 |
| `.create_receivable` | Boolean | 付款申请时可据此生成应收行 |
| `.unit_price`, `.amount_total`, `.manual_amount_total` | Monetary; `.qty` Float | 单价、计算金额、手工金额 |
| `.is_manual_amount` | Boolean; `.remark` Char | 手工金额标志/备注 |
| `operation.order.clearance.cost.line.invoice_line_id` | Many2one → clearance invoice line | 明细上层发票行 |
| `.clearance_id` | Many2one related → clearance | 通过上层行回连作业单 |
| `.charge_type` | Selection required | `quotation`, `manual` |
| `.cost_nature` | Selection | `at cost`, `real cost` |
| `.currency_id` | Many2one related → `res.currency` | 上层票据币种 |
| `.charge_item_id`, `.unit_id` | Many2one → charge item / related unit | 项目/单位 |
| `.create_receivable` | Boolean | 应收行生成标记 |
| `.unit_price`, `.amount_total`, `.manual_amount_total` | Monetary; `.qty` Float | 单价、计算金额、手工金额 |
| `.is_manual_amount` | Boolean; `rule_snapshot`, `source_snapshot` Text; `.remark` Char | 手工标志、规则/来源快照 |

## Odoo Registry 核实字段

来源：本机 Docker Odoo Registry，数据库 `odoo18e_llm`，以 Odoo Shell `SET TRANSACTION READ ONLY` 查询并 rollback。以下是本阶段用到的标准字段，不是 `wd_iffm` 扩展声明。

### `account.move`

| 字段 | 类型 | Selection |
|---|---|---|
| `move_type` | Selection | `entry`, `out_invoice`, `out_refund`, `in_invoice`, `in_refund`, `out_receipt`, `in_receipt` |
| `state` | Selection | `draft`, `posted`, `cancel` |
| `payment_state` | Selection | `not_paid`, `in_payment`, `paid`, `partial`, `reversed`, `blocked`, `invoicing_legacy` |
| `invoice_date` | Date; `date` Date; `invoice_date_due` Date | 发票日、会计日、到期日是不同日期 |
| `amount_total` | Monetary; `currency_id` Many2one → `res.currency` | 账单金额/币种 |
| `matched_payment_ids` | Many2many → `account.payment` | 标准核销相关付款集合 |
| `line_ids` | One2many → `account.move.line` | 会计分录行 |
| IFMM 扩展：`handover_id`, `clearance_id` | Many2one → 对应作业单 | 作业单级链接 |
| IFMM 扩展：`waybill_bill_number` | Char | 提单档案号 |

### `account.payment`

| 字段 | 类型 | Selection / 说明 |
|---|---|---|
| `name` | Char | 付款记录名称 |
| `date` | Date | 付款日期字段 |
| `amount` | Monetary; `currency_id` Many2one → `res.currency` | 付款金额及币种 |
| `company_id` | Many2one → `res.company`; `journal_id` → `account.journal` | 公司/日记账 |
| `partner_id` | Many2one → `res.partner` | 付款对象 |
| `partner_type` | Selection | `customer`, `supplier` |
| `payment_type` | Selection | `outbound`, `inbound` |
| `state` | Selection | `draft`, `in_process`, `paid`, `canceled`, `rejected` |
| `move_id` | Many2one → `account.move` | 付款自己的会计分录，不是 IFMM invoice line 外键 |
| `reconciled_bill_ids` | Many2many → `account.move`, computed/nonstored | 已核销供应商账单集合 |
| `reconciled_invoice_ids` | Many2many → `account.move`, computed/nonstored | 已核销客户发票集合 |
| `is_reconciled` | Boolean | 核销标志 |
| `payment_reference` | Char | 付款参考 |

与供应商账单的标准证据路径是 bill `matched_payment_ids` / payment `reconciled_bill_ids`，背后由 move lines 与 `account.partial.reconcile` 连接。仅看到 `account.payment.move_id` 只能到付款自身会计分录；不能据此断定它支付了哪张账单。

## 本机实际记录核验（仅聚合数）

只读查询时间：2026-12-17；没有输出业务编号、名称、附件或金额。

| 对象 | 上层流程行数 | 关联 `vendor_invoice_id` | 账单类型/状态 | 关联付款行 `payment_id` |
|---|---:|---:|---|---:|
| Handover invoice line | 15 | 15 | 全为 `in_invoice` / `posted` / `not_paid` | 0 |
| Clearance invoice line | 64 | 64 | 全为 `in_invoice` / `posted` / `not_paid` | 0 |
| 唯一关联供应商账单 | — | 79 | 79 个唯一账单；未见多 header 共用同一账单 | — |
| `account.payment` 全部记录 | — | — | 0 条 | — |

所以目标库实际验证了 IFMM 上层票据行→posted vendor bill 关系及当前字段空值，但没有真实付款行可供核验 `matched_payment_ids`/`reconciled_bill_ids` 的业务样例。Registry 已确认上述字段及类型；实际付款关联路径在本库只能确认模型元数据，不能声称已从付款数据验证。样本状态不能推广为设计恒定规则。

## 金额、日期、币种和去重规则

- 每条 cost line 是费用明细；上层 invoice line `amount_total` 对 cost lines 汇总；`account.move.amount_total` 是账单凭证总额；`account.payment.amount` 是一条付款额。统计必须选定其中一层，不得把层级金额相加。
- 同币种条件下若要按账单口径汇总，应按 `vendor_invoice_id` 唯一计一次。一个 bill 可在字段结构上被多条流程行引用；若发生多对一，不可把整张 bill total 在每行重复计入，需业务分摊规则，目前未定义。
- 付款笔数按唯一 `account.payment` 记录计数；付款与账单通过实际 reconciliation 关系确认。一次付款可核销多个账单，一张账单也可由多次/部分付款结清。不能用 `payment_state='paid'` 反推付款笔数。
- 若统计 IFMM 应付明细，按 cost line ID 去重；统计上层票据按 invoice line ID 去重；会计账单按 move ID；付款按 payment ID。不要将 `ref`、账单号或 vendor invoice number 当数据库唯一键，除非来源数据验证且用户要求如此。
- 付款日用 `account.payment.date`；IFMM `paid_time` 是显式同步动作执行时刻，不是付款日。invoice line `invoice_date`、move `invoice_date`、move `date`、`invoice_date_due`、payment `date` 各自语义不同。
- cost line/header/move/payment 币种分别读取其 `currency_id`。不同币种不直接求和；本阶段不指定换算汇率日期或报表币种。

## 金额实现差异与需确认项

- Handover cost line computed `amount_total` 代码只算 `qty × unit_price`，并未应用 `is_manual_amount` / `manual_amount_total`；其 header 汇总及申请账单构建可能另有手工金额逻辑。
- Clearance cost line compute 在 `is_manual_amount=True` 时读取 `manual_amount_total`，但汇总/账单构建的部分代码以 `manual_amount_total > 0` 为条件。零或负手工金额边界尚未统一。
- header cost sum 与构造供应商账单行的公式在极端/缺值情形可能不相等。不要强行用一种值覆盖其他层。
- `payment_id` 字段声明但在 wd_iffm 仓库未发现赋值；本只读 Registry 样本中也全为空。
- 付款同步是显式 account.move 动作；handover 专用动作只更新一个匹配 invoice line (`limit=1`)，通用 operation 动作会更新所有匹配 handover/clearance 行。两入口覆盖范围不相等。
- Handover `customer_paid` 与 Clearance `payment_mode=customer_pay` / 无 `customer_paid` 状态的组合规则尚待业务确认。现有源码不支持自行定义是否应计入已结清或生成供应商付款。

## 应收关系

作业应收和作业应付来自不同 charge/cost line 模型。cost line `create_receivable=True` 可在付款申请过程中按 charge item 生成应收 charge line；应收与应付可以对应一个业务项目的两个侧面，不是同一金额两次收入/费用。金额报表按所问方向分别取数，避免把两者相加成不明口径的“总费用”。详见 `mapping.ifmm_receivables` (`ifmm_receivables.md`)。
