# -*- coding: utf-8 -*-

import math

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.float_utils import float_compare


class OutboundOrder(models.Model):
    _inherit = "world.depot.outbound.order"

    warehouse_operation_charge_lines = fields.One2many("world.depot.outbound.order.charge", "outbound_order_id", string="Warehouse Operation Charges", domain=[("is_warehouse_operation_charge", "=", True)], copy=False)
    payable_lines = fields.One2many("world.depot.outbound.order.payable", "outbound_order_id", string="Payables",
                                    copy=False)
    payable_state = fields.Selection([("not_applied", "Not Applied"), ("paying", "Paying"), ("paid", "Paid")], string="Payable Status", compute="_compute_payable_state", store=True, index=True)
    receivable_state = fields.Selection([("draft", "Charge Unconfirmed"), ("confirmed", "Charge Confirmed")], string="Receivable Status", default="draft", required=True, tracking=True, index=True, copy=False)
    receivable_confirm_user_id = fields.Many2one("res.users", string="Receivable Confirmed By", readonly=True, index=True, copy=False)
    receivable_confirm_time = fields.Datetime(string="Receivable Confirmed On", readonly=True, index=True, copy=False)
    currency_id = fields.Many2one("res.currency", string="Currency", default=lambda self: self.env.company.currency_id.id, copy=False, index=True)
    manual_amount_total = fields.Monetary(string="Manual Total Amount", currency_field="currency_id", default=0.0)
    charge_calculation_remark = fields.Text(string="Charge Calculation Remark", copy=False)
    project_stock_report_date_mode = fields.Selection([("validation", "Picking Validation Time"), ("business", "Order Business Date")], string="Stock Report Date Mode", compute="_compute_project_stock_report_date_mode", store=True, readonly=True)
    statement_outbound_date = fields.Date(string="Statement Outbound Date", compute="_compute_statement_outbound_date", store=True, readonly=True, index=True)
    statement_period_id = fields.Many2one("statement.period", string="Statement Period", ondelete="set null", readonly=True, index=True, copy=False)
    statement_period_id_state = fields.Selection(related="statement_period_id.state", string="Statement Period State", store=True, readonly=True, index=True)

    @api.depends("payable_lines", "payable_lines.payment_state")
    def _compute_payable_state(self):
        for rec in self:
            states = set(rec.payable_lines.mapped("payment_state"))
            if not rec.payable_lines or states == {"draft"}:
                rec.payable_state = "not_applied"
            elif states == {"paid"}:
                rec.payable_state = "paid"
            else:
                rec.payable_state = "paying"

    @api.depends("project")
    def _compute_project_stock_report_date_mode(self):
        for rec in self:
            rec.project_stock_report_date_mode = getattr(rec.project, "stock_report_date_mode", "validation")

    @api.depends("project.stock_report_date_mode", "o_date", "whole_pallet_picking_id.date_done", "partial_pallet_picking_id.date_done", "confirm_time_server")
    def _compute_statement_outbound_date(self):
        for rec in self:
            if getattr(rec.project, "stock_report_date_mode", "validation") == "business":
                rec.statement_outbound_date = rec.o_date or (fields.Datetime.to_datetime(rec.confirm_time_server).date() if rec.confirm_time_server else False)
            else:
                picking_datetimes = [picking.date_done for picking in (rec.whole_pallet_picking_id | rec.partial_pallet_picking_id) if picking.date_done]
                outbound_datetime = max(picking_datetimes) if picking_datetimes else rec.confirm_time_server
                rec.statement_outbound_date = fields.Datetime.to_datetime(outbound_datetime).date() if outbound_datetime else False

    def prepare_outbound_charge_values(self, charge_scope="order"):
        env_move_line = self.env["stock.move.line"]
        env_vas_order = self.env["wd.vas.order"]
        env_outbound_product_line = self.env["world.depot.outbound.order.product"].sudo()
        env_inbound_pallet = self.env["world.depot.inbound.order.product"].sudo()
        env_actual_pallet = self.env["world.depot.inbound.order.actual.pallet"].sudo()
        charge_data_by_order_id = {}
        for rec in self:
            quotation = getattr(rec.project, "quotation_id", False)
            charge_values = []
            remarks = []
            if not quotation:
                charge_data_by_order_id[rec.id] = {"charge_values": charge_values, "currency_id": False, "remark": False}
                continue
            quotation_lines = quotation.quotation_wh_out_lines.filtered(lambda line: line.active)
            quotation_lines.check_outbound_pallet_quantity_source()
            carton_quantity = sum(product_line.quantity or 0.0 for product_line in rec.outbound_order_product_ids)
            carton_weight_data = []
            palletizations = self.env["wd.vas.outbound.palletization"]
            pallet_quantity_by_source = {"palletizing_count": 0, "new_transport_pallet_usage_count": 0, "total_outbound_pallet_count": 0, "transport_pallet": 0, "direct_outbound_pallet": 0, "whole_and_loose_transport_pallet": 0, "source_pallet_count": 0}
            pallet_weight_data = []
            outbound_move_lines = env_move_line.browse()
            source_pallet_data_by_id = {}
            full_source_pallet_ids = set()
            missing_source_pallet_count = 0
            if charge_scope in ("carton_weight", "pallet"):
                move_line_state_operator = "=" if charge_scope == "pallet" else "!="
                move_line_state = "done" if charge_scope == "pallet" else "cancel"
                outbound_move_lines = env_move_line.sudo().search([("picking_id.outbound_order_id", "=", rec.id), ("picking_id.picking_type_id.code", "=", "outgoing"), ("state", move_line_state_operator, move_line_state), ("quantity", ">", 0)])
                for move_line in outbound_move_lines.filtered(lambda line: line.package_id):
                    source_pallet_data = source_pallet_data_by_id.setdefault(move_line.package_id.id, {"package": move_line.package_id, "quantity_by_product_id": {}})
                    product_id = move_line.product_id.id
                    outbound_quantity = move_line.outbound_scanned_quantity or move_line.quantity
                    product_quantity = (move_line.product_uom_id or move_line.product_id.uom_id)._compute_quantity(outbound_quantity, move_line.product_id.uom_id)
                    source_pallet_data["quantity_by_product_id"][product_id] = source_pallet_data["quantity_by_product_id"].get(product_id, 0.0) + product_quantity
                source_package_ids = list(source_pallet_data_by_id)
                actual_pallets = env_actual_pallet.search([("package_id", "in", source_package_ids), ("state", "!=", "void")])
                actual_pallet_by_package_id = {pallet.package_id.id: pallet for pallet in actual_pallets}
                known_pallets = env_inbound_pallet.search([("package_id", "in", source_package_ids), ("inbound_order_id.state", "=", "confirm")], order="id asc")
                known_pallets_by_package_id = {}
                for pallet in known_pallets:
                    known_pallets_by_package_id.setdefault(pallet.package_id.id, []).append(pallet)
                for source_package_id, source_pallet_data in source_pallet_data_by_id.items():
                    original_quantity_by_product_id = {}
                    original_product_by_id = {}
                    actual_pallet = source_pallet_data["package"].actual_inbound_pallet_id
                    if not actual_pallet or actual_pallet.state == "void":
                        actual_pallet = actual_pallet_by_package_id.get(source_package_id)
                    if actual_pallet:
                        for product_line in actual_pallet.product_lines:
                            product_id = product_line.product_id.id
                            original_quantity_by_product_id[product_id] = original_quantity_by_product_id.get(product_id, 0.0) + product_line.quantity
                            original_product_by_id[product_id] = product_line.product_id
                    else:
                        known_pallet_candidates = known_pallets_by_package_id.get(source_package_id, [])
                        original_inbound_order = source_pallet_data["package"].inbound_order_id
                        if original_inbound_order:
                            known_pallet_candidates = [pallet for pallet in known_pallet_candidates if pallet.inbound_order_id == original_inbound_order]
                        else:
                            known_pallet_candidates = known_pallet_candidates[:1]
                        if len(known_pallet_candidates) == 1:
                            inbound_pallet = known_pallet_candidates[0]
                            for product_line in inbound_pallet.inbound_order_product_pallet_ids:
                                product_id = product_line.product_id.id
                                original_quantity_by_product_id[product_id] = original_quantity_by_product_id.get(product_id, 0.0) + product_line.quantity * (inbound_pallet.pallets or 0.0)
                                original_product_by_id[product_id] = product_line.product_id
                    if not original_quantity_by_product_id:
                        missing_source_pallet_count += 1
                        continue
                    is_full_source_pallet = set(original_quantity_by_product_id) == set(source_pallet_data["quantity_by_product_id"])
                    if is_full_source_pallet:
                        for product_id, original_quantity in original_quantity_by_product_id.items():
                            product = original_product_by_id[product_id]
                            if float_compare(source_pallet_data["quantity_by_product_id"][product_id], original_quantity, precision_rounding=product.uom_id.rounding):
                                is_full_source_pallet = False
                                break
                    if is_full_source_pallet:
                        full_source_pallet_ids.add(source_package_id)
                if missing_source_pallet_count:
                    remarks.append(_("%s 个来源托缺少入库原始产品明细，按可计费托处理。") % missing_source_pallet_count)
            if charge_scope == "carton_weight":
                for move_line in outbound_move_lines:
                    if move_line.package_id and move_line.package_id.id in full_source_pallet_ids:
                        continue
                    outbound_product_line = env_outbound_product_line.browse(move_line.move_id.outbound_order_product_id).exists()
                    try:
                        product_gross_weight = float(outbound_product_line.gross_weight or move_line.product_id.gross_weight or 0.0)
                    except (TypeError, ValueError):
                        product_gross_weight = 0.0
                    product_net_weight = outbound_product_line.weight or move_line.product_id.weight or 0.0
                    product_weight = product_gross_weight if math.isfinite(product_gross_weight) and product_gross_weight > 0 else product_net_weight
                    quantity = move_line.outbound_scanned_quantity or move_line.quantity
                    if quantity > 0:
                        carton_weight_data.append((quantity, product_weight if math.isfinite(product_weight) and product_weight > 0 else 0.0))
            elif charge_scope == "pallet":
                palletizations = env_vas_order.sudo().search([("outbound_order_id", "=", rec.id), ("outbound_palletization_id.state", "=", "validated")]).mapped("outbound_palletization_id")
                pallet_quantity_by_source = {"palletizing_count": sum(palletizations.mapped("used_transport_pallet_count")), "new_transport_pallet_usage_count": sum(palletizations.mapped("new_transport_pallet_usage_count")), "total_outbound_pallet_count": sum(palletizations.mapped("total_outbound_pallet_count")), "transport_pallet": sum(palletizations.mapped("used_transport_pallet_count")), "direct_outbound_pallet": sum(palletizations.mapped("direct_outbound_pallet_count")), "whole_and_loose_transport_pallet": sum(palletizations.mapped("whole_and_loose_transport_pallet_count")), "source_pallet_count": len(source_pallet_data_by_id) - len(full_source_pallet_ids)}
                pallet_move_lines_by_destination_id = {}
                for move_line in outbound_move_lines:
                    destination_package = move_line.result_package_id or (move_line.package_id if move_line.outbound_charge_billing_object == "pallet" else self.env["stock.quant.package"])
                    if destination_package:
                        pallet_move_lines_by_destination_id.setdefault(destination_package.id, []).append(move_line)
                for move_lines in pallet_move_lines_by_destination_id.values():
                    gross_weight = 0.0
                    has_missing_weight = False
                    for move_line in move_lines:
                        outbound_product_line = env_outbound_product_line.browse(move_line.move_id.outbound_order_product_id).exists()
                        try:
                            product_gross_weight = float(outbound_product_line.gross_weight or move_line.product_id.gross_weight or 0.0)
                        except (TypeError, ValueError):
                            product_gross_weight = 0.0
                        product_net_weight = outbound_product_line.weight or move_line.product_id.weight or 0.0
                        product_weight = product_gross_weight if math.isfinite(product_gross_weight) and product_gross_weight > 0 else product_net_weight
                        if not math.isfinite(product_weight) or product_weight <= 0:
                            has_missing_weight = True
                        gross_weight += (move_line.quantity or 0.0) * product_weight
                    pallet_weight_data.append((1.0, gross_weight if not has_missing_weight else 0.0))
            for quotation_line in quotation_lines:
                charge_item = quotation_line.charge_item_id
                is_carton_weight_charge = not quotation_line.is_fixed_fee and charge_item.charge_billing_object == "carton" and charge_item.is_weight_tier
                is_pallet_charge = not quotation_line.is_fixed_fee and charge_item.charge_billing_object == "pallet"
                if charge_scope == "order" and (is_carton_weight_charge or is_pallet_charge):
                    continue
                if charge_scope == "carton_weight" and not is_carton_weight_charge:
                    continue
                if charge_scope == "pallet" and not is_pallet_charge:
                    continue
                quantity = 0.0
                if quotation_line.is_fixed_fee or charge_item.charge_billing_object not in ("pallet", "carton"):
                    quantity = 1.0
                elif charge_item.charge_billing_object == "pallet":
                    if charge_item.is_weight_tier:
                        missing_pallet_quantity = sum(pack_quantity for pack_quantity, gross_weight in pallet_weight_data if not gross_weight or not math.isfinite(gross_weight) or gross_weight <= 0)
                        if missing_pallet_quantity:
                            missing_pallet_remark = _("%s 个托盘的毛重和净重均缺失，未生成对应的重量分档费用。") % missing_pallet_quantity
                            if missing_pallet_remark not in remarks:
                                remarks.append(missing_pallet_remark)
                        quantity = sum(pack_quantity for pack_quantity, gross_weight in pallet_weight_data if gross_weight and math.isfinite(gross_weight) and gross_weight > charge_item.minimum_gross_weight and (not charge_item.maximum_gross_weight or gross_weight <= charge_item.maximum_gross_weight))
                    else:
                        if not palletizations and quotation_line.outbound_pallet_quantity_source != "source_pallet_count":
                            remarks.append(_("费用项目“%s”没有已验证的出库组托单或工单，未生成该按托费用。") % charge_item.display_name)
                            continue
                        quantity = pallet_quantity_by_source[quotation_line.outbound_pallet_quantity_source]
                elif charge_item.charge_billing_object == "carton":
                    if charge_item.is_weight_tier:
                        missing_carton_quantity = sum(pack_quantity for pack_quantity, gross_weight in carton_weight_data if not gross_weight or not math.isfinite(gross_weight) or gross_weight <= 0)
                        if missing_carton_quantity:
                            missing_carton_remark = _("%s 个箱的毛重和净重均缺失，未生成对应的重量分档费用。") % missing_carton_quantity
                            if missing_carton_remark not in remarks:
                                remarks.append(missing_carton_remark)
                        quantity = sum(pack_quantity for pack_quantity, gross_weight in carton_weight_data if gross_weight and math.isfinite(gross_weight) and gross_weight > charge_item.minimum_gross_weight and (not charge_item.maximum_gross_weight or gross_weight <= charge_item.maximum_gross_weight))
                    else:
                        quantity = carton_quantity
                if quantity:
                    charge_values.append((0, 0, {"charge_item_id": charge_item.id, "charge_billing_object": "fixed" if quotation_line.is_fixed_fee else charge_item.charge_billing_object or "document", "quantity": quantity, "charge_unit_id": charge_item.unit_id.id, "unit_price": quotation_line.unit_price, "currency_id": quotation.currency_id.id, "description": quotation_line.remark or _("Generated from quotation %s") % quotation.display_name, "quotation_id": quotation.id, "quotation_line_id": quotation_line.id, "is_import_quotation_charge": True}))
            charge_data_by_order_id[rec.id] = {"charge_values": charge_values, "currency_id": quotation.currency_id.id, "remark": "\n".join(remarks) or False}
        return charge_data_by_order_id

    def action_confirm(self):
        charge_data_by_order_id = self.prepare_outbound_charge_values()
        result = super().action_confirm()
        self.apply_outbound_charge_values(charge_data_by_order_id)
        return result

    def apply_outbound_charge_values(self, charge_data_by_order_id, charge_scope="order"):
        env_charge = self.env["world.depot.outbound.order.charge"]
        for rec in self:
            charge_data = charge_data_by_order_id[rec.id]
            values = {"currency_id": charge_data["currency_id"]} if charge_data["currency_id"] else {}
            if charge_scope == "order":
                existing_charge_lines = rec.outbound_order_charge_ids.filtered(lambda line: line.is_import_quotation_charge and line.charge_billing_object != "pallet" and not (line.charge_billing_object == "carton" and line.charge_item_id.is_weight_tier))
            elif charge_scope == "carton_weight":
                existing_charge_lines = rec.outbound_order_charge_ids.filtered(lambda line: line.is_import_quotation_charge and line.charge_billing_object == "carton" and line.charge_item_id.is_weight_tier)
            else:
                existing_charge_lines = rec.outbound_order_charge_ids.filtered(lambda line: line.is_import_quotation_charge and line.charge_billing_object == "pallet")
            existing_charge_by_quotation_line_id = {line.quotation_line_id.id: line for line in existing_charge_lines}
            quotation_line_ids = set()
            for _, _, charge_values in charge_data["charge_values"]:
                quotation_line_ids.add(charge_values["quotation_line_id"])
                existing_charge_line = existing_charge_by_quotation_line_id.get(charge_values["quotation_line_id"])
                if existing_charge_line:
                    existing_charge_line.write(charge_values)
                else:
                    env_charge.create({**charge_values, "outbound_order_id": rec.id})
            existing_charge_lines.filtered(lambda line: line.quotation_line_id.id not in quotation_line_ids).unlink()
            if charge_scope in ("carton_weight", "pallet"):
                if charge_scope == "carton_weight":
                    remark_markers = ("个箱的毛重和净重均缺失", "Gross and net weight are both missing for cartons", "来源托缺少入库原始产品明细")
                else:
                    remark_markers = ("个托盘的毛重和净重均缺失", "Gross and net weight are both missing for pallets", "没有已验证的出库组托单或工单", "No validated outbound palletization is available for", "来源托缺少入库原始产品明细")
                updated_remarks = [remark for remark in (rec.charge_calculation_remark or "").splitlines() if not any(marker in remark for marker in remark_markers)]
                for remark in (charge_data["remark"] or "").splitlines():
                    if remark not in updated_remarks:
                        updated_remarks.append(remark)
                values["charge_calculation_remark"] = "\n".join(updated_remarks) or False
            elif charge_data["remark"]:
                values["charge_calculation_remark"] = charge_data["remark"]
            if values:
                rec.write(values)

    def apply_outbound_carton_weight_charges(self):
        env_picking = self.env["stock.picking"]
        for rec in self:
            if rec.state != "confirm" or rec.receivable_state == "confirmed" or (rec.statement_period_id and rec.statement_period_id.state != "draft"):
                continue
            outgoing_pickings = env_picking.sudo().search([("outbound_order_id", "=", rec.id), ("picking_type_id.code", "=", "outgoing"), ("state", "!=", "cancel")])
            if not outgoing_pickings:
                continue
            if rec.project.outbound_palletization_enabled:
                if any(picking.state != "done" and picking.outbound_preparation_state != "prepared" for picking in outgoing_pickings):
                    continue
            elif any(picking.state != "done" for picking in outgoing_pickings):
                continue
            rec.apply_outbound_charge_values(rec.prepare_outbound_charge_values(charge_scope="carton_weight"), charge_scope="carton_weight")

    def apply_outbound_picking_charges(self):
        env_picking = self.env["stock.picking"]
        for rec in self:
            if rec.state != "confirm" or rec.receivable_state == "confirmed" or (rec.statement_period_id and rec.statement_period_id.state != "draft"):
                continue
            outgoing_pickings = env_picking.sudo().search([("outbound_order_id", "=", rec.id), ("picking_type_id.code", "=", "outgoing"), ("state", "!=", "cancel")])
            if outgoing_pickings and all(picking.state == "done" for picking in outgoing_pickings):
                rec.apply_outbound_charge_values(rec.prepare_outbound_charge_values(charge_scope="pallet"), charge_scope="pallet")

    def action_add_quotation_charges(self):
        for rec in self:
            if rec.state != "confirm":
                raise ValidationError(_("Only confirmed outbound orders can add quotation charges."))
            if rec.receivable_state == "confirmed":
                raise ValidationError(_("Confirmed receivable charges cannot be changed."))
            if rec.statement_period_id and rec.statement_period_id.state != "draft":
                raise ValidationError(_("Charge lines cannot be changed after the statement period is confirmed."))
        for rec in self:
            rec.apply_outbound_charge_values(rec.prepare_outbound_charge_values())
            rec.apply_outbound_carton_weight_charges()
            rec.apply_outbound_picking_charges()
        return True

    def action_add_charges(self):
        self.action_add_quotation_charges()
        self.action_add_warehouse_operation_charges()
        return True

    def action_add_warehouse_operation_charges(self):
        env_vas_order = self.env["wd.vas.order"]
        for rec in self:
            if rec.state != "confirm":
                raise ValidationError(_("Only confirmed outbound orders can add warehouse operation charges."))
            if rec.receivable_state == "confirmed":
                raise ValidationError(_("Confirmed receivable charges cannot be changed."))
            if rec.statement_period_id and rec.statement_period_id.state != "draft":
                raise ValidationError(_("Charge lines cannot be changed after the statement period is confirmed."))
            vas_order_ids = env_vas_order.sudo().search([("outbound_order_id", "=", rec.id), ("state", "=", "submitted")]).ids
            env_vas_order.browse(vas_order_ids).sync_outbound_warehouse_operation_charges()
        return True

    def action_confirm_receivable(self):
        for rec in self:
            if rec.state == "cancel":
                raise ValidationError(_("Cancelled outbound orders cannot confirm receivable."))
            if rec.receivable_state == "confirmed":
                raise ValidationError(_("Receivable is already confirmed."))
            if not rec.outbound_order_charge_ids:
                raise ValidationError(_("Charge lines are required before confirming receivable."))
            seen_charge_item_ids = set()
            duplicate_charge_item_names = set()
            for charge_line in rec.outbound_order_charge_ids:
                if charge_line.charge_item_id.id in seen_charge_item_ids:
                    duplicate_charge_item_names.add(charge_line.charge_item_id.display_name)
                else:
                    seen_charge_item_ids.add(charge_line.charge_item_id.id)
            if duplicate_charge_item_names:
                raise ValidationError(_("Duplicate charge items are not allowed across outbound and warehouse operation fees: %s") % ", ".join(sorted(duplicate_charge_item_names)))
            if rec.outbound_order_charge_ids.filtered(lambda line: (line.amount or 0.0) <= 0):
                raise ValidationError(_("Each charge line amount must be greater than zero before confirming receivable."))
            rec.write({"receivable_state": "confirmed", "receivable_confirm_user_id": self.env.user.id,
                       "receivable_confirm_time": fields.Datetime.now()})
        return {"type": "ir.actions.client", "tag": "display_notification", "params": {"title": _("Receivable"), "message": _("Receivable confirmed successfully."), "type": "success", "sticky": False, "next": {"type": "ir.actions.client", "tag": "soft_reload"}}}

    def action_unconfirm_receivable(self):
        for rec in self:
            if rec.state == "cancel":
                raise ValidationError(_("Cancelled outbound orders cannot unconfirm receivable."))
            if rec.receivable_state != "confirmed":
                raise ValidationError(_("Receivable is not confirmed."))
            if rec.statement_period_id and rec.statement_period_id.state != "draft":
                raise ValidationError(_("Receivable cannot be unconfirmed after the statement period is confirmed."))
            rec.write({"receivable_state": "draft", "receivable_confirm_user_id": False,
                       "receivable_confirm_time": False})
        return {"type": "ir.actions.client", "tag": "display_notification", "params": {"title": _("Receivable"), "message": _("Receivable unconfirmed successfully."), "type": "success", "sticky": False, "next": {"type": "ir.actions.client", "tag": "soft_reload"}}}

    def action_outbound_remove_from_statement_period(self):
        for rec in self:
            if not rec.statement_period_id:
                continue
            if rec.statement_period_id.state != "draft":
                raise ValidationError(_("Outbound orders cannot be removed after the statement period is confirmed."))
            rec.write({"statement_period_id": False})
        return True


class OutboundOrderPayable(models.Model):
    _name = "world.depot.outbound.order.payable"
    _description = "Outbound Order Payable"
    _rec_name = "name"
    _order = "id desc"

    name = fields.Char(string="Outbound Payable", compute="_compute_name", store=True, index=True, copy=False)
    outbound_order_id = fields.Many2one("world.depot.outbound.order", string="Outbound Order", required=True,
                                        ondelete="cascade", index=True, copy=False)
    waybill_bill_number = fields.Char(related="outbound_order_id.billno", string="Bill of Lading", store=True, readonly=True, index=True)
    project_id = fields.Many2one(related="outbound_order_id.project", string="Project", store=True, readonly=True, index=True)
    eta = fields.Date(string="ETA", index=True, copy=False)
    company_id = fields.Many2one("res.company", string="Company", required=True, default=lambda self: self.env.company,
                                 index=True, copy=False)
    clearance_no = fields.Char(string="Clearance No.", index=True, copy=False)
    vendor_partner_id = fields.Many2one("res.partner", string="Customs Broker",  ondelete="restrict", index=True)
    vendor_invoice_num = fields.Char(string="Vendor Invoice No", index=True, copy=False)
    payable_date = fields.Date(string="Invoice Date", required=True, default=fields.Date.context_today, index=True)
    currency_id = fields.Many2one("res.currency", string="Currency", required=True, index=True,
                                  default=lambda self: self.default_currency_id())
    payment_company_id = fields.Many2one("res.partner", string="Payment Company", default=lambda self: self.env.company.partner_id, index=True)
    receipt_company_id = fields.Many2one("res.partner", string="Receipt Company", index=True)

    amount_total = fields.Monetary(string="Total Amount", currency_field="currency_id", compute="_compute_amount_total",
                                   store=True)
    charge_lines = fields.One2many("world.depot.outbound.order.payable.charge", "payable_id", string="Charge Lines",
                                   copy=False)
    vendor_invoice_attachment_ids = fields.Many2many("ir.attachment",
                                                     "wd_outbound_payable_vendor_invoice_attachment_rel", "payable_id",
                                                     "attachment_id", string="Vendor Invoice Attachments", copy=False)
    vendor_invoice_id = fields.Many2one("account.move", string="Vendor Invoice (Optional)", ondelete="restrict", index=True,
                                        copy=False)
    payment_state = fields.Selection([("draft", "Draft"), ("paying", "Payment Requested"), ("paid", "Paid")],
                                     string="Payment Status", required=True, default="draft", index=True, copy=False)
    apply_user_id = fields.Many2one("res.users", string="Applicant", readonly=True, index=True, copy=False)
    apply_datetime = fields.Datetime(string="Application Time", readonly=True, copy=False)
    bank_proof_attachment_ids = fields.Many2many("ir.attachment", "wd_outbound_payable_bank_proof_attachment_rel",
                                                 "payable_id", "attachment_id", string="Bank Proof Attachments",
                                                 readonly=True, copy=False)
    paid_user_id = fields.Many2one("res.users", string="Payment Confirmed By", readonly=True, index=True, copy=False)
    paid_datetime = fields.Datetime(string="Payment Confirmation Time", readonly=True, copy=False)
    remark = fields.Text(string="Remark")

    @api.model
    def default_currency_id(self):
        # outbound_order_id = self.env.context.get("default_outbound_order_id")
        # if outbound_order_id:
        #     outbound_order = self.env["world.depot.outbound.order"].sudo().browse(outbound_order_id)
        #     if outbound_order.currency_id:
        #         return outbound_order.currency_id.id
        return self.env.company.currency_id.id

    @api.onchange("vendor_partner_id")
    def onchange_vendor_partner_id(self):
        for rec in self:
            if rec.vendor_partner_id:
                rec.receipt_company_id = rec.vendor_partner_id

    @api.depends("outbound_order_id.billno", "vendor_invoice_num")
    def _compute_name(self):
        for rec in self:
            rec.name = " - ".join(value for value in [rec.outbound_order_id.billno, rec.vendor_invoice_num] if value)

    @api.constrains("outbound_order_id", "vendor_invoice_num")
    def check_vendor_invoice_num(self):
        payable_model = self.env["world.depot.outbound.order.payable"]
        for rec in self:
            invoice_num = (rec.vendor_invoice_num or "").strip()
            if not invoice_num or not rec.outbound_order_id:
                continue
            duplicate_count = payable_model.sudo().search_count([
                ("outbound_order_id", "=", rec.outbound_order_id.id),
                ("vendor_invoice_num", "=", invoice_num),
                ("id", "!=", rec.id),
            ])
            if duplicate_count:
                raise ValidationError(_("Vendor invoice number must be unique within the same outbound order."))

    @api.constrains("vendor_invoice_attachment_ids", "amount_total")
    def check_vendor_invoice_attachment(self):
        for rec in self:
            if rec.vendor_invoice_attachment_ids and rec.amount_total <= 0:
                raise ValidationError(
                    _("The total amount must be greater than zero when vendor invoice attachments are provided."))

    @api.depends("charge_lines.amount", "charge_lines.manual_amount_total")
    def _compute_amount_total(self):
        for rec in self:
            rec.amount_total = sum(
                line.manual_amount_total if line.manual_amount_total > 0 else line.amount for line in rec.charge_lines)

    def action_request_payment(self):
        move_model = self.env["account.move"]
        move_model.check_invoice_applicant_permission()
        for rec in self:
            if rec.payment_state != "draft":
                raise ValidationError(_("Only draft outbound payables can request payment."))
            if rec.vendor_invoice_id:
                raise ValidationError(_("This outbound payable is already linked to a vendor bill."))
            if not rec.vendor_invoice_num:
                raise ValidationError(_("Vendor Invoice No is required before requesting payment."))
            if not rec.charge_lines:
                raise ValidationError(_("At least one charge line is required before requesting payment."))
            if not rec.vendor_invoice_attachment_ids:
                raise ValidationError(_("Vendor invoice attachments are required before requesting payment."))
            if not rec.payment_company_id:
                raise ValidationError(_("Payment Company is required before requesting payment."))
            if not rec.receipt_company_id:
                raise ValidationError(_("Receipt Company is required before requesting payment."))
            invalid_charge_lines = rec.charge_lines.filtered(
                lambda line: (line.manual_amount_total if line.manual_amount_total > 0 else line.amount) <= 0)
            if invalid_charge_lines:
                raise ValidationError(_("Each charge line amount must be greater than zero."))
            if rec.charge_lines.filtered(lambda line: line.create_receivable) and rec.outbound_order_id.receivable_state == "confirmed":
                raise ValidationError(_("Confirmed receivable charge lines cannot be changed."))
            existing_item_ids = set(rec.outbound_order_id.outbound_order_charge_ids.mapped("charge_item_id").ids)
            receivable_vals = []
            for line in rec.charge_lines.filtered(lambda line: line.create_receivable):
                if line.charge_item_id.id in existing_item_ids:
                    continue
                quantity = line.quantity
                unit_price = 0.0
                receivable_vals.append((0, 0, {"charge_item_id": line.charge_item_id.id, "quantity": quantity,
                                                "charge_unit_id": line.charge_unit_id.id, "unit_price": unit_price,
                                                "currency_id": rec.currency_id.id, "description": line.remark}))
                existing_item_ids.add(line.charge_item_id.id)
            if receivable_vals:
                rec.outbound_order_id.write({"outbound_order_charge_ids": receivable_vals})
            journal = self.env["account.journal"].sudo().search(
                [("type", "=", "purchase"), ("company_id", "=", rec.company_id.id)], limit=1)
            if not journal:
                raise ValidationError(_("No purchase journal is configured for the current company."))
            env_account = self.env["account.account"]
            expense_account = env_account.sudo().search([
                ("code", "=", "WDP400001"),
                ("account_type", "=", "expense"),
                ("company_ids", "in", rec.env.company.id),
            ], limit=1)
            if not expense_account:
                raise ValidationError(_("Clearance expense account WDA5002 is not configured."))
            invoice_line_vals = []
            for line in rec.charge_lines:
                quantity = 1.0 if line.manual_amount_total > 0 else line.quantity
                unit_price = line.manual_amount_total if line.manual_amount_total > 0 else line.unit_price
                name = _("Outbound Order Bill - %s") % (line.charge_item_id.display_name,)
                invoice_line_vals.append(
                    {"name": name, "charge_item_id": line.charge_item_id.id, "quantity": quantity, "price_unit": unit_price,
                     "account_id": expense_account.id})
            vendor_bill = move_model.create(
                {"move_type": "in_invoice", "partner_id": rec.receipt_company_id.id, "invoice_date": rec.payable_date,
                 "currency_id": rec.currency_id.id, "journal_id": journal.id, "ref": rec.outbound_order_id.billno,
                 "waybill_bill_number": rec.waybill_bill_number, "project_id": rec.project_id.id, "invoice_no": rec.vendor_invoice_num,
                 "eta": rec.eta, "outbound_payable_id": rec.id, "invoice_request_user_id": self.env.user.id,
                 "invoice_line_ids": [(0, 0, line_vals) for line_vals in invoice_line_vals]})
            for attachment in rec.vendor_invoice_attachment_ids:
                attachment.copy({"res_model": "account.move", "res_id": vendor_bill.id})
            vendor_bill.action_post_invoice_request()
            rec.write(
                {"vendor_invoice_id": vendor_bill.id, "payment_state": "paying", "apply_user_id": self.env.user.id,
                 "apply_datetime": fields.Datetime.now()})
        return {"type": "ir.actions.client", "tag": "display_notification",
                "params": {"type": "success", "message": _("Payment request submitted."),
                           "next": {"type": "ir.actions.client", "tag": "soft_reload"}}}

    def action_revoke_payment_request(self):
        self.env["account.move"].check_invoice_applicant_permission()
        for rec in self:
            if rec.payment_state != "paying" or not rec.vendor_invoice_id:
                raise ValidationError(_("Only payment requests with a vendor bill can be revoked."))
            vendor_bill = rec.vendor_invoice_id
            if vendor_bill.payment_state != "not_paid":
                raise ValidationError(_("A vendor bill with payment activity cannot be revoked."))
            vendor_bill.action_cancel_invoice_request()
            rec.write(
                {"vendor_invoice_id": False, "payment_state": "draft", "apply_user_id": False, "apply_datetime": False,
                 "bank_proof_attachment_ids": [(5, 0, 0)], "paid_user_id": False, "paid_datetime": False})
        return {"type": "ir.actions.client", "tag": "display_notification",
                "params": {"type": "success", "message": _("Payment request revoked."),
                           "next": {"type": "ir.actions.client", "tag": "soft_reload"}}}

    def unlink(self):
        for rec in self:
            if rec.payment_state != "draft" or rec.vendor_invoice_id:
                raise ValidationError(_("Only draft outbound payables without a vendor bill can be deleted."))
        return super().unlink()


class OutboundOrderCharge(models.Model):
    _inherit = "world.depot.outbound.order.charge"

    manual_amount_total = fields.Monetary(string="Manual Amount", currency_field="currency_id", default=0.0)
    charge_billing_object = fields.Selection([("fixed", "Fixed Fee"), ("document", "Document"), ("carton", "Carton"), ("pallet", "Pallet"), ("operation_quantity", "Operation Quantity")], string="Billing Object", copy=False)
    quotation_id = fields.Many2one("charge.quotation", string="Quotation", readonly=True, index=True, copy=False, ondelete="restrict")
    quotation_line_id = fields.Many2one("charge.quotation.line", string="Quotation Line", readonly=True, index=True, copy=False, ondelete="set null")
    is_import_quotation_charge = fields.Boolean(string="Imported Quotation Charge", default=False, readonly=True, copy=False, index=True)
    is_warehouse_operation_charge = fields.Boolean(string="Warehouse Operation Charge", default=False, index=True, copy=False)
    vas_order_id = fields.Many2one("wd.vas.order", string="Warehouse Work Order", readonly=True, index=True, copy=False, ondelete="restrict")
    vas_order_line_id = fields.Many2one("wd.vas.order.line", string="Warehouse Work Order Line", readonly=True, index=True, copy=False, ondelete="restrict")

    @api.depends("quantity", "unit_price", "manual_amount_total")
    def _compute_amount(self):
        for rec in self:
            rec.amount = rec.manual_amount_total if rec.manual_amount_total > 0 else (rec.quantity or 0.0) * (rec.unit_price or 0.0)

    @api.model_create_multi
    def create(self, vals_list):
        order_ids = [vals.get("outbound_order_id") for vals in vals_list if vals.get("outbound_order_id")]
        outbound_orders = self.env["world.depot.outbound.order"].browse(order_ids).exists()
        if outbound_orders.filtered(lambda rec: rec.receivable_state == "confirmed"):
            raise ValidationError(_("Confirmed receivable charge lines cannot be changed."))
        if outbound_orders.filtered(lambda rec: rec.statement_period_id and rec.statement_period_id.state != "draft"):
            raise ValidationError(_("Charge lines cannot be changed after the statement period is confirmed."))
        return super().create(vals_list)

    def write(self, vals):
        for rec in self:
            if rec.outbound_order_id.receivable_state == "confirmed":
                raise ValidationError(_("Confirmed receivable charge lines cannot be changed."))
            if rec.outbound_order_id.statement_period_id and rec.outbound_order_id.statement_period_id.state != "draft":
                raise ValidationError(_("Charge lines cannot be changed after the statement period is confirmed."))
        if vals.get("outbound_order_id"):
            outbound_order = self.env["world.depot.outbound.order"].browse(vals["outbound_order_id"]).exists()
            if outbound_order.receivable_state == "confirmed":
                raise ValidationError(_("Confirmed receivable charge lines cannot be changed."))
            if outbound_order.statement_period_id and outbound_order.statement_period_id.state != "draft":
                raise ValidationError(_("Charge lines cannot be changed after the statement period is confirmed."))
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.outbound_order_id.receivable_state == "confirmed":
                raise ValidationError(_("Confirmed receivable charge lines cannot be changed."))
            if rec.outbound_order_id.statement_period_id and rec.outbound_order_id.statement_period_id.state != "draft":
                raise ValidationError(_("Charge lines cannot be changed after the statement period is confirmed."))
        return super().unlink()


class OutboundOrderPayableCharge(models.Model):
    _name = "world.depot.outbound.order.payable.charge"
    _description = "Outbound Order Payable Charge"

    payable_id = fields.Many2one("world.depot.outbound.order.payable", string="Payable", required=True,
                                 ondelete="cascade", index=True, copy=False)
    charge_item_id = fields.Many2one("world.depot.charge.item", string="Charge Item", required=True, index=True,
                                     ondelete="restrict")
    quantity = fields.Float(string="Quantity", required=True, default=1.0)
    charge_unit_id = fields.Many2one("world.depot.charge.unit", string="Unit")
    create_receivable = fields.Boolean(string="Create Receivable", default=False)
    unit_price = fields.Monetary(string="Unit Price", required=True, currency_field="currency_id" ,default=0.0)
    manual_amount_total = fields.Monetary(string="Manual Total Amount", currency_field="currency_id", default=0.0)
    amount = fields.Monetary(string="Amount", currency_field="currency_id", compute="_compute_amount", store=True)
    currency_id = fields.Many2one("res.currency", string="Currency", related="payable_id.currency_id", store=True,
                                  readonly=True, index=True)
    remark = fields.Text(string="Remark")

    @api.depends("quantity", "unit_price")
    def _compute_amount(self):
        for rec in self:
            rec.amount = (rec.quantity or 0.0) * (rec.unit_price or 0.0)
