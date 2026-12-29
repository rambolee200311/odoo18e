# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class BlindStockCount(models.Model):
    _inherit = "blind.stock.count"

    def record_pallet_scan(self, package):
        pallet_model = self.env["blind.stock.count.pallet"]
        result = pallet_model
        for rec in self:
            self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [8343, rec.id])
            active_count = self.sudo().search([("id", "=", rec.id), ("state", "=", "counting")], limit=1)
            if not active_count:
                raise UserError(_("A pallet can only be scanned during an active blind stock count."))
            package = self.env["stock.quant.package"].sudo().browse(package.id)
            if rec.work_package_id.inventory_method == "variance_review":
                self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [8342, package.id])
                package_project = package.blind_stock_count_project_id
                if package_project and package_project != rec.work_package_id.project_id:
                    raise UserError(_("Pallet %s belongs to another project.") % package.display_name)
                foreign_claim = pallet_model.sudo().search([("package_id", "=", package.id), ("blind_stock_count_id.work_package_id.project_id", "!=", False), ("blind_stock_count_id.work_package_id.project_id", "!=", rec.work_package_id.project_id.id)], limit=1)
                if foreign_claim:
                    foreign_project = foreign_claim.blind_stock_count_id.work_package_id.project_id
                    raise UserError(_("Pallet %s is already associated with project %s.") % (package.display_name, foreign_project.display_name))
            pallet = pallet_model.sudo().search([("blind_stock_count_id", "=", rec.id), ("package_id", "=", package.id)], limit=1)
            pallet = pallet_model.browse(pallet.id) if pallet else pallet_model.create({"blind_stock_count_id": rec.id, "package_id": package.id})
            if rec.work_package_id.inventory_method == "variance_review":
                active_pallets = pallet_model.sudo().search([("blind_stock_count_id", "=", rec.id), ("is_scan_active", "=", True)])
                for active_pallet in active_pallets.filtered(lambda active: active.id != pallet.id):
                    pallet_model.browse(active_pallet.id).finish_scan_window()
                pallet.start_scan_window()
            result = pallet
        return result

    def finish_active_pallet_scan(self):
        pallet_model = self.env["blind.stock.count.pallet"]
        for rec in self:
            self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [8343, rec.id])
            active_pallets = pallet_model.sudo().search([("blind_stock_count_id", "=", rec.id), ("is_scan_active", "=", True)])
            for active_pallet in active_pallets:
                pallet_model.browse(active_pallet.id).finish_scan_window()
        return True


class BlindStockCountPallet(models.Model):
    _name = "blind.stock.count.pallet"
    _description = "Blind Stock Count Pallet"
    _rec_name = "package_id"
    _order = "id desc"
    _sql_constraints = [("blind_stock_count_package_unique", "unique(blind_stock_count_id, package_id)", "The pallet can only be recorded once on the same blind stock count.")]

    blind_stock_count_id = fields.Many2one("blind.stock.count", string="Blind Stock Count", required=True, ondelete="cascade", copy=False, index=True)
    location_id = fields.Many2one(related="blind_stock_count_id.location_id", string="Count Location", readonly=True, store=True, index=True)
    state = fields.Selection(related="blind_stock_count_id.state", string="Status", readonly=True, store=True, index=True)
    package_id = fields.Many2one("stock.quant.package", string="Pallet Number", required=True, copy=False, index=True)
    is_scan_active = fields.Boolean(string="Active Pallet Scan", readonly=True, copy=False, index=True)
    snapshot_started_at = fields.Datetime(string="Pallet Snapshot Started At", readonly=True, copy=False, index=True)
    snapshot_ended_at = fields.Datetime(string="Pallet Snapshot Ended At", readonly=True, copy=False, index=True)
    product_lines = fields.One2many("blind.stock.count.line", "blind_stock_count_pallet_id", string="Product Lines", copy=False)
    snapshot_line_ids = fields.One2many("blind.stock.count.pallet.snapshot.line", "blind_stock_count_pallet_id", string="Pallet Inventory Snapshots", copy=False)
    movement_log_ids = fields.One2many("blind.stock.count.pallet.movement.log", "blind_stock_count_pallet_id", string="Pallet Inventory Movements", copy=False)

    @api.constrains("blind_stock_count_id", "package_id")
    def check_package_available_for_blind_stock_count(self):
        pallet_model = self.env["blind.stock.count.pallet"]
        quant_model = self.env["stock.quant"]
        move_line_model = self.env["stock.move.line"]
        for rec in self:
            if not rec.blind_stock_count_id or not rec.package_id:
                continue
            package = rec.package_id.sudo()
            self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [8342, package.id])
            work_package = rec.blind_stock_count_id.work_package_id
            used_pallet_domain = [("package_id", "=", package.id), ("blind_stock_count_id", "!=", rec.blind_stock_count_id.id), ("blind_stock_count_id.state", "in", ["draft", "counting"])] if work_package.inventory_method == "variance_review" else [("package_id", "=", package.id), ("blind_stock_count_id", "!=", rec.blind_stock_count_id.id), ("blind_stock_count_id.state", "!=", "cancel")]
            used_pallet = pallet_model.sudo().search(used_pallet_domain, limit=1)
            if used_pallet:
                message = _("Pallet %s is already recorded on active blind stock count %s.") if work_package.inventory_method == "variance_review" else _("Pallet %s is already recorded on blind stock count %s.")
                raise UserError(message % (package.display_name, used_pallet.blind_stock_count_id.display_name))
            stock_quants = quant_model.sudo().search([("package_id", "=", package.id), ("quantity", "!=", 0)])
            if work_package.inventory_method == "variance_review":
                pallet_project = package.blind_stock_count_project_id
                if pallet_project and pallet_project != work_package.project_id:
                    raise UserError(_("Pallet %s does not belong to the selected project.") % package.display_name)
                foreign_claim = pallet_model.sudo().search([("package_id", "=", package.id), ("blind_stock_count_id.work_package_id.project_id", "!=", False), ("blind_stock_count_id.work_package_id.project_id", "!=", work_package.project_id.id)], limit=1)
                if foreign_claim:
                    foreign_project = foreign_claim.blind_stock_count_id.work_package_id.project_id
                    raise UserError(_("Pallet %s is already associated with project %s.") % (package.display_name, foreign_project.display_name))
                scoped_products = self.env["product.product"].sudo().search([("id", "in", stock_quants.mapped("product_id").ids), ("categ_id", "child_of", work_package.category_id.id)])
                if stock_quants.filtered(lambda quant: quant.product_id not in scoped_products):
                    raise UserError(_("Pallet %s contains stock outside the selected project category.") % package.display_name)
                continue
            stock_quant = stock_quants[:1]
            if stock_quant:
                raise UserError(_("Pallet %s already has stock in %s.") % (package.display_name, stock_quant.location_id.display_name))
            inbound_move_line = move_line_model.sudo().search([("result_package_id", "=", package.id), ("picking_id.picking_type_id.code", "=", "incoming"), ("picking_id.state", "!=", "cancel")], limit=1)
            if inbound_move_line:
                raise UserError(_("Pallet %s was already used by inbound picking %s.") % (package.display_name, inbound_move_line.picking_id.display_name))

    def get_scan_data(self):
        line_model = self.env["blind.stock.count.line"]
        result = []
        for rec in self:
            product_lines = line_model.sudo().search([("blind_stock_count_pallet_id", "=", rec.id)], order="id desc")
            product_summaries = {}
            for line in product_lines:
                product_summary = product_summaries.setdefault(line.product_id.id, {"id": line.product_id.id, "name": line.product_id.display_name, "counted_qty": 0.0})
                product_summary["counted_qty"] += line.counted_qty
            result.append({"id": rec.id, "name": rec.package_id.name, "barcode": rec.package_id.barcode or "", "line_count": len(product_lines), "product_summaries": list(product_summaries.values()), "product_lines": [{"id": line.id, "product_id": line.product_id.id, "name": line.product_id.display_name, "barcode": line.product_barcode or "", "tracking": line.product_tracking, "lot_name": line.lot_name or "", "counted_qty": line.counted_qty} for line in product_lines]})
        return result[0] if len(result) == 1 else result

    def write(self, vals):
        snapshot_fields = {"is_scan_active", "snapshot_started_at", "snapshot_ended_at"}
        if snapshot_fields.intersection(vals) and not self.env.context.get("blind_stock_count_pallet_scan_action"):
            raise UserError(_("Pallet scan snapshots are managed by the scan workflow."))
        for rec in self:
            if "package_id" in vals and rec.package_id and vals["package_id"] != rec.package_id.id and rec.blind_stock_count_id.work_package_id.inventory_method == "variance_review" and not rec.package_id.blind_stock_count_project_id:
                raise UserError(_("The pallet cannot be changed after it has been associated with a variance review project."))
            if rec.state != "counting":
                raise UserError(_("Pallets can only be changed while blind stock counting is active."))
        return super().write(vals)

    def start_scan_window(self):
        snapshot_model = self.env["blind.stock.count.pallet.snapshot.line"]
        movement_model = self.env["blind.stock.count.pallet.movement.log"]
        quant_model = self.env["stock.quant"]
        for rec in self:
            if rec.state != "counting" or rec.blind_stock_count_id.work_package_id.inventory_method != "variance_review":
                continue
            self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [8342, rec.package_id.id])
            if not self.env["blind.stock.count"].sudo().search([("id", "=", rec.blind_stock_count_id.id), ("state", "=", "counting")], limit=1):
                raise UserError(_("A pallet snapshot can only be started during an active blind stock count."))
            rec.check_package_available_for_blind_stock_count()
            snapshot_started_at = fields.Datetime.now()
            old_snapshot_ids = snapshot_model.sudo().search([("blind_stock_count_pallet_id", "=", rec.id)]).ids
            old_movement_ids = movement_model.sudo().search([("blind_stock_count_pallet_id", "=", rec.id)]).ids
            if old_snapshot_ids:
                snapshot_model.browse(old_snapshot_ids).unlink()
            if old_movement_ids:
                movement_model.browse(old_movement_ids).unlink()
            groups = quant_model.sudo()._read_group([("package_id", "=", rec.package_id.id), ("quantity", "!=", 0)], ["product_id", "location_id", "lot_id", "owner_id"], ["quantity:sum"])
            values = [{"blind_stock_count_pallet_id": rec.id, "snapshot_type": "start", "product_id": product.id, "location_id": location.id, "lot_id": lot.id if lot else False, "owner_id": owner.id if owner else False, "quantity": quantity} for product, location, lot, owner, quantity in groups]
            if values:
                snapshot_model.create(values)
            rec.with_context(blind_stock_count_pallet_scan_action=True).write({"is_scan_active": True, "snapshot_started_at": snapshot_started_at, "snapshot_ended_at": False})
        return True

    def finish_scan_window(self):
        snapshot_model = self.env["blind.stock.count.pallet.snapshot.line"]
        quant_model = self.env["stock.quant"]
        for rec in self:
            if not rec.is_scan_active:
                continue
            self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [8342, rec.package_id.id])
            if not self.sudo().search([("id", "=", rec.id), ("is_scan_active", "=", True)], limit=1):
                continue
            snapshot_ended_at = fields.Datetime.now()
            groups = quant_model.sudo()._read_group([("package_id", "=", rec.package_id.id), ("quantity", "!=", 0)], ["product_id", "location_id", "lot_id", "owner_id"], ["quantity:sum"])
            values = [{"blind_stock_count_pallet_id": rec.id, "snapshot_type": "end", "product_id": product.id, "location_id": location.id, "lot_id": lot.id if lot else False, "owner_id": owner.id if owner else False, "quantity": quantity} for product, location, lot, owner, quantity in groups]
            if values:
                snapshot_model.create(values)
            rec.with_context(blind_stock_count_pallet_scan_action=True).write({"is_scan_active": False, "snapshot_ended_at": snapshot_ended_at})
        return True

    def unlink(self):
        for rec in self:
            if rec.blind_stock_count_id.work_package_id.inventory_method == "variance_review" and not rec.package_id.blind_stock_count_project_id:
                raise UserError(_("A projectless pallet recorded in variance review cannot be deleted because this record identifies its project."))
            if rec.state != "counting":
                raise UserError(_("Pallets can only be deleted while blind stock counting is active."))
        return super().unlink()


class BlindStockCountPalletSnapshotLine(models.Model):
    _name = "blind.stock.count.pallet.snapshot.line"
    _description = "Blind Stock Count Pallet Inventory Snapshot Line"
    _order = "id desc"

    blind_stock_count_pallet_id = fields.Many2one("blind.stock.count.pallet", string="Blind Stock Count Pallet", required=True, ondelete="cascade", copy=False, index=True)
    snapshot_type = fields.Selection([("start", "Start"), ("end", "End")], string="Snapshot Type", required=True, readonly=True, copy=False, index=True)
    product_id = fields.Many2one("product.product", string="Product", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    location_id = fields.Many2one("stock.location", string="System Location", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    lot_id = fields.Many2one("stock.lot", string="Lot/Serial Number", readonly=True, copy=False, index=True, ondelete="restrict")
    owner_id = fields.Many2one("res.partner", string="Owner", readonly=True, copy=False, index=True, ondelete="restrict")
    quantity = fields.Float(string="System Quantity", required=True, readonly=True, copy=False)


class BlindStockCountPalletMovementLog(models.Model):
    _name = "blind.stock.count.pallet.movement.log"
    _description = "Blind Stock Count Pallet Inventory Movement Log"
    _order = "id desc"
    _sql_constraints = [("blind_stock_count_pallet_move_direction_unique", "unique(blind_stock_count_pallet_id, stock_move_line_id, direction)", "The stock move line is already recorded for this pallet scan direction.")]

    blind_stock_count_pallet_id = fields.Many2one("blind.stock.count.pallet", string="Blind Stock Count Pallet", required=True, ondelete="cascade", copy=False, index=True)
    stock_move_line_id = fields.Many2one("stock.move.line", string="Stock Move Line", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    movement_phase = fields.Selection([("scan_window", "During Pallet Scan"), ("after_scan", "After Pallet Scan")], string="Movement Phase", required=True, default="scan_window", readonly=True, copy=False, index=True)
    direction = fields.Selection([("in", "Inbound"), ("out", "Outbound")], string="Direction", required=True, readonly=True, copy=False, index=True)
    product_id = fields.Many2one("product.product", string="Product", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    source_location_id = fields.Many2one("stock.location", string="Source Location", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    destination_location_id = fields.Many2one("stock.location", string="Destination Location", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    lot_id = fields.Many2one("stock.lot", string="Lot/Serial Number", readonly=True, copy=False, index=True, ondelete="restrict")
    owner_id = fields.Many2one("res.partner", string="Owner", readonly=True, copy=False, index=True, ondelete="restrict")
    quantity = fields.Float(string="Signed Quantity", required=True, readonly=True, copy=False)
    moved_at = fields.Datetime(string="Moved At", required=True, readonly=True, copy=False, index=True)
