# -*- coding: utf-8 -*-

import calendar
import json
from collections import defaultdict
from datetime import datetime, time, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .virtual_pallet import get_order_snapshot


virtual_pallet_timezone = "Europe/Amsterdam"


class FifoStorageChargeReport(models.Model):
    _name = "storage.charge.fifo.report"
    _inherit = "storage.charge.report"
    _description = "FIFO Virtual Pallet Storage Charge Report"
    _order = "id desc"

    lifecycle_source = fields.Selection([("virtual_fifo", "FIFO Virtual Pallets")], string="Lifecycle Source", required=True, default="virtual_fifo", readonly=True, copy=False, index=True)
    opening_balance_date_snapshot = fields.Date(string="Opening Balance Date Snapshot", readonly=True, copy=False)
    stock_report_date_mode_snapshot = fields.Selection([("validation", "Picking Validation Time"), ("business", "Order Business Date")], string="Business Date Basis Snapshot", readonly=True, copy=False)
    quotation_name_snapshot = fields.Char(string="Quotation Snapshot", readonly=True, copy=False)
    quotation_snapshot = fields.Text(string="Quotation Terms Snapshot", readonly=True, copy=False)
    line_ids = fields.One2many("storage.charge.fifo.report.line", "report_id", string="Charge Lines", readonly=True, copy=False)

    @api.depends("lifecycle_source", "project_id", "warehouse_id", "location_id", "date_from", "date_to")
    def _compute_name(self):
        super()._compute_name()
        for rec in self:
            rec.name = _("FIFO Virtual Pallets - %s") % rec.name

    def calculate_report_data(self):
        return self.calculate_virtual_fifo_report_data()

    def action_reset_draft(self):
        result = super().action_reset_draft()
        for rec in self:
            rec.write({"quotation_name_snapshot": False, "quotation_snapshot": False, "opening_balance_date_snapshot": False, "stock_report_date_mode_snapshot": False})
        return result

    def action_open_billing_lines(self):
        report_ids = self.ids
        list_view = self.env.ref("wd_stock_report.view_fifo_storage_charge_report_line_list")
        form_view = self.env.ref("wd_stock_report.view_fifo_storage_charge_report_line_form")
        return {"type": "ir.actions.act_window", "name": _("Billing Lines"), "res_model": "storage.charge.fifo.report.line", "view_mode": "list,form", "views": [(list_view.id, "list"), (form_view.id, "form")], "domain": [("report_id", "in", report_ids)], "target": "current"}

    def action_open_all_pallet_details(self):
        view = self.env.ref("wd_stock_report.view_fifo_storage_charge_report_detail_line_list")
        return {"type": "ir.actions.act_window", "name": _("Pallet Details"), "res_model": "storage.charge.fifo.report.detail.line", "view_mode": "list", "views": [(view.id, "list")], "domain": [("report_line_id.report_id", "in", self.ids)], "target": "current"}

    def calculate_virtual_fifo_report_data(self):
        move_line_model = self.env["stock.move.line"].sudo()
        scope_model = self.env["wd.virtual.pallet.scope"]
        pallet_model = self.env["wd.virtual.pallet"]
        report_line_model = self.env["storage.charge.fifo.report.line"]
        detail_line_model = self.env["storage.charge.fifo.report.detail.line"]
        for rec in self:
            date_from = fields.Date.to_date(rec.date_from)
            date_to = fields.Date.to_date(rec.date_to)
            if not date_from or not date_to or date_from > date_to:
                raise ValidationError(_("Date From must not be later than Date To."))
            if not rec.warehouse_id:
                raise ValidationError(_("A warehouse is required for FIFO virtual pallet charges."))
            if rec.project_id.package_generation_mode != "virtual_pallet":
                raise ValidationError(_("The project Package Generation Mode must be Work Order Virtual Pallets to calculate this report."))
            scope = scope_model.sudo().search([("project_id", "=", rec.project_id.id), ("warehouse_id", "=", rec.warehouse_id.id)], limit=1)
            if not scope:
                raise ValidationError(_("Initialize the virtual pallet opening balance before calculating charges."))
            scope.lock_for_charge_calculation()
            if date_from < scope.effective_from:
                raise ValidationError(_("The report period cannot start before the virtual pallet opening balance date %s.") % scope.effective_from)
            filters = {"project_id": rec.project_id.id, "warehouse_id": rec.warehouse_id.id, "date_from": date_from, "date_to": date_to, "timezone": virtual_pallet_timezone, "week_from": rec.week_from or False, "week_to": rec.week_to or False}
            configuration = move_line_model.get_storage_charge_configuration(filters)
            if rec.storage_billing_unit and rec.storage_billing_unit != configuration["billing_unit"]:
                raise ValidationError(_("The selected billing unit does not match the active storage quotation."))
            billing_unit = configuration["billing_unit"]
            if billing_unit == "pallet_day":
                if rec.week_from or rec.week_to:
                    raise ValidationError(_("Week filters can only be used with pallet-week billing."))
                week_ranges = []
                calculation_from, calculation_to = date_from, date_to
            else:
                if date_from.day != 1 or date_to != date_from.replace(day=calendar.monthrange(date_from.year, date_from.month)[1]):
                    raise ValidationError(_("Pallet-week storage charge calculation requires one complete natural month."))
                week_options = self.env["storage.charge.report"].get_available_billing_weeks(date_from, date_to)
                available_ranges = [(fields.Date.to_date(option["value"]), fields.Date.to_date(option["week_to"])) for option in week_options]
                available_starts = {week_monday for week_monday, _week_sunday in available_ranges}
                selected_from = fields.Date.to_date(rec.week_from) if rec.week_from else False
                selected_to = fields.Date.to_date(rec.week_to) if rec.week_to else False
                if (selected_from and selected_from not in available_starts) or (selected_to and selected_to not in available_starts):
                    raise ValidationError(_("The selected week range is not available for the selected month."))
                if selected_from and selected_to and selected_from > selected_to:
                    raise ValidationError(_("Week From must not be later than Week To."))
                week_ranges = [(week_monday, week_sunday) for week_monday, week_sunday in available_ranges if ((selected_from or selected_to) and (not selected_from or week_monday >= selected_from) and (not selected_to or week_monday <= selected_to)) or (not selected_from and not selected_to and week_sunday.year == date_from.year and week_sunday.month == date_from.month)]
                if not week_ranges:
                    raise ValidationError(_("The selected billing week range is empty."))
                calculation_from, calculation_to = week_ranges[0][0], week_ranges[-1][1]
            if calculation_from < scope.effective_from:
                raise ValidationError(_("The selected billing range cannot start before the virtual pallet opening balance date %s.") % scope.effective_from)
            pallets = pallet_model.sudo().search([("scope_id", "=", scope.id), ("start_date", "<=", calculation_to), "|", ("end_date", "=", False), ("end_date", ">=", calculation_from)], order="start_date asc, id asc")
            pallet_by_id = {pallet.id: pallet for pallet in pallets}
            inbound_orders = self.env["world.depot.inbound.order"].sudo().search([("project", "=", rec.project_id.id), ("warehouse", "=", rec.warehouse_id.id), ("type", "=", "inbound"), ("state", "=", "confirm"), ("status", "=", "inbound")], order="id")
            outbound_orders = self.env["world.depot.outbound.order"].sudo().search([("project", "=", rec.project_id.id), ("warehouse", "=", rec.warehouse_id.id), ("type", "=", "outbound"), ("state", "=", "confirm")], order="id")
            movement_data = defaultdict(lambda: {"inbound": 0, "outbound": 0, "matched_outbound": 0})
            matched_by_order = defaultdict(int)
            generated_inbound_by_order = defaultdict(int)
            for pallet in pallets:
                if pallet.inbound_order_id:
                    generated_inbound_by_order[pallet.inbound_order_id.id] += 1
                if pallet.outbound_order_id:
                    matched_by_order[pallet.outbound_order_id.id] += 1
            for direction, orders in (("inbound", inbound_orders), ("outbound", outbound_orders)):
                for order in orders:
                    snapshot = get_order_snapshot(order, direction)
                    if not snapshot.get("eligible"):
                        continue
                    quantity = snapshot["quantity"]
                    movement_date = snapshot["date"]
                    if not calculation_from <= movement_date <= calculation_to:
                        continue
                    if direction == "inbound":
                        if generated_inbound_by_order.get(order.id, 0) != int(quantity):
                            raise UserError(_("The virtual pallet lifecycle for inbound operation %s is out of sync. Rebuild it before calculating charges.") % (order.billno or order.id))
                        movement_data[movement_date]["inbound"] += int(quantity)
                    else:
                        if matched_by_order.get(order.id, 0) > int(quantity):
                            raise UserError(_("The virtual pallet lifecycle for outbound operation %s exceeds its source pallet quantity.") % (order.billno or order.id))
                        movement_data[movement_date]["outbound"] += int(quantity)
                        movement_data[movement_date]["matched_outbound"] += matched_by_order.get(order.id, 0)
            lifecycle_data = []
            for pallet in pallets:
                end_exclusive = pallet.end_date + timedelta(days=1) if pallet.end_date else calculation_to + timedelta(days=1)
                interval_from = max(pallet.start_date, calculation_from)
                interval_to = min(end_exclusive, calculation_to + timedelta(days=1))
                if interval_from >= interval_to:
                    continue
                lifecycle_data.append({"lifecycle_key": "virtual-%s" % pallet.id, "virtual_pallet_id": pallet.id, "virtual_pallet_name": pallet.name, "actual_inbound_datetime": datetime.combine(pallet.start_date, time.min), "actual_inbound_date": pallet.start_date, "actual_outbound_datetime": datetime.combine(pallet.end_date, time.min) if pallet.end_date else False, "lifecycle_start_move_line_id": pallet.id, "scope_intervals": [{"date_from": interval_from, "date_to": interval_to - timedelta(days=1), "datetime_from": datetime.combine(interval_from, time.min), "datetime_to": datetime.combine(interval_to, time.min)}]})
            line_sources = []
            if billing_unit == "pallet_day":
                billing_date = date_from
                while billing_date <= date_to:
                    active_pallets = [pallet for pallet in pallets if pallet.start_date <= billing_date and (not pallet.end_date or pallet.end_date >= billing_date)]
                    closing_count = sum(1 for pallet in active_pallets if pallet.end_date != billing_date)
                    excess_pallets = sorted(active_pallets, key=lambda pallet: (pallet.start_date, pallet.id), reverse=True)[:max(len(active_pallets) - configuration["reserved_pallet_count"], 0)]
                    excess_details = []
                    excess_amount = 0.0
                    for pallet in excess_pallets:
                        cumulative_days = (billing_date - pallet.start_date).days + 1
                        tier = move_line_model.get_storage_tier(configuration["tier_lines"], cumulative_days)
                        excess_amount += tier["unit_price"]
                        excess_details.append({"billing_role": "excess", "virtual_pallet_id": pallet.id, "virtual_pallet_name_snapshot": pallet.name, "virtual_start_date_snapshot": pallet.start_date, "virtual_end_date_snapshot": pallet.end_date, "inbound_order_id": pallet.inbound_order_id.id or False, "inbound_order_name_snapshot": pallet.inbound_order_id.display_name or "" if pallet.inbound_order_id else "Opening Balance", "outbound_order_id": pallet.outbound_order_id.id or False, "outbound_order_name_snapshot": pallet.outbound_order_id.display_name or "", "lifecycle_key": "virtual-%s" % pallet.id, "actual_inbound_datetime": pallet.inbound_datetime, "actual_outbound_datetime": pallet.outbound_datetime, "lifecycle_start_move_line_id": False, "cumulative_days": cumulative_days, "tier_quotation_line_id": tier["quotation_line_id"], "tier_snapshot_key": str(tier["quotation_line_id"]), "tier_name_snapshot": "%s%s Days" % (tier["minimum_quantity"], "-%s" % tier["maximum_quantity"] if tier["maximum_quantity"] else "+"), "unit_price": tier["unit_price"], "amount": tier["unit_price"]})
                    pallet_details = list(excess_details)
                    for pallet in sorted(active_pallets, key=lambda item: (item.start_date, item.id))[:configuration["reserved_pallet_count"]]:
                        pallet_details.append({"billing_role": "reserved", "virtual_pallet_id": pallet.id, "virtual_pallet_name_snapshot": pallet.name, "virtual_start_date_snapshot": pallet.start_date, "virtual_end_date_snapshot": pallet.end_date, "inbound_order_id": pallet.inbound_order_id.id or False, "inbound_order_name_snapshot": pallet.inbound_order_id.display_name or "" if pallet.inbound_order_id else "Opening Balance", "outbound_order_id": pallet.outbound_order_id.id or False, "outbound_order_name_snapshot": pallet.outbound_order_id.display_name or "", "lifecycle_key": "virtual-%s" % pallet.id, "actual_inbound_datetime": pallet.inbound_datetime, "actual_outbound_datetime": pallet.outbound_datetime, "lifecycle_start_move_line_id": False, "cumulative_days": (billing_date - pallet.start_date).days + 1, "tier_quotation_line_id": False, "tier_snapshot_key": False, "tier_name_snapshot": "Reserved Capacity", "unit_price": 0.0, "amount": 0.0})
                    movement = movement_data[billing_date]
                    abnormal_count = max(movement["outbound"] - movement["matched_outbound"], 0)
                    line_sources.append({"date": billing_date, "pallet_count": len(active_pallets), "closing_pallet_count": closing_count, "inbound_pallet_count": movement["inbound"], "outbound_pallet_count": movement["outbound"], "matched_outbound_pallet_count": movement["matched_outbound"], "abnormal_outbound_pallet_count": abnormal_count, "abnormal_outbound_dates": str(billing_date) if abnormal_count else "", "reserved_pallet_count": configuration["reserved_pallet_count"], "excess_pallet_count": len(excess_pallets), "excess_amount": excess_amount, "excess_details": excess_details, "pallet_details": pallet_details})
                    billing_date += timedelta(days=1)
            else:
                assignment_data = move_line_model.get_storage_capacity_assignment_data(lifecycle_data, configuration["reserved_pallet_count"], calculation_from, calculation_to)
                for week_monday, week_sunday in week_ranges:
                    week_assignments = [line for line in assignment_data["daily_lines"] if week_monday <= line["date"] <= week_sunday]
                    active_keys = {key for line in week_assignments for key in line["active_lifecycle_keys"]}
                    flow_keys = {key for line in week_assignments for key in line["flow_lifecycle_keys"]}
                    lifecycle_by_key = assignment_data["lifecycle_by_key"]
                    excess_details = []
                    excess_amount = 0.0
                    for lifecycle_key in sorted(flow_keys, key=lambda key: lifecycle_by_key[key]["virtual_pallet_id"]):
                        lifecycle = lifecycle_by_key[lifecycle_key]
                        pallet = pallet_by_id[lifecycle["virtual_pallet_id"]]
                        start_date = lifecycle["actual_inbound_date"]
                        start_week = start_date - timedelta(days=start_date.weekday())
                        cumulative_weeks = (week_monday - start_week).days // 7 + 1
                        tier = move_line_model.get_storage_tier(configuration["tier_lines"], cumulative_weeks)
                        excess_amount += tier["unit_price"]
                        excess_details.append({"billing_role": "excess", "virtual_pallet_id": pallet.id, "virtual_pallet_name_snapshot": lifecycle["virtual_pallet_name"], "virtual_start_date_snapshot": start_date, "virtual_end_date_snapshot": pallet.end_date, "inbound_order_id": pallet.inbound_order_id.id or False, "inbound_order_name_snapshot": pallet.inbound_order_id.display_name or "" if pallet.inbound_order_id else "Opening Balance", "outbound_order_id": pallet.outbound_order_id.id or False, "outbound_order_name_snapshot": pallet.outbound_order_id.display_name or "", "lifecycle_key": lifecycle_key, "actual_inbound_datetime": pallet.inbound_datetime, "actual_outbound_datetime": pallet.outbound_datetime, "lifecycle_start_move_line_id": False, "cumulative_weeks": cumulative_weeks, "tier_quotation_line_id": tier["quotation_line_id"], "tier_snapshot_key": str(tier["quotation_line_id"]), "tier_name_snapshot": "%s%s Weeks" % (tier["minimum_quantity"], "-%s" % tier["maximum_quantity"] if tier["maximum_quantity"] else "+"), "unit_price": tier["unit_price"], "amount": tier["unit_price"]})
                    pallet_details = list(excess_details)
                    for lifecycle_key in sorted(active_keys - flow_keys, key=lambda key: lifecycle_by_key[key]["virtual_pallet_id"]):
                        lifecycle = lifecycle_by_key[lifecycle_key]
                        pallet = pallet_by_id[lifecycle["virtual_pallet_id"]]
                        start_date = lifecycle["actual_inbound_date"]
                        cumulative_weeks = (week_monday - (start_date - timedelta(days=start_date.weekday()))).days // 7 + 1
                        pallet_details.append({"billing_role": "reserved", "virtual_pallet_id": pallet.id, "virtual_pallet_name_snapshot": lifecycle["virtual_pallet_name"], "virtual_start_date_snapshot": start_date, "virtual_end_date_snapshot": pallet.end_date, "inbound_order_id": pallet.inbound_order_id.id or False, "inbound_order_name_snapshot": pallet.inbound_order_id.display_name or "" if pallet.inbound_order_id else "Opening Balance", "outbound_order_id": pallet.outbound_order_id.id or False, "outbound_order_name_snapshot": pallet.outbound_order_id.display_name or "", "lifecycle_key": lifecycle_key, "actual_inbound_datetime": pallet.inbound_datetime, "actual_outbound_datetime": pallet.outbound_datetime, "lifecycle_start_move_line_id": False, "cumulative_weeks": cumulative_weeks, "tier_quotation_line_id": False, "tier_snapshot_key": False, "tier_name_snapshot": "Reserved Capacity", "unit_price": 0.0, "amount": 0.0})
                    movement = {key: sum(movement_data[billing_date][key] for billing_date in (week_monday + timedelta(days=offset) for offset in range(7))) for key in ("inbound", "outbound", "matched_outbound")}
                    closing_count = sum(1 for pallet in pallets if pallet.start_date <= week_sunday and (not pallet.end_date or pallet.end_date > week_sunday))
                    abnormal_dates = [str(week_monday + timedelta(days=offset)) for offset in range(7) if movement_data[week_monday + timedelta(days=offset)]["outbound"] > movement_data[week_monday + timedelta(days=offset)]["matched_outbound"]]
                    line_sources.append({"week_monday": week_monday, "week_sunday": week_sunday, "pallet_week_count": len(active_keys), "closing_pallet_count": closing_count, "inbound_pallet_count": movement["inbound"], "outbound_pallet_count": movement["outbound"], "matched_outbound_pallet_count": movement["matched_outbound"], "abnormal_outbound_pallet_count": max(movement["outbound"] - movement["matched_outbound"], 0), "abnormal_outbound_dates": ", ".join(abnormal_dates), "reserved_pallet_count": configuration["reserved_pallet_count"], "excess_pallet_week_count": len(excess_details), "excess_amount": excess_amount, "excess_details": excess_details, "pallet_details": pallet_details})
            rec.line_ids.unlink()
            tier_configuration_map = {tier["quotation_line_id"]: tier for tier in configuration["tier_lines"]}
            line_values = []
            for source_line in line_sources:
                tier_counts = defaultdict(int)
                for detail in source_line["excess_details"]:
                    tier_counts[detail["tier_quotation_line_id"]] += 1
                tier_summary = "; ".join("%s%s: %s" % (tier_configuration_map[tier_id]["minimum_quantity"], "-" + str(tier_configuration_map[tier_id]["maximum_quantity"]) if tier_configuration_map[tier_id]["maximum_quantity"] else "+", quantity) for tier_id, quantity in sorted(tier_counts.items(), key=lambda item: (tier_configuration_map[item[0]]["minimum_quantity"], item[0])))
                line_values.append({"report_id": rec.id, "billing_date": source_line.get("date"), "period_from": source_line.get("week_monday") or source_line["date"], "period_to": source_line.get("week_sunday") or source_line["date"], "pallet_count": source_line.get("pallet_week_count", source_line.get("pallet_count", 0)), "closing_pallet_count": source_line["closing_pallet_count"], "inbound_pallet_count": source_line["inbound_pallet_count"], "outbound_pallet_count": source_line["outbound_pallet_count"], "matched_outbound_pallet_count": source_line["matched_outbound_pallet_count"], "abnormal_outbound_pallet_count": source_line["abnormal_outbound_pallet_count"], "abnormal_outbound_dates": source_line["abnormal_outbound_dates"], "reserved_pallet_count": source_line["reserved_pallet_count"], "excess_pallet_count": source_line.get("excess_pallet_week_count", source_line.get("excess_pallet_count", 0)), "tier_quantity_summary": tier_summary, "excess_fee": source_line["excess_amount"]})
            report_lines = report_line_model.create(line_values) if line_values else report_line_model
            detail_values = []
            for report_line, source_line in zip(report_lines, line_sources):
                for detail in source_line["pallet_details"]:
                    detail_values.append({"report_line_id": report_line.id, "billing_role": detail["billing_role"], "virtual_pallet_id": detail["virtual_pallet_id"], "virtual_pallet_name_snapshot": detail["virtual_pallet_name_snapshot"], "virtual_start_date_snapshot": detail["virtual_start_date_snapshot"], "virtual_end_date_snapshot": detail["virtual_end_date_snapshot"], "inbound_order_id": detail["inbound_order_id"], "inbound_order_name_snapshot": detail["inbound_order_name_snapshot"], "outbound_order_id": detail["outbound_order_id"], "outbound_order_name_snapshot": detail["outbound_order_name_snapshot"], "tier_quotation_line_id": detail["tier_quotation_line_id"], "tier_snapshot_key": detail["tier_snapshot_key"], "tier_name_snapshot": detail["tier_name_snapshot"], "lifecycle_key": detail["lifecycle_key"], "actual_inbound_datetime": detail["actual_inbound_datetime"], "actual_outbound_datetime": detail["actual_outbound_datetime"], "lifecycle_start_move_line_id": False, "cumulative_quantity": detail.get("cumulative_days", detail.get("cumulative_weeks", 0)), "unit_price": detail["unit_price"], "amount": detail["amount"]})
            if detail_values:
                for offset in range(0, len(detail_values), 1000):
                    detail_line_model.create(detail_values[offset:offset + 1000])
            quotation_snapshot = {"quotation_id": configuration["quotation_id"], "quotation_name": rec.project_id.sudo().quotation_id.display_name or "", "effective_from": str(rec.project_id.sudo().quotation_id.effective_from or ""), "effective_to": str(rec.project_id.sudo().quotation_id.effective_to or ""), "reserved_pallet_count": configuration["reserved_pallet_count"], "base_fee": configuration["base_fee"], "billing_unit": billing_unit, "tier_lines": configuration["tier_lines"]}
            excess_total = sum(source_line["excess_amount"] for source_line in line_sources)
            rec.write({"quotation_id": configuration["quotation_id"], "quotation_name_snapshot": quotation_snapshot["quotation_name"], "quotation_snapshot": json.dumps(quotation_snapshot, ensure_ascii=False, sort_keys=True), "opening_balance_date_snapshot": scope.effective_from, "stock_report_date_mode_snapshot": rec.project_id.stock_report_date_mode, "storage_calculation_logic": "reserved_capacity_pallet_day_tiered" if billing_unit == "pallet_day" else "reserved_capacity_pallet_week_tiered", "storage_billing_unit": billing_unit, "currency_id": configuration["currency_id"], "base_fee": configuration["base_fee"], "excess_fee": excess_total, "total_fee": configuration["base_fee"] + excess_total, "state": "calculated", "calculation_error_message": False, "calculated_by_id": self.env.user.id, "calculated_datetime": fields.Datetime.now()})
        return True

    def get_tier_matrix_for_billing_lines(self):
        result = {}
        report_line_model = self.env["storage.charge.fifo.report.line"]
        detail_line_model = self.env["storage.charge.fifo.report.detail.line"]
        for rec in self:
            snapshot = json.loads(rec.quotation_snapshot or "{}")
            tier_columns = [{"id": str(tier["quotation_line_id"]), "label": "%s%s %s" % (tier["minimum_quantity"], "-%s" % tier["maximum_quantity"] if tier["maximum_quantity"] else "+", "Days" if rec.storage_billing_unit == "pallet_day" else "Weeks")} for tier in snapshot.get("tier_lines", [])]
            report_lines = report_line_model.sudo().search([("report_id", "=", rec.id)])
            detail_lines = detail_line_model.sudo().search([("report_line_id", "in", report_lines.ids), ("billing_role", "=", "excess"), ("tier_snapshot_key", "!=", False)], order="report_line_id, tier_snapshot_key, id")
            quantities = defaultdict(dict)
            totals = {column["id"]: 0 for column in tier_columns}
            for detail in detail_lines:
                line_key = str(detail.report_line_id.id)
                tier_key = detail.tier_snapshot_key or str(detail.tier_quotation_line_id.id)
                quantities[line_key][tier_key] = quantities[line_key].get(tier_key, 0) + 1
                totals[tier_key] = totals.get(tier_key, 0) + 1
            result[rec.id] = {"columns": tier_columns, "quantities": dict(quantities), "totals": totals}
        return result


class FifoStorageChargeReportLine(models.Model):
    _name = "storage.charge.fifo.report.line"
    _inherit = "storage.charge.report.line"
    _description = "FIFO Virtual Pallet Storage Charge Report Line"
    _order = "period_from asc, billing_date asc, id asc"

    report_id = fields.Many2one("storage.charge.fifo.report", string="Storage Charge Report", required=True, readonly=True, ondelete="cascade", copy=False, index=True)
    closing_pallet_count = fields.Integer(string="Closing Pallet Count", readonly=True, copy=False)
    inbound_pallet_count = fields.Integer(string="Inbound Pallet Count", readonly=True, copy=False)
    outbound_pallet_count = fields.Integer(string="Recorded Outbound Pallets", readonly=True, copy=False)
    matched_outbound_pallet_count = fields.Integer(string="Matched Outbound Pallets", readonly=True, copy=False)
    abnormal_outbound_pallet_count = fields.Integer(string="Excess Outbound Pallets", readonly=True, copy=False)
    abnormal_outbound_dates = fields.Char(string="Excess Outbound Dates", readonly=True, copy=False)
    detail_line_ids = fields.One2many("storage.charge.fifo.report.detail.line", "report_line_id", string="Pallet Billing Details", readonly=True, copy=False)

    def get_pallet_details_for_expansion(self, page=0):
        detail_model = self.env["storage.charge.fifo.report.detail.line"].sudo()
        page = max(int(page or 0), 0)
        page_size = 25
        result = {}
        for rec in self:
            domain = [("report_line_id", "=", rec.id)]
            detail_count = detail_model.search_count(domain)
            detail_lines = detail_model.search(domain, order="id asc", limit=page_size, offset=page * page_size)
            result[rec.id] = {"details": [{"id": detail.id, "package_name": "", "virtual_pallet_name": detail.virtual_pallet_name_snapshot or "", "billing_role": detail.billing_role, "virtual_start_date": fields.Date.to_string(detail.virtual_start_date_snapshot) if detail.virtual_start_date_snapshot else False, "virtual_end_date": fields.Date.to_string(detail.virtual_end_date_snapshot) if detail.virtual_end_date_snapshot else False, "inbound_order_name_snapshot": detail.inbound_order_name_snapshot or "", "outbound_order_name_snapshot": detail.outbound_order_name_snapshot or "", "tier_name": detail.tier_name_snapshot or "", "actual_inbound_datetime": fields.Datetime.to_string(detail.actual_inbound_datetime) if detail.actual_inbound_datetime else False, "actual_outbound_datetime": fields.Datetime.to_string(detail.actual_outbound_datetime) if detail.actual_outbound_datetime else False, "cumulative_quantity": detail.cumulative_quantity, "unit_price": detail.unit_price, "amount": detail.amount, "currency_id": detail.currency_id.id or False} for detail in detail_lines], "page": page, "page_size": page_size, "total": detail_count, "page_count": (detail_count + page_size - 1) // page_size}
        return result


class FifoStorageChargeReportDetailLine(models.Model):
    _name = "storage.charge.fifo.report.detail.line"
    _inherit = "storage.charge.report.detail.line"
    _description = "FIFO Virtual Pallet Storage Charge Report Detail Line"
    _order = "id desc"

    report_line_id = fields.Many2one("storage.charge.fifo.report.line", string="Storage Charge Report Line", required=True, readonly=True, ondelete="cascade", copy=False, index=True)
    package_id = fields.Many2one("stock.quant.package", string="Package", required=False, readonly=True, ondelete="restrict", copy=False, index=True)
    actual_inbound_datetime = fields.Datetime(string="Inbound Time Basis", required=False, readonly=True, copy=False, index=True)
    actual_outbound_datetime = fields.Datetime(string="Outbound Time Basis", required=False, readonly=True, copy=False, index=True)
    lifecycle_start_move_line_id = fields.Many2one("stock.move.line", string="Lifecycle Start Move Line", required=False, readonly=True, ondelete="restrict", copy=False, index=True)
    billing_role = fields.Selection([("reserved", "Reserved Capacity"), ("excess", "Excess Storage")], string="Pricing Allocation", required=True, default="excess", readonly=True, copy=False, index=True)
    virtual_pallet_id = fields.Many2one("wd.virtual.pallet", string="Virtual Pallet", readonly=True, ondelete="set null", copy=False, index=True)
    virtual_pallet_name_snapshot = fields.Char(string="Virtual Pallet Snapshot", readonly=True, copy=False, index=True)
    virtual_start_date_snapshot = fields.Date(string="Start Date Snapshot", readonly=True, copy=False, index=True)
    virtual_end_date_snapshot = fields.Date(string="Simulated Outbound Date Snapshot", readonly=True, copy=False, index=True)
    inbound_order_id = fields.Many2one("world.depot.inbound.order", string="Inbound Order", readonly=True, ondelete="set null", copy=False, index=True)
    inbound_order_name_snapshot = fields.Char(string="Inbound Order Snapshot", readonly=True, copy=False)
    outbound_order_id = fields.Many2one("world.depot.outbound.order", string="Outbound Order", readonly=True, ondelete="set null", copy=False, index=True)
    outbound_order_name_snapshot = fields.Char(string="Outbound Order Snapshot", readonly=True, copy=False)
    tier_snapshot_key = fields.Char(string="Tier Snapshot Key", readonly=True, copy=False, index=True)
    tier_name_snapshot = fields.Char(string="Tier Name Snapshot", readonly=True, copy=False)

    @api.constrains("package_id", "virtual_pallet_id")
    def validate_storage_charge_detail_source(self):
        for rec in self:
            if bool(rec.package_id) == bool(rec.virtual_pallet_id):
                raise ValidationError(_("A storage charge detail must reference either one real package or one virtual pallet."))

