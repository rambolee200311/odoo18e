## Model Mapping

- `product.template` 表示产品模板；`product.product` 表示产品变体。产品目录本身不表示客户归属。
- `world.depot.product.template` 是本地产品导入记录，`state` 描述导入处理状态，不是标准产品模型。

## Relation Mapping

- `product.product.product_tmpl_id` → `product.template`；一个模板可对应多个产品变体。
- `product.template.categ_id` → `product.category`；模板及变体关联计量单位 `uom.uom`。
- `world.depot.product.template.product_id` → `product.template`，表示导入记录链接到的标准产品模板。
- 入库、出库产品行及托盘/包装内容行可通过 `product_id` 关联 `product.product`。
- `stock.quant`、`stock.move`、`stock.move.line` 的 `product_id` → `product.product`；库存或订单上下文可继续关联所属业务对象。

## Business Description

- 模板粒度适合描述共享产品信息；变体粒度代表具体产品记录。按模板汇总变体会改变记录数和统计粒度。
- 分类是产品目录分类，不等同于客户、项目或货主归属。客户与产品的业务关联应从任务指定的关系中动态发现，例如订单行或库存。
- 导入模板行、标准模板、产品变体、订单产品行和库存记录是不同对象，不应混合计数。
- 产品数量应保留其所在业务行、库存单位及关联关系；字段含义与当前模型关系按需从 Odoo Registry 动态确认。
