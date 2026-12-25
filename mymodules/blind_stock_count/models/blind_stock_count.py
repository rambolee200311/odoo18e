# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class BlindStockCount(models.Model):
    _name = "blind.stock.count"
    _inherit = ["mail.thread"]
    _description = "Blind Stock Count"
    _order = "id desc"

    name = fields.Char(string="Blind Stock Count", required=True, readonly=True, copy=False, default=lambda self: self.env["ir.sequence"].next_by_code("blind.stock.count") or _("New"))
    date = fields.Datetime(string="Count Date", required=True, default=fields.Datetime.now, copy=False, tracking=True)
    work_package_id = fields.Many2one("blind.stock.count.work.package", string="Work Package", copy=False, index=True, tracking=True)
    product_category_id = fields.Many2one(related="work_package_id.category_id", string="Product Category", readonly=True)
    location_id = fields.Many2one("stock.location", string="Count Location", required=True, copy=False, index=True, domain=[("usage", "=", "internal")], tracking=True)
    state = fields.Selection([("draft", "Draft"), ("counting", "Counting"), ("done", "Done"), ("cancel", "Cancelled")], string="Status", required=True, default="draft", copy=False, index=True, tracking=True)
    recount_round = fields.Integer(string="Count Round", required=True, default=1, copy=False, index=True, tracking=True)
    recounted_from_id = fields.Many2one("blind.stock.count", string="Recounted From", ondelete="restrict", copy=False, index=True, readonly=True)
    recount_lines = fields.One2many("blind.stock.count", "recounted_from_id", string="Recounts", copy=False)
    is_replaced = fields.Boolean(string="Replaced", default=False, readonly=True, copy=False, index=True, tracking=True)
    is_empty_location_confirmed = fields.Boolean(string="Location Confirmed Empty", readonly=True, copy=False, index=True)
    can_return_to_counting = fields.Boolean(compute="compute_can_return_to_counting")
    pallet_lines = fields.One2many("blind.stock.count.pallet", "blind_stock_count_id", string="Pallets", copy=False)
    check_lines = fields.One2many("blind.stock.count.check", "blind_stock_count_id", string="Checks", copy=False)
    note = fields.Text(string="Notes", copy=False, tracking=True)

    @api.constrains("work_package_id", "location_id")
    def check_work_package_and_location(self):
        for rec in self:
            if not rec.work_package_id:
                continue
            if rec.location_id.usage != "internal":
                raise ValidationError(_("The count location must be an internal location."))
            if rec.work_package_id.location_line_ids and rec.location_id not in rec.work_package_id.location_line_ids:
                raise ValidationError(_("The count location is outside the selected work package location scope."))

    @api.constrains("location_id", "recounted_from_id")
    def check_recount_location(self):
        for rec in self:
            if rec.recounted_from_id and rec.location_id != rec.recounted_from_id.location_id:
                raise ValidationError(_("A recount must use the same location as its source blind stock count."))

    @api.depends("state", "is_replaced", "work_package_id.state", "work_package_id.inventory_method", "variance_review_id.state", "recount_lines.state")
    def compute_can_return_to_counting(self):
        active_recounted_ids = set(self.env["blind.stock.count"].sudo().search([("recounted_from_id", "in", self.ids), ("state", "!=", "cancel")]).mapped("recounted_from_id").ids) if self else set()
        can_manage = self.env.user.has_group("blind_stock_count.group_blind_stock_count_administrator") or self.env.user.has_group("base.group_system")
        for rec in self:
            can_return_before_review = rec.work_package_id.inventory_method == "full_rebuild" or (rec.work_package_id.inventory_method == "variance_review" and rec.work_package_id.state == "in_progress" and not rec.variance_review_id)
            can_return_pending_review = rec.work_package_id.inventory_method == "variance_review" and rec.work_package_id.state in ("in_progress", "review") and rec.variance_review_id.state == "pending_review"
            rec.can_return_to_counting = can_manage and rec.state == "done" and not rec.is_replaced and rec.id not in active_recounted_ids and (can_return_before_review or can_return_pending_review)

    @api.model_create_multi
    def create(self, vals_list):
        work_package_model = self.env["blind.stock.count.work.package"]
        active_count_keys = set()
        for vals in vals_list:
            vals["is_replaced"] = False
            work_package = work_package_model.sudo().search([("id", "=", vals.get("work_package_id"))], limit=1)
            if not work_package:
                raise UserError(_("A work package is required to create a blind stock count."))
            if work_package.state != "in_progress":
                raise UserError(_("Blind stock counts can only be created in an in-progress work package."))
            location_id = vals.get("location_id")
            if not location_id:
                raise UserError(_("A count location is required to create a blind stock count."))
            self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [work_package.id, location_id])
            active_count_key = (work_package.id, location_id)
            if active_count_key in active_count_keys:
                raise UserError(_("Only one draft or counting blind stock count can be created for the same work package and location."))
            active_count = self.sudo().search([("work_package_id", "=", work_package.id), ("location_id", "=", location_id), ("state", "in", ["draft", "counting"])], limit=1)
            if active_count:
                raise UserError(_("Blind stock count %s is already draft or counting for this work package and location. Continue that record instead.") % active_count.name)
            active_count_keys.add(active_count_key)
            source_count = self.sudo().search([("id", "=", vals.get("recounted_from_id")), ("state", "=", "done")], limit=1)
            if vals.get("recounted_from_id"):
                if not source_count or source_count.is_replaced:
                    raise UserError(_("Only the current completed blind stock count can be recounted."))
                if source_count.work_package_id != work_package or vals.get("location_id") != source_count.location_id.id:
                    raise UserError(_("A recount must use the same work package and location as its source blind stock count."))
                if self.sudo().search_count([("recounted_from_id", "=", source_count.id), ("state", "!=", "cancel")]):
                    raise UserError(_("A recount already exists for this blind stock count."))
                vals["recount_round"] = source_count.recount_round + 1
            else:
                effective_count = self.get_effective_count(work_package.id, vals.get("location_id"))
                if effective_count:
                    raise UserError(_("A completed blind stock count already exists for this work package and location. Create a recount from that record instead."))
                vals["recount_round"] = 1
        return super().create(vals_list)

    @api.model
    def get_effective_count(self, work_package_id, location_id, excluded_count_id=False):
        domain = [("work_package_id", "=", work_package_id), ("location_id", "=", location_id), ("state", "=", "done"), ("is_replaced", "=", False)]
        if excluded_count_id:
            domain.append(("id", "!=", excluded_count_id))
        return self.sudo().search(domain, order="id desc", limit=1)

    def check_product_for_count(self, product):
        product_model = self.env["product.product"]
        for rec in self:
            if not rec.work_package_id or not rec.product_category_id:
                raise UserError(_("Select a work package with a product category."))
            for product_rec in product:
                if not product_model.sudo().search([("id", "=", product_rec.id), ("categ_id", "child_of", rec.product_category_id.id)], limit=1):
                    raise UserError(_("The product does not belong to the selected work package category."))
        return True

    def action_start_counting(self):
        for rec in self:
            if rec.state != "draft":
                raise UserError(_("Only draft blind stock counts can be started."))
            if not rec.work_package_id or not rec.product_category_id:
                raise UserError(_("Select a work package with a product category."))
            if rec.location_id.usage != "internal":
                raise UserError(_("The count location must be an internal location."))
            if rec.work_package_id.location_line_ids and rec.location_id not in rec.work_package_id.location_line_ids:
                raise UserError(_("The count location is outside the selected work package location scope."))
            rec.write({"state": "counting"})
        return True

    def action_done(self):
        count_model = self.env["blind.stock.count"]
        for rec in self:
            if rec.state != "counting":
                raise UserError(_("Only active blind stock counts can be completed."))
            effective_count = count_model.get_effective_count(rec.work_package_id.id, rec.location_id.id, rec.id)
            if rec.recounted_from_id:
                if rec.recounted_from_id.state != "done":
                    raise UserError(_("The source blind stock count is no longer available for recounting."))
                if effective_count and effective_count.id != rec.recounted_from_id.id:
                    raise UserError(_("Another completed blind stock count is already effective for this work package and location."))
                if not rec.recounted_from_id.is_replaced:
                    rec.recounted_from_id.with_context(blind_stock_count_recount_action=True).write({"is_replaced": True})
            elif effective_count:
                raise UserError(_("A completed blind stock count is already effective for this work package and location. Create a recount from that record instead."))
            rec.write({"state": "done"})
        return True

    def action_return_to_counting(self):
        for rec in self:
            if rec.state != "done":
                raise UserError(_("Only completed blind stock counts can be returned to counting."))
            rec.write({"state": "counting"})
        return True

    def action_create_check(self):
        check_model = self.env["blind.stock.count.check"]
        for rec in self:
            if rec.state != "done":
                raise UserError(_("Only completed blind stock counts can be checked."))
            check = check_model.create({"blind_stock_count_id": rec.id})
            return {"type": "ir.actions.act_window", "res_model": "blind.stock.count.check", "view_mode": "form", "res_id": check.id, "target": "current"}

    def action_create_recount(self):
        count_model = self.env["blind.stock.count"]
        for rec in self:
            if rec.state != "done" or rec.is_replaced:
                raise UserError(_("Only the current completed blind stock count can be recounted."))
            recount = count_model.create({"work_package_id": rec.work_package_id.id, "location_id": rec.location_id.id, "recounted_from_id": rec.id})
            return {"type": "ir.actions.act_window", "res_model": "blind.stock.count", "view_mode": "form", "res_id": recount.id, "target": "current"}

    def action_cancel(self):
        for rec in self:
            if rec.state not in ("draft", "counting"):
                raise UserError(_("Only draft or counting blind stock counts can be cancelled."))
            rec.write({"state": "cancel"})
        return True

    def action_open_continue_scan(self):
        for rec in self:
            if rec.state != "counting":
                raise UserError(_("Only active blind stock counts can continue scanning."))
            return {"type": "ir.actions.client", "tag": "blind_stock_count.scan", "target": "main", "params": {"blind_stock_count_id": rec.id}}

    def action_open_from_work_package(self):
        for rec in self:
            return {"type": "ir.actions.act_window", "name": _("Blind Stock Count"), "res_model": "blind.stock.count", "view_mode": "form", "res_id": rec.id, "target": "current"}

    def write(self, vals):
        line_model = self.env["blind.stock.count.line"]
        loose_line_model = self.env["blind.stock.count.loose.line"]
        changed_location_keys = set()
        for rec in self:
            is_replacement_update = set(vals) == {"is_replaced"} and self.env.context.get("blind_stock_count_recount_action")
            is_return_to_counting = set(vals) == {"state"} and vals.get("state") == "counting" and rec.state == "done"
            is_receipt_queue_update = set(vals).issubset({"receipt_generation_state", "receipt_generation_error", "receipt_queue_job_id"}) and self.env.context.get("blind_stock_count_receipt_queue_action")
            is_variance_completion_update = set(vals).issubset({"completed_at", "completed_by_id"}) and self.env.context.get("blind_stock_count_variance_completion_action")
            is_variance_review_update = set(vals) == {"variance_review_id"} and self.env.context.get("blind_stock_count_variance_review_action")
            is_empty_confirmation_update = set(vals) == {"is_empty_location_confirmed"} and self.env.context.get("blind_stock_count_empty_confirmation_action")
            if "is_empty_location_confirmed" in vals and not is_empty_confirmation_update:
                raise UserError(_("The empty-location confirmation is managed by the blind stock count completion action."))
            if is_return_to_counting:
                if not (self.env.user.has_group("blind_stock_count.group_blind_stock_count_administrator") or self.env.user.has_group("base.group_system")):
                    raise UserError(_("Only a warehouse manager or system administrator can return a completed blind stock count to counting."))
                if rec.is_replaced or self.sudo().search_count([("recounted_from_id", "=", rec.id), ("state", "!=", "cancel")]):
                    raise UserError(_("A blind stock count with an active recount cannot be returned to counting."))
            if rec.state in ("done", "cancel") and not (is_replacement_update or is_return_to_counting or is_receipt_queue_update or is_variance_completion_update or is_variance_review_update):
                raise UserError(_("Completed or cancelled blind stock counts cannot be changed."))
            if "is_replaced" in vals and not is_replacement_update:
                raise UserError(_("The replacement status is managed by the recount completion action."))
            if "recounted_from_id" in vals:
                raise UserError(_("The recount source cannot be changed."))
            if rec.state == "counting" and "work_package_id" in vals and not (set(vals) == {"work_package_id"} and not rec.work_package_id and vals.get("work_package_id")):
                raise UserError(_("The work package cannot be changed after counting starts."))
            if "location_id" in vals and vals["location_id"] and rec.location_id.id != vals["location_id"] and rec.work_package_id:
                self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [rec.work_package_id.id, vals["location_id"]])
                location_key = (rec.work_package_id.id, vals["location_id"])
                if location_key in changed_location_keys:
                    raise UserError(_("Only one draft or counting blind stock count can use the same work package and location."))
                active_count = self.sudo().search([("work_package_id", "=", rec.work_package_id.id), ("location_id", "=", vals["location_id"]), ("state", "in", ["draft", "counting"]), ("id", "not in", self.ids)], limit=1)
                if active_count:
                    raise UserError(_("Blind stock count %s is already draft or counting for this work package and location. Continue that record instead.") % active_count.name)
                changed_location_keys.add(location_key)
            if vals.get("state") == "done" and not rec.is_empty_location_confirmed and not line_model.sudo().search_count([("blind_stock_count_id", "=", rec.id)]) and not loose_line_model.sudo().search_count([("blind_stock_count_id", "=", rec.id)]):
                raise UserError(_("Record at least one product line before completing the blind stock count."))
            if vals.get("state") == "done" and self.get_effective_count(rec.work_package_id.id, rec.location_id.id, rec.id):
                raise UserError(_("A completed blind stock count is already effective for this work package and location."))
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.state != "draft":
                raise UserError(_("Only draft blind stock counts can be deleted."))
        return super().unlink()

    @api.model
    def get_scannable_work_packages(self):
        work_packages = self.env["blind.stock.count.work.package"].sudo().search(["|", ("state", "=", "in_progress"), "&", ("state", "=", "done"), ("count_lines.state", "in", ["draft", "counting"])], order="id desc")
        return [{"id": rec.id, "name": rec.display_name, "category_name": rec.category_id.display_name, "owner_name": rec.owner_id.display_name, "comparison_dimension": rec.comparison_dimension, "location_names": ", ".join(rec.location_line_ids.mapped("display_name"))} for rec in work_packages]

    @api.model
    def get_pda_home_access(self):
        user = self.env.user
        return {"can_count": user.has_group("blind_stock_count.group_blind_stock_count_user") or user.has_group("base.group_system"), "can_check": user.has_group("blind_stock_count.group_blind_stock_count_checker") or user.has_group("base.group_system"), "can_manage_work_packages": user.has_group("blind_stock_count.group_blind_stock_count_administrator") or user.has_group("base.group_system")}

    @api.model
    def get_continue_scan_data(self, count_id):
        count = self.sudo().search([("id", "=", count_id), ("state", "in", ["draft", "counting", "done"])], limit=1)
        if not count:
            raise UserError(_("The blind stock count was not found."))
        if not count.work_package_id:
            raise UserError(_("Select a work package on the blind stock count before continuing PDA scanning."))
        if count.state != "done" and count.work_package_id.state not in ("in_progress", "done"):
            raise UserError(_("The work package is not active."))
        pallets = self.env["blind.stock.count.pallet"].sudo().search([("blind_stock_count_id", "=", count.id)], order="id desc")
        pallet_data = pallets.get_scan_data()
        loose_lines = self.env["blind.stock.count.loose.line"].sudo().search([("blind_stock_count_id", "=", count.id)], order="id desc")
        can_return_to_counting = count.state == "done" and count.work_package_id.state == "in_progress" and not count.is_replaced and not self.env["blind.stock.count"].sudo().search_count([("recounted_from_id", "=", count.id), ("state", "!=", "cancel")]) and (self.env.user.has_group("blind_stock_count.group_blind_stock_count_administrator") or self.env.user.has_group("base.group_system"))
        return {"work_package": {"id": count.work_package_id.id, "name": count.work_package_id.display_name, "comparison_dimension": count.comparison_dimension, "inventory_method": count.inventory_method}, "count": {"id": count.id, "name": count.name, "state": count.state, "location_name": count.location_id.display_name, "recount_round": count.recount_round, "comparison_dimension": count.comparison_dimension, "inventory_method": count.inventory_method, "can_return_to_counting": can_return_to_counting}, "pallets": pallet_data if isinstance(pallet_data, list) else [pallet_data] if pallet_data else [], "loose_lines": [{"id": line.id, "product_id": line.product_id.id, "name": line.product_id.display_name, "barcode": line.product_barcode or "", "tracking": line.product_tracking, "lot_name": line.lot_name or "", "counted_qty": line.counted_qty} for line in loose_lines]}

    @api.model
    def action_verify_count_location(self, count_id, barcode):
        count = self.sudo().search([("id", "=", count_id), ("state", "in", ["draft", "counting"])], limit=1)
        if not count:
            raise UserError(_("The unfinished blind stock count was not found."))
        barcode = (barcode or "").strip()
        if not barcode:
            raise UserError(_("Please scan the count location."))
        locations = self.env["stock.location"].sudo().search([("usage", "=", "internal"), "|", "|", ("barcode", "=", barcode), ("complete_name", "=", barcode), ("name", "=", barcode)], limit=2)
        if not locations:
            raise UserError(_("No internal location matches this barcode."))
        if len(locations) > 1:
            raise UserError(_("More than one internal location matches this barcode."))
        if locations != count.location_id:
            raise UserError(_("The scanned location does not match the blind stock count location."))
        if count.state == "draft":
            self.browse(count.id).action_start_counting()
            count = self.sudo().browse(count.id)
        next_item = _("product") if count.comparison_dimension == "product" else _("pallet")
        return {"count": {"id": count.id, "name": count.name, "location_name": count.location_id.display_name, "recount_round": count.recount_round, "comparison_dimension": count.comparison_dimension, "inventory_method": count.inventory_method}, "message": _("Location verified. Now scan a %s.") % next_item}

    @api.model
    def get_pda_count_list(self, work_package_id):
        work_package = self.env["blind.stock.count.work.package"].sudo().search([("id", "=", work_package_id)], limit=1)
        if not work_package:
            raise UserError(_("The blind stock count work package was not found."))
        if work_package.state not in ("in_progress", "done"):
            raise UserError(_("The work package is not active."))
        counts = self.sudo().search([("work_package_id", "=", work_package.id)], order="id desc")
        return [{"id": rec.id, "name": rec.name, "date": rec.date, "work_package_name": rec.work_package_id.display_name, "location_id": rec.location_id.id, "location_name": rec.location_id.display_name, "recount_round": rec.recount_round, "comparison_dimension": rec.comparison_dimension, "recounted_from_name": rec.recounted_from_id.name or "", "is_replaced": rec.is_replaced, "state": rec.state} for rec in counts]

    @api.model
    def search_pda_locations(self, work_package_id, search_term="", exact_match=False):
        work_package = self.env["blind.stock.count.work.package"].sudo().search([("id", "=", work_package_id)], limit=1)
        if not work_package or not work_package.category_id:
            raise UserError(_("Please select a work package with a product category."))
        if work_package.state != "in_progress":
            raise UserError(_("The work package is not active."))
        search_term = (search_term or "").strip()
        domain = [("usage", "=", "internal")]
        if work_package.location_line_ids:
            domain.append(("id", "in", work_package.location_line_ids.ids))
        if search_term:
            operator = "=" if exact_match else "ilike"
            domain.extend(["|", "|", ("barcode", operator, search_term), ("complete_name", operator, search_term), ("name", operator, search_term)])
        locations = self.env["stock.location"].sudo().search(domain, order="complete_name, id", limit=2 if exact_match else 20)
        return [{"id": rec.id, "name": rec.display_name, "barcode": rec.barcode or ""} for rec in locations]

    @api.model
    def action_scan_location(self, work_package_id, barcode, location_id=False):
        work_package = self.env["blind.stock.count.work.package"].sudo().search([("id", "=", work_package_id)], limit=1)
        if not work_package or not work_package.category_id:
            raise UserError(_("Please select a work package with a product category."))
        if work_package.state != "in_progress":
            raise UserError(_("The work package is not active."))
        barcode = (barcode or "").strip()
        locations = self.env["stock.location"].sudo().search([("usage", "=", "internal"), ("id", "=", location_id)], limit=1) if location_id else self.env["stock.location"].sudo().search([("usage", "=", "internal"), "|", "|", ("barcode", "=", barcode), ("complete_name", "=", barcode), ("name", "=", barcode)], limit=2)
        if not location_id and not barcode:
            raise UserError(_("Please scan an internal location."))
        if not locations:
            raise UserError(_("No internal location matches this barcode."))
        if len(locations) > 1:
            raise UserError(_("More than one internal location matches this barcode."))
        if work_package.location_line_ids and locations not in work_package.location_line_ids:
            raise UserError(_("The scanned location is outside the selected work package location scope."))
        count = self.create({"work_package_id": work_package.id, "location_id": locations.id, "state": "counting"})
        next_item = _("product") if count.comparison_dimension == "product" else _("pallet")
        return {"count": {"id": count.id, "name": count.name, "location_name": count.location_id.display_name, "recount_round": count.recount_round, "comparison_dimension": count.comparison_dimension, "inventory_method": count.inventory_method}, "message": _("Location scanned. Now scan a %s.") % next_item}

    @api.model
    def action_scan_package(self, count_id, barcode):
        count = self.sudo().search([("id", "=", count_id), ("state", "=", "counting")], limit=1)
        if not count:
            raise UserError(_("The active blind stock count was not found."))
        if count.comparison_dimension != "pallet":
            raise UserError(_("This work package counts by product total. Scan a product instead."))
        barcode = (barcode or "").strip()
        if not barcode:
            raise UserError(_("Please scan a pallet."))
        packages = self.env["stock.quant.package"].sudo().search(["|", ("barcode", "=", barcode), ("name", "=", barcode)], limit=2)
        if not packages:
            raise UserError(_("No pallet matches this barcode."))
        if len(packages) > 1:
            raise UserError(_("More than one pallet matches this barcode."))
        pallet = self.browse(count.id).record_pallet_scan(packages)
        return {"pallet": pallet.get_scan_data(), "message": _("Pallet scanned. Now scan a product.")}

    @api.model
    def classify_scan_value(self, pallet_id, barcode):
        pallet = self.env["blind.stock.count.pallet"].sudo().search([("id", "=", pallet_id), ("state", "=", "counting")], limit=1)
        if not pallet:
            raise UserError(_("The active blind stock count pallet was not found."))
        barcode = (barcode or "").strip()
        if not barcode:
            raise UserError(_("Please scan a product barcode."))
        packages = self.env["stock.quant.package"].sudo().search(["|", ("barcode", "=", barcode), ("name", "=", barcode)], limit=2)
        if len(packages) > 1:
            raise UserError(_("More than one pallet matches this barcode."))
        if packages:
            scanned_pallet = self.browse(pallet.blind_stock_count_id.id).record_pallet_scan(packages)
            return {"scan_type": "pallet", "pallet": scanned_pallet.get_scan_data()}
        product_model = self.env["product.product"]
        products = product_model.sudo().search([("barcode", "=", barcode)], limit=2)
        if not products:
            return {"scan_type": "not_product"}
        if len(products) > 1:
            raise UserError(_("More than one product matches this barcode."))
        product = products[0]
        if not product_model.sudo().search([("id", "=", product.id), ("categ_id", "child_of", pallet.blind_stock_count_id.product_category_id.id)], limit=1):
            return {"scan_type": "out_of_scope", "product_name": product.display_name}
        manual_line = self.env["blind.stock.count.line"].sudo().search([("blind_stock_count_pallet_id", "=", pallet.id), ("product_id", "=", products.id), ("lot_name", "=", False)], order="id desc", limit=1)
        scanned_serial_count = self.env["blind.stock.count.line"].sudo().search_count([("blind_stock_count_pallet_id", "=", pallet.id), ("product_id", "=", products.id), ("lot_name", "!=", False)])
        return {"scan_type": "product", "product": {"id": product.id, "name": product.display_name, "barcode": product.barcode or "", "tracking": product.tracking, "manual_line_id": manual_line.id if manual_line else False, "counted_qty": manual_line.counted_qty if manual_line else "", "scanned_serial_count": scanned_serial_count}}

    @api.model
    def action_scan_product(self, pallet_id, barcode):
        scan_result = self.classify_scan_value(pallet_id, barcode)
        if scan_result["scan_type"] == "pallet":
            raise UserError(_("A pallet barcode was scanned. Now scan a product."))
        if scan_result["scan_type"] == "not_product":
            raise UserError(_("No product matches this barcode."))
        if scan_result["scan_type"] == "out_of_scope":
            raise UserError(_("Product %s does not belong to the current work package product category.") % scan_result["product_name"])
        return {"product": scan_result["product"], "message": _("Product scanned.")}

    @api.model
    def action_scan_serial_numbers(self, pallet_id, product_id, barcode):
        pallet = self.env["blind.stock.count.pallet"].sudo().search([("id", "=", pallet_id), ("state", "=", "counting")], limit=1)
        product = self.env["product.product"].sudo().search([("id", "=", product_id)], limit=1)
        if not pallet or not product:
            raise UserError(_("The active pallet or product was not found."))
        if product.tracking != "serial":
            raise UserError(_("This product does not use serial numbers."))
        pallet.blind_stock_count_id.check_product_for_count(product)
        serial_numbers = [serial_number.strip() for serial_number in (barcode or "").replace("，", ",").split(",")]
        if not serial_numbers or any(not serial_number for serial_number in serial_numbers):
            raise UserError(_("Enter one or more serial numbers separated by commas."))
        if len(serial_numbers) != len(set(serial_numbers)):
            raise UserError(_("The same serial number cannot be entered twice."))
        recount_source_ids = []
        recount_source = pallet.blind_stock_count_id.recounted_from_id
        while recount_source:
            recount_source_ids.append(recount_source.id)
            recount_source = recount_source.recounted_from_id
        duplicate_domain = [("work_package_id", "=", pallet.blind_stock_count_id.work_package_id.id), ("product_id", "=", product.id), ("lot_name", "in", serial_numbers), ("product_tracking", "=", "serial"), ("state", "!=", "cancel"), ("blind_stock_count_id", "not in", recount_source_ids)]
        duplicate_line = self.env["blind.stock.count.line"].sudo().search(duplicate_domain, limit=1)
        if duplicate_line:
            raise UserError(_("Serial number %s is already recorded in blind stock count %s, pallet %s, product %s.") % (duplicate_line.lot_name, duplicate_line.blind_stock_count_id.name, duplicate_line.blind_stock_count_pallet_id.package_id.name, duplicate_line.product_id.display_name))
        product_lines = self.env["blind.stock.count.line"].create([{"blind_stock_count_pallet_id": pallet.id, "product_id": product.id, "lot_name": serial_number, "counted_qty": 1.0} for serial_number in serial_numbers])
        scanned_serial_count = self.env["blind.stock.count.line"].sudo().search_count([("blind_stock_count_pallet_id", "=", pallet.id), ("product_id", "=", product.id), ("lot_name", "!=", False)])
        return {"created_count": len(serial_numbers), "line_ids": product_lines.ids, "pallet": pallet.get_scan_data(), "scanned_serial_count": scanned_serial_count, "message": _("%s serial number(s) recorded.") % len(serial_numbers)}

    @api.model
    def action_add_lot_quantity(self, pallet_id, product_id, lot_name, quantity):
        pallet = self.env["blind.stock.count.pallet"].sudo().search([("id", "=", pallet_id), ("state", "=", "counting")], limit=1)
        product = self.env["product.product"].sudo().search([("id", "=", product_id)], limit=1)
        if not pallet or not product:
            raise UserError(_("The active pallet or product was not found."))
        if product.tracking != "lot":
            raise UserError(_("This product does not use batch tracking."))
        pallet.blind_stock_count_id.check_product_for_count(product)
        lot_name = (lot_name or "").strip()
        if not lot_name:
            raise UserError(_("Enter a batch number."))
        try:
            quantity = float(quantity)
        except (TypeError, ValueError):
            raise UserError(_("Enter a valid counted quantity."))
        if quantity <= 0:
            raise UserError(_("The counted quantity must be greater than zero."))
        line_model = self.env["blind.stock.count.line"]
        product_line = line_model.sudo().search([("blind_stock_count_pallet_id", "=", pallet.id), ("product_id", "=", product.id), ("lot_name", "=", lot_name), ("state", "!=", "cancel")], limit=1)
        if product_line:
            product_line = line_model.browse(product_line.id)
            product_line.write({"counted_qty": product_line.counted_qty + quantity})
        else:
            product_line = line_model.create({"blind_stock_count_pallet_id": pallet.id, "product_id": product.id, "lot_name": lot_name, "counted_qty": quantity})
        return {"line_ids": product_line.ids, "pallet": pallet.get_scan_data(), "message": _("Batch quantity recorded.")}

    @api.model
    def action_add_manual_quantity(self, pallet_id, product_id, quantity):
        pallet = self.env["blind.stock.count.pallet"].sudo().search([("id", "=", pallet_id), ("state", "=", "counting")], limit=1)
        product = self.env["product.product"].sudo().search([("id", "=", product_id)], limit=1)
        if not pallet or not product:
            raise UserError(_("The active pallet or product was not found."))
        if product.tracking != "none":
            raise UserError(_("This product requires serial number scanning."))
        pallet.blind_stock_count_id.check_product_for_count(product)
        try:
            quantity = float(quantity)
        except (TypeError, ValueError):
            raise UserError(_("Enter a valid counted quantity."))
        if quantity <= 0:
            raise UserError(_("The counted quantity must be greater than zero."))
        line_model = self.env["blind.stock.count.line"]
        product_line = line_model.sudo().search([("blind_stock_count_pallet_id", "=", pallet.id), ("product_id", "=", product.id), ("lot_name", "=", False)], order="id desc", limit=1)
        if product_line:
            product_line = line_model.browse(product_line.id)
            product_line.write({"counted_qty": quantity})
        else:
            product_line = line_model.create({"blind_stock_count_pallet_id": pallet.id, "product_id": product.id, "counted_qty": quantity})
        return {"line_ids": product_line.ids, "pallet": pallet.get_scan_data(), "message": _("Quantity recorded.")}

    @api.model
    def classify_loose_scan_value(self, count_id, barcode):
        count = self.sudo().search([("id", "=", count_id), ("state", "=", "counting")], limit=1)
        barcode = (barcode or "").strip()
        if not count or not barcode:
            raise UserError(_("An active blind stock count and product barcode are required."))
        if count.comparison_dimension != "product":
            raise UserError(_("This work package counts by pallet. Scan a pallet instead."))
        products = self.env["product.product"].sudo().search([("barcode", "=", barcode)], limit=2)
        if not products:
            return {"scan_type": "not_product"}
        if len(products) > 1:
            raise UserError(_("More than one product matches this barcode."))
        product = products[0]
        if not self.env["product.product"].sudo().search([("id", "=", product.id), ("categ_id", "child_of", count.product_category_id.id)], limit=1):
            return {"scan_type": "out_of_scope", "product_name": product.display_name}
        loose_line_model = self.env["blind.stock.count.loose.line"]
        manual_line = loose_line_model.sudo().search([("blind_stock_count_id", "=", count.id), ("product_id", "=", product.id), ("lot_name", "=", False)], order="id desc", limit=1)
        scanned_serial_count = loose_line_model.sudo().search_count([("blind_stock_count_id", "=", count.id), ("product_id", "=", product.id), ("lot_name", "!=", False)])
        return {"scan_type": "product", "product": {"id": product.id, "name": product.display_name, "barcode": product.barcode or "", "tracking": product.tracking, "manual_line_id": manual_line.id if manual_line else False, "counted_qty": manual_line.counted_qty if manual_line else "", "scanned_serial_count": scanned_serial_count}}

    @api.model
    def action_scan_loose_serial_numbers(self, count_id, product_id, barcode):
        count = self.sudo().search([("id", "=", count_id), ("state", "=", "counting")], limit=1)
        product = self.env["product.product"].sudo().search([("id", "=", product_id)], limit=1)
        if not count or not product or product.tracking != "serial":
            raise UserError(_("An active blind stock count and serial-tracked product are required."))
        if count.comparison_dimension != "product":
            raise UserError(_("This work package counts by pallet. Scan a pallet instead."))
        serial_numbers = [serial_number.strip() for serial_number in (barcode or "").replace("，", ",").split(",")]
        if not serial_numbers or any(not serial_number for serial_number in serial_numbers) or len(serial_numbers) != len(set(serial_numbers)):
            raise UserError(_("Enter unique serial numbers separated by commas."))
        loose_lines = self.env["blind.stock.count.loose.line"].create([{"blind_stock_count_id": count.id, "product_id": product.id, "lot_name": serial_number, "counted_qty": 1.0} for serial_number in serial_numbers])
        scan_data = self.get_continue_scan_data(count.id)
        return {"line_ids": loose_lines.ids, "loose_lines": scan_data["loose_lines"], "message": _("%s product total serial number(s) recorded.") % len(serial_numbers)}

    @api.model
    def action_add_loose_lot_quantity(self, count_id, product_id, lot_name, quantity):
        count = self.sudo().search([("id", "=", count_id), ("state", "=", "counting")], limit=1)
        product = self.env["product.product"].sudo().search([("id", "=", product_id)], limit=1)
        if not count or not product or product.tracking != "lot":
            raise UserError(_("An active blind stock count and batch-tracked product are required."))
        if count.comparison_dimension != "product":
            raise UserError(_("This work package counts by pallet. Scan a pallet instead."))
        try:
            quantity = float(quantity)
        except (TypeError, ValueError):
            raise UserError(_("Enter a valid counted quantity."))
        if quantity <= 0 or not (lot_name or "").strip():
            raise UserError(_("Enter a batch number and a positive counted quantity."))
        line_model = self.env["blind.stock.count.loose.line"]
        product_line = line_model.sudo().search([("blind_stock_count_id", "=", count.id), ("product_id", "=", product.id), ("lot_name", "=", lot_name.strip()), ("state", "!=", "cancel")], limit=1)
        if product_line:
            product_line = line_model.browse(product_line.id)
            product_line.write({"counted_qty": product_line.counted_qty + quantity})
        else:
            product_line = line_model.create({"blind_stock_count_id": count.id, "product_id": product.id, "lot_name": lot_name.strip(), "counted_qty": quantity})
        return {"line_ids": product_line.ids, "loose_lines": self.get_continue_scan_data(count.id)["loose_lines"], "message": _("Product total batch quantity recorded.")}

    @api.model
    def action_add_loose_manual_quantity(self, count_id, product_id, quantity):
        count = self.sudo().search([("id", "=", count_id), ("state", "=", "counting")], limit=1)
        product = self.env["product.product"].sudo().search([("id", "=", product_id)], limit=1)
        if not count or not product or product.tracking != "none":
            raise UserError(_("An active blind stock count and non-tracked product are required."))
        if count.comparison_dimension != "product":
            raise UserError(_("This work package counts by pallet. Scan a pallet instead."))
        try:
            quantity = float(quantity)
        except (TypeError, ValueError):
            raise UserError(_("Enter a valid counted quantity."))
        if quantity <= 0:
            raise UserError(_("The counted quantity must be greater than zero."))
        line_model = self.env["blind.stock.count.loose.line"]
        product_line = line_model.sudo().search([("blind_stock_count_id", "=", count.id), ("product_id", "=", product.id), ("lot_name", "=", False), ("state", "!=", "cancel")], limit=1)
        if product_line:
            product_line = line_model.browse(product_line.id)
            product_line.write({"counted_qty": quantity})
        else:
            product_line = line_model.create({"blind_stock_count_id": count.id, "product_id": product.id, "counted_qty": quantity})
        return {"line_ids": product_line.ids, "loose_lines": self.get_continue_scan_data(count.id)["loose_lines"], "message": _("Product total quantity recorded.")}

    @api.model
    def action_delete_line(self, line_id):
        line_model = self.env["blind.stock.count.line"]
        line = line_model.sudo().search([("id", "=", line_id), ("state", "=", "counting")], limit=1)
        if not line:
            raise UserError(_("The active blind stock count line was not found."))
        pallet_id = line.blind_stock_count_pallet_id.id
        product_id = line.product_id.id
        line_model.browse(line.id).unlink()
        pallet = self.env["blind.stock.count.pallet"].sudo().search([("id", "=", pallet_id), ("state", "=", "counting")], limit=1)
        scanned_serial_count = line_model.sudo().search_count([("blind_stock_count_pallet_id", "=", pallet.id), ("product_id", "=", product_id), ("lot_name", "!=", False)])
        return {"pallet": pallet.get_scan_data(), "product_id": product_id, "scanned_serial_count": scanned_serial_count, "message": _("Recorded line deleted.")}
