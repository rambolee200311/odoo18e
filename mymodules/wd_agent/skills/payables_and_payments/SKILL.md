# IFMM 应付发票与付款 Public Skill

## 适用范围

用于 IFMM 应付 cost line、上层供应商票据流程、会计供应商账单、标准付款记录及账单核销查询。先确认用户问的是应付明细、流程状态、会计账单金额还是实际付款，再选择对应粒度。

## 关系路径

```text
operation.order.*
→ operation.order.*.invoice.line
→ operation.order.*.cost.line                 # IFMM 应付发票明细
→ vendor_invoice_id → account.move(in_invoice) # 会计供应商账单
→ matched_payment_ids / reconciliation
→ account.payment                             # 标准付款记录
```

- 上层 invoice line 的 `payment_id → account.payment` 字段存在，但 wd_iffm 源码无赋值实现；本机实际记录亦全部为空。不可将其当可靠连接。
- Odoo Registry 的标准连接通过账单 `matched_payment_ids`、付款 `reconciled_bill_ids` 和账单/付款 move lines 的 reconciliation。付款 `move_id` 指向付款自己的 journal entry，不表示所付账单。
- `account.move.payment_state` 是账单核销摘要；上层 `payment_state` 是 IFMM 付款流程状态；`account.payment.state` 是付款记录状态。三者不可互换。

## 状态与日期

- Handover invoice line: `draft`, `paying`, `paid`, `customer_paid`。
- Clearance invoice line: `draft`, `paying`, `paid`；另有 `payment_mode=advance` / `customer_pay`，但没有 `customer_paid` 状态。
- Vendor bill `move_type=in_invoice`; `state=draft/posted/cancel`; `payment_state=not_paid/in_payment/paid/partial/reversed/blocked/invoicing_legacy`。
- Payment `partner_type=customer/supplier`; `payment_type=outbound/inbound`; `state=draft/in_process/paid/canceled/rejected`。
- 日期口径分开：IFMM `invoice_date`；付款申请 `apply_datetime`；IFMM `paid_time`（显式同步时间）；bill `invoice_date`、会计 `date`、`invoice_date_due`；payment `date`。源码的 `paid_time` 记录同步动作当前时刻，不是 payment date。
- 标准付款注册扩展要求供应商账单具备银行水单后才调用标准付款创建。账单 paid 后另需显式 IFMM move 同步动作更新 invoice line 状态/附件；同步不是自动 payment callback。

## 金额、币种和避免重复

- cost line：行级应付费用。
- invoice line：所属 cost lines 汇总。
- `account.move.amount_total`：一张会计供应商账单的凭证金额。
- `account.payment.amount`：单笔实际付款金额。
- 输出只能选择任务所问的层级；禁止将上述金额相加。一个 payment 可对应多账单、一个账单可由多笔/部分付款，须依据实际 reconciliation 关系；`payment_state='paid'` 不能推出 payment 笔数。
- 对多 header 共用一 bill 的情况，bill total 只能按唯一 move 计一次；没有分摊依据就不把 move total 分摊到 header/cost line。
- 按 `currency_id` 分币种汇总。未获用户指定时不自行折算或假设汇率日期。
- Handover 与 clearance cost line 对 manual amount 的 compute/汇总逻辑不一致；按 `mapping.ifmm_payables` 披露所取层级和字段，不自行统一公式。

## 实际库证据边界（2026-12-17）

目标本地 Odoo Registry 只读核验：79 条 IFMM 上层票据行都链接到唯一 posted `in_invoice`，全部 vendor bills 当时为 `not_paid`；目标库共 0 条 `account.payment` 记录，且上层 `payment_id` 均空。因此本库没有真实付款样本可以验证 bill↔payment reconciliation 数据；只核实了 Registry 字段结构。该结果是样本时点现状，不能作为所有环境或所有记录的业务规则。

## 需保留的源码不一致

- Handover 有 `customer_paid`，但 Clearance `customer_pay` 没有相应流程状态；父单 `payable_state` 及 close 条件把 `paid` 当作完成。是否调整该行为需业务确认。
- 同一供应商账单同步动作存在 handover 专用 `limit=1` 与通用搜索所有匹配行两种实现。
- Handover cost line compute 没使用 `is_manual_amount/manual_amount_total`；Clearance 使用 flag，但 bill line 构建按 manual amount 大于零优先。报表金额不能假设各层天然相等。
- 一张 vendor bill 是否允许多 IFMM header、header 与 bill 金额如何分摊、部分付款 KPI 如何定义，源码没有给出完整统一业务口径。

## Mapping

使用 `mapping.ifmm_payables`、`mapping.ifmm_operations`；成本创建应收行时参考 `mapping.ifmm_receivables`。如按提单筛选，关联 `mapping.ifmm_waybill`，但清关全量查询不能只由提单入口驱动。
