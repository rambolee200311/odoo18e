# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class BlindStockCountTransportPalletBatch(models.Model):
    _name = "blind.stock.count.transport.pallet.batch"
    _description = "Blind Stock Count Transport Pallet Batch"
    _order = "id desc"

    name = fields.Char(string="Batch Number", required=True, readonly=True, copy=False, default="New")
    project_id = fields.Many2one("project.project", string="Project", required=True, ondelete="restrict", copy=False, index=True)
    pallet_quantity = fields.Integer(string="Pallet Quantity", required=True, default=1, copy=False)
    state = fields.Selection([("created", "Created"), ("printed", "Printed")], string="Status", required=True, readonly=True, default="created", copy=False, index=True)
    pallet_lines = fields.One2many("stock.quant.package", "blind_stock_count_transport_pallet_batch_id", string="Transport Pallets", readonly=True, copy=False)
    printed_by_id = fields.Many2one("res.users", string="Printed By", readonly=True, copy=False, ondelete="restrict")
    printed_at = fields.Datetime(string="Printed At", readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        sequence_model = self.env["ir.sequence"]
        package_model = self.env["stock.quant.package"]
        for vals in vals_list:
            if vals.get("pallet_quantity", 1) <= 0:
                raise ValidationError(_("Pallet quantity must be greater than zero."))
            if vals.get("name", "New") == "New":
                vals["name"] = sequence_model.next_by_code("blind.stock.count.transport.pallet.batch") or _("New")
        records = super().create(vals_list)
        for rec in records:
            pallet_values = []
            for number in range(rec.pallet_quantity):
                sequence_number = sequence_model.next_by_code("blind.stock.count.transport.pallet")
                if not sequence_number:
                    raise UserError(_("Transport pallet sequence is not configured."))
                pallet_name = "%s-blind-%s-%s" % (rec.project_id.name, fields.Date.context_today(rec).year, sequence_number)
                pallet_values.append({"name": pallet_name, "package_use": "disposable", "blind_stock_count_generation_type": "batch_generated", "blind_stock_count_transport_pallet_batch_id": rec.id})
            package_model.create(pallet_values)
        return records

    def write(self, vals):
        for rec in self:
            if "pallet_quantity" in vals and vals["pallet_quantity"] != rec.pallet_quantity:
                raise UserError(_("Pallet quantity cannot be changed after pallets are generated."))
            if "project_id" in vals and vals["project_id"] != rec.project_id.id:
                raise UserError(_("Project cannot be changed after pallets are generated."))
        return super().write(vals)

    def action_print_transport_pallet_labels(self):
        for rec in self:
            if not rec.pallet_lines:
                raise UserError(_("No transport pallets were generated for this batch."))
            rec.write({"state": "printed", "printed_by_id": self.env.user.id, "printed_at": fields.Datetime.now()})
        return self.env.ref("blind_stock_count.action_report_blind_stock_count_transport_pallet_batch_label").report_action(self)
