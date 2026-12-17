# -*- coding: utf-8 -*-

from odoo import _, api, fields, models


class StockQuantPackage(models.Model):
    _inherit = "stock.quant.package"

    blind_stock_count_generation_type = fields.Selection([("normal", "Normal"), ("batch_generated", "Batch Generated")], string="Blind Stock Count Generation Type", default="normal", readonly=True, copy=False, index=True)
    blind_stock_count_transport_pallet_batch_id = fields.Many2one("blind.stock.count.transport.pallet.batch", string="Transport Pallet Batch", readonly=True, copy=False, ondelete="restrict", index=True)
    blind_stock_count_project_id = fields.Many2one("project.project", string="Blind Stock Count Project", compute="compute_blind_stock_count_project_id", store=True, readonly=True, copy=False, index=True)

    @api.depends("inbound_order_id.project", "blind_stock_count_transport_pallet_batch_id.project_id")
    def compute_blind_stock_count_project_id(self):
        for rec in self:
            rec.blind_stock_count_project_id = rec.blind_stock_count_transport_pallet_batch_id.project_id or rec.inbound_order_id.project

    def action_open_blind_stock_count_print_pallet_labels(self):
        for rec in self:
            active_domain = rec.env.context.get("active_domain", [])
            break
        else:
            active_domain = self.env.context.get("active_domain", [])
        return {"type": "ir.actions.act_window", "name": _("Print Label Range"), "res_model": "blind.stock.count.print.pallet.labels", "view_mode": "form", "target": "new", "context": {"active_domain": active_domain}}
