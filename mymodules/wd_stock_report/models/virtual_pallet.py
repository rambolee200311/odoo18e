# -*- coding: utf-8 -*-

from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


virtual_pallet_timezone = "Europe/Amsterdam"


class ProjectVirtualPalletConfiguration(models.Model):
    _inherit = "project.project"

    def write(self, values):
        if not {"package_generation_mode", "stock_report_date_mode"}.intersection(values):
            return super().write(values)
        scope_model = self.env["wd.virtual.pallet.scope"]
        scopes = scope_model.sudo().search([("project_id", "in", self.ids)])
        result = super().write(values)
        for scope in scopes:
            scope.request_lifecycle_rebuild(scope.effective_from)
        return result


def get_order_snapshot(order, direction, strict=True):
    if not order.project or order.project.package_generation_mode != "virtual_pallet":
        return {"eligible": False}
    if direction == "inbound":
        completed = order.type == "inbound" and order.state == "confirm" and order.status == "inbound"
        picking = order.stock_picking_id
        business_datetime = order.actual_inbound_datetime
        business_datetime_label = _("Actual Inbound Time")
        operation_type_name = "total number of inbound pallets入库总托盘数"
        vas_order_relation = "inbound_order_id"
    else:
        completed = order.type == "outbound" and order.state == "confirm"
        picking = order.picking_PICK
        business_datetime = order.actual_outbound_datetime
        business_datetime_label = _("Actual Outbound Datetime")
        operation_type_name = "total number of outbound pallets出库总托盘数"
        vas_order_relation = "outbound_order_id"
    if not completed or not picking or picking.state != "done":
        return {"eligible": False}
    vas_orders = order.env["wd.vas.order"].sudo().search([("order_type", "=", direction), ("state", "=", "submitted"), (vas_order_relation, "=", order.id)])
    operation_lines = vas_orders.mapped("line_ids").filtered(lambda line: (line.operation_type_id.name or "").strip().lower() == operation_type_name)
    pallet_quantity = float(sum(operation_lines.mapped("quantity_time")) or 0.0)
    if pallet_quantity < 0 or not pallet_quantity.is_integer():
        raise ValidationError(_("Pallet quantity for %(operation_type)s on work order %(order)s must be a non-negative integer.") % {"operation_type": operation_type_name, "order": order.billno or order.id})
    project = order.project
    if project.stock_report_date_mode == "business":
        operation_datetime = business_datetime
        if not operation_datetime:
            if strict:
                raise ValidationError(_("%(field_name)s is required for completed pallet operation %(operation)s because the project uses Order Business Date.") % {"field_name": business_datetime_label, "operation": order.billno or order.id})
            return {"eligible": False, "requires_rebuild": True, "project_id": project.id, "warehouse_id": order.warehouse.id or False, "quantity": int(pallet_quantity)}
    elif project.stock_report_date_mode == "validation":
        operation_datetime = picking.date_done
        if not operation_datetime:
            if strict:
                raise ValidationError(_("Completed pallet operation %s has no completed stock picking date.") % (order.billno or order.id))
            return {"eligible": False, "requires_rebuild": True, "project_id": project.id, "warehouse_id": order.warehouse.id or False, "quantity": int(pallet_quantity)}
    else:
        raise ValidationError(_("Project %s has an unsupported stock report date mode.") % project.display_name)
    operation_date = fields.Datetime.context_timestamp(order.with_context(tz=virtual_pallet_timezone), operation_datetime).date()
    return {"eligible": True, "project_id": order.project.id, "warehouse_id": order.warehouse.id, "date": operation_date, "datetime": operation_datetime, "quantity": int(pallet_quantity)}


def queue_order_scope_rebuild(order, snapshots, direction):
    new_snapshot = get_order_snapshot(order, direction, strict=False)
    old_snapshot = snapshots.get(order.id, {"eligible": False})
    if old_snapshot == new_snapshot:
        return
    scope_model = order.env["wd.virtual.pallet.scope"]
    scope_requests = {}
    if new_snapshot.get("eligible") and new_snapshot.get("date") and new_snapshot.get("project_id") and new_snapshot.get("warehouse_id"):
        existing_scope = scope_model.sudo().search([("project_id", "=", new_snapshot["project_id"]), ("warehouse_id", "=", new_snapshot["warehouse_id"])], limit=1)
        if not existing_scope:
            scope_model.create({"project_id": new_snapshot["project_id"], "warehouse_id": new_snapshot["warehouse_id"], "effective_from": new_snapshot["date"]})
    for snapshot in (old_snapshot, new_snapshot):
        if (not snapshot.get("eligible") and not snapshot.get("requires_rebuild")) or not snapshot.get("project_id") or not snapshot.get("warehouse_id"):
            continue
        scope = scope_model.sudo().search([("project_id", "=", snapshot["project_id"]), ("warehouse_id", "=", snapshot["warehouse_id"])], limit=1)
        if not scope:
            continue
        requested_date = snapshot.get("date") or scope.effective_from
        scope_requests[scope.id] = min(scope_requests.get(scope.id, requested_date), requested_date)
    for scope_id, requested_date in scope_requests.items():
        scope_model.browse(scope_id).request_lifecycle_rebuild(requested_date)


class VirtualPalletScope(models.Model):
    _name = "wd.virtual.pallet.scope"
    _description = "Virtual Pallet Lifecycle Scope"
    _order = "id desc"

    project_id = fields.Many2one("project.project", string="Project", required=True, ondelete="restrict", index=True, copy=False)
    warehouse_id = fields.Many2one("stock.warehouse", string="Warehouse", required=True, ondelete="restrict", index=True, copy=False)
    company_id = fields.Many2one("res.company", string="Company", related="warehouse_id.company_id", store=True, readonly=True, index=True)
    effective_from = fields.Date(string="Opening Balance Date", required=True, index=True, copy=False)
    state = fields.Selection([("ready", "Ready"), ("rebuilding", "Rebuilding"), ("failed", "Failed")], string="Lifecycle Status", required=True, default="ready", readonly=True, index=True, copy=False)
    pending_from = fields.Date(string="Rebuild From", readonly=True, copy=False, index=True)
    last_rebuild_datetime = fields.Datetime(string="Last Rebuilt At", readonly=True, copy=False)
    last_error = fields.Text(string="Last Error", readonly=True, copy=False)
    virtual_pallet_lines = fields.One2many("wd.virtual.pallet", "scope_id", string="Virtual Pallets", readonly=True, copy=False)
    virtual_pallet_count = fields.Integer(string="All Virtual Pallets", compute="_compute_virtual_pallet_counts")
    in_stock_virtual_pallet_count = fields.Integer(string="Currently in Stock", compute="_compute_virtual_pallet_counts")
    departed_virtual_pallet_count = fields.Integer(string="Simulated Departed", compute="_compute_virtual_pallet_counts")

    _sql_constraints = [("project_warehouse_scope_uniq", "unique(project_id, warehouse_id)", "A virtual pallet lifecycle is already initialized for this project and warehouse.")]

    @api.depends("virtual_pallet_lines", "virtual_pallet_lines.end_date")
    def _compute_virtual_pallet_counts(self):
        pallet_model = self.env["wd.virtual.pallet"].sudo()
        for rec in self:
            domain = [("scope_id", "=", rec.id)]
            rec.virtual_pallet_count = pallet_model.search_count(domain)
            rec.in_stock_virtual_pallet_count = pallet_model.search_count(domain + [("end_date", "=", False)])
            rec.departed_virtual_pallet_count = pallet_model.search_count(domain + [("end_date", "!=", False)])

    def action_open_virtual_pallet_lines(self):
        pallet_filter = self.env.context.get("pallet_filter", "all")
        for rec in self:
            domain = [("scope_id", "=", rec.id)]
            group_by = ["source_type", "start_date"]
            action_name = _("All Virtual Pallet Details")
            if pallet_filter == "in_stock":
                domain.append(("end_date", "=", False))
                action_name = _("Virtual Pallets Currently in Stock")
            elif pallet_filter == "departed":
                domain.append(("end_date", "!=", False))
                group_by = ["outbound_order_id", "end_date"]
                action_name = _("Simulated Departed Virtual Pallets")
            return {"type": "ir.actions.act_window", "name": action_name, "res_model": "wd.virtual.pallet", "view_mode": "list,form", "views": [(self.env.ref("wd_stock_report.view_wd_virtual_pallet_list").id, "list"), (False, "form")], "search_view_id": self.env.ref("wd_stock_report.view_wd_virtual_pallet_search").id, "domain": domain, "context": {"group_by": group_by}, "target": "current"}
        return False

    def request_lifecycle_rebuild(self, requested_date):
        for rec in self:
            rebuild_from = max(fields.Date.to_date(requested_date), rec.effective_from)
            rec.write({"state": "rebuilding", "last_error": False, "last_rebuild_datetime": fields.Datetime.now()})
            rec.invalidate_recordset(["pending_from"])
            if rec.pending_from:
                rebuild_from = min(rebuild_from, rec.pending_from)
            rec.write({"pending_from": rebuild_from})
            rec.with_delay(description="Rebuild virtual pallet FIFO lifecycle", identity_key="wd_virtual_pallet_scope:%s" % rec.id, channel="root").job_rebuild_lifecycle()
        return True

    def job_rebuild_lifecycle(self):
        for rec in self:
            self.env.cr.execute("SELECT id FROM wd_virtual_pallet_scope WHERE id = %s FOR UPDATE", [rec.id])
            rec.invalidate_recordset(["state", "pending_from"])
            rec.write({"state": "rebuilding", "last_rebuild_datetime": fields.Datetime.now()})
            rebuild_from = rec.pending_from or rec.effective_from
            try:
                with self.env.cr.savepoint():
                    rec.rebuild_lifecycle_from_date(rebuild_from)
            except Exception as error:
                rec.write({"state": "failed", "last_error": str(error)})
            else:
                rec.write({"state": "ready", "pending_from": False, "last_error": False, "last_rebuild_datetime": fields.Datetime.now()})
        return True

    def lock_for_charge_calculation(self):
        for rec in self:
            self.env.cr.execute("SELECT id FROM wd_virtual_pallet_scope WHERE id = %s FOR UPDATE", [rec.id])
            rec.invalidate_recordset(["state"])
            if rec.state != "ready":
                raise UserError(_("Virtual pallet lifecycle is not ready for %s / %s.") % (rec.project_id.display_name, rec.warehouse_id.display_name))
        return True

    def action_retry_lifecycle_rebuild(self):
        for rec in self:
            rec.request_lifecycle_rebuild(rec.effective_from)
        return True

    def rebuild_lifecycle_from_date(self, rebuild_from):
        pallet_model = self.env["wd.virtual.pallet"]
        for rec in self:
            scope_rebuild_from = max(fields.Date.to_date(rebuild_from), rec.effective_from)
            all_pallet_ids = pallet_model.sudo().search([("scope_id", "=", rec.id)]).ids
            all_pallets = pallet_model.browse(all_pallet_ids)
            delete_pallets = all_pallets.filtered(lambda pallet: pallet.source_type == "inbound" and pallet.start_date >= scope_rebuild_from)
            rewind_pallets = all_pallets.filtered(lambda pallet: pallet.start_date < scope_rebuild_from and pallet.end_date and pallet.end_date >= scope_rebuild_from)
            if rewind_pallets:
                rewind_pallets.write({"end_date": False, "outbound_datetime": False, "outbound_order_id": False})
            if delete_pallets:
                delete_pallets.unlink()
            active_pallets = {pallet.id: pallet for pallet in all_pallets - delete_pallets if pallet.start_date <= scope_rebuild_from and (not pallet.end_date or pallet.end_date >= scope_rebuild_from)}
            inbound_orders = self.env["world.depot.inbound.order"].sudo().search([("project", "=", rec.project_id.id), ("warehouse", "=", rec.warehouse_id.id), ("type", "=", "inbound"), ("state", "=", "confirm"), ("status", "=", "inbound")], order="id")
            outbound_orders = self.env["world.depot.outbound.order"].sudo().search([("project", "=", rec.project_id.id), ("warehouse", "=", rec.warehouse_id.id), ("type", "=", "outbound"), ("state", "=", "confirm")], order="id")
            events = defaultdict(lambda: {"inbound": [], "outbound": []})
            for order in inbound_orders:
                snapshot = get_order_snapshot(order, "inbound")
                if snapshot.get("eligible") and snapshot["date"] >= scope_rebuild_from:
                    events[snapshot["date"]]["inbound"].append((order, snapshot))
            for order in outbound_orders:
                snapshot = get_order_snapshot(order, "outbound")
                if snapshot.get("eligible") and snapshot["date"] >= scope_rebuild_from:
                    events[snapshot["date"]]["outbound"].append((order, snapshot))
            sequence_model = self.env["ir.sequence"]
            for movement_date in sorted(events):
                for order, snapshot in events[movement_date]["inbound"]:
                    pallet_quantity = snapshot["quantity"]
                    for offset in range(0, pallet_quantity, 1000):
                        values_list = [{"name": sequence_model.next_by_code("wd.virtual.pallet") or "New", "scope_id": rec.id, "company_id": rec.company_id.id, "project_id": rec.project_id.id, "warehouse_id": rec.warehouse_id.id, "start_date": movement_date, "inbound_datetime": snapshot["datetime"], "source_type": "inbound", "inbound_order_id": order.id, "source_index": index} for index in range(offset + 1, min(offset + 1000, pallet_quantity) + 1)]
                        created_pallets = pallet_model.create(values_list)
                        for pallet in created_pallets:
                            active_pallets[pallet.id] = pallet
                for order, snapshot in events[movement_date]["outbound"]:
                    pallet_quantity = snapshot["quantity"]
                    available_pallets = sorted((pallet for pallet in active_pallets.values() if pallet.start_date <= movement_date), key=lambda pallet: (pallet.start_date, pallet.id))
                    selected_pallets = available_pallets[:pallet_quantity]
                    if selected_pallets:
                        pallet_model.browse([pallet.id for pallet in selected_pallets]).write({"end_date": movement_date, "outbound_datetime": snapshot["datetime"], "outbound_order_id": order.id})
                        for pallet in selected_pallets:
                            active_pallets.pop(pallet.id, None)
        return True


class VirtualPallet(models.Model):
    _name = "wd.virtual.pallet"
    _description = "Virtual Pallet"
    _order = "id desc"

    name = fields.Char(string="Virtual Pallet No.", required=True, readonly=True, default="New", copy=False, index=True)
    scope_id = fields.Many2one("wd.virtual.pallet.scope", string="Lifecycle Scope", required=True, ondelete="cascade", index=True, copy=False)
    company_id = fields.Many2one("res.company", string="Company", required=True, index=True, copy=False)
    project_id = fields.Many2one("project.project", string="Project", required=True, ondelete="restrict", index=True, copy=False)
    warehouse_id = fields.Many2one("stock.warehouse", string="Warehouse", required=True, ondelete="restrict", index=True, copy=False)
    start_date = fields.Date(string="Start Date", required=True, index=True, copy=False)
    end_date = fields.Date(string="Simulated Outbound Date", index=True, copy=False)
    inbound_datetime = fields.Datetime(string="Inbound Time Basis", readonly=True, copy=False)
    outbound_datetime = fields.Datetime(string="Outbound Time Basis", readonly=True, copy=False)
    source_type = fields.Selection([("opening", "Opening Balance"), ("inbound", "Inbound Order")], string="Source Type", required=True, default="inbound", index=True, copy=False)
    inbound_order_id = fields.Many2one("world.depot.inbound.order", string="Inbound Order", ondelete="set null", index=True, copy=False)
    outbound_order_id = fields.Many2one("world.depot.outbound.order", string="Outbound Order", ondelete="set null", index=True, copy=False)
    opening_balance_line_id = fields.Many2one("wd.virtual.pallet.opening.balance.line", string="Opening Balance Batch", ondelete="restrict", index=True, copy=False)
    source_index = fields.Integer(string="Source Pallet Index", required=True, default=0, copy=False)

    _sql_constraints = [("inbound_source_pallet_uniq", "unique(inbound_order_id, source_index)", "This inbound order has already generated this virtual pallet."), ("opening_source_pallet_uniq", "unique(opening_balance_line_id, source_index)", "This opening balance batch has already generated this virtual pallet.")]

    @api.model_create_multi
    def create(self, vals_list):
        sequence_model = self.env["ir.sequence"]
        for values in vals_list:
            if not values.get("name") or values["name"] == "New":
                values["name"] = sequence_model.next_by_code("wd.virtual.pallet") or "New"
        return super().create(vals_list)

    @api.constrains("start_date", "end_date", "scope_id", "project_id", "warehouse_id", "company_id")
    def validate_virtual_pallet_scope(self):
        for rec in self:
            if rec.end_date and rec.end_date < rec.start_date:
                raise ValidationError(_("Simulated outbound date cannot be earlier than the virtual pallet start date."))
            if rec.scope_id and (rec.scope_id.project_id != rec.project_id or rec.scope_id.warehouse_id != rec.warehouse_id or rec.scope_id.company_id != rec.company_id):
                raise ValidationError(_("Virtual pallet project, warehouse, and company must match its lifecycle scope."))


class VirtualPalletOpeningBalance(models.Model):
    _name = "wd.virtual.pallet.opening.balance"
    _description = "Virtual Pallet Opening Balance"
    _order = "id desc"
    _rec_name = "effective_from"

    project_id = fields.Many2one("project.project", string="Project", required=True, ondelete="restrict", index=True, copy=False)
    warehouse_id = fields.Many2one("stock.warehouse", string="Warehouse", required=True, ondelete="restrict", index=True, copy=False)
    effective_from = fields.Date(string="Opening Balance Date", required=True, index=True, copy=False)
    state = fields.Selection([("draft", "Draft"), ("initialized", "Initialized")], string="Status", required=True, default="draft", readonly=True, copy=False, index=True)
    scope_id = fields.Many2one("wd.virtual.pallet.scope", string="FIFO Lifecycle", readonly=True, ondelete="restrict", copy=False, index=True)
    cohort_lines = fields.One2many("wd.virtual.pallet.opening.balance.line", "opening_balance_id", string="Opening Pallet Cohorts", copy=False)

    def action_initialize(self):
        for rec in self:
            if rec.state != "draft":
                raise UserError(_("This opening balance has already been initialized."))
            if rec.project_id.package_generation_mode != "virtual_pallet":
                raise ValidationError(_("Set Package Generation Mode to Work Order Virtual Pallets on the project before initializing its opening balance."))
            if not rec.cohort_lines:
                raise ValidationError(_("Add at least one opening pallet cohort."))
            scope_model = self.env["wd.virtual.pallet.scope"]
            existing_scope = scope_model.sudo().search([("project_id", "=", rec.project_id.id), ("warehouse_id", "=", rec.warehouse_id.id)], limit=1)
            if existing_scope:
                raise UserError(_("Virtual pallet lifecycle is already initialized for this project and warehouse."))
            scope = scope_model.create({"project_id": rec.project_id.id, "warehouse_id": rec.warehouse_id.id, "effective_from": rec.effective_from})
            for line in rec.cohort_lines:
                if line.start_date > rec.effective_from:
                    raise ValidationError(_("Opening pallet start date must be on or before the opening balance date."))
                if line.quantity <= 0:
                    raise ValidationError(_("Opening pallet quantity must be greater than zero."))
            pallet_model = self.env["wd.virtual.pallet"]
            sequence_model = self.env["ir.sequence"]
            for line in rec.cohort_lines:
                for offset in range(0, line.quantity, 1000):
                    values_list = [{"name": sequence_model.next_by_code("wd.virtual.pallet") or "New", "scope_id": scope.id, "company_id": scope.company_id.id, "project_id": scope.project_id.id, "warehouse_id": scope.warehouse_id.id, "start_date": line.start_date, "source_type": "opening", "opening_balance_line_id": line.id, "source_index": index} for index in range(offset + 1, min(offset + 1000, line.quantity) + 1)]
                    pallet_model.create(values_list)
            rec.write({"scope_id": scope.id, "state": "initialized"})
            scope.request_lifecycle_rebuild(rec.effective_from)
            return {"type": "ir.actions.act_window", "name": _("Virtual Pallet Opening Balance"), "res_model": rec._name, "view_mode": "form", "res_id": rec.id, "target": "current"}
        return True

    def write(self, values):
        for rec in self:
            if rec.state == "initialized" and {"project_id", "warehouse_id", "effective_from", "cohort_lines", "scope_id", "state"}.intersection(values):
                raise UserError(_("An initialized opening balance cannot be changed."))
        return super().write(values)

    def unlink(self):
        for rec in self:
            if rec.state == "initialized":
                raise UserError(_("An initialized opening balance cannot be deleted."))
        return super().unlink()


class VirtualPalletOpeningBalanceLine(models.Model):
    _name = "wd.virtual.pallet.opening.balance.line"
    _description = "Virtual Pallet Opening Balance Batch"
    _order = "id desc"

    opening_balance_id = fields.Many2one("wd.virtual.pallet.opening.balance", string="Opening Balance", required=True, ondelete="cascade", index=True, copy=False)
    start_date = fields.Date(string="Original Inbound Date", required=True)
    quantity = fields.Integer(string="Pallet Quantity", required=True, default=1)

    @api.constrains("start_date", "quantity", "opening_balance_id")
    def validate_opening_pallet_quantity(self):
        for rec in self:
            if rec.quantity <= 0:
                raise ValidationError(_("Opening pallet quantity must be greater than zero."))
            if rec.opening_balance_id and rec.start_date > rec.opening_balance_id.effective_from:
                raise ValidationError(_("Opening pallet start date must be on or before the opening balance date."))
            if rec.opening_balance_id and rec.opening_balance_id.state != "draft":
                raise UserError(_("An initialized opening balance cannot accept new batches."))

    def write(self, values):
        for rec in self:
            if rec.opening_balance_id.state == "initialized":
                raise UserError(_("An initialized opening balance batch cannot be changed."))
        return super().write(values)

    def unlink(self):
        for rec in self:
            if rec.opening_balance_id.state == "initialized":
                raise UserError(_("An initialized opening balance batch cannot be deleted."))
        return super().unlink()


class VirtualPalletInboundOrder(models.Model):
    _inherit = "world.depot.inbound.order"

    @api.model
    def create(self, values):
        rec = super().create(values)
        queue_order_scope_rebuild(rec, {}, "inbound")
        return rec

    def write(self, values):
        tracked_fields = {"type", "state", "status", "pallets", "project", "warehouse", "stock_picking_id", "i_date", "actual_inbound_datetime"}
        snapshots = {rec.id: get_order_snapshot(rec, "inbound", strict=False) for rec in self} if tracked_fields.intersection(values) else {}
        result = super().write(values)
        for rec in self:
            if snapshots:
                queue_order_scope_rebuild(rec, snapshots, "inbound")
        return result


class VirtualPalletOutboundOrder(models.Model):
    _inherit = "world.depot.outbound.order"

    @api.model
    def create(self, values):
        rec = super().create(values)
        queue_order_scope_rebuild(rec, {}, "outbound")
        return rec

    def write(self, values):
        tracked_fields = {"type", "state", "pallets", "project", "warehouse", "picking_Out", "picking_Out_date", "actual_outbound_datetime", "o_date"}
        snapshots = {rec.id: get_order_snapshot(rec, "outbound", strict=False) for rec in self} if tracked_fields.intersection(values) else {}
        result = super().write(values)
        for rec in self:
            if snapshots:
                queue_order_scope_rebuild(rec, snapshots, "outbound")
        return result


class VirtualPalletVasOrder(models.Model):
    _inherit = "wd.vas.order"

    def get_lifecycle_sources(self):
        sources = {}
        for rec in self:
            if rec.order_type == "inbound" and rec.inbound_order_id:
                sources[("inbound", rec.inbound_order_id.id)] = rec.inbound_order_id
            elif rec.order_type == "outbound" and rec.outbound_order_id:
                sources[("outbound", rec.outbound_order_id.id)] = rec.outbound_order_id
        return sources

    def capture_lifecycle_sources(self):
        sources = self.get_lifecycle_sources()
        snapshots = {key: get_order_snapshot(source_order, key[0], strict=False) for key, source_order in sources.items()}
        return sources, snapshots

    def queue_lifecycle_sources(self, sources, snapshots):
        sources.update(self.get_lifecycle_sources())
        for key, source_order in sources.items():
            queue_order_scope_rebuild(source_order, {source_order.id: snapshots.get(key, {"eligible": False})}, key[0])
        return True

    @api.model_create_multi
    def create(self, values_list):
        records = super().create(values_list)
        for rec in records.filtered(lambda item: item.state == "submitted"):
            sources = rec.get_lifecycle_sources()
            rec.queue_lifecycle_sources(sources, {})
        return records

    def write(self, values):
        tracked_fields = {"state", "order_type", "inbound_order_id", "outbound_order_id", "line_ids"}
        if not tracked_fields.intersection(values):
            return super().write(values)
        sources, snapshots = self.capture_lifecycle_sources()
        result = super().write(values)
        self.queue_lifecycle_sources(sources, snapshots)
        return result

    def action_write(self, values):
        tracked_fields = {"state", "order_type", "inbound_order_id", "outbound_order_id", "line_ids"}
        if not tracked_fields.intersection(values):
            return super().action_write(values)
        sources, snapshots = self.capture_lifecycle_sources()
        result = super().action_write(values)
        self.queue_lifecycle_sources(sources, snapshots)
        return result


class VirtualPalletStockPicking(models.Model):
    _inherit = "stock.picking"

    def write(self, values):
        if not {"date_done", "state"}.intersection(values):
            return super().write(values)
        inbound_snapshots = {order.id: get_order_snapshot(order, "inbound", strict=False) for order in self.mapped("inbound_order_id")}
        outbound_snapshots = {order.id: get_order_snapshot(order, "outbound", strict=False) for order in self.mapped("outbound_order_id")}
        result = super().write(values)
        for rec in self:
            if rec.inbound_order_id:
                queue_order_scope_rebuild(rec.inbound_order_id, inbound_snapshots, "inbound")
            if rec.outbound_order_id:
                queue_order_scope_rebuild(rec.outbound_order_id, outbound_snapshots, "outbound")
        return result

