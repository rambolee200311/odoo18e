# -*- coding: utf-8 -*-

from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools.float_utils import float_compare


class BlindStockCount(models.Model):
    _inherit = "blind.stock.count"

    snapshot_started_at = fields.Datetime(string="Snapshot Started At", readonly=True, copy=False, index=True)
    completed_at = fields.Datetime(string="Completed At", readonly=True, copy=False, index=True)
    completed_by_id = fields.Many2one("res.users", string="Completed By", readonly=True, copy=False, index=True, ondelete="restrict")
    inventory_method = fields.Selection(related="work_package_id.inventory_method", string="Inventory Method", store=True, readonly=True, index=True)
    comparison_dimension = fields.Selection(related="work_package_id.comparison_dimension", string="Comparison Dimension", store=True, readonly=True, index=True)
    snapshot_line_ids = fields.One2many("blind.stock.count.snapshot", "blind_stock_count_id", string="Inventory Snapshots", copy=False)
    movement_log_ids = fields.One2many("blind.stock.count.movement.log", "blind_stock_count_id", string="Inventory Movement Logs", copy=False)
    loose_line_ids = fields.One2many("blind.stock.count.loose.line", "blind_stock_count_id", string="Product Total Lines", copy=False)
    variance_review_id = fields.Many2one("blind.stock.count.variance.review", string="Variance Review", readonly=True, copy=False, index=True, ondelete="set null")

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        for rec in records.filtered(lambda record: record.state == "counting" and record.work_package_id.inventory_method == "variance_review"):
            rec.action_create_variance_snapshot()
        return records

    def action_start_counting(self):
        result = super().action_start_counting()
        for rec in self.filtered(lambda record: record.work_package_id.inventory_method == "variance_review"):
            rec.action_create_variance_snapshot()
        return result

    def action_done(self, confirm_empty=False):
        count_line_model = self.env["blind.stock.count.line"]
        loose_line_model = self.env["blind.stock.count.loose.line"]
        for rec in self:
            has_counted_lines = count_line_model.sudo().search_count([("blind_stock_count_id", "=", rec.id)]) or loose_line_model.sudo().search_count([("blind_stock_count_id", "=", rec.id)])
            if rec.work_package_id.inventory_method == "variance_review" and rec.comparison_dimension == "pallet" and not has_counted_lines:
                if not confirm_empty:
                    raise UserError(_("Confirm that this location was fully checked and is empty before completing the count."))
                rec.with_context(blind_stock_count_empty_confirmation_action=True).write({"is_empty_location_confirmed": True})
            rec.finish_active_pallet_scan()
        result = super().action_done()
        for rec in self:
            rec.with_context(blind_stock_count_variance_completion_action=True).write({"completed_at": fields.Datetime.now(), "completed_by_id": self.env.user.id})
        return result

    def action_cancel(self):
        for rec in self:
            rec.finish_active_pallet_scan()
        return super().action_cancel()

    def action_return_to_counting(self):
        for rec in self:
            if rec.work_package_id.inventory_method != "variance_review" or not rec.variance_review_id:
                continue
            review = rec.variance_review_id
            if review.state == "approved":
                raise UserError(_("An approved variance review cannot be returned to counting."))
            if review.state == "rejected":
                raise UserError(_("A rejected variance review must continue through its recount."))
            if review.state == "pending_review":
                review.write({"state": "cancel", "reviewed_by_id": self.env.user.id, "reviewed_at": fields.Datetime.now()})
            rec.with_context(blind_stock_count_variance_review_action=True).write({"variance_review_id": False})
            if rec.is_empty_location_confirmed:
                rec.with_context(blind_stock_count_empty_confirmation_action=True).write({"is_empty_location_confirmed": False})
            if rec.work_package_id.state == "review":
                rec.work_package_id.with_context(blind_stock_count_work_package_action=True).write({"state": "in_progress"})
        return super().action_return_to_counting()

    def action_create_variance_snapshot(self):
        snapshot_model = self.env["blind.stock.count.snapshot"]
        quant_model = self.env["stock.quant"]
        for rec in self:
            if rec.work_package_id.inventory_method != "variance_review" or rec.snapshot_line_ids:
                continue
            self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [8341, rec.location_id.id])
            domain = [("location_id", "=", rec.location_id.id), ("quantity", "!=", 0), ("product_id.categ_id", "child_of", rec.product_category_id.id)]
            groups = quant_model.sudo()._read_group(domain, ["product_id", "location_id", "lot_id", "package_id", "owner_id"], ["quantity:sum"])
            values = []
            for product, location, lot, package, owner, quantity in groups:
                values.append({"blind_stock_count_id": rec.id, "product_id": product.id, "location_id": location.id, "lot_id": lot.id, "package_id": package.id, "owner_id": owner.id, "quantity": quantity})
            if values:
                snapshot_model.create(values)
            rec.with_context(blind_stock_count_variance_snapshot_action=True).write({"snapshot_started_at": fields.Datetime.now()})
        return True


class BlindStockCountWorkPackage(models.Model):
    _inherit = "blind.stock.count.work.package"

    def action_submit_variance_review(self):
        review_model = self.env["blind.stock.count.variance.review"]
        if not (self.env.user.has_group("blind_stock_count.group_blind_stock_count_administrator") or self.env.user.has_group("base.group_system")):
            raise UserError(_("Only a warehouse manager or system administrator can submit variance review."))
        for rec in self:
            if rec.inventory_method != "variance_review" or rec.state != "in_progress":
                raise UserError(_("Only an in-progress Variance Review work package can be submitted."))
            if rec.count_lines.filtered(lambda count: count.state in ("draft", "counting")):
                raise UserError(_("Complete or cancel every active blind stock count before submitting variance review."))
            effective_counts = rec.count_lines.filtered(lambda count: count.state == "done" and not count.is_replaced)
            if not effective_counts:
                raise UserError(_("Complete at least one blind stock count before submitting variance review."))
            active_review = review_model.sudo().search([("work_package_id", "=", rec.id), ("state", "=", "pending_review")], limit=1)
            if active_review:
                raise UserError(_("Variance review %s is already pending.") % active_review.name)
            if rec.comparison_dimension == "pallet":
                review = review_model.create({"work_package_id": rec.id, "blind_stock_count_id": effective_counts[:1].id, "blind_stock_count_ids": [(6, 0, effective_counts.ids)]})
                review.action_generate_variance_lines()
                for count in effective_counts:
                    count.with_context(blind_stock_count_variance_review_action=True).write({"variance_review_id": review.id})
                rec.with_context(blind_stock_count_work_package_action=True).write({"state": "review"})
                continue
            counts_to_review = effective_counts.filtered(lambda count: not count.variance_review_id or count.variance_review_id.state in ("cancel", "rejected"))
            if not counts_to_review:
                raise UserError(_("There are no blind stock counts requiring a new variance review."))
            for count in counts_to_review:
                review = review_model.create({"work_package_id": rec.id, "blind_stock_count_id": count.id, "blind_stock_count_ids": [(6, 0, [count.id])]})
                review.action_generate_variance_lines()
                count.with_context(blind_stock_count_variance_review_action=True).write({"variance_review_id": review.id})
            rec.with_context(blind_stock_count_work_package_action=True).write({"state": "review"})
        return True

    def action_open_variance_review_list(self):
        for rec in self:
            return {"type": "ir.actions.act_window", "name": _("Variance Reviews"), "res_model": "blind.stock.count.variance.review", "view_mode": "list,form", "domain": [("work_package_id", "=", rec.id)], "context": {"create": False}, "target": "current"}


class BlindStockCountSnapshot(models.Model):
    _name = "blind.stock.count.snapshot"
    _description = "Blind Stock Count Inventory Snapshot"
    _order = "id desc"

    blind_stock_count_id = fields.Many2one("blind.stock.count", string="Blind Stock Count", required=True, ondelete="cascade", copy=False, index=True)
    work_package_id = fields.Many2one(related="blind_stock_count_id.work_package_id", string="Work Package", store=True, readonly=True, index=True)
    product_id = fields.Many2one("product.product", string="Product", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    location_id = fields.Many2one("stock.location", string="Location", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    lot_id = fields.Many2one("stock.lot", string="Lot/Serial Number", readonly=True, copy=False, index=True, ondelete="restrict")
    package_id = fields.Many2one("stock.quant.package", string="Pallet", readonly=True, copy=False, index=True, ondelete="restrict")
    owner_id = fields.Many2one("res.partner", string="Owner", readonly=True, copy=False, index=True, ondelete="restrict")
    quantity = fields.Float(string="Snapshot Quantity", required=True, readonly=True, copy=False)


class BlindStockCountMovementLog(models.Model):
    _name = "blind.stock.count.movement.log"
    _description = "Blind Stock Count Inventory Movement Log"
    _order = "id desc"
    _sql_constraints = [("blind_stock_count_move_direction_unique", "unique(blind_stock_count_id, stock_move_line_id, direction)", "The stock move line is already recorded for this blind stock count.")]

    blind_stock_count_id = fields.Many2one("blind.stock.count", string="Blind Stock Count", required=True, ondelete="cascade", copy=False, index=True)
    work_package_id = fields.Many2one(related="blind_stock_count_id.work_package_id", string="Work Package", store=True, readonly=True, index=True)
    stock_move_line_id = fields.Many2one("stock.move.line", string="Stock Move Line", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    direction = fields.Selection([("in", "Inbound"), ("out", "Outbound")], string="Direction", required=True, readonly=True, copy=False, index=True)
    product_id = fields.Many2one("product.product", string="Product", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    location_id = fields.Many2one("stock.location", string="Location", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    lot_id = fields.Many2one("stock.lot", string="Lot/Serial Number", readonly=True, copy=False, index=True, ondelete="restrict")
    package_id = fields.Many2one("stock.quant.package", string="Pallet", readonly=True, copy=False, index=True, ondelete="restrict")
    owner_id = fields.Many2one("res.partner", string="Owner", readonly=True, copy=False, index=True, ondelete="restrict")
    quantity = fields.Float(string="Signed Quantity", required=True, readonly=True, copy=False)
    moved_at = fields.Datetime(string="Moved At", required=True, readonly=True, copy=False, index=True)


class BlindStockCountVarianceReview(models.Model):
    _name = "blind.stock.count.variance.review"
    _inherit = ["mail.thread"]
    _description = "Blind Stock Count Variance Review"
    _order = "id desc"

    name = fields.Char(string="Variance Review Number", required=True, readonly=True, copy=False, index=True, default=lambda self: self.env["ir.sequence"].next_by_code("blind.stock.count.variance.review") or _("New"), tracking=True)
    work_package_id = fields.Many2one("blind.stock.count.work.package", string="Work Package", required=True, readonly=True, copy=False, index=True, ondelete="restrict", tracking=True)
    blind_stock_count_id = fields.Many2one("blind.stock.count", string="Primary Blind Stock Count", readonly=True, copy=False, index=True, ondelete="restrict", tracking=True)
    blind_stock_count_ids = fields.Many2many("blind.stock.count", "blind_stock_count_variance_review_count_rel", "variance_review_id", "blind_stock_count_id", string="Blind Stock Counts", readonly=True, copy=False)
    recount_count_id = fields.Many2one("blind.stock.count", string="Location to Recount", copy=False, index=True, ondelete="restrict")
    project_id = fields.Many2one(related="work_package_id.project_id", string="Project", store=True, readonly=True, index=True)
    location_id = fields.Many2one(related="blind_stock_count_id.location_id", string="Location", store=True, readonly=True, index=True)
    comparison_dimension = fields.Selection(related="work_package_id.comparison_dimension", string="Comparison Dimension", store=True, readonly=True, index=True)
    state = fields.Selection([("pending_review", "Pending Review"), ("approved", "Approved"), ("rejected", "Rejected"), ("cancel", "Cancelled")], string="Status", required=True, default="pending_review", readonly=True, copy=False, index=True, tracking=True)
    submitted_by_id = fields.Many2one("res.users", string="Submitted By", required=True, default=lambda self: self.env.user, readonly=True, copy=False, index=True, ondelete="restrict")
    submitted_at = fields.Datetime(string="Submitted At", required=True, default=fields.Datetime.now, readonly=True, copy=False, index=True)
    reviewed_by_id = fields.Many2one("res.users", string="Reviewed By", readonly=True, copy=False, index=True, ondelete="restrict", tracking=True)
    reviewed_at = fields.Datetime(string="Reviewed At", readonly=True, copy=False, index=True, tracking=True)
    review_note = fields.Text(string="Review Note", copy=False, tracking=True)
    line_ids = fields.One2many("blind.stock.count.variance.line", "variance_review_id", string="Variance Lines", copy=False)
    allocation_ids = fields.One2many("blind.stock.count.variance.allocation", "variance_review_id", string="Adjustment Allocations", copy=False)
    adjustment_ids = fields.One2many("blind.stock.count.variance.adjustment", "variance_review_id", string="Inventory Adjustments", copy=False)

    @api.constrains("work_package_id", "blind_stock_count_id", "blind_stock_count_ids")
    def check_count_matches_work_package(self):
        for rec in self:
            counts = rec.blind_stock_count_ids | rec.blind_stock_count_id
            if counts.filtered(lambda count: count.work_package_id != rec.work_package_id):
                raise ValidationError(_("The blind stock count must belong to the selected work package."))

    def check_reviewer_access(self):
        if not (self.env.user.has_group("blind_stock_count.group_blind_stock_count_administrator") or self.env.user.has_group("base.group_system")):
            raise UserError(_("Only a warehouse manager or system administrator can review variances."))

    def action_generate_variance_lines(self):
        line_model = self.env["blind.stock.count.variance.line"]
        count_line_model = self.env["blind.stock.count.line"]
        loose_line_model = self.env["blind.stock.count.loose.line"]
        for rec in self:
            if rec.line_ids:
                continue
            if rec.comparison_dimension == "pallet" and rec.blind_stock_count_ids:
                counts = rec.blind_stock_count_ids.filtered(lambda count: count.state == "done" and not count.is_replaced)
                count_location_ids = set(counts.mapped("location_id").ids)
                system_values = defaultdict(lambda: {"snapshot": 0.0, "movement": 0.0, "movement_in": 0.0, "movement_out": 0.0, "count_id": False})
                counted_values = defaultdict(lambda: {"quantity": 0.0, "observed": 0.0, "post_count_movement": 0.0, "post_count_in": 0.0, "post_count_out": 0.0, "count_id": False})
                pallet_trace_values = defaultdict(lambda: {"scan_start": 0.0, "scan_end": 0.0, "scan_in": 0.0, "scan_out": 0.0, "after_scan_in": 0.0, "after_scan_out": 0.0, "scan_started_at": False, "scan_ended_at": False, "count_id": False})
                source_values = defaultdict(lambda: {"quantity": 0.0, "count_id": False})
                lot_ids = {}
                counted_line_keys = set()
                snapshots = self.env["blind.stock.count.snapshot"].sudo().search([("blind_stock_count_id", "in", counts.ids)])
                movements = self.env["blind.stock.count.movement.log"].sudo().search([("blind_stock_count_id", "in", counts.ids)])
                for snapshot in snapshots:
                    key = (snapshot.product_id.id, snapshot.lot_id.name if snapshot.lot_id else False, snapshot.location_id.id, snapshot.package_id.id)
                    system_values[key]["snapshot"] += snapshot.quantity
                    system_values[key]["count_id"] = snapshot.blind_stock_count_id.id
                    if snapshot.lot_id:
                        lot_ids[(snapshot.product_id.id, snapshot.lot_id.name)] = snapshot.lot_id.id
                for movement in movements:
                    key = (movement.product_id.id, movement.lot_id.name if movement.lot_id else False, movement.location_id.id, movement.package_id.id)
                    system_values[key]["movement"] += movement.quantity
                    system_values[key]["movement_in"] += movement.quantity if movement.direction == "in" else 0.0
                    system_values[key]["movement_out"] += -movement.quantity if movement.direction == "out" else 0.0
                    system_values[key]["count_id"] = movement.blind_stock_count_id.id
                    if movement.lot_id:
                        lot_ids[(movement.product_id.id, movement.lot_id.name)] = movement.lot_id.id
                count_lines = count_line_model.sudo().search([("blind_stock_count_id", "in", counts.ids)])
                for count_line in count_lines:
                    key = (count_line.product_id.id, count_line.lot_name or False, count_line.location_id.id, count_line.blind_stock_count_pallet_id.package_id.id)
                    counted_line_keys.add(key)
                    counted_values[key]["quantity"] += count_line.counted_qty
                    counted_values[key]["observed"] += count_line.counted_qty
                    counted_values[key]["count_id"] = count_line.blind_stock_count_id.id
                    if count_line.matched_lot_id:
                        lot_ids[(count_line.product_id.id, count_line.lot_name)] = count_line.matched_lot_id.id
                    later_movements = movements.filtered(lambda movement: movement.blind_stock_count_id == count_line.blind_stock_count_id and movement.product_id == count_line.product_id and (movement.lot_id.name if movement.lot_id else False) == (count_line.lot_name or False) and movement.location_id == count_line.location_id and movement.package_id == count_line.blind_stock_count_pallet_id.package_id and movement.moved_at > (count_line.counted_at or count_line.create_date))
                    post_count_movement = sum(later_movements.mapped("quantity"))
                    counted_values[key]["quantity"] += post_count_movement
                    counted_values[key]["post_count_movement"] += post_count_movement
                    counted_values[key]["post_count_in"] += sum(later_movements.filtered(lambda movement: movement.direction == "in").mapped("quantity"))
                    counted_values[key]["post_count_out"] += -sum(later_movements.filtered(lambda movement: movement.direction == "out").mapped("quantity"))
                for key, system_value in system_values.items():
                    if key in counted_line_keys or not system_value["count_id"]:
                        continue
                    count = counts.filtered(lambda item: item.id == system_value["count_id"])[:1]
                    if not count:
                        continue
                    product_id, lot_name, location_id, package_id = key
                    later_movements = movements.filtered(lambda movement: movement.blind_stock_count_id == count and movement.product_id.id == product_id and (movement.lot_id.name if movement.lot_id else False) == lot_name and movement.location_id.id == location_id and movement.package_id.id == package_id and movement.moved_at > (count.completed_at or count.create_date))
                    post_count_movement = sum(later_movements.mapped("quantity"))
                    counted_values[key].update({"quantity": post_count_movement, "post_count_movement": post_count_movement, "post_count_in": sum(later_movements.filtered(lambda movement: movement.direction == "in").mapped("quantity")), "post_count_out": -sum(later_movements.filtered(lambda movement: movement.direction == "out").mapped("quantity")), "count_id": count.id})
                pallet_model = self.env["blind.stock.count.pallet"]
                pallet_lines = pallet_model.sudo().search([("blind_stock_count_id", "in", counts.ids)])
                snapshot_line_model = self.env["blind.stock.count.pallet.snapshot.line"]
                pallet_snapshots = snapshot_line_model.sudo().search([("blind_stock_count_pallet_id", "in", pallet_lines.ids)])
                pallet_movements = self.env["blind.stock.count.pallet.movement.log"].sudo().search([("blind_stock_count_pallet_id", "in", pallet_lines.ids)])
                for snapshot in pallet_snapshots:
                    key = (snapshot.product_id.id, snapshot.lot_id.name if snapshot.lot_id else False, snapshot.location_id.id, snapshot.blind_stock_count_pallet_id.package_id.id)
                    pallet_trace_values[key]["scan_start" if snapshot.snapshot_type == "start" else "scan_end"] += snapshot.quantity
                    pallet_trace_values[key]["count_id"] = snapshot.blind_stock_count_pallet_id.blind_stock_count_id.id
                    pallet_trace_values[key]["scan_started_at" if snapshot.snapshot_type == "start" else "scan_ended_at"] = snapshot.blind_stock_count_pallet_id.snapshot_started_at if snapshot.snapshot_type == "start" else snapshot.blind_stock_count_pallet_id.snapshot_ended_at
                    if snapshot.lot_id:
                        lot_ids[(snapshot.product_id.id, snapshot.lot_id.name)] = snapshot.lot_id.id
                for movement in pallet_movements:
                    location = movement.source_location_id if movement.direction == "out" else movement.destination_location_id
                    key = (movement.product_id.id, movement.lot_id.name if movement.lot_id else False, location.id, movement.blind_stock_count_pallet_id.package_id.id)
                    trace_prefix = "scan" if movement.movement_phase == "scan_window" else "after_scan"
                    trace_direction = "in" if movement.direction == "in" else "out"
                    pallet_trace_values[key]["%s_%s" % (trace_prefix, trace_direction)] += movement.quantity if movement.direction == "in" else -movement.quantity
                    pallet_trace_values[key]["count_id"] = movement.blind_stock_count_pallet_id.blind_stock_count_id.id
                    if movement.lot_id:
                        lot_ids[(movement.product_id.id, movement.lot_id.name)] = movement.lot_id.id
                product_lot_keys = {(key[0], key[1]) for key in set(system_values) | set(counted_values) | set(pallet_trace_values)}
                source_quants = self.env["stock.quant"].sudo()._read_group([("product_id", "in", list({key[0] for key in product_lot_keys})), ("location_id.usage", "=", "internal"), ("quantity", ">", 0)], ["product_id", "location_id", "lot_id", "package_id", "owner_id"], ["quantity:sum", "reserved_quantity:sum"]) if product_lot_keys else []
                package_ids = [package.id for product, location, lot, package, owner, quantity, reserved_quantity in source_quants if package]
                claim_lines = pallet_model.sudo().search([("package_id", "in", package_ids), ("blind_stock_count_id.work_package_id.project_id", "!=", False)], order="id desc")
                claimed_projects_by_package = {}
                for claim_line in claim_lines:
                    claimed_projects_by_package.setdefault(claim_line.package_id.id, set()).add(claim_line.blind_stock_count_id.work_package_id.project_id.id)
                source_location_ids = {}
                for product, location, lot, package, owner, quantity, reserved_quantity in source_quants:
                    lot_name = lot.name if lot else False
                    key = (product.id, lot_name, location.id, package.id)
                    claimed_project_ids = claimed_projects_by_package.get(package.id, set()) if package else set()
                    if (product.id, lot_name) in product_lot_keys and (not package or (not package.blind_stock_count_project_id or package.blind_stock_count_project_id == rec.project_id) and not any(project_id != rec.project_id.id for project_id in claimed_project_ids)):
                        source_values[key]["quantity"] += max(quantity - reserved_quantity, 0.0)
                        source_location_ids[key] = location.id
                        if lot:
                            lot_ids[(product.id, lot_name)] = lot.id
                keys = set(system_values) | set(counted_values) | set(source_values) | set(pallet_trace_values)
                values = []
                for key in keys:
                    product_id, lot_name, location_id, package_id = key
                    system_value = system_values[key]
                    counted_value = counted_values[key]
                    source_value = source_values[key]
                    pallet_trace = pallet_trace_values[key]
                    is_count_location = location_id in count_location_ids
                    values.append({"variance_review_id": rec.id, "blind_stock_count_id": counted_value["count_id"] or system_value["count_id"] or pallet_trace["count_id"], "count_location_id": location_id, "current_stock_location_id": source_location_ids.get(key, False), "is_count_location": is_count_location, "product_id": product_id, "lot_id": lot_ids.get((product_id, lot_name)), "lot_name": lot_name, "package_id": package_id, "snapshot_quantity": system_value["snapshot"] if is_count_location else 0.0, "movement_quantity": system_value["movement"] if is_count_location else 0.0, "movement_in_quantity": system_value["movement_in"] if is_count_location else 0.0, "movement_out_quantity": system_value["movement_out"] if is_count_location else 0.0, "system_quantity": system_value["snapshot"] + system_value["movement"] if is_count_location else 0.0, "observed_quantity": counted_value["observed"] if is_count_location else 0.0, "post_count_movement_quantity": counted_value["post_count_movement"] if is_count_location else 0.0, "post_count_in_quantity": counted_value["post_count_in"] if is_count_location else 0.0, "post_count_out_quantity": counted_value["post_count_out"] if is_count_location else 0.0, "counted_quantity": counted_value["quantity"] if is_count_location else 0.0, "source_quantity": source_value["quantity"], "pallet_scan_started_at": pallet_trace["scan_started_at"], "pallet_scan_ended_at": pallet_trace["scan_ended_at"], "pallet_scan_start_quantity": pallet_trace["scan_start"], "pallet_scan_end_quantity": pallet_trace["scan_end"], "pallet_scan_in_quantity": pallet_trace["scan_in"], "pallet_scan_out_quantity": pallet_trace["scan_out"], "pallet_after_scan_in_quantity": pallet_trace["after_scan_in"], "pallet_after_scan_out_quantity": pallet_trace["after_scan_out"]})
                lines = line_model.create(values) if values else line_model
                for line in lines.filtered(lambda item: item.is_count_location and item.counted_quantity > item.system_quantity and item.package_id):
                    source_lines = lines.filtered(lambda item: item.product_id == line.product_id and item.lot_name == line.lot_name and item.package_id == line.package_id and item.current_stock_location_id != line.count_location_id and item.source_quantity > 0)
                    if len(source_lines) == 1:
                        source_line = source_lines[:1]
                        transfer_quantity = min(line.counted_quantity - line.system_quantity, source_line.source_quantity)
                        line.write({"source_line_id": source_line.id, "transfer_quantity": transfer_quantity})
                continue
            quantities = defaultdict(lambda: {"snapshot": 0.0, "movement": 0.0, "counted": 0.0})
            lot_ids = {}
            for snapshot in rec.blind_stock_count_id.snapshot_line_ids:
                lot_name = snapshot.lot_id.name if snapshot.lot_id else False
                key = (snapshot.product_id.id, lot_name, snapshot.package_id.id if rec.comparison_dimension == "pallet" else False)
                quantities[key]["snapshot"] += snapshot.quantity
                if snapshot.lot_id:
                    lot_ids[(snapshot.product_id.id, lot_name)] = snapshot.lot_id.id
            for movement in rec.blind_stock_count_id.movement_log_ids:
                lot_name = movement.lot_id.name if movement.lot_id else False
                key = (movement.product_id.id, lot_name, movement.package_id.id if rec.comparison_dimension == "pallet" else False)
                quantities[key]["movement"] += movement.quantity
                if movement.lot_id:
                    lot_ids[(movement.product_id.id, lot_name)] = movement.lot_id.id
            for count_line in count_line_model.sudo().search([("blind_stock_count_id", "=", rec.blind_stock_count_id.id)]):
                key = (count_line.product_id.id, count_line.lot_name or False, count_line.blind_stock_count_pallet_id.package_id.id if rec.comparison_dimension == "pallet" else False)
                quantities[key]["counted"] += count_line.counted_qty
                if count_line.matched_lot_id:
                    lot_ids[(count_line.product_id.id, count_line.lot_name)] = count_line.matched_lot_id.id
            for loose_line in loose_line_model.sudo().search([("blind_stock_count_id", "=", rec.blind_stock_count_id.id)]):
                key = (loose_line.product_id.id, loose_line.lot_name or False, False)
                quantities[key]["counted"] += loose_line.counted_qty
                if loose_line.matched_lot_id:
                    lot_ids[(loose_line.product_id.id, loose_line.lot_name)] = loose_line.matched_lot_id.id
            values = []
            for key, quantity_values in quantities.items():
                product_id, lot_name, package_id = key
                values.append({"variance_review_id": rec.id, "blind_stock_count_id": rec.blind_stock_count_id.id, "count_location_id": rec.location_id.id, "current_stock_location_id": rec.location_id.id, "is_count_location": True, "product_id": product_id, "lot_id": lot_ids.get((product_id, lot_name)), "lot_name": lot_name, "package_id": package_id, "snapshot_quantity": quantity_values["snapshot"], "movement_quantity": quantity_values["movement"], "system_quantity": quantity_values["snapshot"] + quantity_values["movement"], "counted_quantity": quantity_values["counted"]})
            if values:
                line_model.create(values)
        return True

    def action_refresh_variance_balances(self):
        snapshot_model = self.env["blind.stock.count.snapshot"]
        movement_model = self.env["blind.stock.count.movement.log"]
        count_line_model = self.env["blind.stock.count.line"]
        pallet_model = self.env["blind.stock.count.pallet"]
        pallet_snapshot_model = self.env["blind.stock.count.pallet.snapshot.line"]
        pallet_movement_model = self.env["blind.stock.count.pallet.movement.log"]
        quant_model = self.env["stock.quant"]
        line_model = self.env["blind.stock.count.variance.line"]
        for rec in self:
            rec.check_reviewer_access()
            if rec.state != "pending_review" or rec.comparison_dimension != "pallet" or not rec.blind_stock_count_ids:
                raise UserError(_("Only a pending pallet variance review can refresh its balances."))
            counts = rec.blind_stock_count_ids.filtered(lambda count: count.state == "done" and not count.is_replaced)
            count_location_ids = set(counts.mapped("location_id").ids)
            snapshots = snapshot_model.sudo().search([("blind_stock_count_id", "in", counts.ids)])
            movements = movement_model.sudo().search([("blind_stock_count_id", "in", counts.ids)])
            count_lines = count_line_model.sudo().search([("blind_stock_count_id", "in", counts.ids)])
            count_pallets = pallet_model.sudo().search([("blind_stock_count_id", "in", counts.ids)])
            pallet_snapshots = pallet_snapshot_model.sudo().search([("blind_stock_count_pallet_id", "in", count_pallets.ids)])
            pallet_movements = pallet_movement_model.sudo().search([("blind_stock_count_pallet_id", "in", count_pallets.ids)])
            system_values = defaultdict(lambda: {"snapshot": 0.0, "movement": 0.0, "movement_in": 0.0, "movement_out": 0.0})
            counted_values = defaultdict(lambda: {"observed": 0.0, "post_count_movement": 0.0, "post_count_in": 0.0, "post_count_out": 0.0})
            pallet_values = defaultdict(lambda: {"scan_start": 0.0, "scan_end": 0.0, "scan_in": 0.0, "scan_out": 0.0, "after_scan_in": 0.0, "after_scan_out": 0.0, "scan_started_at": False, "scan_ended_at": False})
            movement_by_key = defaultdict(list)
            count_id_by_key = {}
            lot_ids = {}
            counted_line_keys = set()
            for snapshot in snapshots:
                key = (snapshot.product_id.id, snapshot.lot_id.name if snapshot.lot_id else False, snapshot.location_id.id, snapshot.package_id.id)
                system_values[key]["snapshot"] += snapshot.quantity
                count_id_by_key[key] = snapshot.blind_stock_count_id.id
                if snapshot.lot_id:
                    lot_ids[(snapshot.product_id.id, snapshot.lot_id.name)] = snapshot.lot_id.id
            for movement in movements:
                key = (movement.product_id.id, movement.lot_id.name if movement.lot_id else False, movement.location_id.id, movement.package_id.id)
                system_values[key]["movement"] += movement.quantity
                system_values[key]["movement_in"] += movement.quantity if movement.direction == "in" else 0.0
                system_values[key]["movement_out"] += -movement.quantity if movement.direction == "out" else 0.0
                movement_by_key[key].append(movement)
                count_id_by_key[key] = movement.blind_stock_count_id.id
                if movement.lot_id:
                    lot_ids[(movement.product_id.id, movement.lot_id.name)] = movement.lot_id.id
            for count_line in count_lines:
                key = (count_line.product_id.id, count_line.lot_name or False, count_line.location_id.id, count_line.blind_stock_count_pallet_id.package_id.id)
                counted_line_keys.add(key)
                counted_values[key]["observed"] += count_line.counted_qty
                count_id_by_key[key] = count_line.blind_stock_count_id.id
                if count_line.matched_lot_id:
                    lot_ids[(count_line.product_id.id, count_line.lot_name)] = count_line.matched_lot_id.id
                for movement in movement_by_key[key]:
                    if movement.blind_stock_count_id == count_line.blind_stock_count_id and movement.moved_at > (count_line.counted_at or count_line.create_date):
                        counted_values[key]["post_count_movement"] += movement.quantity
                        counted_values[key]["post_count_in"] += movement.quantity if movement.direction == "in" else 0.0
                        counted_values[key]["post_count_out"] += -movement.quantity if movement.direction == "out" else 0.0
            for key in set(system_values) - counted_line_keys:
                count = counts.filtered(lambda item: item.id == count_id_by_key.get(key))[:1]
                if not count:
                    continue
                for movement in movement_by_key[key]:
                    if movement.blind_stock_count_id == count and movement.moved_at > (count.completed_at or count.create_date):
                        counted_values[key]["post_count_movement"] += movement.quantity
                        counted_values[key]["post_count_in"] += movement.quantity if movement.direction == "in" else 0.0
                        counted_values[key]["post_count_out"] += -movement.quantity if movement.direction == "out" else 0.0
            for snapshot in pallet_snapshots:
                key = (snapshot.product_id.id, snapshot.lot_id.name if snapshot.lot_id else False, snapshot.location_id.id, snapshot.blind_stock_count_pallet_id.package_id.id)
                pallet_values[key]["scan_start" if snapshot.snapshot_type == "start" else "scan_end"] += snapshot.quantity
                pallet_values[key]["scan_started_at" if snapshot.snapshot_type == "start" else "scan_ended_at"] = snapshot.blind_stock_count_pallet_id.snapshot_started_at if snapshot.snapshot_type == "start" else snapshot.blind_stock_count_pallet_id.snapshot_ended_at
                count_id_by_key[key] = snapshot.blind_stock_count_pallet_id.blind_stock_count_id.id
                if snapshot.lot_id:
                    lot_ids[(snapshot.product_id.id, snapshot.lot_id.name)] = snapshot.lot_id.id
            for movement in pallet_movements:
                location = movement.source_location_id if movement.direction == "out" else movement.destination_location_id
                key = (movement.product_id.id, movement.lot_id.name if movement.lot_id else False, location.id, movement.blind_stock_count_pallet_id.package_id.id)
                trace_prefix = "scan" if movement.movement_phase == "scan_window" else "after_scan"
                trace_direction = "in" if movement.direction == "in" else "out"
                pallet_values[key]["%s_%s" % (trace_prefix, trace_direction)] += movement.quantity if movement.direction == "in" else -movement.quantity
                count_id_by_key[key] = movement.blind_stock_count_pallet_id.blind_stock_count_id.id
                if movement.lot_id:
                    lot_ids[(movement.product_id.id, movement.lot_id.name)] = movement.lot_id.id
            existing_lines = rec.line_ids
            existing_by_key = {(line.product_id.id, line.lot_name or False, line.count_location_id.id, line.package_id.id): line for line in existing_lines}
            keys = set(system_values) | set(counted_values) | set(pallet_values) | set(existing_by_key)
            product_lot_keys = {(key[0], key[1]) for key in keys}
            source_values = defaultdict(float)
            source_location_ids = {}
            source_quants = quant_model.sudo()._read_group([("product_id", "in", list({key[0] for key in product_lot_keys})), ("location_id.usage", "=", "internal"), ("quantity", ">", 0)], ["product_id", "location_id", "lot_id", "package_id", "owner_id"], ["quantity:sum", "reserved_quantity:sum"]) if product_lot_keys else []
            package_ids = [package.id for product, location, lot, package, owner, quantity, reserved_quantity in source_quants if package]
            claim_lines = self.env["blind.stock.count.pallet"].sudo().search([("package_id", "in", package_ids), ("blind_stock_count_id.work_package_id.project_id", "!=", False)], order="id desc")
            claimed_projects_by_package = {}
            for claim_line in claim_lines:
                claimed_projects_by_package.setdefault(claim_line.package_id.id, set()).add(claim_line.blind_stock_count_id.work_package_id.project_id.id)
            for product, location, lot, package, owner, quantity, reserved_quantity in source_quants:
                lot_name = lot.name if lot else False
                key = (product.id, lot_name, location.id, package.id)
                claimed_project_ids = claimed_projects_by_package.get(package.id, set()) if package else set()
                if (product.id, lot_name) in product_lot_keys and (not package or (not package.blind_stock_count_project_id or package.blind_stock_count_project_id == rec.project_id) and not any(project_id != rec.project_id.id for project_id in claimed_project_ids)):
                    source_values[key] += max(quantity - reserved_quantity, 0.0)
                    source_location_ids[key] = location.id
                    if lot:
                        lot_ids[(product.id, lot_name)] = lot.id
            keys.update(source_values)
            create_values = []
            for key in keys:
                product_id, lot_name, location_id, package_id = key
                existing_line = existing_by_key.get(key)
                system_value = system_values[key]
                counted_value = counted_values[key]
                pallet_value = pallet_values[key]
                is_count_location = location_id in count_location_ids
                current_location_id = source_location_ids.get(key, False)
                values = {"blind_stock_count_id": count_id_by_key.get(key) or (existing_line.blind_stock_count_id.id if existing_line else counts[:1].id), "count_location_id": location_id, "current_stock_location_id": current_location_id, "is_count_location": is_count_location, "product_id": product_id, "lot_id": lot_ids.get((product_id, lot_name)), "lot_name": lot_name, "package_id": package_id, "snapshot_quantity": system_value["snapshot"] if is_count_location else 0.0, "movement_quantity": system_value["movement"] if is_count_location else 0.0, "movement_in_quantity": system_value["movement_in"] if is_count_location else 0.0, "movement_out_quantity": system_value["movement_out"] if is_count_location else 0.0, "system_quantity": system_value["snapshot"] + system_value["movement"] if is_count_location else 0.0, "observed_quantity": counted_value["observed"] if is_count_location else 0.0, "post_count_movement_quantity": counted_value["post_count_movement"] if is_count_location else 0.0, "post_count_in_quantity": counted_value["post_count_in"] if is_count_location else 0.0, "post_count_out_quantity": counted_value["post_count_out"] if is_count_location else 0.0, "counted_quantity": counted_value["observed"] + counted_value["post_count_movement"] if is_count_location else 0.0, "source_quantity": source_values[key], "pallet_scan_started_at": pallet_value["scan_started_at"], "pallet_scan_ended_at": pallet_value["scan_ended_at"], "pallet_scan_start_quantity": pallet_value["scan_start"], "pallet_scan_end_quantity": pallet_value["scan_end"], "pallet_scan_in_quantity": pallet_value["scan_in"], "pallet_scan_out_quantity": pallet_value["scan_out"], "pallet_after_scan_in_quantity": pallet_value["after_scan_in"], "pallet_after_scan_out_quantity": pallet_value["after_scan_out"]}
                if existing_line:
                    existing_line.with_context(blind_stock_count_variance_refresh_action=True).write(values)
                else:
                    create_values.append(dict(values, variance_review_id=rec.id))
            if create_values:
                line_model.create(create_values)
                rec.invalidate_recordset(["line_ids"])
            for line in rec.line_ids.filtered(lambda item: item.is_count_location and item.source_line_id):
                source_line = line.source_line_id
                remaining_difference = max(line.counted_quantity - line.system_quantity, 0.0)
                if source_line.current_stock_location_id == line.count_location_id and source_line.package_id == line.package_id or not remaining_difference or source_line.transfer_available_quantity <= 0:
                    line.write({"source_line_id": False, "transfer_quantity": 0.0})
                elif line.transfer_quantity > min(remaining_difference, source_line.transfer_available_quantity):
                    line.write({"transfer_quantity": min(remaining_difference, source_line.transfer_available_quantity)})
        return True

    def get_line_final_quantity(self, line):
        if line.resolution == "keep_count":
            return line.counted_quantity
        if line.resolution == "manual_adjust":
            return line.adjusted_quantity
        return line.system_quantity

    def post_inventory_adjustment(self, variance_line, package, quantity, allocation=False, location=False):
        quant_model = self.env["stock.quant"]
        adjustment_model = self.env["blind.stock.count.variance.adjustment"]
        lot_model = self.env["stock.lot"]
        for rec in self:
            if float_compare(quantity, 0.0, precision_rounding=variance_line.product_id.uom_id.rounding) == 0:
                continue
            destination_location = location or rec.location_id
            lot = variance_line.lot_id
            if variance_line.lot_name and not lot:
                lot = lot_model.sudo().search([("product_id", "=", variance_line.product_id.id), ("name", "=", variance_line.lot_name)], limit=1)
                if not lot:
                    lot = lot_model.create({"name": variance_line.lot_name, "product_id": variance_line.product_id.id})
            domain = [("product_id", "=", variance_line.product_id.id), ("location_id", "=", destination_location.id), ("lot_id", "=", lot.id), ("package_id", "=", package.id), ("company_id", "=", destination_location.company_id.id or self.env.company.id)]
            quants = quant_model.sudo().search(domain, order="id")
            current_quantity = sum(quants.mapped("quantity"))
            target_quantity = current_quantity + quantity
            if float_compare(target_quantity, 0.0, precision_rounding=variance_line.product_id.uom_id.rounding) < 0:
                raise UserError(_("Inventory adjustment would make product %s negative in the selected pallet or product total.") % variance_line.product_id.display_name)
            adjustment = adjustment_model.create({"operation_type": "inventory_adjustment", "variance_review_id": rec.id, "variance_line_id": variance_line.id, "allocation_id": allocation.id if allocation else False, "product_id": variance_line.product_id.id, "location_id": destination_location.id, "lot_id": lot.id, "package_id": package.id, "quantity": quantity, "target_quantity": target_quantity})
            if float_compare(quantity, 0.0, precision_rounding=variance_line.product_id.uom_id.rounding) > 0:
                quant = quants[:1]
                target = (quant.quantity if quant else 0.0) + quantity
                quant_model.with_context(inventory_mode=True, set_inventory_quantity_auto_apply=True, blind_stock_count_variance_adjustment_id=adjustment.id).create({"product_id": variance_line.product_id.id, "location_id": destination_location.id, "lot_id": lot.id, "package_id": package.id, "owner_id": quant.owner_id.id if quant else False, "inventory_quantity_auto_apply": target})
            else:
                remaining_quantity = -quantity
                for quant in quants.filtered(lambda current: current.quantity > 0):
                    adjustment_quantity = min(quant.quantity, remaining_quantity)
                    if not adjustment_quantity:
                        continue
                    quant_model.with_context(inventory_mode=True, set_inventory_quantity_auto_apply=True, blind_stock_count_variance_adjustment_id=adjustment.id).create({"product_id": variance_line.product_id.id, "location_id": destination_location.id, "lot_id": lot.id, "package_id": package.id, "owner_id": quant.owner_id.id, "inventory_quantity_auto_apply": quant.quantity - adjustment_quantity})
                    remaining_quantity -= adjustment_quantity
                    if float_compare(remaining_quantity, 0.0, precision_rounding=variance_line.product_id.uom_id.rounding) <= 0:
                        break
        return True

    def post_internal_transfer(self, variance_line, quantity):
        quant_model = self.env["stock.quant"]
        picking_model = self.env["stock.picking"]
        move_model = self.env["stock.move"]
        adjustment_model = self.env["blind.stock.count.variance.adjustment"]
        for rec in self:
            source_line = variance_line.source_line_id
            source_location = source_line.current_stock_location_id
            destination_location = variance_line.count_location_id
            source_package = source_line.package_id
            destination_package = variance_line.package_id
            if not source_location or not destination_location or (source_location == destination_location and source_package == destination_package):
                raise UserError(_("Select a different source location or pallet for an internal transfer."))
            rounding = variance_line.product_id.uom_id.rounding
            if float_compare(quantity, 0.0, precision_rounding=rounding) <= 0:
                continue
            company = source_location.company_id or source_location.warehouse_id.company_id or destination_location.company_id or destination_location.warehouse_id.company_id or self.env.company
            if source_location.company_id and destination_location.company_id and source_location.company_id != destination_location.company_id:
                raise UserError(_("Variance transfers cannot cross companies."))
            for location_id in sorted({source_location.id, destination_location.id}):
                self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [8341, location_id])
            for package_id in sorted({package.id for package in (source_package, destination_package) if package}):
                self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [8342, package_id])
            lot = variance_line.lot_id
            if variance_line.lot_name and not lot:
                lot = self.env["stock.lot"].sudo().search([("product_id", "=", variance_line.product_id.id), ("name", "=", variance_line.lot_name)], limit=1)
            source_quants = quant_model.sudo().search([("product_id", "=", variance_line.product_id.id), ("location_id", "=", source_location.id), ("lot_id", "=", lot.id), ("package_id", "=", source_package.id), ("company_id", "=", company.id), ("quantity", ">", 0)], order="id")
            available_quantity = sum(max(quant.quantity - quant.reserved_quantity, 0.0) for quant in source_quants)
            if float_compare(available_quantity, quantity, precision_rounding=rounding) < 0:
                raise UserError(_("The confirmed source pallet no longer has enough available stock. Refresh the review and confirm the source again."))
            picking_type = source_location.warehouse_id.int_type_id
            if not picking_type or picking_type.code != "internal" or picking_type.company_id != company:
                picking_type = self.env["stock.picking.type"].sudo().search([("code", "=", "internal"), ("company_id", "=", company.id)], order="sequence, id", limit=1)
            if not picking_type:
                raise UserError(_("No internal transfer operation type is configured for the source company."))
            adjustment = adjustment_model.create({"operation_type": "internal_transfer", "variance_review_id": rec.id, "variance_line_id": variance_line.id, "product_id": variance_line.product_id.id, "source_location_id": source_location.id, "source_package_id": source_package.id, "location_id": destination_location.id, "lot_id": lot.id, "package_id": destination_package.id, "quantity": quantity, "target_quantity": sum(quant_model.sudo().search([("product_id", "=", variance_line.product_id.id), ("location_id", "=", destination_location.id), ("lot_id", "=", lot.id), ("package_id", "=", destination_package.id), ("company_id", "=", company.id)]).mapped("quantity")) + quantity})
            picking = picking_model.with_company(company).create({"picking_type_id": picking_type.id, "company_id": company.id, "location_id": source_location.id, "location_dest_id": destination_location.id, "origin": rec.name})
            remaining_quantity = quantity
            for source_quant in source_quants:
                available = max(source_quant.quantity - source_quant.reserved_quantity, 0.0)
                allocated_quantity = min(available, remaining_quantity)
                if float_compare(allocated_quantity, 0.0, precision_rounding=rounding) <= 0:
                    continue
                move = move_model.with_company(company).with_context(blind_stock_count_variance_adjustment_id=adjustment.id).create({"name": variance_line.product_id.display_name, "product_id": variance_line.product_id.id, "product_uom": variance_line.product_id.uom_id.id, "product_uom_qty": allocated_quantity, "picking_id": picking.id, "picking_type_id": picking_type.id, "company_id": company.id, "location_id": source_location.id, "location_dest_id": destination_location.id})
                move._action_confirm()
                source_key = (variance_line.product_id.id, source_location.id, lot.id or False, source_package.id or False, source_quant.owner_id.id or False)
                quant_cache = defaultdict(lambda: quant_model)
                quant_cache[source_key] = source_quant
                if lot:
                    quant_cache[(variance_line.product_id.id, source_location.id, False, source_package.id or False, source_quant.owner_id.id or False)] = quant_model
                reserved_quantity = move.with_context(quants_cache=quant_cache)._update_reserved_quantity(allocated_quantity, source_location, lot_id=lot, package_id=source_package, owner_id=source_quant.owner_id, strict=True)
                if float_compare(reserved_quantity, allocated_quantity, precision_rounding=rounding):
                    raise UserError(_("The source stock changed while preparing the variance transfer."))
                move.move_line_ids.write({"result_package_id": destination_package.id, "picked": True})
                remaining_quantity -= allocated_quantity
                if float_compare(remaining_quantity, 0.0, precision_rounding=rounding) <= 0:
                    break
            if float_compare(remaining_quantity, 0.0, precision_rounding=rounding) > 0:
                raise UserError(_("The source stock changed while preparing the variance transfer."))
            picking.with_company(company).with_context(skip_backorder=True).button_validate()
            if picking.state != "done":
                raise UserError(_("The internal variance transfer did not complete."))
            adjustment.write({"stock_picking_id": picking.id})
        return True

    def action_bulk_set_resolution(self):
        resolution = self.env.context.get("bulk_resolution")
        if resolution not in ("keep_system", "keep_count"):
            raise UserError(_("Choose either Keep System or Keep Count for the bulk resolution."))
        for rec in self:
            rec.check_reviewer_access()
            if rec.state != "pending_review":
                raise UserError(_("Resolutions can only be updated while review is pending."))
            variance_lines = rec.line_ids.filtered(lambda line: float_compare(line.difference_quantity, 0.0, precision_rounding=line.product_id.uom_id.rounding) != 0)
            variance_lines.write({"resolution": resolution})
        return True

    def action_open_count_detail_lines(self):
        for rec in self:
            group_by = "product_id" if rec.comparison_dimension == "pallet" else "package_id"
            return {
                "type": "ir.actions.act_window", "name": _("Difference Lines"), "res_model": "blind.stock.count.variance.line", "view_mode": "list",
                "domain": [("variance_review_id", "=", rec.id)], "context": {"create": False, "delete": False, "group_by": group_by}, "target": "current",
            }
        return False

    def action_approve(self):
        for rec in self:
            rec.check_reviewer_access()
            if rec.state != "pending_review":
                raise UserError(_("Only pending variance reviews can be approved."))
            if rec.comparison_dimension == "pallet" and rec.blind_stock_count_ids:
                rec.action_refresh_variance_balances()
                pallet_lines = rec.line_ids.filtered("is_count_location")
                transfer_lines = rec.line_ids.filtered(lambda line: line.transfer_quantity > 0)
                source_package_ids = transfer_lines.mapped("source_line_id.package_id").ids
                claim_lines = self.env["blind.stock.count.pallet"].sudo().search([("package_id", "in", source_package_ids), ("blind_stock_count_id.work_package_id.project_id", "!=", False)], order="id desc")
                claimed_projects_by_package = {}
                for claim_line in claim_lines:
                    claimed_projects_by_package.setdefault(claim_line.package_id.id, set()).add(claim_line.blind_stock_count_id.work_package_id.project_id.id)
                transfer_totals = defaultdict(float)
                for line in transfer_lines:
                    rounding = line.product_id.uom_id.rounding
                    if line.resolution != "keep_count" or not line.source_line_id:
                        raise UserError(_("Select Keep Count and a confirmed source for every internal transfer."))
                    if float_compare(line.counted_quantity - line.system_quantity, line.transfer_quantity, precision_rounding=rounding) < 0:
                        raise UserError(_("The transfer quantity cannot exceed the product difference on the destination line."))
                    source_package = line.source_line_id.package_id
                    claimed_project_ids = claimed_projects_by_package.get(source_package.id, set()) if source_package else set()
                    source_project_mismatch = source_package and ((source_package.blind_stock_count_project_id and source_package.blind_stock_count_project_id != rec.project_id) or any(project_id != rec.project_id.id for project_id in claimed_project_ids))
                    if line.source_line_id.variance_review_id != rec or line.source_line_id.product_id != line.product_id or line.source_line_id.lot_name != line.lot_name or source_project_mismatch:
                        raise UserError(_("The source line must match the destination product and lot/serial number."))
                    if line.source_line_id.is_count_location and line.source_line_id.resolution != "keep_count":
                        raise UserError(_("Select Keep Count on the counted source line before transferring its stock."))
                    transfer_totals[line.source_line_id.id] += line.transfer_quantity
                for source_line_id, transfer_quantity in transfer_totals.items():
                    source_line = rec.line_ids.browse(source_line_id)
                    if float_compare(transfer_quantity, source_line.transfer_available_quantity, precision_rounding=source_line.product_id.uom_id.rounding) > 0:
                        raise UserError(_("The selected source pallet does not have enough uncounted stock for the requested transfers."))
                for line in transfer_lines:
                    rec.post_internal_transfer(line, line.transfer_quantity)
                quant_model = self.env["stock.quant"]
                for line in pallet_lines:
                    rounding = line.product_id.uom_id.rounding
                    if float_compare(line.difference_quantity, 0.0, precision_rounding=rounding) and not line.resolution:
                        raise UserError(_("Select a resolution for every product, location, or pallet difference."))
                    if line.resolution == "manual_adjust" and not line.reason:
                        raise UserError(_("Enter a reason for every manual adjustment."))
                    if line.resolution == "manual_adjust" and line.adjusted_quantity < 0:
                        raise UserError(_("The manually adjusted quantity cannot be negative."))
                    if line.resolution == "keep_count" and float_compare(line.difference_quantity, 0.0, precision_rounding=rounding) > 0 and line.source_candidate_line_ids and (not line.source_line_id or float_compare(line.transfer_quantity, line.difference_quantity, precision_rounding=rounding) < 0) and not line.reason:
                        raise UserError(_("Select a source for the full increase, or explain why the remaining quantity is new stock."))
                    if line.source_line_id and line.resolution == "keep_count" and float_compare(line.difference_quantity, 0.0, precision_rounding=rounding) > 0 and float_compare(line.transfer_quantity, 0.0, precision_rounding=rounding) <= 0:
                        raise UserError(_("Enter the quantity to transfer from the confirmed source."))
                    if line.resolution == "keep_system":
                        continue
                    if line.resolution not in ("keep_count", "manual_adjust"):
                        continue
                    target_quantity = line.counted_quantity if line.resolution == "keep_count" else line.adjusted_quantity
                    lot = line.lot_id or self.env["stock.lot"].sudo().search([("product_id", "=", line.product_id.id), ("name", "=", line.lot_name)], limit=1) if line.lot_name else line.lot_id
                    quants = quant_model.sudo().search([("product_id", "=", line.product_id.id), ("location_id", "=", line.count_location_id.id), ("lot_id", "=", lot.id), ("package_id", "=", line.package_id.id), ("company_id", "=", line.count_location_id.company_id.id or self.env.company.id)])
                    current_quantity = sum(quants.mapped("quantity"))
                    quantity = target_quantity - current_quantity
                    if float_compare(quantity, 0.0, precision_rounding=rounding):
                        rec.post_inventory_adjustment(line, line.package_id, quantity, location=line.count_location_id)
                rec.write({"state": "approved", "reviewed_by_id": self.env.user.id, "reviewed_at": fields.Datetime.now()})
                rec.work_package_id.with_context(blind_stock_count_work_package_action=True).write({"state": "done"})
                continue
            for line in rec.line_ids:
                rounding = line.product_id.uom_id.rounding
                difference = rec.get_line_final_quantity(line) - line.system_quantity
                if float_compare(line.difference_quantity, 0.0, precision_rounding=rounding) and not line.resolution:
                    raise UserError(_("Select a resolution for every variance line with a difference."))
                if line.resolution == "manual_adjust" and not line.reason:
                    raise UserError(_("Enter a reason for every manual adjustment."))
                if rec.comparison_dimension == "product" and float_compare(difference, 0.0, precision_rounding=rounding):
                    allocated_quantity = sum(line.allocation_ids.mapped("quantity"))
                    if float_compare(allocated_quantity, difference, precision_rounding=rounding):
                        raise UserError(_("The allocation total must equal the approved adjustment for product %s.") % line.product_id.display_name)
                    for allocation in line.allocation_ids:
                        rec.post_inventory_adjustment(line, allocation.package_id, allocation.quantity, allocation)
                elif rec.comparison_dimension == "pallet" and float_compare(difference, 0.0, precision_rounding=rounding):
                    rec.post_inventory_adjustment(line, line.package_id, difference)
            rec.write({"state": "approved", "reviewed_by_id": self.env.user.id, "reviewed_at": fields.Datetime.now()})
            pending_review = self.env["blind.stock.count.variance.review"].sudo().search([("work_package_id", "=", rec.work_package_id.id), ("state", "=", "pending_review")], limit=1)
            outstanding_count = rec.work_package_id.count_lines.filtered(lambda count: not count.is_replaced and (count.state in ("draft", "counting") or (count.state == "done" and count.variance_review_id.state != "approved")))
            if not pending_review and not outstanding_count:
                rec.work_package_id.with_context(blind_stock_count_work_package_action=True).write({"state": "done"})
        return True

    def action_reject(self):
        count_model = self.env["blind.stock.count"]
        for rec in self:
            rec.check_reviewer_access()
            if rec.state != "pending_review":
                raise UserError(_("Only pending variance reviews can be rejected."))
            if not rec.review_note:
                raise UserError(_("Enter a review note before rejecting a variance review."))
            recount_source = rec.recount_count_id if rec.comparison_dimension == "pallet" and rec.blind_stock_count_ids else rec.blind_stock_count_id
            if not recount_source:
                raise UserError(_("Select the blind stock count location that must be recounted."))
            if rec.comparison_dimension == "pallet" and rec.blind_stock_count_ids and (recount_source not in rec.blind_stock_count_ids or recount_source.state != "done" or recount_source.is_replaced):
                raise UserError(_("Choose an effective completed blind stock count from this variance review."))
            rec.write({"state": "rejected", "reviewed_by_id": self.env.user.id, "reviewed_at": fields.Datetime.now()})
            rec.work_package_id.with_context(blind_stock_count_work_package_action=True).write({"state": "in_progress"})
            recount = count_model.create({"work_package_id": rec.work_package_id.id, "location_id": recount_source.location_id.id, "recounted_from_id": recount_source.id})
            return {"type": "ir.actions.act_window", "name": _("Blind Stock Count"), "res_model": "blind.stock.count", "view_mode": "form", "res_id": recount.id, "target": "current"}


class BlindStockCountVarianceLine(models.Model):
    _name = "blind.stock.count.variance.line"
    _description = "Blind Stock Count Variance Line"
    _order = "id desc"

    variance_review_id = fields.Many2one("blind.stock.count.variance.review", string="Variance Review", required=True, ondelete="cascade", copy=False, index=True)
    location_id = fields.Many2one(related="variance_review_id.location_id", string="Location", store=True, readonly=True, index=True)
    count_location_id = fields.Many2one("stock.location", string="System / Count Location", readonly=True, copy=False, index=True, ondelete="restrict")
    current_stock_location_id = fields.Many2one("stock.location", string="Current Stock Location", readonly=True, copy=False, index=True, ondelete="restrict")
    blind_stock_count_id = fields.Many2one("blind.stock.count", string="Blind Stock Count", readonly=True, copy=False, index=True, ondelete="restrict")
    is_count_location = fields.Boolean(string="Location Was Counted", readonly=True, copy=False, index=True)
    comparison_dimension = fields.Selection(related="variance_review_id.comparison_dimension", string="Comparison Dimension", store=True, readonly=True, index=True)
    product_id = fields.Many2one("product.product", string="Product", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    lot_id = fields.Many2one("stock.lot", string="Lot/Serial Number", readonly=True, copy=False, index=True, ondelete="restrict")
    lot_name = fields.Char(string="Lot / Serial Number", readonly=True, copy=False, index=True)
    package_id = fields.Many2one("stock.quant.package", string="Pallet", readonly=True, copy=False, index=True, ondelete="restrict")
    owner_id = fields.Many2one("res.partner", string="Owner", readonly=True, copy=False, index=True, ondelete="restrict")
    snapshot_quantity = fields.Float(string="Snapshot Quantity", readonly=True, copy=False)
    movement_quantity = fields.Float(string="Movement Quantity", readonly=True, copy=False)
    movement_in_quantity = fields.Float(string="Inbound Since Snapshot", readonly=True, copy=False)
    movement_out_quantity = fields.Float(string="Outbound Since Snapshot", readonly=True, copy=False)
    system_quantity = fields.Float(string="System Quantity", readonly=True, copy=False, index=True)
    observed_quantity = fields.Float(string="Counted at Scan", readonly=True, copy=False)
    post_count_movement_quantity = fields.Float(string="Movements After Count", readonly=True, copy=False)
    post_count_in_quantity = fields.Float(string="Inbound After Count", readonly=True, copy=False)
    post_count_out_quantity = fields.Float(string="Outbound After Count", readonly=True, copy=False)
    counted_quantity = fields.Float(string="Counted Quantity", readonly=True, copy=False)
    source_quantity = fields.Float(string="Available Source Stock", readonly=True, copy=False, index=True)
    pallet_scan_started_at = fields.Datetime(string="Pallet Scan Started At", readonly=True, copy=False)
    pallet_scan_ended_at = fields.Datetime(string="Pallet Scan Ended At", readonly=True, copy=False)
    pallet_scan_start_quantity = fields.Float(string="Pallet Scan Start Snapshot", readonly=True, copy=False)
    pallet_scan_end_quantity = fields.Float(string="Pallet Scan End Snapshot", readonly=True, copy=False)
    pallet_scan_in_quantity = fields.Float(string="Inbound During Pallet Scan", readonly=True, copy=False)
    pallet_scan_out_quantity = fields.Float(string="Outbound During Pallet Scan", readonly=True, copy=False)
    pallet_after_scan_in_quantity = fields.Float(string="Inbound After Pallet Scan", readonly=True, copy=False)
    pallet_after_scan_out_quantity = fields.Float(string="Outbound After Pallet Scan", readonly=True, copy=False)
    source_line_id = fields.Many2one("blind.stock.count.variance.line", string="Confirmed Source", copy=False, index=True, ondelete="restrict")
    source_location_id = fields.Many2one(related="source_line_id.current_stock_location_id", string="Source Location", readonly=True, store=True, index=True)
    source_package_id = fields.Many2one(related="source_line_id.package_id", string="Source Pallet", readonly=True, store=True, index=True)
    source_candidate_line_ids = fields.Many2many("blind.stock.count.variance.line", "blind_stock_count_variance_source_candidate_rel", "line_id", "candidate_line_id", string="Candidate Sources", compute="compute_source_candidate_line_ids")
    transfer_available_quantity = fields.Float(string="Available to Transfer", compute="compute_transfer_available_quantity")
    transfer_quantity = fields.Float(string="Transfer Quantity", copy=False)
    difference_quantity = fields.Float(string="Difference", compute="compute_difference_quantity", store=True, readonly=True)
    resolution = fields.Selection([("keep_system", "Keep System"), ("keep_count", "Keep Count"), ("manual_adjust", "Manual Adjustment")], string="Resolution", copy=False, tracking=True)
    adjusted_quantity = fields.Float(string="Manual Final Quantity", copy=False, tracking=True)
    final_quantity = fields.Float(string="Approved Final Quantity", compute="compute_final_quantity", store=True, readonly=True)
    reason = fields.Char(string="Reason", copy=False, index=True, tracking=True)
    allocation_ids = fields.One2many("blind.stock.count.variance.allocation", "variance_line_id", string="Adjustment Allocations", copy=False)

    @api.depends("system_quantity", "counted_quantity")
    def compute_difference_quantity(self):
        for rec in self:
            rec.difference_quantity = rec.counted_quantity - rec.system_quantity

    @api.depends("source_quantity")
    def compute_transfer_available_quantity(self):
        for rec in self:
            rec.transfer_available_quantity = rec.source_quantity

    @api.depends("variance_review_id.line_ids.product_id", "variance_review_id.line_ids.lot_name", "variance_review_id.line_ids.count_location_id", "variance_review_id.line_ids.package_id", "variance_review_id.line_ids.source_quantity", "variance_review_id.line_ids.system_quantity", "variance_review_id.line_ids.counted_quantity", "product_id", "lot_name", "count_location_id", "package_id", "transfer_available_quantity")
    def compute_source_candidate_line_ids(self):
        for rec in self:
            candidates = rec.variance_review_id.line_ids.sudo().filtered(lambda line: line.id != rec.id and line.product_id == rec.product_id and (line.lot_name or False) == (rec.lot_name or False) and line.transfer_available_quantity > 0)
            rec.source_candidate_line_ids = candidates.filtered(lambda line: line.transfer_available_quantity > 0 and (line.current_stock_location_id != rec.count_location_id or line.package_id != rec.package_id))

    @api.depends("system_quantity", "counted_quantity", "resolution", "adjusted_quantity")
    def compute_final_quantity(self):
        for rec in self:
            if rec.resolution == "keep_count":
                rec.final_quantity = rec.counted_quantity
            elif rec.resolution == "manual_adjust":
                rec.final_quantity = rec.adjusted_quantity
            else:
                rec.final_quantity = rec.system_quantity

    def write(self, vals):
        protected_fields = {"blind_stock_count_id", "count_location_id", "current_stock_location_id", "is_count_location", "product_id", "lot_id", "lot_name", "package_id", "owner_id", "snapshot_quantity", "movement_quantity", "movement_in_quantity", "movement_out_quantity", "system_quantity", "observed_quantity", "post_count_movement_quantity", "post_count_in_quantity", "post_count_out_quantity", "counted_quantity", "source_quantity", "pallet_scan_started_at", "pallet_scan_ended_at", "pallet_scan_start_quantity", "pallet_scan_end_quantity", "pallet_scan_in_quantity", "pallet_scan_out_quantity", "pallet_after_scan_in_quantity", "pallet_after_scan_out_quantity"}
        for rec in self:
            if rec.variance_review_id.state != "pending_review":
                raise UserError(_("Variance lines can only be changed while review is pending."))
            if protected_fields.intersection(vals) and not self.env.context.get("blind_stock_count_variance_refresh_action"):
                raise UserError(_("System and counted quantities cannot be changed on a variance line."))
            if vals.get("source_line_id") and vals["source_line_id"] == rec.id:
                raise UserError(_("A variance line cannot be its own source."))
            if "transfer_quantity" in vals and vals["transfer_quantity"] < 0:
                raise UserError(_("The transfer quantity cannot be negative."))
        return super().write(vals)


class BlindStockCountVarianceAllocation(models.Model):
    _name = "blind.stock.count.variance.allocation"
    _description = "Blind Stock Count Variance Allocation"
    _order = "id desc"

    variance_line_id = fields.Many2one("blind.stock.count.variance.line", string="Variance Line", required=True, ondelete="cascade", copy=False, index=True)
    variance_review_id = fields.Many2one("blind.stock.count.variance.review", string="Variance Review", required=True, readonly=True, copy=False, index=True, ondelete="cascade")
    product_id = fields.Many2one(related="variance_line_id.product_id", string="Product", store=True, readonly=True, index=True)
    lot_id = fields.Many2one(related="variance_line_id.lot_id", string="Lot/Serial Number", store=True, readonly=True, index=True)
    lot_name = fields.Char(related="variance_line_id.lot_name", string="Lot / Serial Number", store=True, readonly=True, index=True)
    owner_id = fields.Many2one(related="variance_line_id.owner_id", string="Owner", store=True, readonly=True, index=True)
    package_id = fields.Many2one("stock.quant.package", string="Pallet", copy=False, index=True, ondelete="restrict")
    quantity = fields.Float(string="Adjustment Quantity", required=True, copy=False)

    @api.constrains("quantity")
    def check_quantity(self):
        for rec in self:
            if fields.Float.is_zero(rec.quantity, precision_rounding=rec.product_id.uom_id.rounding):
                raise ValidationError(_("The adjustment quantity cannot be zero."))

    @api.constrains("package_id")
    def check_package_scope(self):
        quant_model = self.env["stock.quant"]
        product_model = self.env["product.product"]
        package_ids = self.mapped("package_id").ids
        claim_lines = self.env["blind.stock.count.pallet"].sudo().search([("package_id", "in", package_ids), ("blind_stock_count_id.work_package_id.project_id", "!=", False)], order="id desc")
        claimed_projects_by_package = {}
        for claim_line in claim_lines:
            claimed_projects_by_package.setdefault(claim_line.package_id.id, set()).add(claim_line.blind_stock_count_id.work_package_id.project_id.id)
        for rec in self:
            if not rec.package_id:
                continue
            pallet_project = rec.package_id.blind_stock_count_project_id
            claimed_project_ids = claimed_projects_by_package.get(rec.package_id.id, set())
            if (pallet_project and pallet_project != rec.variance_review_id.project_id) or any(project_id != rec.variance_review_id.project_id.id for project_id in claimed_project_ids):
                raise ValidationError(_("The allocation pallet must belong to the selected project."))
            quants = quant_model.sudo().search([("package_id", "=", rec.package_id.id), ("quantity", ">", 0)])
            scoped_products = product_model.sudo().search([("id", "in", quants.mapped("product_id").ids), ("categ_id", "child_of", rec.variance_review_id.work_package_id.category_id.id)])
            if quants.filtered(lambda quant: quant.location_id != rec.variance_review_id.location_id or quant.product_id not in scoped_products):
                raise ValidationError(_("The allocation pallet contains stock outside the reviewed location or project category."))

    @api.model_create_multi
    def create(self, vals_list):
        line_model = self.env["blind.stock.count.variance.line"]
        for vals in vals_list:
            line = line_model.sudo().search([("id", "=", vals.get("variance_line_id"))], limit=1)
            if not line or line.variance_review_id.state != "pending_review" or line.comparison_dimension != "product":
                raise UserError(_("Allocations can only be added to a pending product-total variance line."))
            vals["variance_review_id"] = line.variance_review_id.id
        return super().create(vals_list)

    def write(self, vals):
        if {"variance_line_id", "variance_review_id"}.intersection(vals):
            raise UserError(_("The variance review and variance line cannot be changed on an allocation."))
        for rec in self:
            if rec.variance_review_id.state != "pending_review":
                raise UserError(_("Allocations can only be changed while review is pending."))
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.variance_review_id.state != "pending_review":
                raise UserError(_("Allocations can only be deleted while review is pending."))
        return super().unlink()


class BlindStockCountVarianceAdjustment(models.Model):
    _name = "blind.stock.count.variance.adjustment"
    _description = "Blind Stock Count Variance Inventory Adjustment"
    _order = "id desc"

    operation_type = fields.Selection([("inventory_adjustment", "Inventory Adjustment"), ("internal_transfer", "Internal Transfer")], string="Operation Type", required=True, default="inventory_adjustment", readonly=True, copy=False, index=True)
    variance_review_id = fields.Many2one("blind.stock.count.variance.review", string="Variance Review", required=True, ondelete="cascade", copy=False, index=True)
    variance_line_id = fields.Many2one("blind.stock.count.variance.line", string="Variance Line", required=True, ondelete="restrict", copy=False, index=True)
    allocation_id = fields.Many2one("blind.stock.count.variance.allocation", string="Allocation", readonly=True, copy=False, index=True, ondelete="restrict")
    product_id = fields.Many2one("product.product", string="Product", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    source_location_id = fields.Many2one("stock.location", string="Source Location", readonly=True, copy=False, index=True, ondelete="restrict")
    source_package_id = fields.Many2one("stock.quant.package", string="Source Pallet", readonly=True, copy=False, index=True, ondelete="restrict")
    location_id = fields.Many2one("stock.location", string="Location", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    lot_id = fields.Many2one("stock.lot", string="Lot/Serial Number", readonly=True, copy=False, index=True, ondelete="restrict")
    package_id = fields.Many2one("stock.quant.package", string="Pallet", readonly=True, copy=False, index=True, ondelete="restrict")
    owner_id = fields.Many2one("res.partner", string="Owner", readonly=True, copy=False, index=True, ondelete="restrict")
    inventory_move_lines = fields.One2many("stock.move", "blind_stock_count_variance_adjustment_id", string="Inventory Moves", readonly=True, copy=False)
    stock_picking_id = fields.Many2one("stock.picking", string="Internal Transfer", readonly=True, copy=False, index=True, ondelete="restrict")
    quantity = fields.Float(string="Posted Adjustment Quantity", required=True, readonly=True, copy=False)
    target_quantity = fields.Float(string="Target Quantity", required=True, readonly=True, copy=False)

    def action_open_inventory_moves(self):
        move_model = self.env["stock.move"]
        for rec in self:
            move_ids = move_model.sudo().search([("blind_stock_count_variance_adjustment_id", "=", rec.id)], order="id desc").ids
            if not move_ids:
                fallback_domain = [
                    ("blind_stock_count_variance_adjustment_id", "=", False), ("is_inventory", "=", True), ("product_id", "=", rec.product_id.id),
                    ("move_line_ids.lot_id", "=", rec.lot_id.id), ("date", ">=", rec.create_date), ("date", "<=", fields.Datetime.add(rec.create_date, seconds=60)),
                ]
                if rec.quantity > 0:
                    fallback_domain.extend([("location_dest_id", "=", rec.location_id.id), ("move_line_ids.result_package_id", "=", rec.package_id.id)])
                else:
                    fallback_domain.extend([("location_id", "=", rec.location_id.id), ("move_line_ids.package_id", "=", rec.package_id.id)])
                move_ids = move_model.sudo().search(fallback_domain, order="id desc").ids
            return {
                "type": "ir.actions.act_window", "name": _("Inventory Adjustment Moves"), "res_model": "stock.move", "view_mode": "list,form",
                "domain": [("id", "in", move_ids)], "context": {"create": False}, "target": "current",
            }


class StockMove(models.Model):
    _inherit = "stock.move"

    blind_stock_count_variance_adjustment_id = fields.Many2one("blind.stock.count.variance.adjustment", string="Variance Adjustment", readonly=True, copy=False, index=True, ondelete="set null")

    @api.model_create_multi
    def create(self, vals_list):
        adjustment_id = self.env.context.get("blind_stock_count_variance_adjustment_id")
        if adjustment_id:
            for vals in vals_list:
                vals["blind_stock_count_variance_adjustment_id"] = adjustment_id
        return super().create(vals_list)

    def _action_done(self, cancel_backorder=False):
        internal_location_ids = sorted((self.location_id | self.location_dest_id).filtered(lambda location: location.usage == "internal").ids)
        for location_id in internal_location_ids:
            self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [8341, location_id])
        move_lines = self.mapped("move_line_ids")
        package_ids = sorted((move_lines.mapped("package_id") | move_lines.mapped("result_package_id")).ids)
        for package_id in package_ids:
            self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [8342, package_id])
        result = super()._action_done(cancel_backorder=cancel_backorder)
        movement_at = fields.Datetime.now()
        count_model = self.env["blind.stock.count"]
        log_model = self.env["blind.stock.count.movement.log"]
        pallet_model = self.env["blind.stock.count.pallet"]
        pallet_movement_model = self.env["blind.stock.count.pallet.movement.log"]
        product_model = self.env["product.product"]
        active_counts = count_model.sudo().search([("work_package_id.inventory_method", "=", "variance_review"), ("snapshot_started_at", "!=", False), ("is_replaced", "=", False), ("work_package_id.state", "in", ["in_progress", "review"]), "|", ("state", "=", "counting"), "&", ("state", "=", "done"), ("comparison_dimension", "=", "pallet")])
        for move_line in move_lines.filtered(lambda line: line.state == "done" and line.quantity_product_uom):
            for count in active_counts:
                product = product_model.sudo().search([("id", "=", move_line.product_id.id), ("categ_id", "child_of", count.product_category_id.id)], limit=1)
                if not product:
                    continue
                entries = []
                if move_line.location_id == count.location_id:
                    entries.append(("out", move_line.package_id, -move_line.quantity_product_uom))
                if move_line.location_dest_id == count.location_id:
                    entries.append(("in", move_line.result_package_id or move_line.package_id, move_line.quantity_product_uom))
                for direction, package, quantity in entries:
                    existing_log = log_model.sudo().search([("blind_stock_count_id", "=", count.id), ("stock_move_line_id", "=", move_line.id), ("direction", "=", direction)], limit=1)
                    if not existing_log:
                        log_model.create({"blind_stock_count_id": count.id, "stock_move_line_id": move_line.id, "direction": direction, "product_id": move_line.product_id.id, "location_id": count.location_id.id, "lot_id": move_line.lot_id.id, "package_id": package.id, "owner_id": move_line.owner_id.id, "quantity": quantity, "moved_at": movement_at})
        active_pallets = pallet_model.sudo().search([("package_id", "in", package_ids), ("blind_stock_count_id.state", "in", ["counting", "done"]), ("blind_stock_count_id.comparison_dimension", "=", "pallet"), ("blind_stock_count_id.is_replaced", "=", False), ("blind_stock_count_id.work_package_id.state", "in", ["in_progress", "review"])]) if package_ids else pallet_model
        pallet_movement_values = []
        for move_line in move_lines.filtered(lambda line: line.state == "done" and line.quantity_product_uom):
            for pallet in active_pallets:
                if move_line.package_id == pallet.package_id:
                    if not pallet_movement_model.sudo().search([("blind_stock_count_pallet_id", "=", pallet.id), ("stock_move_line_id", "=", move_line.id), ("direction", "=", "out")], limit=1):
                        pallet_movement_values.append({"blind_stock_count_pallet_id": pallet.id, "stock_move_line_id": move_line.id, "direction": "out", "movement_phase": "scan_window" if pallet.is_scan_active else "after_scan", "product_id": move_line.product_id.id, "source_location_id": move_line.location_id.id, "destination_location_id": move_line.location_dest_id.id, "lot_id": move_line.lot_id.id, "owner_id": move_line.owner_id.id, "quantity": -move_line.quantity_product_uom, "moved_at": movement_at})
                if move_line.result_package_id == pallet.package_id:
                    if not pallet_movement_model.sudo().search([("blind_stock_count_pallet_id", "=", pallet.id), ("stock_move_line_id", "=", move_line.id), ("direction", "=", "in")], limit=1):
                        pallet_movement_values.append({"blind_stock_count_pallet_id": pallet.id, "stock_move_line_id": move_line.id, "direction": "in", "movement_phase": "scan_window" if pallet.is_scan_active else "after_scan", "product_id": move_line.product_id.id, "source_location_id": move_line.location_id.id, "destination_location_id": move_line.location_dest_id.id, "lot_id": move_line.lot_id.id, "owner_id": move_line.owner_id.id, "quantity": move_line.quantity_product_uom, "moved_at": movement_at})
        if pallet_movement_values:
            pallet_movement_model.create(pallet_movement_values)
        return result


class StockQuant(models.Model):
    _inherit = "stock.quant"

    def _get_inventory_move_values(self, qty, location_id, location_dest_id, package_id=False, package_dest_id=False):
        move_values = super()._get_inventory_move_values(qty, location_id, location_dest_id, package_id, package_dest_id)
        adjustment_id = self.env.context.get("blind_stock_count_variance_adjustment_id")
        if adjustment_id:
            move_values["blind_stock_count_variance_adjustment_id"] = adjustment_id
        return move_values
