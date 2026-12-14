# -*- coding: utf-8 -*-

import base64
import io
from datetime import datetime, time

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.misc import xlsxwriter


class DirectStorageChargeReport(models.Model):
    _name = "storage.charge.direct.report"
    _inherit = "storage.charge.report"
    _description = "Direct Pallet Storage Charge Report"
    _order = "id desc"

    storage_calculation_logic = fields.Selection(selection_add=[("direct_pallet_day", "Direct Pallet Day"), ("direct_pallet_week", "Direct Pallet Week")], ondelete={"direct_pallet_day": "set null", "direct_pallet_week": "set null"})
    storage_price_mode = fields.Selection([("fixed", "Fixed"), ("tiered", "Tiered")], string="Storage Price Mode", readonly=True, copy=False, index=True)
    direct_fee = fields.Monetary(string="Direct Storage Fee", currency_field="currency_id", readonly=True, copy=False)
    line_ids = fields.One2many("storage.charge.direct.report.line", "report_id", string="Charge Lines", readonly=True, copy=False)

    @api.depends("project_id", "warehouse_id", "location_id", "date_from", "date_to")
    def _compute_name(self):
        super()._compute_name()
        for rec in self:
            rec.name = _("Direct Pallet Fee - %s") % rec.name

    @api.onchange("project_id")
    def onchange_project_id(self):
        quotation_line_model = self.env["charge.quotation.line"]
        for rec in self:
            rec.week_from = False
            rec.week_to = False
            quotation = rec.project_id.sudo().quotation_id.sudo() if rec.project_id else self.env["charge.quotation"]
            if not quotation or quotation.state != "active" or not quotation.is_active:
                rec.storage_billing_unit = False
                rec.storage_price_mode = False
                continue
            direct_lines = quotation_line_model.sudo().search([("quotation_id", "=", quotation.id), ("tab_category", "=", "storage"), ("storage_charge_role", "=", "direct_pallet"), ("active", "=", True)], order="storage_minimum_quantity, id")
            rec.storage_billing_unit = direct_lines[:1].storage_billing_unit or False
            rec.storage_price_mode = direct_lines[:1].storage_price_mode or False

    def calculate_report_data(self):
        move_line_model = self.env["stock.move.line"].sudo()
        report_line_model = self.env["storage.charge.direct.report.line"]
        detail_line_model = self.env["storage.charge.direct.report.detail.line"]
        tier_line_model = self.env["storage.charge.direct.report.tier.line"]
        for rec in self:
            if not rec.date_from or not rec.date_to or rec.date_from > rec.date_to:
                raise ValidationError(_("Date From must not be later than Date To."))
            location = rec.location_id or rec.warehouse_id.view_location_id
            filters = {"project_id": rec.project_id.id, "warehouse_id": rec.warehouse_id.id or False, "location_id": location.id or False, "date_from": rec.date_from, "date_to": rec.date_to, "timezone": self.env.user.tz or "UTC", "week_from": rec.week_from or False, "week_to": rec.week_to or False}
            charge_data = move_line_model.get_direct_pallet_storage_charge_data(filters)
            if rec.storage_billing_unit and rec.storage_billing_unit != charge_data["billing_unit"]:
                raise ValidationError(_("The selected billing unit does not match the active storage quotation."))
            if rec.storage_price_mode and rec.storage_price_mode != charge_data["price_mode"]:
                raise ValidationError(_("The selected storage price mode does not match the active storage quotation."))
            tier_configuration_map = {tier["quotation_line_id"]: tier for tier in charge_data["tier_lines"]}
            source_lines = charge_data["lines"]
            rec.line_ids.unlink()
            line_values = [{"report_id": rec.id, "billing_date": source_line.get("date"), "period_from": source_line["period_from"], "period_to": source_line["period_to"], "pallet_count": source_line["pallet_count"], "direct_fee": source_line["direct_fee"]} for source_line in source_lines]
            report_lines = report_line_model.create(line_values) if line_values else report_line_model
            detail_values = []
            tier_values_map = {}
            for report_line, source_line in zip(report_lines, source_lines):
                for detail in source_line["details"]:
                    detail_values.append({"report_line_id": report_line.id, "billing_role": "direct", "package_id": detail["package_id"], "tier_quotation_line_id": detail["tier_quotation_line_id"], "lifecycle_key": detail["lifecycle_key"], "actual_inbound_datetime": detail["actual_inbound_datetime"], "actual_outbound_datetime": detail["actual_outbound_datetime"], "lifecycle_start_move_line_id": detail["lifecycle_start_move_line_id"], "cumulative_quantity": detail["cumulative_quantity"], "unit_price": detail["unit_price"], "amount": detail["amount"]})
                    tier_id = detail["tier_quotation_line_id"]
                    if tier_id:
                        tier_values = tier_values_map.setdefault((report_line.id, tier_id), {"report_line_id": report_line.id, "quotation_line_id": tier_id, "quantity": 0, "unit_price": detail["unit_price"], "amount": 0.0})
                        tier_values["quantity"] += 1
                        tier_values["amount"] += detail["amount"]
            if detail_values:
                for offset in range(0, len(detail_values), 1000):
                    detail_line_model.create(detail_values[offset:offset + 1000])
            if tier_values_map:
                tier_line_model.create([dict(values, minimum_quantity=tier_configuration_map[values["quotation_line_id"]]["minimum_quantity"], maximum_quantity=tier_configuration_map[values["quotation_line_id"]]["maximum_quantity"]) for values in tier_values_map.values()])
            rec.write({"quotation_id": charge_data["quotation_id"], "storage_calculation_logic": "direct_pallet_day" if charge_data["billing_unit"] == "pallet_day" else "direct_pallet_week", "storage_billing_unit": charge_data["billing_unit"], "storage_price_mode": charge_data["price_mode"], "currency_id": charge_data["currency_id"], "base_fee": 0.0, "excess_fee": 0.0, "direct_fee": charge_data["direct_fee"], "total_fee": charge_data["total_amount"], "state": "calculated", "calculation_error_message": False, "calculated_by_id": self.env.user.id, "calculated_datetime": fields.Datetime.now()})
        return True

    def action_reset_draft(self):
        super().action_reset_draft()
        for rec in self:
            rec.write({"direct_fee": 0.0})
        return True

    def action_open_billing_lines(self):
        list_view = self.env.ref("wd_stock_report.view_direct_storage_charge_report_line_list")
        form_view = self.env.ref("wd_stock_report.view_direct_storage_charge_report_line_form")
        return {"type": "ir.actions.act_window", "name": _("Direct Pallet Billing Lines"), "res_model": "storage.charge.direct.report.line", "view_mode": "list,form", "views": [(list_view.id, "list"), (form_view.id, "form")], "domain": [("report_id", "in", self.ids)], "target": "current"}

    def action_open_all_pallet_details(self):
        view = self.env.ref("wd_stock_report.view_direct_storage_charge_report_detail_line_list")
        return {"type": "ir.actions.act_window", "name": _("Direct Pallet Details"), "res_model": "storage.charge.direct.report.detail.line", "view_mode": "list", "views": [(view.id, "list")], "domain": [("report_line_id.report_id", "in", self.ids)], "target": "current"}

    def get_tier_matrix_for_billing_lines(self):
        report_line_model = self.env["storage.charge.direct.report.line"]
        tier_line_model = self.env["storage.charge.direct.report.tier.line"]
        quotation_line_model = self.env["charge.quotation.line"]
        matrix_by_report = {}
        for rec in self:
            quotation_lines = quotation_line_model.sudo().search([("quotation_id", "=", rec.quotation_id.id), ("tab_category", "=", "storage"), ("storage_charge_role", "=", "direct_pallet"), ("storage_billing_unit", "=", rec.storage_billing_unit), ("storage_price_mode", "=", "tiered"), ("active", "=", True)], order="storage_minimum_quantity, id") if rec.quotation_id and rec.storage_price_mode == "tiered" else quotation_line_model
            columns = [{"id": line.id, "label": "%s%s %s" % (line.storage_minimum_quantity, "-%s" % line.storage_maximum_quantity if line.storage_maximum_quantity else "+", "Days" if rec.storage_billing_unit == "pallet_day" else "Weeks")} for line in quotation_lines]
            report_lines = report_line_model.sudo().search([("report_id", "=", rec.id)])
            tier_lines = tier_line_model.sudo().search([("report_line_id", "in", report_lines.ids)], order="report_line_id, minimum_quantity, id")
            quantities = {}
            totals = {column["id"]: 0 for column in columns}
            for tier_line in tier_lines:
                quantities.setdefault(tier_line.report_line_id.id, {})[tier_line.quotation_line_id.id] = tier_line.quantity
                totals[tier_line.quotation_line_id.id] = totals.get(tier_line.quotation_line_id.id, 0) + tier_line.quantity
            matrix_by_report[rec.id] = {"columns": columns, "quantities": quantities, "totals": totals}
        return matrix_by_report

    def action_export_excel(self):
        for rec in self:
            report_lines = self.env["storage.charge.direct.report.line"].sudo().search([("report_id", "=", rec.id)], order="period_from asc, id asc")
            detail_lines = self.env["storage.charge.direct.report.detail.line"].sudo().search([("report_line_id", "in", report_lines.ids)], order="report_line_id, package_id, id")
            tier_lines = self.env["storage.charge.direct.report.tier.line"].sudo().search([("report_line_id", "in", report_lines.ids)], order="report_line_id, minimum_quantity, id")
            quotation_tiers = self.env["charge.quotation.line"].sudo().search([("quotation_id", "=", rec.quotation_id.id), ("tab_category", "=", "storage"), ("storage_charge_role", "=", "direct_pallet"), ("storage_billing_unit", "=", rec.storage_billing_unit), ("storage_price_mode", "=", "tiered"), ("active", "=", True)], order="storage_minimum_quantity, id")
            tier_labels = {line.id: "%s%s %s" % (line.storage_minimum_quantity, "-%s" % line.storage_maximum_quantity if line.storage_maximum_quantity else "+", "Days" if rec.storage_billing_unit == "pallet_day" else "Weeks") for line in quotation_tiers}
            tier_quantities = {(line.report_line_id.id, line.quotation_line_id.id): line.quantity for line in tier_lines}
            output = io.BytesIO()
            workbook = xlsxwriter.Workbook(output, {"in_memory": True})
            title_format = workbook.add_format({"bold": True, "font_size": 14})
            header_format = workbook.add_format({"bold": True, "font_color": "#FFFFFF", "bg_color": "#5B87C9", "border": 1, "align": "center"})
            cell_format = workbook.add_format({"border": 1})
            count_format = workbook.add_format({"border": 1, "num_format": "#,##0"})
            money_format = workbook.add_format({"border": 1, "num_format": "#,##0.00"})
            date_format = workbook.add_format({"border": 1, "num_format": "yyyy-mm-dd"})
            datetime_format = workbook.add_format({"border": 1, "num_format": "yyyy-mm-dd hh:mm"})
            summary_sheet = workbook.add_worksheet("Direct Storage Summary")
            summary_sheet.write(0, 0, "Direct Pallet Storage Charge Report", title_format)
            scope_location = rec.location_id or rec.warehouse_id.view_location_id
            summary_info = [("Project", rec.project_id.display_name or ""), ("Warehouse", rec.warehouse_id.display_name or ""), ("Location", scope_location.complete_name or scope_location.display_name or _("All Internal Locations")), ("Period", "%s - %s" % (rec.date_from or "", rec.date_to or "")), ("Quotation", rec.quotation_id.display_name or ""), ("Billing Unit", dict(rec._fields["storage_billing_unit"].selection).get(rec.storage_billing_unit, "")), ("Price Mode", dict(rec._fields["storage_price_mode"].selection).get(rec.storage_price_mode, "")), ("Direct Storage Fee", rec.direct_fee), ("Storage Fee Total", rec.total_fee)]
            for row, (label, value) in enumerate(summary_info, start=2):
                summary_sheet.write(row, 0, label, header_format)
                if label in ("Direct Storage Fee", "Storage Fee Total"):
                    summary_sheet.write_number(row, 1, value, money_format)
                else:
                    summary_sheet.write(row, 1, value, cell_format)
            summary_headers = ["Charge Date", "Pallet Count"] if rec.storage_billing_unit == "pallet_day" else ["Period From", "Period To", "Week Number", "Pallet Count"]
            summary_headers += [tier_labels[line.id] for line in quotation_tiers] + ["Direct Storage Fee"]
            header_row = 13
            for column, header in enumerate(summary_headers):
                summary_sheet.write(header_row, column, header, header_format)
            for row, report_line in enumerate(report_lines, start=header_row + 1):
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
                column += 1
                for quotation_tier in quotation_tiers:
                    summary_sheet.write_number(row, column, tier_quantities.get((report_line.id, quotation_tier.id), 0), count_format)
                    column += 1
                summary_sheet.write_number(row, column, report_line.direct_fee, money_format)
            summary_sheet.set_column(0, len(summary_headers) - 1, 18)
            summary_sheet.freeze_panes(header_row + 1, 0)
            summary_sheet.autofilter(header_row, 0, header_row + len(report_lines), len(summary_headers) - 1)
            detail_sheet = workbook.add_worksheet("Pallet Billing Details")
            detail_headers = ["Charge Date", "Pallet", "Actual Inbound Time", "Actual Outbound Time", "Cumulative Days", "Matched Tier", "Unit Price", "Amount"] if rec.storage_billing_unit == "pallet_day" else ["Period From", "Period To", "Pallet", "Actual Inbound Time", "Actual Outbound Time", "Cumulative Weeks", "Matched Tier", "Unit Price", "Amount"]
            for column, header in enumerate(detail_headers):
                detail_sheet.write(0, column, header, header_format)
            for row, detail in enumerate(detail_lines, start=1):
                report_line = detail.report_line_id
                column = 0
                if rec.storage_billing_unit == "pallet_day":
                    detail_sheet.write_datetime(row, column, datetime.combine(report_line.billing_date, time.min), date_format)
                    column += 1
                else:
                    detail_sheet.write_datetime(row, column, datetime.combine(report_line.period_from, time.min), date_format)
                    detail_sheet.write_datetime(row, column + 1, datetime.combine(report_line.period_to, time.min), date_format)
                    column += 2
                detail_sheet.write(row, column, detail.package_id.display_name or "", cell_format)
                detail_sheet.write_datetime(row, column + 1, detail.actual_inbound_datetime, datetime_format)
                if detail.actual_outbound_datetime:
                    detail_sheet.write_datetime(row, column + 2, detail.actual_outbound_datetime, datetime_format)
                else:
                    detail_sheet.write_blank(row, column + 2, None, cell_format)
                detail_sheet.write_number(row, column + 3, detail.cumulative_quantity, count_format)
                detail_sheet.write(row, column + 4, tier_labels.get(detail.tier_quotation_line_id.id, _("Fixed Rate")), cell_format)
                detail_sheet.write_number(row, column + 5, detail.unit_price, money_format)
                detail_sheet.write_number(row, column + 6, detail.amount, money_format)
            detail_sheet.set_column(0, len(detail_headers) - 1, 22)
            detail_sheet.freeze_panes(1, 0)
            detail_sheet.autofilter(0, 0, len(detail_lines), len(detail_headers) - 1)
            workbook.close()
            attachment = self.env["ir.attachment"].create({"name": "%s.xlsx" % rec.name, "type": "binary", "datas": base64.b64encode(output.getvalue()), "res_model": rec._name, "res_id": rec.id, "mimetype": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"})
            return {"type": "ir.actions.act_url", "url": "/web/content/%s?download=true" % attachment.id, "target": "self"}
        return False


class DirectStorageChargeReportLine(models.Model):
    _name = "storage.charge.direct.report.line"
    _inherit = "storage.charge.report.line"
    _description = "Direct Pallet Storage Charge Report Line"
    _order = "id desc"

    report_id = fields.Many2one("storage.charge.direct.report", string="Storage Charge Report", required=True, readonly=True, ondelete="cascade", copy=False, index=True)
    storage_price_mode = fields.Selection(related="report_id.storage_price_mode", string="Storage Price Mode", store=True, readonly=True)
    tier_quantity_summary = fields.Char(string="Tier Quantities", readonly=True, copy=False)
    direct_fee = fields.Monetary(string="Direct Storage Fee", currency_field="currency_id", readonly=True, copy=False)
    detail_line_ids = fields.One2many("storage.charge.direct.report.detail.line", "report_line_id", string="Pallet Billing Details", readonly=True, copy=False)
    tier_line_ids = fields.One2many("storage.charge.direct.report.tier.line", "report_line_id", string="Tier Quantities", readonly=True, copy=False)

    def get_pallet_details_for_expansion(self, page=0):
        detail_line_model = self.env["storage.charge.direct.report.detail.line"]
        page = max(int(page or 0), 0)
        page_size = 25
        page_values = {}
        for rec in self:
            domain = [("report_line_id", "=", rec.id)]
            detail_count = detail_line_model.sudo().search_count(domain)
            detail_lines = detail_line_model.sudo().search(domain, order="id asc", limit=page_size, offset=page * page_size)
            detail_values = []
            for detail in detail_lines:
                tier = detail.tier_quotation_line_id
                tier_name = _("Fixed Rate") if not tier else "%s%s %s" % (tier.storage_minimum_quantity, "-%s" % tier.storage_maximum_quantity if tier.storage_maximum_quantity else "+", "Days" if rec.storage_billing_unit == "pallet_day" else "Weeks")
                detail_values.append({"id": detail.id, "package_name": detail.package_id.display_name or "", "actual_inbound_datetime": fields.Datetime.to_string(detail.actual_inbound_datetime) if detail.actual_inbound_datetime else False, "actual_outbound_datetime": fields.Datetime.to_string(detail.actual_outbound_datetime) if detail.actual_outbound_datetime else False, "cumulative_quantity": detail.cumulative_quantity, "tier_name": tier_name, "billing_role": "direct", "unit_price": detail.unit_price, "amount": detail.amount, "currency_id": detail.currency_id.id or False})
            page_values[rec.id] = {"details": detail_values, "page": page, "page_size": page_size, "total": detail_count, "page_count": (detail_count + page_size - 1) // page_size}
        return page_values


class DirectStorageChargeReportTierLine(models.Model):
    _name = "storage.charge.direct.report.tier.line"
    _inherit = "storage.charge.report.tier.line"
    _description = "Direct Pallet Storage Charge Report Tier Line"
    _order = "id desc"

    report_line_id = fields.Many2one("storage.charge.direct.report.line", string="Storage Charge Report Line", required=True, readonly=True, ondelete="cascade", copy=False, index=True)
    quantity = fields.Integer(string="Pallet Count", readonly=True, copy=False)


class DirectStorageChargeReportDetailLine(models.Model):
    _name = "storage.charge.direct.report.detail.line"
    _inherit = "storage.charge.report.detail.line"
    _description = "Direct Pallet Storage Charge Report Detail Line"
    _order = "id desc"

    report_line_id = fields.Many2one("storage.charge.direct.report.line", string="Storage Charge Report Line", required=True, readonly=True, ondelete="cascade", copy=False, index=True)
    billing_role = fields.Selection([("direct", "Direct Pallet Fee")], string="Billing Role", readonly=True, copy=False)
