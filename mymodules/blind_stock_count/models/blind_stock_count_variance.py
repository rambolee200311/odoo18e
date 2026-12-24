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

    def action_done(self):
        result = super().action_done()
        for rec in self:
            rec.with_context(blind_stock_count_variance_completion_action=True).write({"completed_at": fields.Datetime.now(), "completed_by_id": self.env.user.id})
        return result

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
            counts_to_review = effective_counts.filtered(lambda count: not count.variance_review_id or count.variance_review_id.state == "cancel")
            if not counts_to_review:
                raise UserError(_("There are no blind stock counts requiring a new variance review."))
            active_review = review_model.sudo().search([("work_package_id", "=", rec.id), ("state", "=", "pending_review")], limit=1)
            if active_review:
                raise UserError(_("Variance review %s is already pending.") % active_review.name)
            for count in counts_to_review:
                review = review_model.create({"work_package_id": rec.id, "blind_stock_count_id": count.id})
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
    blind_stock_count_id = fields.Many2one("blind.stock.count", string="Blind Stock Count", required=True, readonly=True, copy=False, index=True, ondelete="restrict", tracking=True)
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

    @api.constrains("work_package_id", "blind_stock_count_id")
    def check_count_matches_work_package(self):
        for rec in self:
            if rec.blind_stock_count_id.work_package_id != rec.work_package_id:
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
                values.append({"variance_review_id": rec.id, "product_id": product_id, "lot_id": lot_ids.get((product_id, lot_name)), "lot_name": lot_name, "package_id": package_id, "snapshot_quantity": quantity_values["snapshot"], "movement_quantity": quantity_values["movement"], "system_quantity": quantity_values["snapshot"] + quantity_values["movement"], "counted_quantity": quantity_values["counted"]})
            if values:
                line_model.create(values)
        return True

    def get_line_final_quantity(self, line):
        if line.resolution == "keep_count":
            return line.counted_quantity
        if line.resolution == "manual_adjust":
            return line.adjusted_quantity
        return line.system_quantity

    def post_inventory_adjustment(self, variance_line, package, quantity, allocation=False):
        quant_model = self.env["stock.quant"]
        adjustment_model = self.env["blind.stock.count.variance.adjustment"]
        lot_model = self.env["stock.lot"]
        for rec in self:
            if float_compare(quantity, 0.0, precision_rounding=variance_line.product_id.uom_id.rounding) == 0:
                continue
            lot = variance_line.lot_id
            if variance_line.lot_name and not lot:
                lot = lot_model.sudo().search([("product_id", "=", variance_line.product_id.id), ("name", "=", variance_line.lot_name)], limit=1)
                if not lot:
                    lot = lot_model.create({"name": variance_line.lot_name, "product_id": variance_line.product_id.id})
            domain = [("product_id", "=", variance_line.product_id.id), ("location_id", "=", rec.location_id.id), ("lot_id", "=", lot.id), ("package_id", "=", package.id), ("company_id", "=", self.env.company.id)]
            quants = quant_model.sudo().search(domain, order="id")
            current_quantity = sum(quants.mapped("quantity"))
            target_quantity = current_quantity + quantity
            if float_compare(target_quantity, 0.0, precision_rounding=variance_line.product_id.uom_id.rounding) < 0:
                raise UserError(_("Inventory adjustment would make product %s negative in the selected pallet or product total.") % variance_line.product_id.display_name)
            adjustment = adjustment_model.create({"variance_review_id": rec.id, "variance_line_id": variance_line.id, "allocation_id": allocation.id if allocation else False, "product_id": variance_line.product_id.id, "location_id": rec.location_id.id, "lot_id": lot.id, "package_id": package.id, "quantity": quantity, "target_quantity": target_quantity})
            if float_compare(quantity, 0.0, precision_rounding=variance_line.product_id.uom_id.rounding) > 0:
                quant = quants[:1]
                target = (quant.quantity if quant else 0.0) + quantity
                quant_model.with_context(inventory_mode=True, set_inventory_quantity_auto_apply=True, blind_stock_count_variance_adjustment_id=adjustment.id).create({"product_id": variance_line.product_id.id, "location_id": rec.location_id.id, "lot_id": lot.id, "package_id": package.id, "owner_id": quant.owner_id.id if quant else False, "inventory_quantity_auto_apply": target})
            else:
                remaining_quantity = -quantity
                for quant in quants.filtered(lambda current: current.quantity > 0):
                    adjustment_quantity = min(quant.quantity, remaining_quantity)
                    if not adjustment_quantity:
                        continue
                    quant_model.with_context(inventory_mode=True, set_inventory_quantity_auto_apply=True, blind_stock_count_variance_adjustment_id=adjustment.id).create({"product_id": variance_line.product_id.id, "location_id": rec.location_id.id, "lot_id": lot.id, "package_id": package.id, "owner_id": quant.owner_id.id, "inventory_quantity_auto_apply": quant.quantity - adjustment_quantity})
                    remaining_quantity -= adjustment_quantity
                    if float_compare(remaining_quantity, 0.0, precision_rounding=variance_line.product_id.uom_id.rounding) <= 0:
                        break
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
            return {
                "type": "ir.actions.act_window", "name": _("Difference Lines"), "res_model": "blind.stock.count.variance.line", "view_mode": "list",
                "domain": [("variance_review_id", "=", rec.id)], "context": {"create": False, "delete": False, "group_by": "package_id"}, "target": "current",
            }
        return False

    def action_approve(self):
        for rec in self:
            rec.check_reviewer_access()
            if rec.state != "pending_review":
                raise UserError(_("Only pending variance reviews can be approved."))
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
            rec.write({"state": "rejected", "reviewed_by_id": self.env.user.id, "reviewed_at": fields.Datetime.now()})
            rec.work_package_id.with_context(blind_stock_count_work_package_action=True).write({"state": "in_progress"})
            recount = count_model.create({"work_package_id": rec.work_package_id.id, "location_id": rec.location_id.id, "recounted_from_id": rec.blind_stock_count_id.id})
            return {"type": "ir.actions.act_window", "name": _("Blind Stock Count"), "res_model": "blind.stock.count", "view_mode": "form", "res_id": recount.id, "target": "current"}


class BlindStockCountVarianceLine(models.Model):
    _name = "blind.stock.count.variance.line"
    _description = "Blind Stock Count Variance Line"
    _order = "id desc"

    variance_review_id = fields.Many2one("blind.stock.count.variance.review", string="Variance Review", required=True, ondelete="cascade", copy=False, index=True)
    location_id = fields.Many2one(related="variance_review_id.location_id", string="Location", store=True, readonly=True, index=True)
    comparison_dimension = fields.Selection(related="variance_review_id.comparison_dimension", string="Comparison Dimension", store=True, readonly=True, index=True)
    product_id = fields.Many2one("product.product", string="Product", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    lot_id = fields.Many2one("stock.lot", string="Lot/Serial Number", readonly=True, copy=False, index=True, ondelete="restrict")
    lot_name = fields.Char(string="Lot / Serial Number", readonly=True, copy=False, index=True)
    package_id = fields.Many2one("stock.quant.package", string="Pallet", readonly=True, copy=False, index=True, ondelete="restrict")
    owner_id = fields.Many2one("res.partner", string="Owner", readonly=True, copy=False, index=True, ondelete="restrict")
    snapshot_quantity = fields.Float(string="Snapshot Quantity", readonly=True, copy=False)
    movement_quantity = fields.Float(string="Movement Quantity", readonly=True, copy=False)
    system_quantity = fields.Float(string="System Quantity", readonly=True, copy=False)
    counted_quantity = fields.Float(string="Counted Quantity", readonly=True, copy=False)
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
        protected_fields = {"product_id", "lot_id", "lot_name", "package_id", "owner_id", "snapshot_quantity", "movement_quantity", "system_quantity", "counted_quantity"}
        for rec in self:
            if rec.variance_review_id.state != "pending_review":
                raise UserError(_("Variance lines can only be changed while review is pending."))
            if protected_fields.intersection(vals):
                raise UserError(_("System and counted quantities cannot be changed on a variance line."))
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
        for rec in self:
            if not rec.package_id:
                continue
            pallet_project = rec.package_id.blind_stock_count_project_id
            if pallet_project and pallet_project != rec.variance_review_id.project_id:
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

    variance_review_id = fields.Many2one("blind.stock.count.variance.review", string="Variance Review", required=True, ondelete="cascade", copy=False, index=True)
    variance_line_id = fields.Many2one("blind.stock.count.variance.line", string="Variance Line", required=True, ondelete="restrict", copy=False, index=True)
    allocation_id = fields.Many2one("blind.stock.count.variance.allocation", string="Allocation", readonly=True, copy=False, index=True, ondelete="restrict")
    product_id = fields.Many2one("product.product", string="Product", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    location_id = fields.Many2one("stock.location", string="Location", required=True, readonly=True, copy=False, index=True, ondelete="restrict")
    lot_id = fields.Many2one("stock.lot", string="Lot/Serial Number", readonly=True, copy=False, index=True, ondelete="restrict")
    package_id = fields.Many2one("stock.quant.package", string="Pallet", readonly=True, copy=False, index=True, ondelete="restrict")
    owner_id = fields.Many2one("res.partner", string="Owner", readonly=True, copy=False, index=True, ondelete="restrict")
    inventory_move_lines = fields.One2many("stock.move", "blind_stock_count_variance_adjustment_id", string="Inventory Moves", readonly=True, copy=False)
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
        result = super()._action_done(cancel_backorder=cancel_backorder)
        count_model = self.env["blind.stock.count"]
        log_model = self.env["blind.stock.count.movement.log"]
        product_model = self.env["product.product"]
        active_counts = count_model.sudo().search([("state", "=", "counting"), ("work_package_id.inventory_method", "=", "variance_review"), ("snapshot_started_at", "!=", False)])
        if not active_counts:
            return result
        for move_line in self.mapped("move_line_ids").filtered(lambda line: line.state == "done" and line.quantity_product_uom):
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
                        log_model.create({"blind_stock_count_id": count.id, "stock_move_line_id": move_line.id, "direction": direction, "product_id": move_line.product_id.id, "location_id": count.location_id.id, "lot_id": move_line.lot_id.id, "package_id": package.id, "owner_id": move_line.owner_id.id, "quantity": quantity, "moved_at": move_line.date or fields.Datetime.now()})
        return result


class StockQuant(models.Model):
    _inherit = "stock.quant"

    def _get_inventory_move_values(self, qty, location_id, location_dest_id, package_id=False, package_dest_id=False):
        move_values = super()._get_inventory_move_values(qty, location_id, location_dest_id, package_id, package_dest_id)
        adjustment_id = self.env.context.get("blind_stock_count_variance_adjustment_id")
        if adjustment_id:
            move_values["blind_stock_count_variance_adjustment_id"] = adjustment_id
        return move_values
