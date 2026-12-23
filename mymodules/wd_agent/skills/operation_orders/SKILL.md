# IFMM 换单与清关作业单 Public Skill

## 适用范围

用于换单/清关作业单、状态、父子单、到港/放行/提货节点、逾期标志及关联应收应付行。提单不是所有业务的总入口：换单必须关联 waybill；清关可以关联 waybill，也可为 `waybill_id=False` 的独立单。

## 模型选择与主子单

- 换单：`operation.order.handover`。`waybill_id` required；同模型 `parent_id` / `child_ids` 表示父子单。
- 清关：`operation.order.clearance`。`waybill_id` optional；同模型 `parent_id` / `child_lines` 表示父子单。无提单的独立清关仍可有关联子单、`clearance_container_ids` / `clearance_container_line_ids`、应收和应付。
- 找“所有清关”必须搜索 clearance 模型本身，不能只从 waybill 反查。
- 统计根单、子单还是全量需遵循用户指定；父子单各是一条记录。聚合时不重复加入父单汇总和其子行。

## 状态与工作节点

- Handover `state`: `open`, `released`, `close`, `cancelled`；`receivable_state`: `draft`, `confirmed`；计算 `payable_state`: `not_applied`, `paying`, `paid`。
- Clearance `state`: `open`, `clearanced`, `close`, `cancelled`；`receivable_state`: `draft`, `confirmed`；计算 `payable_state`: `not_applied`, `paying`, `paid`。
- 两类 `receivable_state` 是作业收费确认状态，不是客户发票或收款状态。
- Clearance 类型决定完成 Datetime：`general` → `customs_release_datetime`; `bonded_in` → `inbound_release_datetime`; `bonded_out` → `outbound_release_datetime`; `t1_transit` → `t1_closed_datetime`; `t1_bonded` → `t1_inbound_release_datetime`。
- Handover 日期使用 `do_issue_datetime`、`expected_pickup_datetime`、`actual_pickup_datetime`；父子记录另有 `actual_datetime`。不要把这些字段视为同一日期。
- 关闭条件及工作台算法有源码差异，具体规则见 `mapping.ifmm_operations`；只报告模型状态、字段和实际计算，不根据用户未指定的 KPI 自行选择范围。

## 日期与期限

- ETA/ATA 从关联 waybill 取得且是 Date；独立清关的 related ETA/ATA 为空。
- 换单代码以 ATA 优先、否则 ETA 的当日末加 `handover_available_days`（缺值默认 3），再与 `do_issue_datetime or now` 比较计算逾期；清关以同类到港日期加 `clearance_available_days`（缺值默认 5）与完成时间/当前时间比较。取消单排除。
- 代码默认天数是否代表完整可用天、子单是否独立计逾期需业务确认。若用户问明确日期字段，优先直接报字段值和字段名称，不把 computed overdue 当作独立发生日期。
- Clearance 工作台辅助计算与记录 compute 对“已完成但缺完成日期”存在不同处理；跨来源统计需披露采用的字段/方法。

## 作业量与关联金额

- 清关有 `clearance_container_ids` Many2many 以及 `clearance_container_line_ids` One2many，两者不是同一模型关系；需要箱清单时说明使用哪个来源。
- 作业应收通过两类 `charge_line_ids` 关联；应付票据通过 `invoice_line_ids`，成本明细通过其 One2many。金额统计分别使用应收或应付 Skill 的粒度，不把状态摘要当余额。
- `payable_state=paid` 是从 invoice line 流程状态计算；它不是付款笔数和付款总额。

## Mapping

主用 `mapping.ifmm_operations`，提单字段关联 `mapping.ifmm_waybill`；应收和应付明细分别参考 `mapping.ifmm_receivables`、`mapping.ifmm_payables`。
