from odoo import models


class StockPicking(models.Model):
    _inherit = "stock.picking"

    def _get_stock_barcode_data(self):
        data = super()._get_stock_barcode_data()
        is_pytes = bool(self)
        for rec in self:
            if rec.project_id.name != "PYTES":
                is_pytes = False
                break
        data["config"]["pytes_aggregate_serial_skip_enabled"] = is_pytes and self.env["ir.config_parameter"].sudo().get_param(
            "stock_barcode_patch.pytes_aggregate_serial_skip_enabled", "1"
        ) == "1"
        return data
