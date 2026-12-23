# IFMM 作业应收 Public Skill

## 适用范围

用于换单/清关作业收费行、应收确认状态、行级及作业单级应收统计。这里的“应收”是 IFMM 作业收费数据；它不自动表示客户会计发票、已开票收入或已收款。

## 模型与关系

- 换单应收：`operation.order.handover.charge.line` → `handover_id` → `operation.order.handover`。
- 清关应收：`operation.order.clearance.charge.line` → `clearance_id` → `operation.order.clearance`。
- 父单 `receivable_state` 为 `draft` / `confirmed`；确认动作校验收费行并锁定行的修改。确认时间使用父单 `receivable_confirm_time`。
- Clearance 支持 `waybill_id=False`，所以按提单归属统计不能覆盖全部清关应收；若用户要全量，按作业模型和项目等条件直接检索。
- 报价或手工来源由 `charge_origin_type` (`quotation`/`manual`) 表示。费用行关联 `charge_item_id`、`currency_id`、`unit_id`。

## 金额口径

- Handover charge line 的 computed `amount_total`：`is_fixed_fee=True` 时取 `unit_price`，否则 `qty × unit_price`。`manual_amount_total` 是独立字段；源码的父单汇总/确认校验在 `manual_amount_total > 0` 时优先用该值，但 line compute 不被其覆盖。
- Clearance charge line 亦按固定费或数量×单价计算。`charge_based_on_max` 会依箱数和 HS Code 数计算 `charge_qty`，源码 onchange 会影响非固定费 `qty`；不要用 `charge_qty` 或箱数直接当金额。
- 行级统计使用 charge line 粒度；作业单统计使用父单汇总。一个结果只采用一种粒度，不把 line sum 与 parent `amount_total_change` 再相加。
- 不同 `currency_id` 金额不得未经汇率规则直接合并。当前知识不规定报表币种或折算日期。
- 对零/负手工金额、manual flag 与 manual amount 不一致情形，报告实际字段与计算结果，不补充规则。

## 状态与发票边界

- `receivable_state=confirmed` 表示作业收费确认；源码没有在确认时直接创建 customer invoice。
- Statement Period 可以汇总多张换单/清关作业单生成 `account.move` 客户账单。作业应收若与客户已开票金额同时展示，两者是前置业务额与会计凭证额，应分列而不是相加。
- `create_receivable=True` 的 AP cost line 可在付款申请过程中按 charge item 生成相应 charge line，并跳过已有项目；这代表关联收费行，不足以证明该 AR 行已确认或已开票。

## 统计去重

- 行级：按 charge line 记录计一次；按业务方向分别计算 handover/clearance。
- 作业级：先决定根单/子单范围，然后每张作业单汇总其 charge lines 一次。
- 作业应收与 cost line 应付是不同方向。不要把两侧金额相加称为“总费用”或“总收入”。
- 用户问客户发票或收款时，转查会计客户发票/付款，不把 charge line 当作会计凭证。

## Mapping

使用 `mapping.ifmm_receivables` 与 `mapping.ifmm_operations`；提单筛选用 `mapping.ifmm_waybill`；AP 联动用 `mapping.ifmm_payables`。
