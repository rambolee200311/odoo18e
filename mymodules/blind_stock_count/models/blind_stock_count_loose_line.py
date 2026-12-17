# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class BlindStockCountLooseLine(models.Model):
    _name = "blind.stock.count.loose.line"
    _description = "Blind Stock Count Loose Product Line"
    _order = "id desc"

    blind_stock_count_id = fields.Many2one("blind.stock.count", string="Blind Stock Count", required=True, ondelete="cascade", copy=False, index=True)
    work_package_id = fields.Many2one(related="blind_stock_count_id.work_package_id", string="Work Package", store=True, readonly=True, index=True)
    location_id = fields.Many2one(related="blind_stock_count_id.location_id", string="Count Location", store=True, readonly=True, index=True)
    product_category_id = fields.Many2one(related="blind_stock_count_id.product_category_id", string="Product Category", readonly=True)
    state = fields.Selection(related="blind_stock_count_id.state", string="Status", store=True, readonly=True, index=True)
    product_id = fields.Many2one("product.product", string="Product", required=True, copy=False, index=True)
    product_barcode = fields.Char(related="product_id.barcode", string="Product Barcode", readonly=True)
    product_tracking = fields.Selection(related="product_id.tracking", string="Tracking", store=True, readonly=True, index=True)
    lot_name = fields.Char(string="Lot / Serial Number", copy=False, index=True)
    matched_lot_id = fields.Many2one("stock.lot", string="Matched Serial Number", compute="compute_matched_lot_id", store=True, readonly=True, copy=False, index=True, compute_sudo=True)
    counted_qty = fields.Float(string="Counted Quantity", required=True, default=1.0, copy=False)
    counted_by_id = fields.Many2one("res.users", string="Counted By", required=True, default=lambda self: self.env.user.id, readonly=True, copy=False, index=True)
    counted_at = fields.Datetime(string="Counted At", required=True, default=fields.Datetime.now, readonly=True, copy=False, index=True)
    note = fields.Char(string="Notes", copy=False)

    def init(self):
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS blind_stock_count_loose_line_lot_product_active_unique
            ON blind_stock_count_loose_line (blind_stock_count_id, product_id, lot_name)
            WHERE lot_name IS NOT NULL AND product_tracking = 'lot' AND (state IS NULL OR state != 'cancel')
        """)
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS blind_stock_count_loose_line_manual_product_active_unique
            ON blind_stock_count_loose_line (blind_stock_count_id, product_id)
            WHERE lot_name IS NULL AND (state IS NULL OR state != 'cancel')
        """)

    @api.depends("product_id", "product_id.tracking", "lot_name", "blind_stock_count_id.location_id")
    def compute_matched_lot_id(self):
        quant_model = self.env["stock.quant"]
        for rec in self:
            rec.matched_lot_id = False
            if rec.product_id.tracking == "none" or not rec.lot_name or not rec.location_id:
                continue
            quant = quant_model.sudo().search([("product_id", "=", rec.product_id.id), ("lot_id.name", "=", rec.lot_name), ("location_id", "=", rec.location_id.id), ("location_id.usage", "=", "internal"), ("quantity", ">", 0)], limit=1)
            rec.matched_lot_id = quant.lot_id

    @api.model_create_multi
    def create(self, vals_list):
        count_model = self.env["blind.stock.count"]
        product_model = self.env["product.product"]
        pallet_line_model = self.env["blind.stock.count.line"]
        serial_keys = set()
        for vals in vals_list:
            vals["lot_name"] = (vals.get("lot_name") or "").strip() or False
            count = count_model.sudo().search([("id", "=", vals.get("blind_stock_count_id")), ("state", "=", "counting")], limit=1)
            product = product_model.sudo().search([("id", "=", vals.get("product_id"))], limit=1)
            if not count or not product:
                raise UserError(_("An active blind stock count and product are required."))
            if count.work_package_id.comparison_dimension != "product":
                raise UserError(_("Product total lines can only be recorded for a By Product Total work package."))
            count.check_product_for_count(product)
            if product.tracking != "none" and not vals["lot_name"]:
                raise UserError(_("A lot or serial number is required for this product."))
            if product.tracking == "none":
                vals["lot_name"] = False
                if self.sudo().search([("blind_stock_count_id", "=", count.id), ("product_id", "=", product.id), ("lot_name", "=", False), ("state", "!=", "cancel")], limit=1):
                    raise UserError(_("This non-tracked product is already recorded in the product total. Update its quantity instead."))
            if product.tracking == "serial":
                serial_key = (count.work_package_id.id, product.id, vals["lot_name"])
                if serial_key in serial_keys:
                    raise UserError(_("The same serial number cannot be recorded twice in the same work package."))
                serial_keys.add(serial_key)
                recount_source_ids = []
                recount_source = count.recounted_from_id
                while recount_source:
                    recount_source_ids.append(recount_source.id)
                    recount_source = recount_source.recounted_from_id
                lock_key = "%s:%s:%s" % (count.work_package_id.id, product.id, vals["lot_name"])
                self.env.cr.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [lock_key])
                domain = [("work_package_id", "=", count.work_package_id.id), ("product_id", "=", product.id), ("lot_name", "=", vals["lot_name"]), ("product_tracking", "=", "serial"), ("state", "!=", "cancel"), ("blind_stock_count_id", "not in", recount_source_ids)]
                if self.sudo().search(domain, limit=1) or pallet_line_model.sudo().search(domain, limit=1):
                    raise UserError(_("Serial number %s is already recorded in this work package.") % vals["lot_name"])
        return super().create(vals_list)

    @api.constrains("product_id", "lot_name", "counted_qty")
    def check_line_values(self):
        for rec in self:
            rec.blind_stock_count_id.check_product_for_count(rec.product_id)
            if rec.counted_qty <= 0:
                raise ValidationError(_("The counted quantity must be greater than zero."))
            if rec.product_id.tracking != "none" and not rec.lot_name:
                raise ValidationError(_("A lot or serial number is required for this product."))
            if rec.product_id.tracking == "serial" and rec.counted_qty != 1:
                raise ValidationError(_("A serial-numbered product must have a counted quantity of 1 per line."))
            if rec.product_id.tracking == "none" and rec.lot_name:
                raise ValidationError(_("A non-tracked product cannot have a lot or serial number."))

    def write(self, vals):
        if {"blind_stock_count_id", "product_id", "matched_lot_id"}.intersection(vals):
            raise UserError(_("The product total line product and matched lot are managed automatically."))
        for rec in self:
            if rec.state != "counting":
                raise UserError(_("Product total lines can only be changed while blind stock counting is active."))
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.state != "counting":
                raise UserError(_("Product total lines can only be deleted while blind stock counting is active."))
        return super().unlink()
