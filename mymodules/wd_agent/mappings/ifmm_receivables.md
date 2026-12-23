## Model Mapping

IFMM 作业单应收明细不是 `account.move`。其实际模型是：

- `operation.order.handover.charge.line`，父关系 `handover_id → operation.order.handover`；
- `operation.order.clearance.charge.line`，父关系 `clearance_id → operation.order.clearance`。

应收确认状态保存在父作业单 `receivable_state`；确认的含义是作业收费行锁定/确认，不等于客户账单已创建、过账或收款。

## 字段与 Selection

### `operation.order.handover.charge.line`

| 字段 | 类型 / 关系 | 说明 |
|---|---|---|
| `handover_id` | Many2one → `operation.order.handover`, required | 所属换单作业单 |
| `container_qty` | Integer, compute | 关联作业集装箱数 |
| `charge_origin_type` | Selection, required | `quotation`, `manual` |
| `quotation_id` | Many2one → `charge.quotation`, related | waybill 报价 |
| `project_id` | Many2one → `project.project`, related | 作业项目 |
| `currency_id` | Many2one → `res.currency`, related | 作业/报价币种 |
| `charge_item_id` | Many2one → `world.depot.charge.item` | 收费项目 |
| `quotation_tab_category` | Selection, related | `charge_item_id.tab_category`，其值可能动态/继承 |
| `charge_item_operation_type` | Selection, related | `charge_item_id.operation_type`，其值可能动态/继承 |
| `is_fixed_fee` | Boolean | 固定收费标记 |
| `qty` | Float | 数量 |
| `unit_price` | Monetary | 单价 |
| `amount_total` | Monetary, compute | 固定费取单价，否则数量×单价 |
| `unit_id` | Many2one → `world.depot.charge.unit`, related | 收费单位 |
| `manual_amount_total` | Monetary | 手工金额字段 |
| `remark` | Char | 备注 |

### `operation.order.clearance.charge.line`

| 字段 | 类型 / 关系 | 说明 |
|---|---|---|
| `clearance_id` | Many2one → `operation.order.clearance`, required | 所属清关作业单 |
| `container_qty` | Integer, compute | 关联/适用集装箱数 |
| `charge_origin_type` | Selection, required | `quotation`, `manual` |
| `quotation_id` | Many2one → `charge.quotation`, related | 清关报价 |
| `project_id` | Many2one → `project.project`, related | 作业项目 |
| `currency_id` | Many2one → `res.currency`, related | 报价币种 |
| `charge_item_id` | Many2one → `world.depot.charge.item` | 收费项目 |
| `charge_based_on_max` | Boolean, related | 费用项目的按最大值标志 |
| `quotation_tab_category`, `charge_item_operation_type` | Selection, related | 值来自收费项目，可能动态/继承 |
| `is_fixed_fee` | Boolean | 固定费用标记 |
| `qty`, `charge_qty` | Integer; `charge_qty` compute | 计算用数量与最大计费数 |
| `unit_price`, `amount_total`, `manual_amount_total` | Monetary | 金额/手工金额；`amount_total` 由 compute 产生 |
| `unit_id` | Many2one → `world.depot.charge.unit`, related | 收费单位 |
| `remark` | Char | 备注 |

## 父单状态与来源关系

- 父作业单的 `charge_line_ids` 为 One2many；`receivable_state` Selection 为 `draft` / `confirmed`；`receivable_confirm_user_id` 与 `receivable_confirm_time` 记录确认者/时间。
- 源码确认动作要求至少一行有效收费金额；确认后阻止 charge line 的新建、修改和删除。确认后能否撤销受账期等条件控制。
- Clearance charge line 可由带 `create_receivable=True` 的成本行按 charge item 生成。源代码会避免给该作业单重复创建相同 charge item；这只是行生成关系，不表示应收与应付金额可直接相加。
- 费用行是客户收费口径；上层应收不是客户会计发票。客户 invoice 可在 statement period 汇总多张作业单，不能把 charge line 与客户发票金额相加为两笔收入。

## 金额、币种与去重

- Handover 每条行 `amount_total`：固定费为 `unit_price`，否则 `qty × unit_price`。`manual_amount_total` 在父单汇总/应收确认校验里按大于 0 时优先，但不覆盖该行 computed `amount_total`。
- Clearance 行同样根据固定费或数量×单价计算；当 `charge_based_on_max` 时源码还用 container/HS code 数计算 `charge_qty`，onchange 会设置非固定费 `qty`。金额仍从实际数量与单价计算，箱数不是金额。
- 父单 `amount_total_change` 是作业单层汇总字段；`manual_amount_total_change` 是另一个父单手工金额字段。按用户要求在行级或单据级选择一个粒度，不把子行金额、父单汇总和账单再相加。
- `currency_id` 来自作业/报价关系。不同币种金额不得直接求和；源码没有为 Public Skill 定义报告汇率日期或换算币种。
- `manual_amount_total > 0` 才在所述优先逻辑中覆盖 computed amount；零值、负值及手工旗标在应收报表中的预期业务意义未被统一定义。
- 若用户问“作业应收”，按 charge line 或父单应收摘要回答并说明粒度；若问“客户已开票”，需要从客户 `account.move` / statement period 取证，不能用本 Mapping 的 charge lines 代替。

## 状态/日期口径

- `receivable_state=confirmed` 是费用确认，不是会计 `payment_state`。
- 确认日期使用父单 `receivable_confirm_time`；账期归属使用父单 `statement_period_id`。不要用收费行创建日期替代确认时间。
- 手工清关可以 `waybill_id=False`，但仍可有自身的项目/报价、charge lines；不能只从提单树计算清关应收。

## 关联 Mapping

- 作业主子单、clearance 独立入口：`mapping.ifmm_operations` (`ifmm_operations.md`)。
- 应付 cost line 到 charge line 的生成关系与 AP 去重：`mapping.ifmm_payables` (`ifmm_payables.md`)。
