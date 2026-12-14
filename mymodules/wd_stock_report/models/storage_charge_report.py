# -*- coding: utf-8 -*-

import base64
import calendar
import io
import json
import os
from datetime import datetime, time, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools.misc import xlsxwriter


class StorageChargeReport(models.Model):
    _name = "storage.charge.report"
    _description = "Storage Charge Report"
    _order = "id desc"

    name = fields.Char(string="Name", compute="_compute_name", store=True, readonly=True, copy=False, index=True)
    project_id = fields.Many2one("project.project", string="Project", required=True, ondelete="restrict", copy=False, index=True)
    warehouse_id = fields.Many2one("stock.warehouse", string="Warehouse", ondelete="restrict", copy=False, index=True)
    location_id = fields.Many2one("stock.location", string="Location", domain=[("usage", "=", "internal")], ondelete="restrict", copy=False, index=True)
    date_from = fields.Date(string="Date From", required=True, default=lambda self: fields.Date.context_today(self).replace(day=1), copy=False, index=True)
    date_to = fields.Date(string="Date To", required=True, default=fields.Date.context_today, copy=False, index=True)
    quotation_id = fields.Many2one("charge.quotation", string="Quotation", readonly=True, copy=False, index=True, ondelete="restrict")
    storage_calculation_logic = fields.Selection([("reserved_capacity_pallet_day_tiered", "Reserved Capacity + Excess Tiered Pallet Day"), ("reserved_capacity_pallet_week_tiered", "Reserved Capacity + Excess Tiered Pallet Week")], string="Calculation Logic", readonly=True, copy=False, index=True)
    storage_billing_unit = fields.Selection([("pallet_day", "Pallet Day"), ("pallet_week", "Pallet Week")], string="Excess Billing Unit", copy=False, index=True)
    week_from = fields.Char(string="Week From", copy=False)
    week_to = fields.Char(string="Week To", copy=False)
    currency_id = fields.Many2one("res.currency", string="Currency", readonly=True, copy=False, ondelete="restrict")
    base_fee = fields.Monetary(string="Reserved Capacity Base Fee", currency_field="currency_id", readonly=True, copy=False)
    excess_fee = fields.Monetary(string="Excess Storage Fee", currency_field="currency_id", readonly=True, copy=False)
    total_fee = fields.Monetary(string="Storage Fee Total", currency_field="currency_id", readonly=True, copy=False)
    state = fields.Selection([("draft", "Draft"), ("queued", "Queued"), ("running", "Running"), ("calculated", "Calculated"), ("failed", "Failed")], string="Status", default="draft", required=True, readonly=True, copy=False, index=True)
    queue_job_id = fields.Many2one("queue.job", string="Queue Job", readonly=True, ondelete="set null", copy=False, index=True)
    calculation_error_message = fields.Text(string="Calculation Error", readonly=True, copy=False)
    calculated_by_id = fields.Many2one("res.users", string="Calculated By", readonly=True, copy=False, index=True, ondelete="restrict")
    calculated_datetime = fields.Datetime(string="Calculated At", readonly=True, copy=False, index=True)
    line_ids = fields.One2many("storage.charge.report.line", "report_id", string="Charge Lines", readonly=True, copy=False)

    @api.depends("project_id", "warehouse_id", "location_id", "date_from", "date_to")
    def _compute_name(self):
        for rec in self:
            scope_name = rec.location_id.complete_name or rec.location_id.display_name or rec.warehouse_id.display_name or _("All Internal Locations")
            rec.name = "%s - %s - %s ~ %s" % (rec.project_id.display_name or "", scope_name, rec.date_from or "", rec.date_to or "")

    @api.model
    def get_available_billing_weeks(self, date_from, date_to):
        date_from = fields.Date.to_date(date_from)
        date_to = fields.Date.to_date(date_to)
        if not date_from or not date_to or date_from.day != 1 or date_to != date_from.replace(day=calendar.monthrange(date_from.year, date_from.month)[1]):
            return []
        week_options = []
        week_monday = date_from - timedelta(days=date_from.weekday())
        while week_monday <= date_to:
            week_sunday = week_monday + timedelta(days=6)
            if week_sunday >= date_from and week_monday <= date_to:
                iso_week = week_monday.isocalendar()
                week_options.append({"value": week_monday.isoformat(), "week_to": week_sunday.isoformat(), "label": "%s年第%s周（%s ~ %s）" % (iso_week.year, iso_week.week, week_monday, week_sunday)})
            week_monday += timedelta(days=7)
        return week_options

    @api.onchange("project_id")
    def onchange_project_id(self):
        for rec in self:
            rec.week_from = False
            rec.week_to = False
            quotation = rec.project_id.sudo().quotation_id.sudo() if rec.project_id else self.env["charge.quotation"]
            if not quotation or quotation.state != "active" or not quotation.is_active:
                rec.storage_billing_unit = False
                continue
            excess_lines = self.env["charge.quotation.line"].sudo().search([("quotation_id", "=", quotation.id), ("tab_category", "=", "storage"), ("storage_charge_role", "=", "excess"), ("active", "=", True)], order="id")
            rec.storage_billing_unit = excess_lines[:1].storage_billing_unit or False

    @api.onchange("storage_billing_unit")
    def onchange_storage_billing_unit(self):
        for rec in self:
            if rec.storage_billing_unit != "pallet_week":
                rec.week_from = False
                rec.week_to = False

    def action_calculate_report(self):
        if os.getenv("QUEUE_JOB__NO_DELAY") or self.env.context.get("queue_job__no_delay"):
            raise UserError(_("Queue workers must be enabled before submitting storage charge calculation tasks."))
        action = False
        for rec in self:
            if rec.date_from > rec.date_to:
                raise ValidationError(_("Date From must not be later than Date To."))
            if rec.state in ("queued", "running"):
                raise UserError(_("A storage charge calculation task is already queued or running for %s.") % rec.name)
            job = rec.with_delay(description=_("Calculate storage charge report for %s") % rec.name, identity_key="wd_stock_report_storage_charge:%s:%s" % (rec._name, rec.id), channel="root").job_calculate_report()
            queue_job = job.db_record() if job and hasattr(job, "db_record") else self.env["queue.job"]
            values = {"state": "queued", "calculation_error_message": False}
            if queue_job:
                values["queue_job_id"] = queue_job.id
            rec.write(values)
            action = {"type": "ir.actions.act_window", "res_model": rec._name, "res_id": rec.id, "view_mode": "form", "target": "current"}
        return action

    def job_calculate_report(self):
        for rec in self:
            if rec.state != "queued":
                continue
            rec.write({"state": "running", "calculation_error_message": False})
            try:
                with self.env.cr.savepoint():
                    rec.calculate_report_data()
            except Exception as error:
                rec.write({"state": "failed", "calculation_error_message": str(error)})
        return True

    def calculate_report_data(self):
        move_line_model = self.env["stock.move.line"].sudo()
        report_line_model = self.env["storage.charge.report.line"]
        detail_line_model = self.env["storage.charge.report.detail.line"]
        tier_line_model = self.env["storage.charge.report.tier.line"]
        for rec in self:
            if rec.date_from > rec.date_to:
                raise ValidationError(_("Date From must not be later than Date To."))
            location = rec.location_id or rec.warehouse_id.view_location_id
            filters = {"project_id": rec.project_id.id, "warehouse_id": rec.warehouse_id.id or False, "location_id": location.id or False, "date_from": rec.date_from, "date_to": rec.date_to, "timezone": self.env.user.tz or "UTC", "week_from": rec.week_from or False, "week_to": rec.week_to or False}
            configuration = move_line_model.get_storage_charge_configuration(filters)
            if rec.storage_billing_unit and rec.storage_billing_unit != configuration["billing_unit"]:
                raise ValidationError(_("The selected billing unit does not match the active storage quotation."))
            if not rec.storage_billing_unit:
                rec.storage_billing_unit = configuration["billing_unit"]
            if configuration["billing_unit"] == "pallet_day":
                if rec.week_from or rec.week_to:
                    raise ValidationError(_("Week filters can only be used with pallet-week billing."))
                charge_data = move_line_model.get_reserved_capacity_pallet_day_charge_data(filters)
                source_lines = charge_data["daily_lines"]
            else:
                charge_data = move_line_model.get_reserved_capacity_pallet_week_charge_data(filters)
                source_lines = charge_data["weekly_lines"]
            rec.line_ids.unlink()
            tier_configuration_map = {tier_line["quotation_line_id"]: tier_line for tier_line in configuration["tier_lines"]}
            line_values_list = []
            for source_line in source_lines:
                period_from = source_line.get("week_monday") or source_line["date"]
                period_to = source_line.get("week_sunday") or source_line["date"]
                tier_count_map = {}
                for detail in source_line["excess_details"]:
                    tier_count_map[detail["tier_quotation_line_id"]] = tier_count_map.get(detail["tier_quotation_line_id"], 0) + 1
                tier_quantity_summary = "; ".join(["%s%s: %s" % (tier_configuration_map[tier_line_id]["minimum_quantity"], "-" + str(tier_configuration_map[tier_line_id]["maximum_quantity"]) if tier_configuration_map[tier_line_id]["maximum_quantity"] else "+", quantity) for tier_line_id, quantity in sorted(tier_count_map.items(), key=lambda item: (tier_configuration_map[item[0]]["minimum_quantity"], item[0]))])
                line_values_list.append({"report_id": rec.id, "billing_date": source_line.get("date"), "period_from": period_from, "period_to": period_to, "pallet_count": source_line.get("pallet_week_count", source_line.get("pallet_count", 0)), "reserved_pallet_count": source_line["reserved_pallet_count"], "excess_pallet_count": source_line.get("excess_pallet_week_count", source_line.get("excess_pallet_count", 0)), "tier_quantity_summary": tier_quantity_summary, "excess_fee": source_line["excess_amount"]})
            report_lines = report_line_model.create(line_values_list) if line_values_list else report_line_model
            detail_values_list = []
            tier_values_map = {}
            for report_line, source_line in zip(report_lines, source_lines):
                for detail in source_line["excess_details"]:
                    detail_values_list.append({"report_line_id": report_line.id, "package_id": detail["package_id"], "tier_quotation_line_id": detail["tier_quotation_line_id"], "lifecycle_key": detail["lifecycle_key"], "actual_inbound_datetime": detail["actual_inbound_datetime"], "actual_outbound_datetime": detail["actual_outbound_datetime"], "lifecycle_start_move_line_id": detail["lifecycle_start_move_line_id"], "cumulative_quantity": detail.get("cumulative_days", detail.get("cumulative_weeks", 0)), "unit_price": detail["unit_price"], "amount": detail["amount"]})
                    tier_key = (report_line.id, detail["tier_quotation_line_id"])
                    tier_values = tier_values_map.setdefault(tier_key, {"report_line_id": report_line.id, "quotation_line_id": detail["tier_quotation_line_id"], "quantity": 0, "unit_price": detail["unit_price"], "amount": 0.0})
                    tier_values["quantity"] += 1
                    tier_values["amount"] += detail["amount"]
            if detail_values_list:
                detail_line_model.create(detail_values_list)
            if tier_values_map:
                tier_line_model.create([dict(tier_values, minimum_quantity=tier_configuration_map[tier_values["quotation_line_id"]]["minimum_quantity"], maximum_quantity=tier_configuration_map[tier_values["quotation_line_id"]]["maximum_quantity"]) for tier_values in tier_values_map.values()])
            rec.write({"quotation_id": charge_data["quotation_id"], "storage_calculation_logic": "reserved_capacity_pallet_day_tiered" if configuration["billing_unit"] == "pallet_day" else "reserved_capacity_pallet_week_tiered", "storage_billing_unit": configuration["billing_unit"], "currency_id": charge_data["currency_id"], "base_fee": charge_data["base_fee"], "excess_fee": charge_data["excess_amount"], "total_fee": charge_data["total_amount"], "state": "calculated", "calculation_error_message": False, "calculated_by_id": self.env.user.id, "calculated_datetime": fields.Datetime.now()})
        return True

    def action_reset_draft(self):
        for rec in self:
            if rec.state in ("queued", "running"):
                raise UserError(_("A storage charge calculation task is in progress for %s.") % rec.name)
            rec.line_ids.unlink()
            rec.write({"quotation_id": False, "storage_calculation_logic": False, "currency_id": False, "base_fee": 0.0, "excess_fee": 0.0, "total_fee": 0.0, "state": "draft", "calculation_error_message": False, "calculated_by_id": False, "calculated_datetime": False})

    def action_open_billing_lines(self):
        report_ids = [rec.id for rec in self]
        list_view = self.env.ref("wd_stock_report.view_storage_charge_report_line_list")
        form_view = self.env.ref("wd_stock_report.view_storage_charge_report_line_form")
        return {"type": "ir.actions.act_window", "name": _("Billing Lines"), "res_model": "storage.charge.report.line", "view_mode": "list,form", "views": [(list_view.id, "list"), (form_view.id, "form")], "domain": [("report_id", "in", report_ids)], "target": "current"}

    def action_open_all_pallet_details(self):
        report_ids = [rec.id for rec in self]
        view = self.env.ref("wd_stock_report.view_storage_charge_report_detail_line_list")
        return {"type": "ir.actions.act_window", "name": _("Pallet Details"), "res_model": "storage.charge.report.detail.line", "view_mode": "list", "views": [(view.id, "list")], "domain": [("report_line_id.report_id", "in", report_ids)], "target": "current"}

    def get_tier_matrix_for_billing_lines(self):
        quotation_line_model = self.env["charge.quotation.line"]
        report_line_model = self.env["storage.charge.report.line"]
        tier_line_model = self.env["storage.charge.report.tier.line"]
        matrix_by_report = {}
        for rec in self:
            report = rec.sudo()
            columns = []
            quantities = {}
            totals = {}
            if report.quotation_id and report.storage_billing_unit:
                quotation_lines = quotation_line_model.sudo().search([("quotation_id", "=", report.quotation_id.id), ("tab_category", "=", "storage"), ("storage_charge_role", "=", "excess"), ("storage_billing_unit", "=", report.storage_billing_unit), ("storage_price_mode", "=", "tiered"), ("active", "=", True)], order="storage_minimum_quantity, id")
                unit_name = "Days" if report.storage_billing_unit == "pallet_day" else "Weeks"
                columns = [{"id": quotation_line.id, "label": "%s%s %s" % (quotation_line.storage_minimum_quantity, "-%s" % quotation_line.storage_maximum_quantity if quotation_line.storage_maximum_quantity else "+", unit_name)} for quotation_line in quotation_lines]
                totals = {str(quotation_line.id): 0 for quotation_line in quotation_lines}
                report_lines = report_line_model.sudo().search([("report_id", "=", report.id)])
                tier_lines = tier_line_model.sudo().search([("report_line_id", "in", report_lines.ids)], order="report_line_id, minimum_quantity, id")
                for tier_line in tier_lines:
                    line_key = str(tier_line.report_line_id.id)
                    tier_key = str(tier_line.quotation_line_id.id)
                    quantities.setdefault(line_key, {})[tier_key] = tier_line.quantity
                    totals[tier_key] = totals.get(tier_key, 0) + tier_line.quantity
            matrix_by_report[rec.id] = {"columns": columns, "quantities": quantities, "totals": totals}
        return matrix_by_report

    def action_export_excel(self):
        quotation_line_model = self.env["charge.quotation.line"]
        action = False
        for rec in self:
            if rec.state != "calculated":
                raise UserError(_("Calculate the storage charge report before exporting."))
            is_fifo_report = rec._name == "storage.charge.fifo.report"
            report_line_model_name = "storage.charge.fifo.report.line" if is_fifo_report else "storage.charge.report.line"
            detail_line_model_name = "storage.charge.fifo.report.detail.line" if is_fifo_report else "storage.charge.report.detail.line"
            report_line_model = self.env[report_line_model_name]
            detail_line_model = self.env[detail_line_model_name]
            report_lines = report_line_model.sudo().search([("report_id", "=", rec.id)], order="billing_date, period_from, id")
            quotation_snapshot = json.loads(rec.quotation_snapshot or "{}") if is_fifo_report else {}
            if quotation_snapshot:
                unit_name = "Days" if rec.storage_billing_unit == "pallet_day" else "Weeks"
                tier_specs = [{"id": int(tier["quotation_line_id"]), "label": "%s%s %s" % (tier["minimum_quantity"], "-%s" % tier["maximum_quantity"] if tier["maximum_quantity"] else "+", unit_name)} for tier in quotation_snapshot.get("tier_lines", [])]
            else:
                tier_quotation_lines = quotation_line_model.sudo().search([("quotation_id", "=", rec.quotation_id.id), ("tab_category", "=", "storage"), ("storage_charge_role", "=", "excess"), ("storage_billing_unit", "=", rec.storage_billing_unit), ("storage_price_mode", "=", "tiered"), ("active", "=", True)], order="storage_minimum_quantity, id")
                unit_name = "Days" if rec.storage_billing_unit == "pallet_day" else "Weeks"
                tier_specs = [{"id": tier.id, "label": "%s%s %s" % (tier.storage_minimum_quantity, "-%s" % tier.storage_maximum_quantity if tier.storage_maximum_quantity else "+", unit_name)} for tier in tier_quotation_lines]
            tier_labels = {tier["id"]: tier["label"] for tier in tier_specs}
            detail_lines = detail_line_model.sudo().search([("report_line_id", "in", report_lines.ids)], order="report_line_id, package_id, id")
            tier_quantity_map = {}
            if is_fifo_report:
                for detail_line in detail_lines:
                    if detail_line.billing_role == "excess" and detail_line.tier_snapshot_key:
                        tier_key = int(detail_line.tier_snapshot_key or detail_line.tier_quotation_line_id.id)
                        quantity_key = (detail_line.report_line_id.id, tier_key)
                        tier_quantity_map[quantity_key] = tier_quantity_map.get(quantity_key, 0) + 1
            else:
                tier_lines = self.env["storage.charge.report.tier.line"].sudo().search([("report_line_id", "in", report_lines.ids)], order="report_line_id, minimum_quantity, id")
                tier_quantity_map = {(tier_line.report_line_id.id, tier_line.quotation_line_id.id): tier_line.quantity for tier_line in tier_lines}
            output = io.BytesIO()
            workbook = xlsxwriter.Workbook(output, {"in_memory": True})
            title_format = workbook.add_format({"bold": True, "font_size": 14})
            key_format = workbook.add_format({"bold": True, "bg_color": "#D9E2F3", "border": 1})
            header_format = workbook.add_format({"bold": True, "font_color": "#FFFFFF", "bg_color": "#5B87C9", "border": 1, "align": "center", "valign": "vcenter"})
            cell_format = workbook.add_format({"border": 1})
            count_format = workbook.add_format({"border": 1, "num_format": "#,##0"})
            money_format = workbook.add_format({"border": 1, "num_format": "#,##0.00"})
            date_format = workbook.add_format({"border": 1, "num_format": "yyyy-mm-dd"})
            datetime_format = workbook.add_format({"border": 1, "num_format": "yyyy-mm-dd hh:mm"})
            total_format = workbook.add_format({"bold": True, "bg_color": "#D9E2F3", "border": 1})
            total_count_format = workbook.add_format({"bold": True, "bg_color": "#D9E2F3", "border": 1, "num_format": "#,##0"})
            total_money_format = workbook.add_format({"bold": True, "bg_color": "#D9E2F3", "border": 1, "num_format": "#,##0.00"})
            summary_sheet = workbook.add_worksheet("Storage Charge Summary")
            summary_sheet.hide_gridlines(2)
            if rec.storage_billing_unit == "pallet_day":
                summary_headers = ["Charge Date", "Pallet Count", "Reserved Capacity", "Excess Pallet Count"] + [tier["label"] for tier in tier_specs] + ["Excess Fee"]
            else:
                summary_headers = ["Period From", "Period To", "Week Number", "Pallet Week Count", "Reserved Capacity", "Excess Pallet Week Count"] + [tier["label"] for tier in tier_specs] + ["Excess Fee"]
            if is_fifo_report:
                summary_headers += ["Closing Pallets", "Inbound Pallets", "Recorded Outbound", "Matched Outbound", "Excess Outbound", "Excess Outbound Dates"]
            summary_sheet.merge_range(0, 0, 0, len(summary_headers) - 1, "FIFO Virtual Pallet Charge Report" if is_fifo_report else "Storage Charge Report", title_format)
            scope_location = rec.location_id or rec.warehouse_id.view_location_id
            quotation_name = (rec.quotation_name_snapshot or rec.quotation_id.display_name or "") if is_fifo_report else rec.quotation_id.display_name or ""
            summary_info = [("Project", rec.project_id.display_name or ""), ("Warehouse", rec.warehouse_id.display_name or ""), ("Location", scope_location.complete_name or scope_location.display_name or _("All Internal Locations")), ("Period", "%s - %s" % (rec.date_from or "", rec.date_to or "")), ("Quotation", quotation_name), ("Calculation Logic", dict(rec._fields["storage_calculation_logic"].selection).get(rec.storage_calculation_logic, "")), ("Billing Unit", dict(rec._fields["storage_billing_unit"].selection).get(rec.storage_billing_unit, "")), ("Currency", rec.currency_id.name or ""), ("Reserved Capacity Base Fee", rec.base_fee), ("Excess Storage Fee", rec.excess_fee), ("Storage Fee Total", rec.total_fee)]
            if is_fifo_report:
                date_basis = dict(rec._fields["stock_report_date_mode_snapshot"].selection).get(rec.stock_report_date_mode_snapshot, "")
                summary_info.append(("Business Date Basis", date_basis))
            for row, (label, value) in enumerate(summary_info, start=2):
                summary_sheet.write(row, 0, label, key_format)
                if label in ("Reserved Capacity Base Fee", "Excess Storage Fee", "Storage Fee Total"):
                    summary_sheet.write_number(row, 1, value, money_format)
                else:
                    summary_sheet.write(row, 1, value, cell_format)
            header_row = 14
            for column, header in enumerate(summary_headers):
                summary_sheet.write(header_row, column, header, header_format)
            for row_offset, report_line in enumerate(report_lines, start=1):
                row = header_row + row_offset
                column = 0
                if rec.storage_billing_unit == "pallet_day":
                    summary_sheet.write_datetime(row, column, datetime.combine(report_line.billing_date, time.min), date_format)
                    column += 1
                else:
                    summary_sheet.write_datetime(row, column, datetime.combine(report_line.period_from, time.min), date_format)
                    summary_sheet.write_datetime(row, column + 1, datetime.combine(report_line.period_to, time.min), date_format)
                    summary_sheet.write_number(row, column + 2, report_line.calendar_week_number, count_format)
                    column += 3
                summary_sheet.write_number(row, column, report_line.pallet_count, count_format)
                summary_sheet.write_number(row, column + 1, report_line.reserved_pallet_count, count_format)
                summary_sheet.write_number(row, column + 2, report_line.excess_pallet_count, count_format)
                column += 3
                for tier in tier_specs:
                    summary_sheet.write_number(row, column, tier_quantity_map.get((report_line.id, tier["id"]), 0), count_format)
                    column += 1
                summary_sheet.write_number(row, column, report_line.excess_fee, money_format)
                column += 1
                if is_fifo_report:
                    for field_name in ("closing_pallet_count", "inbound_pallet_count", "outbound_pallet_count", "matched_outbound_pallet_count", "abnormal_outbound_pallet_count"):
                        summary_sheet.write_number(row, column, getattr(report_line, field_name), count_format)
                        column += 1
                    summary_sheet.write(row, column, report_line.abnormal_outbound_dates or "", cell_format)
            total_row = header_row + len(report_lines) + 1
            summary_sheet.write(total_row, 0, "Total", total_format)
            date_column_count = 1 if rec.storage_billing_unit == "pallet_day" else 3
            for column in range(date_column_count, len(summary_headers)):
                relative_column = column - date_column_count
                if relative_column < 3:
                    value = sum(getattr(report_line, ("pallet_count", "reserved_pallet_count", "excess_pallet_count")[relative_column]) for report_line in report_lines)
                elif relative_column < 3 + len(tier_specs):
                    value = sum(tier_quantity_map.get((report_line.id, tier_specs[relative_column - 3]["id"]), 0) for report_line in report_lines)
                elif relative_column == 3 + len(tier_specs):
                    value = sum(report_line.excess_fee for report_line in report_lines)
                elif is_fifo_report and relative_column < 3 + len(tier_specs) + 6:
                    field_name = ("closing_pallet_count", "inbound_pallet_count", "outbound_pallet_count", "matched_outbound_pallet_count", "abnormal_outbound_pallet_count")[relative_column - 4 - len(tier_specs)]
                    value = sum(getattr(report_line, field_name) for report_line in report_lines)
                else:
                    value = ", ".join(dict.fromkeys(filter(None, (report_line.abnormal_outbound_dates for report_line in report_lines))))
                    summary_sheet.write(total_row, column, value, total_format)
                    continue
                summary_sheet.write_number(total_row, column, value, total_money_format if relative_column == 3 + len(tier_specs) else total_count_format)
            summary_sheet.set_column(0, 0, 30)
            summary_sheet.set_column(1, 1, 48)
            summary_sheet.set_column(2, len(summary_headers) - 2, 18)
            summary_sheet.set_column(len(summary_headers) - 1, len(summary_headers) - 1, 16)
            summary_sheet.freeze_panes(header_row + 1, 0)
            summary_sheet.autofilter(header_row, 0, header_row + len(report_lines), len(summary_headers) - 1)
            detail_sheet = workbook.add_worksheet("Pallet Billing Details" if is_fifo_report else "Excess Pallet Details")
            detail_sheet.hide_gridlines(2)
            if is_fifo_report:
                if rec.storage_billing_unit == "pallet_day":
                    detail_headers = ["Charge Date", "Virtual Pallet", "Pricing Allocation", "Start / Inbound Time Basis", "Leave / Outbound Time Basis", "Cumulative Days", "Matched Tier", "Unit Price", "Amount"]
                else:
                    detail_headers = ["Period From", "Period To", "Virtual Pallet", "Pricing Allocation", "Start / Inbound Time Basis", "Leave / Outbound Time Basis", "Cumulative Weeks", "Matched Tier", "Unit Price", "Amount"]
                detail_headers += ["Inbound Order Source", "Outbound Order Source"]
            elif rec.storage_billing_unit == "pallet_day":
                detail_headers = ["Charge Date", "Pallet", "Actual Inbound Time", "Actual Outbound Time", "Cumulative Days", "Matched Tier", "Unit Price", "Amount"]
            else:
                detail_headers = ["Period From", "Period To", "Pallet", "Actual Inbound Time", "Actual Outbound Time", "Cumulative Weeks", "Matched Tier", "Unit Price", "Amount"]
            for column, header in enumerate(detail_headers):
                detail_sheet.write(0, column, header, header_format)
            for row, detail_line in enumerate(detail_lines, start=1):
                column = 0
                if rec.storage_billing_unit == "pallet_day":
                    detail_sheet.write_datetime(row, column, datetime.combine(detail_line.report_line_id.billing_date, time.min), date_format)
                    column += 1
                else:
                    detail_sheet.write_datetime(row, column, datetime.combine(detail_line.report_line_id.period_from, time.min), date_format)
                    detail_sheet.write_datetime(row, column + 1, datetime.combine(detail_line.report_line_id.period_to, time.min), date_format)
                    column += 2
                if is_fifo_report:
                    detail_sheet.write(row, column, detail_line.virtual_pallet_name_snapshot or "", cell_format)
                    detail_sheet.write(row, column + 1, dict(detail_line._fields["billing_role"].selection).get(detail_line.billing_role, ""), cell_format)
                    if detail_line.actual_inbound_datetime:
                        detail_sheet.write_datetime(row, column + 2, detail_line.actual_inbound_datetime, datetime_format)
                    elif detail_line.virtual_start_date_snapshot:
                        detail_sheet.write_datetime(row, column + 2, datetime.combine(detail_line.virtual_start_date_snapshot, time.min), date_format)
                    else:
                        detail_sheet.write_blank(row, column + 2, None, cell_format)
                    if detail_line.actual_outbound_datetime:
                        detail_sheet.write_datetime(row, column + 3, detail_line.actual_outbound_datetime, datetime_format)
                    elif detail_line.virtual_end_date_snapshot:
                        detail_sheet.write_datetime(row, column + 3, datetime.combine(detail_line.virtual_end_date_snapshot, time.min), date_format)
                    else:
                        detail_sheet.write_blank(row, column + 3, None, cell_format)
                    detail_sheet.write_number(row, column + 4, detail_line.cumulative_quantity, count_format)
                    detail_sheet.write(row, column + 5, detail_line.tier_name_snapshot or "", cell_format)
                    detail_sheet.write_number(row, column + 6, detail_line.unit_price, money_format)
                    detail_sheet.write_number(row, column + 7, detail_line.amount, money_format)
                    detail_sheet.write(row, column + 8, detail_line.inbound_order_name_snapshot or "", cell_format)
                    detail_sheet.write(row, column + 9, detail_line.outbound_order_name_snapshot or "", cell_format)
                else:
                    detail_sheet.write(row, column, detail_line.package_id.display_name or "", cell_format)
                    if detail_line.actual_inbound_datetime:
                        detail_sheet.write_datetime(row, column + 1, detail_line.actual_inbound_datetime, datetime_format)
                    else:
                        detail_sheet.write_blank(row, column + 1, None, cell_format)
                    if detail_line.actual_outbound_datetime:
                        detail_sheet.write_datetime(row, column + 2, detail_line.actual_outbound_datetime, datetime_format)
                    else:
                        detail_sheet.write_blank(row, column + 2, None, cell_format)
                    detail_sheet.write_number(row, column + 3, detail_line.cumulative_quantity, count_format)
                    detail_sheet.write(row, column + 4, tier_labels.get(detail_line.tier_quotation_line_id.id, ""), cell_format)
                    detail_sheet.write_number(row, column + 5, detail_line.unit_price, money_format)
                    detail_sheet.write_number(row, column + 6, detail_line.amount, money_format)
            detail_sheet.set_column(0, 1 if rec.storage_billing_unit == "pallet_week" else 0, 14)
            detail_sheet.set_column(1 if rec.storage_billing_unit == "pallet_day" else 2, 1 if rec.storage_billing_unit == "pallet_day" else 2, 20)
            detail_sheet.set_column(2 if rec.storage_billing_unit == "pallet_day" else 3, 3 if rec.storage_billing_unit == "pallet_day" else 4, 22)
            detail_sheet.set_column(4 if rec.storage_billing_unit == "pallet_day" else 5, 5 if rec.storage_billing_unit == "pallet_day" else 6, 18)
            detail_sheet.set_column(6 if rec.storage_billing_unit == "pallet_day" else 7, 7 if rec.storage_billing_unit == "pallet_day" else 8, 14)
            detail_sheet.freeze_panes(1, 0)
            detail_sheet.autofilter(0, 0, len(detail_lines), len(detail_headers) - 1)
            workbook.close()
            attachment = self.env["ir.attachment"].create({"name": "%s.xlsx" % rec.name, "type": "binary", "datas": base64.b64encode(output.getvalue()), "res_model": rec._name, "res_id": rec.id, "mimetype": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"})
            action = {"type": "ir.actions.act_url", "url": "/web/content/%s?download=true" % attachment.id, "target": "self"}
        return action


class StorageChargeReportLine(models.Model):
    _name = "storage.charge.report.line"
    _description = "Storage Charge Report Line"
    _order = "period_from asc, billing_date asc, id asc"

    report_id = fields.Many2one("storage.charge.report", string="Storage Charge Report", required=True, readonly=True, ondelete="cascade", copy=False, index=True)
    storage_billing_unit = fields.Selection(related="report_id.storage_billing_unit", string="Billing Unit", store=True, readonly=True)
    billing_date = fields.Date(string="Charge Date", readonly=True, copy=False, index=True)
    period_from = fields.Date(string="Period From", required=True, readonly=True, copy=False, index=True)
    period_to = fields.Date(string="Period To", required=True, readonly=True, copy=False, index=True)
    calendar_week_number = fields.Integer(string="Week Number", compute="_compute_calendar_week_number", store=True, readonly=True)
    pallet_count = fields.Integer(string="Pallet Count", readonly=True, copy=False)
    reserved_pallet_count = fields.Integer(string="Reserved Pallet Count", readonly=True, copy=False)
    excess_pallet_count = fields.Integer(string="Excess Pallet Count", readonly=True, copy=False)
    tier_quantity_summary = fields.Char(string="Excess Tier Quantities", readonly=True, copy=False)
    excess_fee = fields.Monetary(string="Excess Fee", currency_field="currency_id", readonly=True, copy=False)
    currency_id = fields.Many2one("res.currency", string="Currency", related="report_id.currency_id", store=True, readonly=True)
    detail_line_ids = fields.One2many("storage.charge.report.detail.line", "report_line_id", string="Excess Pallet Details", readonly=True, copy=False)
    tier_line_ids = fields.One2many("storage.charge.report.tier.line", "report_line_id", string="Excess Tier Lines", readonly=True, copy=False)

    def get_pallet_details_for_expansion(self, page=0):
        detail_line_model = self.env["storage.charge.report.detail.line"]
        page = max(int(page or 0), 0)
        page_size = 25
        page_values = {}
        for rec in self:
            domain = [("report_line_id", "=", rec.id)]
            detail_count = detail_line_model.sudo().search_count(domain)
            detail_lines = detail_line_model.sudo().search(domain, order="id asc", limit=page_size, offset=page * page_size)
            detail_values = []
            for detail in detail_lines:
                detail_values.append({
                    "id": detail.id,
                    "package_name": detail.package_id.display_name or "",
                    "actual_inbound_datetime": fields.Datetime.to_string(detail.actual_inbound_datetime) if detail.actual_inbound_datetime else False,
                    "actual_outbound_datetime": fields.Datetime.to_string(detail.actual_outbound_datetime) if detail.actual_outbound_datetime else False,
                    "cumulative_quantity": detail.cumulative_quantity,
                    "unit_price": detail.unit_price,
                    "amount": detail.amount,
                    "currency_id": detail.currency_id.id or False,
                })
            page_values[rec.id] = {"details": detail_values, "page": page, "page_size": page_size, "total": detail_count, "page_count": (detail_count + page_size - 1) // page_size}
        return page_values

    @api.depends("period_from")
    def _compute_calendar_week_number(self):
        for rec in self:
            rec.calendar_week_number = rec.period_from.isocalendar().week if rec.period_from else 0


class StorageChargeReportTierLine(models.Model):
    _name = "storage.charge.report.tier.line"
    _description = "Storage Charge Report Tier Line"
    _order = "id desc"

    report_line_id = fields.Many2one("storage.charge.report.line", string="Storage Charge Report Line", required=True, readonly=True, ondelete="cascade", copy=False, index=True)
    quotation_line_id = fields.Many2one("charge.quotation.line", string="Quotation Tier", required=True, readonly=True, ondelete="restrict", copy=False, index=True)
    minimum_quantity = fields.Integer(string="Minimum Quantity", readonly=True, copy=False)
    maximum_quantity = fields.Integer(string="Maximum Quantity", readonly=True, copy=False)
    quantity = fields.Integer(string="Excess Quantity", readonly=True, copy=False)
    unit_price = fields.Monetary(string="Unit Price", currency_field="currency_id", readonly=True, copy=False)
    amount = fields.Monetary(string="Amount", currency_field="currency_id", readonly=True, copy=False)
    currency_id = fields.Many2one("res.currency", string="Currency", related="report_line_id.currency_id", store=True, readonly=True)


class StorageChargeReportDetailLine(models.Model):
    _name = "storage.charge.report.detail.line"
    _description = "Storage Charge Report Detail Line"
    _order = "id desc"

    report_line_id = fields.Many2one("storage.charge.report.line", string="Storage Charge Report Line", required=True, readonly=True, ondelete="cascade", copy=False, index=True)
    package_id = fields.Many2one("stock.quant.package", string="Package", required=True, readonly=True, ondelete="restrict", copy=False, index=True)
    tier_quotation_line_id = fields.Many2one("charge.quotation.line", string="Matched Tier", readonly=True, ondelete="restrict", copy=False, index=True)
    lifecycle_key = fields.Char(string="Lifecycle Key", required=True, readonly=True, copy=False, index=True)
    actual_inbound_datetime = fields.Datetime(string="Actual Inbound Time", required=True, readonly=True, copy=False, index=True)
    actual_outbound_datetime = fields.Datetime(string="Actual Outbound Time", readonly=True, copy=False, index=True)
    lifecycle_start_move_line_id = fields.Many2one("stock.move.line", string="Lifecycle Start Move Line", required=True, readonly=True, ondelete="restrict", copy=False, index=True)
    cumulative_quantity = fields.Integer(string="Cumulative Days / Weeks", readonly=True, copy=False)
    unit_price = fields.Monetary(string="Unit Price", currency_field="currency_id", readonly=True, copy=False)
    amount = fields.Monetary(string="Amount", currency_field="currency_id", readonly=True, copy=False)
    currency_id = fields.Many2one("res.currency", string="Currency", related="report_line_id.currency_id", store=True, readonly=True)
