# -*- coding: utf-8 -*-

import base64
import io
from collections import defaultdict
from datetime import datetime, time, timedelta

import pytz
import xlsxwriter

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.osv import expression
from odoo.tools.float_utils import float_compare


class GeneralStockReport(models.Model):
    _name = "general.stock.report"
    _description = "General Stock Report"
    _order = "id desc"

    name = fields.Char(string="Name", compute="_compute_name", store=True, readonly=True, copy=False, index=True)
    date_from = fields.Date(string="Date From", required=True, default=lambda self: fields.Date.context_today(self), copy=False, index=True)
    date_to = fields.Date(string="Date To", required=True, default=lambda self: fields.Date.context_today(self), copy=False, index=True)
    project_id = fields.Many2one("project.project", string="Project", required=True, ondelete="restrict", copy=False, index=True)
    warehouse_id = fields.Many2one("stock.warehouse", string="Warehouse", required=True, ondelete="restrict", copy=False, index=True)
    location_id = fields.Many2one("stock.location", string="Location", domain=[("usage", "=", "internal")], ondelete="restrict", copy=False, index=True)
    state = fields.Selection([("draft", "Draft"), ("queued", "Queued"), ("running", "Running"), ("done", "Done"), ("failed", "Failed")], string="State", default="draft", required=True, readonly=True, copy=False, index=True)
    queue_job_id = fields.Many2one("queue.job", string="Queue Job", readonly=True, ondelete="set null", copy=False, index=True)
    calculation_error_message = fields.Text(string="Calculation Error", readonly=True, copy=False)
    opening_baseline_batch_id = fields.Many2one("blind.stock.count.clearance.batch", string="Opening Stocktake Baseline", readonly=True, ondelete="set null", copy=False, index=True)
    opening_baseline_datetime = fields.Datetime(string="Opening Baseline Time", readonly=True, copy=False, index=True)
    closing_baseline_batch_id = fields.Many2one("blind.stock.count.clearance.batch", string="Closing Stocktake Baseline", readonly=True, ondelete="set null", copy=False, index=True)
    closing_baseline_datetime = fields.Datetime(string="Closing Baseline Time", readonly=True, copy=False, index=True)
    opening_basis = fields.Selection([("stocktake", "Stocktake baseline"), ("current_quant", "Back-calculated from current stock"), ("mixed", "Mixed by product")], string="Opening Basis", readonly=True, copy=False)
    closing_basis = fields.Selection([("current_quant", "Current quant (direct or back-calculated)"), ("stocktake", "Stocktake baseline + movements")], string="Closing Basis", readonly=True, copy=False)
    refreshed_by_id = fields.Many2one("res.users", string="Last Refreshed By", readonly=True, copy=False, index=True)
    refreshed_datetime = fields.Datetime(string="Last Refreshed At", readonly=True, copy=False, index=True)
    line_ids = fields.One2many("general.stock.report.line", "report_id", string="Product Lines", readonly=True, copy=False)

    @api.depends("date_from", "date_to", "project_id", "warehouse_id", "location_id")
    def _compute_name(self):
        for rec in self:
            rec.name = "%s - %s - %s ~ %s%s" % (rec.project_id.display_name or "", rec.warehouse_id.display_name or "", rec.date_from or "", rec.date_to or "", " - %s" % rec.location_id.display_name if rec.location_id else "")

    def action_refresh_report(self):
        action = False
        for rec in self:
            rec.validate_report_filters()
            if rec.state in ("queued", "running"):
                raise ValidationError(_("A general stock report task is already queued or running for %s.") % rec.name)
            job = rec.with_delay(description=_("Refresh general stock report for %s") % rec.name, identity_key="wd_stock_report_general:%s" % rec.id, channel="root").job_refresh_report()
            queue_job = job.db_record() if job and hasattr(job, "db_record") else self.env["queue.job"]
            values = {"state": "queued", "calculation_error_message": False, "opening_baseline_batch_id": False, "opening_baseline_datetime": False, "closing_baseline_batch_id": False, "closing_baseline_datetime": False, "opening_basis": False, "closing_basis": False}
            if queue_job:
                values["queue_job_id"] = queue_job.id
            rec.write(values)
            action = {"type": "ir.actions.act_window", "res_model": rec._name, "res_id": rec.id, "view_mode": "form", "target": "current"}
        return action

    def validate_report_filters(self):
        for rec in self:
            if not rec.date_from or not rec.date_to or rec.date_from > rec.date_to:
                raise ValidationError(_("Date From and Date To are required, and Date From must not be later than Date To."))
            if rec.date_to > fields.Date.context_today(rec):
                raise ValidationError(_("Date To cannot be later than today."))
            project = self.env["project.project"].sudo().browse(rec.project_id.id).exists()
            if not project or not project.category:
                raise ValidationError(_("The selected project must have a product category."))
            warehouse = self.env["stock.warehouse"].sudo().browse(rec.warehouse_id.id).exists()
            if not warehouse:
                raise ValidationError(_("Select a valid warehouse."))
            location = self.env["stock.location"].sudo().browse(rec.location_id.id).exists() if rec.location_id else warehouse.view_location_id
            if not location or location.usage not in ("internal", "view"):
                raise ValidationError(_("Select a valid warehouse and an internal location."))
            if rec.location_id and location.usage != "internal":
                raise ValidationError(_("The selected location must be an internal location."))
            warehouse_location_ids = set(self.env["stock.location"].sudo().search([("id", "child_of", warehouse.view_location_id.id)]).ids)
            if rec.location_id and rec.location_id.id not in warehouse_location_ids:
                raise ValidationError(_("The selected location must belong to the selected warehouse."))
        return True

    def job_refresh_report(self):
        for rec in self:
            if rec.state != "queued":
                continue
            rec.write({"state": "running", "calculation_error_message": False})
            try:
                with self.env.cr.savepoint():
                    rec.refresh_report_data()
            except Exception as error:
                rec.write({"state": "failed", "calculation_error_message": str(error)})
        return True

    def refresh_report_data(self):
        for rec in self:
            rec.validate_report_filters()
            timezone_name = self.env.user.tz or "UTC"
            try:
                timezone = pytz.timezone(timezone_name)
            except pytz.UnknownTimeZoneError:
                raise ValidationError(_("Your user timezone is invalid."))
            today = fields.Date.context_today(rec)
            start_datetime = timezone.localize(datetime.combine(rec.date_from, time.min)).astimezone(pytz.UTC).replace(tzinfo=None)
            end_datetime = fields.Datetime.now() if rec.date_to == today else timezone.localize(datetime.combine(rec.date_to + timedelta(days=1), time.min)).astimezone(pytz.UTC).replace(tzinfo=None)
            project = self.env["project.project"].sudo().browse(rec.project_id.id).exists()
            warehouse = self.env["stock.warehouse"].sudo().browse(rec.warehouse_id.id).exists()
            scope_location = self.env["stock.location"].sudo().browse(rec.location_id.id).exists() if rec.location_id else warehouse.view_location_id
            location_model = self.env["stock.location"].sudo()
            location_ids = set(location_model.search([("id", "child_of", scope_location.id), ("usage", "=", "internal")]).ids)
            if not location_ids:
                raise ValidationError(_("The selected warehouse or location has no internal stock locations."))
            inbound_product_lines = self.env["world.depot.inbound.order.product"].sudo().search([("inbound_order_id.project", "=", project.id), ("product_id", "!=", False)])
            outbound_product_lines = self.env["world.depot.outbound.order.product"].sudo().search([("outbound_order_id.project", "=", project.id), ("product_id", "!=", False)])
            project_product_ids = set(inbound_product_lines.mapped("product_id").ids + outbound_product_lines.mapped("product_id").ids)
            product_domain = expression.OR([[('product_id.categ_id', '=', project.category.id)], [('product_id', 'in', list(project_product_ids))]]) if project_product_ids else [('product_id.categ_id', '=', project.category.id)]
            current_quant = rec.date_to == today
            move_line_model = self.env["stock.move.line"].sudo()
            product_model = self.env["product.product"].sudo()
            clearance_batch_model = self.env["blind.stock.count.clearance.batch"].sudo()
            picking_model = self.env["stock.picking"].sudo()
            covered_project_products = product_model.search([("id", "in", list(project_product_ids)), ("categ_id", "child_of", project.category.id)])
            uncovered_project_product_ids = project_product_ids - set(covered_project_products.ids)
            baseline_candidates = []
            clearance_batches = clearance_batch_model.search([("state", "=", "done"), ("work_package_id.category_id", "=", project.category.id), ("work_package_id.is_supplementary_count", "=", False)], order="id desc")
            for batch in clearance_batches:
                batch_location_ids = set(batch.work_package_id.location_line_ids.ids)
                if batch_location_ids and not location_ids.issubset(batch_location_ids):
                    continue
                clearance_pickings = picking_model.search([("blind_stock_count_clearance_batch_id", "=", batch.id), ("is_blind_stock_count_clearance", "=", True)])
                if clearance_pickings:
                    if any(picking.state != "done" or not picking.date_done for picking in clearance_pickings):
                        continue
                    baseline_datetime = max(clearance_pickings.mapped("date_done"))
                    baseline_line = move_line_model.search([("picking_id", "in", clearance_pickings.ids), ("state", "=", "done")], order="id desc", limit=1)
                    baseline_line_id = baseline_line.id
                elif batch.completed_at:
                    baseline_datetime = batch.completed_at
                    baseline_domain = [("state", "=", "done"), ("company_id", "=", warehouse.company_id.id), ("product_id.categ_id", "child_of", project.category.id), ("date", "<=", baseline_datetime), "|", ("location_id", "in", list(location_ids)), ("location_dest_id", "in", list(location_ids))]
                    baseline_line = move_line_model.search(baseline_domain, order="id desc", limit=1)
                    baseline_line_id = baseline_line.id
                else:
                    continue
                if not baseline_datetime or (clearance_pickings and not baseline_line_id):
                    continue
                baseline_candidates.append({"batch": batch, "datetime": baseline_datetime, "line_id": baseline_line_id or 0})
            opening_baseline = max((baseline for baseline in baseline_candidates if baseline["datetime"] <= start_datetime), key=lambda baseline: (baseline["datetime"], baseline["batch"].id), default=False)
            closing_baseline = max((baseline for baseline in baseline_candidates if baseline["datetime"] < end_datetime), key=lambda baseline: (baseline["datetime"], baseline["batch"].id), default=False)
            historical_quant_fallback = not current_quant and not opening_baseline
            if historical_quant_fallback:
                closing_baseline = False
            location_domain = expression.OR([[('location_id', 'in', list(location_ids))], [('location_dest_id', 'in', list(location_ids))]])
            move_line_domain = expression.AND([[('state', '=', 'done'), ('company_id', '=', warehouse.company_id.id)], product_domain, location_domain])
            if project.stock_report_date_mode != "business":
                move_line_domain.append(("date", ">=", start_datetime) if historical_quant_fallback else ("date", "<", end_datetime))
            move_lines = move_line_model.search(move_line_domain, order="date asc, id asc")
            outbound_product_model = self.env["world.depot.outbound.order.product"].sudo()
            quantity_data = defaultdict(lambda: {"opening_quantity": 0.0, "inbound_quantity": 0.0, "outbound_quantity": 0.0, "history_closing_quantity": 0.0, "post_period_movement_quantity": 0.0, "movement_seen": False, "anomalies": set()})
            historical_uncovered_product_ids = set()
            for move_line in move_lines:
                source_inside = move_line.location_id.id in location_ids
                destination_inside = move_line.location_dest_id.id in location_ids
                event_datetime = move_line.date
                if project.stock_report_date_mode == "business":
                    inbound_order = move_line.picking_id.inbound_order_id
                    outbound_product = outbound_product_model.browse(move_line.move_id.outbound_order_product_id.id) if move_line.move_id.outbound_order_product_id else outbound_product_model
                    outbound_order = move_line.picking_id.outbound_order_id or outbound_product.outbound_order_id
                    is_actual_inbound = move_line.location_id.usage != "internal" and move_line.location_dest_id.usage == "internal"
                    is_actual_outbound = move_line.location_id.usage == "internal" and move_line.location_dest_id.usage != "internal"
                    business_datetime = inbound_order.actual_inbound_datetime if is_actual_inbound and inbound_order else outbound_order.actual_outbound_datetime if is_actual_outbound and outbound_order else False
                    if business_datetime:
                        event_datetime = business_datetime
                    elif (is_actual_inbound and inbound_order or is_actual_outbound and outbound_order) and move_line.date < end_datetime:
                        raise ValidationError(_("An inbound or outbound order is missing its actual business datetime: %s.") % move_line.picking_id.display_name)
                product = move_line.product_id
                quantity = move_line.quantity_product_uom
                delta = (quantity if destination_inside else 0.0) - (quantity if source_inside else 0.0)
                if event_datetime >= end_datetime:
                    if historical_quant_fallback:
                        quantity_data[product.id]["post_period_movement_quantity"] += delta
                    continue
                if not current_quant and not historical_quant_fallback and product.id in uncovered_project_product_ids:
                    historical_uncovered_product_ids.add(product.id)
                event_key = (event_datetime, move_line.id)
                after_opening_baseline = opening_baseline and event_key > (opening_baseline["datetime"], opening_baseline["line_id"])
                after_closing_baseline = closing_baseline and event_key > (closing_baseline["datetime"], closing_baseline["line_id"])
                in_report_period = event_datetime >= start_datetime
                if not (after_opening_baseline or after_closing_baseline or in_report_period):
                    continue
                values = quantity_data[product.id]
                if after_opening_baseline:
                    values["movement_seen"] = True
                    if event_datetime < start_datetime:
                        values["opening_quantity"] += delta
                if after_closing_baseline:
                    values["history_closing_quantity"] += delta
                if in_report_period:
                    values["movement_seen"] = True
                    if destination_inside and not source_inside:
                        values["inbound_quantity"] += quantity
                    if source_inside and not destination_inside:
                        values["outbound_quantity"] += quantity
            if not current_quant and not historical_quant_fallback and historical_uncovered_product_ids:
                uncovered_product = product_model.browse(min(historical_uncovered_product_ids))
                raise ValidationError(_("The stocktake baseline does not cover project product %(product)s because its category is outside %(category)s.", product=uncovered_product.display_name, category=project.category.display_name))
            quant_model = self.env["stock.quant"].sudo()
            if current_quant or historical_quant_fallback:
                quant_domain = expression.AND([[('company_id', '=', warehouse.company_id.id), ('location_id', 'in', list(location_ids)), ('quantity', '!=', 0)], product_domain])
                quants = quant_model.search(quant_domain)
                for quant in quants:
                    quantity_data[quant.product_id.id]["quant_closing_quantity"] = quantity_data[quant.product_id.id].get("quant_closing_quantity", 0.0) + quant.quantity
            product_ids = sorted(quantity_data)
            products = {product.id: product for product in product_model.browse(product_ids).exists()}
            covered_products = product_model.search([("id", "in", product_ids), ("categ_id", "child_of", project.category.id)])
            covered_product_ids = set(covered_products.ids)
            uncovered_product_ids = set(product_ids) - covered_product_ids
            if not current_quant and not historical_quant_fallback and uncovered_product_ids:
                uncovered_product = products[next(iter(uncovered_product_ids))]
                raise ValidationError(_("The stocktake baseline does not cover project product %(product)s because its category is outside %(category)s.", product=uncovered_product.display_name, category=project.category.display_name))
            line_values_list = []
            for product_id, values in sorted(quantity_data.items()):
                product = products.get(product_id)
                if not product:
                    continue
                closing_quantity = values.get("quant_closing_quantity", 0.0) if current_quant else values.get("quant_closing_quantity", 0.0) - values["post_period_movement_quantity"] if historical_quant_fallback else values["history_closing_quantity"]
                product_has_baseline = bool(opening_baseline and product_id in covered_product_ids)
                opening_basis = "stocktake" if product_has_baseline else "current_quant"
                opening_quantity = values["opening_quantity"] if product_has_baseline else closing_quantity - values["inbound_quantity"] + values["outbound_quantity"]
                precision = product.uom_id.rounding
                if all(float_compare(quantity, 0.0, precision_rounding=precision) == 0 for quantity in (opening_quantity, values["inbound_quantity"], values["outbound_quantity"])) and float_compare(closing_quantity, 0.0, precision_rounding=precision) == 0:
                    continue
                if current_quant and opening_basis == "current_quant":
                    values["anomalies"].add(_("Opening quantity was back-calculated from current stock because no covered stocktake baseline exists before the report start."))
                    if float_compare(opening_quantity, 0.0, precision_rounding=precision) < 0:
                        values["anomalies"].add(_("The back-calculated opening is negative; movement history in the selected period needs reconciliation."))
                if historical_quant_fallback:
                    values["anomalies"].add(_("Historical closing stock was back-calculated from current quant using completed stock movements because no stocktake baseline covers the report start date."))
                    if float_compare(opening_quantity, 0.0, precision_rounding=precision) < 0:
                        values["anomalies"].add(_("The back-calculated opening is negative; movement history in the selected period needs reconciliation."))
                if current_quant and closing_baseline and product_id in covered_product_ids:
                    reconciliation_difference = values["history_closing_quantity"] - closing_quantity
                    reconciliation_status = "matched" if float_compare(reconciliation_difference, 0.0, precision_rounding=precision) == 0 else "mismatch"
                    if reconciliation_status == "mismatch":
                        values["anomalies"].add(_("Current stock differs from movements since the last completed stocktake by %s.") % reconciliation_difference)
                elif not current_quant and opening_baseline:
                    reconciliation_difference = opening_quantity + values["inbound_quantity"] - values["outbound_quantity"] - closing_quantity
                    reconciliation_status = "matched" if float_compare(reconciliation_difference, 0.0, precision_rounding=precision) == 0 else "mismatch"
                    if reconciliation_status == "mismatch":
                        values["anomalies"].add(_("Period movements differ from the stocktake-based closing balance by %s.") % reconciliation_difference)
                else:
                    reconciliation_difference = 0.0
                    reconciliation_status = "unavailable"
                if not current_quant and (float_compare(opening_quantity, 0.0, precision_rounding=precision) < 0 or float_compare(closing_quantity, 0.0, precision_rounding=precision) < 0):
                    values["anomalies"].add(_("Negative historical stock balance requires verification."))
                if not historical_quant_fallback and not values["movement_seen"] and float_compare(closing_quantity, 0.0, precision_rounding=precision) != 0:
                    values["anomalies"].add(_("Stock has no matching completed movement after its baseline."))
                if current_quant and not closing_baseline:
                    values["anomalies"].add(_("No completed stocktake baseline covers this report scope; current closing stock comes from quant."))
                if current_quant and product_id not in covered_product_ids:
                    values["anomalies"].add(_("This product is outside the stocktake category; its opening quantity was back-calculated from current stock."))
                line_values_list.append({"report_id": rec.id, "product_id": product.id, "product_code": product.default_code or product.barcode or "", "uom_id": product.uom_id.id, "opening_quantity": opening_quantity, "opening_basis": opening_basis, "inbound_quantity": values["inbound_quantity"], "outbound_quantity": values["outbound_quantity"], "closing_quantity": closing_quantity, "reconciliation_status": reconciliation_status, "reconciliation_difference": reconciliation_difference, "anomaly_message": "; ".join(sorted(values["anomalies"]))})
            rec.line_ids.unlink()
            if line_values_list:
                self.env["general.stock.report.line"].create(line_values_list)
            report_opening_basis = "stocktake" if opening_baseline and not uncovered_product_ids else "current_quant" if not opening_baseline else "mixed"
            rec.write({"state": "done", "calculation_error_message": False, "opening_baseline_batch_id": opening_baseline["batch"].id if opening_baseline else False, "opening_baseline_datetime": opening_baseline["datetime"] if opening_baseline else False, "closing_baseline_batch_id": closing_baseline["batch"].id if closing_baseline else False, "closing_baseline_datetime": closing_baseline["datetime"] if closing_baseline else False, "opening_basis": report_opening_basis, "closing_basis": "current_quant" if current_quant or historical_quant_fallback else "stocktake", "refreshed_by_id": self.env.user.id, "refreshed_datetime": fields.Datetime.now()})
        return True

    def action_view_report_lines(self):
        action = False
        for rec in self:
            action = {"type": "ir.actions.act_window", "name": _("General Stock Report Lines"), "res_model": "general.stock.report.line", "view_mode": "list,form", "domain": [("report_id", "=", rec.id)], "context": {"create": False, "edit": False}, "target": "current"}
        return action

    def action_export_excel(self):
        action = False
        for rec in self:
            if rec.state != "done":
                raise ValidationError(_("Please refresh the report before exporting."))
            lines = self.env["general.stock.report.line"].sudo().search([("report_id", "=", rec.id)], order="product_id, id")
            output = io.BytesIO()
            workbook = xlsxwriter.Workbook(output, {"in_memory": True})
            worksheet = workbook.add_worksheet("Product Stock")
            title_format = workbook.add_format({"bold": True, "font_size": 14, "align": "center"})
            label_format = workbook.add_format({"bold": True, "border": 1})
            value_format = workbook.add_format({"border": 1})
            header_format = workbook.add_format({"bold": True, "align": "center", "text_wrap": True, "bg_color": "#D9EAF7", "border": 1})
            text_format = workbook.add_format({"border": 1, "text_wrap": True})
            number_format = workbook.add_format({"border": 1, "num_format": "0.00"})
            headers = ["Product", "Product Code", "Unit", "Opening Quantity", "Opening Basis", "Inbound Quantity", "Outbound Quantity", "Closing Quantity", "Closing Basis", "Reconciliation", "Reconciliation Difference", "Anomaly"]
            worksheet.merge_range(0, 0, 0, len(headers) - 1, rec.name or "General Stock Report", title_format)
            worksheet.write(1, 0, "Project", label_format)
            worksheet.merge_range(1, 1, 1, 3, rec.project_id.display_name or "", value_format)
            worksheet.write(2, 0, "Warehouse", label_format)
            worksheet.merge_range(2, 1, 2, 3, rec.warehouse_id.display_name or "", value_format)
            worksheet.write(3, 0, "Location", label_format)
            worksheet.merge_range(3, 1, 3, 3, rec.location_id.complete_name or rec.warehouse_id.view_location_id.complete_name or "", value_format)
            worksheet.write(4, 0, "Period", label_format)
            worksheet.merge_range(4, 1, 4, 3, "%s to %s" % (rec.date_from or "", rec.date_to or ""), value_format)
            worksheet.write(5, 0, "Timezone / Refreshed At", label_format)
            refreshed_datetime = fields.Datetime.context_timestamp(rec, rec.refreshed_datetime).strftime("%Y-%m-%d %H:%M:%S") if rec.refreshed_datetime else ""
            worksheet.merge_range(5, 1, 5, 3, "%s / %s" % (self.env.user.tz or "UTC", refreshed_datetime), value_format)
            opening_baseline = "%s / %s" % (rec.opening_baseline_batch_id.display_name or "", rec.opening_baseline_datetime or "") if rec.opening_baseline_datetime else ""
            closing_baseline = "%s / %s" % (rec.closing_baseline_batch_id.display_name or "", rec.closing_baseline_datetime or "") if rec.closing_baseline_datetime else ""
            worksheet.write(6, 0, "Opening Baseline", label_format)
            worksheet.merge_range(6, 1, 6, 3, opening_baseline, value_format)
            worksheet.write(6, 4, "Closing Baseline", label_format)
            worksheet.merge_range(6, 5, 6, 7, closing_baseline, value_format)
            worksheet.write_row(7, 0, headers, header_format)
            worksheet.freeze_panes(8, 0)
            worksheet.autofilter(7, 0, 7 + len(lines), len(headers) - 1)
            worksheet.set_column(0, len(headers) - 1, 20)
            opening_basis_labels = dict(line._fields["opening_basis"].selection)
            reconciliation_labels = dict(lines[0]._fields["reconciliation_status"].selection) if lines else {}
            for row_index, line in enumerate(lines, start=8):
                values = [line.product_id.display_name or "", line.product_code or "", line.uom_id.name or "", line.opening_quantity, opening_basis_labels.get(line.opening_basis, ""), line.inbound_quantity, line.outbound_quantity, line.closing_quantity, dict(rec._fields["closing_basis"].selection).get(rec.closing_basis, ""), reconciliation_labels.get(line.reconciliation_status, ""), line.reconciliation_difference, line.anomaly_message or ""]
                for column_index, value in enumerate(values):
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        worksheet.write_number(row_index, column_index, value, number_format)
                    else:
                        worksheet.write(row_index, column_index, value or "", text_format)
            workbook.close()
            output.seek(0)
            attachment = self.env["ir.attachment"].create({"name": "General_Stock_%s.xlsx" % (rec.name or rec.id), "type": "binary", "datas": base64.b64encode(output.read()), "res_model": rec._name, "res_id": rec.id, "mimetype": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"})
            action = {"type": "ir.actions.act_url", "url": "/web/content/%s?download=true" % attachment.id, "target": "self"}
        return action


class GeneralStockReportLine(models.Model):
    _name = "general.stock.report.line"
    _description = "General Stock Report Line"
    _order = "product_id, id"

    report_id = fields.Many2one("general.stock.report", string="Report", required=True, readonly=True, ondelete="cascade", copy=False, index=True)
    product_id = fields.Many2one("product.product", string="Product", required=True, readonly=True, ondelete="restrict", copy=False, index=True)
    product_code = fields.Char(string="Product Code", readonly=True, copy=False, index=True)
    uom_id = fields.Many2one("uom.uom", string="Unit", readonly=True, copy=False)
    opening_quantity = fields.Float(string="Opening Quantity", readonly=True, copy=False)
    opening_basis = fields.Selection([("stocktake", "Stocktake baseline"), ("current_quant", "Back-calculated from current stock")], string="Opening Basis", readonly=True, copy=False)
    inbound_quantity = fields.Float(string="Inbound Quantity", readonly=True, copy=False)
    outbound_quantity = fields.Float(string="Outbound Quantity", readonly=True, copy=False)
    closing_quantity = fields.Float(string="Closing Quantity", readonly=True, copy=False)
    reconciliation_status = fields.Selection([("matched", "Matched"), ("mismatch", "Mismatch"), ("unavailable", "Not Available")], string="Reconciliation", readonly=True, copy=False)
    reconciliation_difference = fields.Float(string="Reconciliation Difference", readonly=True, copy=False)
    anomaly_message = fields.Char(string="Anomaly", readonly=True, copy=False)
