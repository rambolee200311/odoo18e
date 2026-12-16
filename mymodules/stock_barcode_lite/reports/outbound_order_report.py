# -*- coding: utf-8 -*-
from odoo import models


class ReportOutboundOrderCodeCheck(models.AbstractModel):
    _name = "report.stock_barcode_lite.report_outbound_order_code_check"
    _description = "Outbound Order Report"

    def _get_report_values(self, docids, data=None):
        order_model = self.env["world.depot.outbound.order"]
        picking_model = self.env["stock.picking"]
        move_model = self.env["stock.move"]
        move_line_model = self.env["stock.move.line"]
        location_model = self.env["stock.location"]
        quant_model = self.env["stock.quant"]
        docs = order_model.sudo().browse(docids).exists()
        suggested_locations_by_line = {}

        for rec in docs:
            picking_list = picking_model.sudo().search([
                ("outbound_order_id", "=", rec.id),
                ("picking_type_id.code", "=", "outgoing"),
                ("state", "!=", "cancel"),
            ])
            move_line_list = move_line_model.sudo().search([
                ("move_id", "in", move_model.sudo().search([
                    ("picking_id", "in", picking_list.ids),
                    ("outbound_order_product_id", "!=", False),
                    ("state", "!=", "cancel"),
                ]).ids),
                ("state", "!=", "cancel"),
            ]) if picking_list else move_line_model
            move_line_order_line_ids = set(move_line_list.mapped("move_id.outbound_order_product_id"))
            suggestion_line_list = rec.outbound_order_product_ids.filtered(
                lambda line: line.product_id and line.id not in move_line_order_line_ids
            )
            warehouse = rec.warehouse or rec.pick_type.warehouse_id
            if not suggestion_line_list or not warehouse or not warehouse.view_location_id:
                continue
            location_list = location_model.sudo().search([
                ("id", "child_of", warehouse.view_location_id.id),
                ("usage", "=", "internal"),
            ], order="complete_name, id")
            quant_list = quant_model.sudo().search([
                ("location_id", "in", location_list.ids),
                ("product_id", "in", suggestion_line_list.product_id.ids),
                ("quantity", ">", 0),
            ], order="location_id, product_id, in_date, id")
            available_quantity_by_key = {}
            for quant in quant_list:
                available_quantity = max((quant.quantity or 0.0) - (quant.reserved_quantity or 0.0), 0.0)
                if available_quantity <= 0:
                    continue
                key = (quant.product_id.id, quant.location_id.id)
                available_quantity_by_key[key] = available_quantity_by_key.get(key, 0.0) + available_quantity
            for line in suggestion_line_list:
                remaining_quantity = line.quantity or 0.0
                suggested_location_list = []
                for location in location_list:
                    if len(suggested_location_list) == 2:
                        break
                    key = (line.product_id.id, location.id)
                    available_quantity = available_quantity_by_key.get(key, 0.0)
                    if available_quantity <= 0:
                        continue
                    if remaining_quantity <= 0:
                        suggested_location_list.append({"name": location.complete_name or location.display_name, "quantity": available_quantity, "is_alternative": True})
                        continue
                    suggested_quantity = min(available_quantity, remaining_quantity)
                    available_quantity_by_key[key] -= suggested_quantity
                    remaining_quantity -= suggested_quantity
                    suggested_location_list.append({"name": location.complete_name or location.display_name, "quantity": suggested_quantity})
                if suggested_location_list:
                    suggested_locations_by_line[line.id] = suggested_location_list

        return {
            "doc_ids": docids,
            "doc_model": "world.depot.outbound.order",
            "docs": docs,
            "suggested_locations_by_line": suggested_locations_by_line,
        }
