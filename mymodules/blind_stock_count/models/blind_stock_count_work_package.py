# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class BlindStockCountWorkPackage(models.Model):
    _name = "blind.stock.count.work.package"
    _inherit = ["mail.thread"]
    _description = "Blind Stock Count Work Package"

    _order = "id desc"

    name = fields.Char(string="Work Package Number", required=True, readonly=True, copy=False, index=True, default=lambda self: self.env["ir.sequence"].next_by_code("blind.stock.count.work.package") or _("New"), tracking=True)
    task_name = fields.Char(string="Work Package Name", required=True, copy=False, index=True, tracking=True)
    date = fields.Datetime(string="Work Package Date", required=True, default=fields.Datetime.now, copy=False, tracking=True)
    project_id = fields.Many2one("project.project", string="Project", copy=False, index=True, tracking=True)
    category_id = fields.Many2one("product.category", string="Product Category", required=True, copy=False, index=True, tracking=True)
    owner_id = fields.Many2one("res.partner", string="Owner", compute="compute_owner_id", readonly=True)
    inventory_method = fields.Selection([("full_rebuild", "Full Rebuild"), ("variance_review", "Variance Review")], string="Inventory Method", required=True, default="full_rebuild", copy=False, index=True, tracking=True)
    comparison_dimension = fields.Selection([("pallet", "By Pallet"), ("product", "By Product Total")], string="Comparison Dimension", required=True, default="pallet", copy=False, index=True, tracking=True)
    is_supplementary_count = fields.Boolean(string="Supplementary Count", default=False, copy=False, tracking=True)
    state = fields.Selection([("draft", "Draft"), ("in_progress", "In Progress"), ("review", "Pending Review"), ("done", "Done"), ("cancel", "Cancelled")], string="Status", required=True, default="draft", copy=False, index=True, tracking=True)
    location_line_ids = fields.Many2many("stock.location", "blind_stock_count_work_package_location_rel", "work_package_id", "location_id",tracking=True, string="Location Scope", copy=False)
    count_lines = fields.One2many("blind.stock.count", "work_package_id", string="Blind Stock Counts", copy=False)
    variance_review_ids = fields.One2many("blind.stock.count.variance.review", "work_package_id", string="Variance Reviews", copy=False)
    cancelled_picking_log_lines = fields.One2many("blind.stock.count.cancelled.picking.log", "work_package_id", string="Cancelled Picking Logs", copy=False)
    note = fields.Text(string="Notes", copy=False)

    @api.depends("name", "task_name")
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = "%s — %s" % (rec.name, rec.task_name) if rec.task_name else rec.name

    @api.constrains("location_line_ids")
    def check_location_scope(self):
        for rec in self:
            if rec.location_line_ids.filtered(lambda location: location.usage != "internal"):
                raise ValidationError(_("Work package locations must be internal locations."))

    @api.depends("project_id", "category_id")
    def compute_owner_id(self):
        project_model = self.env["project.project"]
        for rec in self:
            project = rec.project_id or (project_model.sudo().search([("category", "=", rec.category_id.id)], order="id desc", limit=1) if rec.category_id else False)
            rec.owner_id = project.owner if project else False

    @api.onchange("project_id")
    def onchange_project_id(self):
        for rec in self:
            rec.category_id = rec.project_id.category if rec.project_id else False

    @api.constrains("project_id", "category_id", "inventory_method", "is_supplementary_count")
    def check_project_and_supplementary_count(self):
        for rec in self:
            if rec.project_id and rec.project_id.category != rec.category_id:
                raise ValidationError(_("The product category must match the selected project."))
            if rec.inventory_method != "full_rebuild" and rec.is_supplementary_count:
                raise ValidationError(_("Supplementary Count is only available for Full Rebuild work packages."))

    @api.model_create_multi
    def create(self, vals_list):
        project_model = self.env["project.project"]
        for vals in vals_list:
            project = project_model.sudo().search([("id", "=", vals.get("project_id"))], limit=1)
            if not project or not project.category:
                raise ValidationError(_("Select a project with a product category before creating the work package."))
            vals["category_id"] = project.category.id
            if vals.get("inventory_method", "full_rebuild") != "full_rebuild":
                vals["is_supplementary_count"] = False
        return super().create(vals_list)

    def action_start(self):
        for rec in self:
            if rec.state != "draft":
                raise UserError(_("Only draft work packages can be started."))
            if not rec.project_id or not rec.category_id:
                raise UserError(_("Select a project with a product category before starting the work package."))
            rec.with_context(blind_stock_count_work_package_action=True).write({"state": "in_progress"})
        return True

    def action_open_blind_stock_count_list(self):
        for rec in self:
            return {"type": "ir.actions.act_window", "name": _("Blind Stock Counts"), "res_model": "blind.stock.count", "view_mode": "list,form", "domain": [("work_package_id", "=", rec.id)], "context": {"default_work_package_id": rec.id, "create": False}, "target": "current"}

    def action_open_pallet_list(self):
        for rec in self:
            return {"type": "ir.actions.act_window", "name": _("Blind Stock Count Pallets"), "res_model": "blind.stock.count.pallet", "view_mode": "list,form", "domain": [("blind_stock_count_id.work_package_id", "=", rec.id)], "context": {"create": False}, "target": "current"}

    def action_open_product_line_list(self):
        for rec in self:
            return {"type": "ir.actions.act_window", "name": _("Blind Stock Count Product Lines"), "res_model": "blind.stock.count.line", "view_mode": "list,form", "domain": [("work_package_id", "=", rec.id)], "context": {"create": False}, "target": "current"}

    def action_open_outbound_picking_list(self):
        outbound_picking_list_view = self.env.ref("blind_stock_count.view_blind_stock_count_outbound_picking_list")
        for rec in self:
            return {"type": "ir.actions.act_window", "name": _("Outbound Pickings"), "res_model": "stock.picking", "view_mode": "list,form", "views": [(outbound_picking_list_view.id, "list"), (False, "form")], "domain": [("blind_stock_count_work_package_id", "=", rec.id), ("is_blind_stock_count_clearance", "=", True)], "context": {"create": False, "edit": False, "delete": False}, "target": "current"}

    def action_done(self):
        variance_work_packages = self.filtered(lambda rec: rec.inventory_method == "variance_review")
        full_rebuild_work_packages = self - variance_work_packages
        if variance_work_packages:
            variance_work_packages.action_submit_variance_review()
        for rec in full_rebuild_work_packages:
            if rec.state != "in_progress":
                raise UserError(_("Only in-progress work packages can be completed."))
            if not rec.is_supplementary_count and (not rec.clearance_picking_type_id or rec.clearance_picking_type_id.code != "outgoing"):
                raise UserError(_("Select a clearance outbound operation type before completing the work package."))
            if not rec.is_supplementary_count and not rec.clearance_destination_location_id:
                raise UserError(_("Select a clearance destination location before completing the work package."))
            if not rec.receipt_picking_type_id or rec.receipt_picking_type_id.code != "incoming":
                raise UserError(_("Select a receipt inbound operation type before completing the work package."))
            if not rec.receipt_source_location_id:
                raise UserError(_("Select a receipt source location before completing the work package."))
            rec.with_context(blind_stock_count_work_package_action=True).write({"state": "done"})
        return True

    def action_mark_supplementary_count(self):
        picking_model = self.env["stock.picking"]
        for rec in self:
            if rec.inventory_method != "full_rebuild":
                raise UserError(_("Only Full Rebuild work packages can be marked as supplementary."))
            if rec.state not in ("in_progress", "done"):
                raise UserError(_("Only in-progress or completed work packages can be marked as supplementary."))
            if picking_model.sudo().search_count([("blind_stock_count_work_package_id", "=", rec.id), ("is_blind_stock_count_clearance", "=", True), ("state", "!=", "cancel")]):
                raise UserError(_("A work package with active clearance pickings cannot be marked as supplementary."))
            if picking_model.sudo().search_count([("blind_stock_count_work_package_id", "=", rec.id), ("is_blind_stock_count_receipt", "=", True), ("state", "!=", "cancel")]):
                raise UserError(_("A work package with active inbound pickings cannot be marked as supplementary."))
            rec.with_context(blind_stock_count_supplementary_action=True).write({"is_supplementary_count": True})
        return True

    def action_cancel(self):
        count_model = self.env["blind.stock.count"]
        for rec in self:
            if rec.state not in ("draft", "in_progress"):
                raise UserError(_("Only draft or in-progress work packages can be cancelled."))
            if count_model.sudo().search_count([("work_package_id", "=", rec.id), ("state", "=", "counting")]):
                raise UserError(_("Complete or cancel active blind stock counts before cancelling the work package."))
            rec.with_context(blind_stock_count_work_package_action=True).write({"state": "cancel"})
        return True

    def write(self, vals):
        for rec in self:
            is_supplementary_action = self.env.context.get("blind_stock_count_supplementary_action") and set(vals) == {"is_supplementary_count"} and vals.get("is_supplementary_count")
            if rec.state in ("done", "cancel") and not is_supplementary_action:
                raise UserError(_("Completed or cancelled work packages cannot be changed."))
            if "state" in vals and vals["state"] != rec.state and not self.env.context.get("blind_stock_count_work_package_action"):
                raise UserError(_("The work package status cannot be changed directly."))
            if rec.state != "draft" and "task_name" in vals:
                raise UserError(_("The work package name cannot be changed after the work package starts."))
            if "project_id" in vals and vals["project_id"] and vals["project_id"] != rec.project_id.id:
                project = self.env["project.project"].sudo().search([("id", "=", vals["project_id"])], limit=1)
                if not project or not project.category:
                    raise ValidationError(_("The selected project must have a product category."))
                vals["category_id"] = project.category.id
            if vals.get("inventory_method") and vals["inventory_method"] != "full_rebuild":
                vals["is_supplementary_count"] = False
            if rec.state != "draft" and {"project_id", "category_id", "location_line_ids", "inventory_method", "comparison_dimension", "is_supplementary_count"}.intersection(vals) and not is_supplementary_action:
                raise UserError(_("Project, product category, location scope, counting method, comparison dimension, and supplementary count setting cannot be changed after the work package starts."))
        return super().write(vals)
