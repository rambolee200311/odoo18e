# -*- coding: utf-8 -*-

from odoo import models, _
from odoo.exceptions import UserError


class ReportInboundProductQrLabels(models.AbstractModel):
    _name = "report.stock_barcode_lite.report_inbound_product_qr_labels"
    _description = "Inbound Product QR Labels Report"

    def _get_report_values(self, docids, data=None):
        docs = self.env["world.depot.inbound.order"].sudo().browse(docids).exists()
        for order in docs:
            for pallet in order.inbound_order_product_ids:
                if pallet.pallets <= 0:
                    raise UserError(
                        _("Pallet count must be greater than zero to print product QR labels.")
                    )
                for product_line in pallet.inbound_order_product_pallet_ids:
                    if product_line.quantity <= 0:
                        raise UserError(
                            _("Product quantity per pallet must be greater than zero to print product QR labels.")
                        )

        return {
            "doc_ids": docs.ids,
            "doc_model": "world.depot.inbound.order",
            "docs": docs,
        }
