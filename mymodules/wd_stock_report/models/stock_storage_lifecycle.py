# -*- coding: utf-8 -*-

import calendar
from collections import defaultdict
from datetime import datetime, time, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


STORAGE_TIMEZONE_NAME = "Europe/Amsterdam"


class StockMoveLineStorageLifecycle(models.Model):
    _inherit = "stock.move.line"

    @api.model
    def get_active_storage_quotation_data(self, filters=None):
        filters = filters or {}
        date_from = fields.Date.to_date(filters.get("date_from"))
        date_to = fields.Date.to_date(filters.get("date_to"))
        project_id = filters.get("project_id")
        if not project_id or not date_from or not date_to:
            raise ValidationError(_("Project, Date From, and Date To are required for storage charge calculation."))
        project = self.env["project.project"].sudo().browse(project_id).exists()
        if not project:
            raise ValidationError(_("Project was not found."))
        quotation = project.quotation_id.sudo()
        if not quotation or quotation.state != "active" or not quotation.is_active:
            raise ValidationError(_("The project must have an active quotation before storage charges can be calculated."))
        if quotation.effective_from > date_from or quotation.effective_to and quotation.effective_to < date_to:
            raise ValidationError(_("The active quotation does not cover the selected storage charge period."))
        quotation.check_storage_configuration()
        line_model = self.env["charge.quotation.line"]
        storage_lines = line_model.sudo().search([("quotation_id", "=", quotation.id), ("tab_category", "=", "storage"), ("active", "=", True)], order="storage_billing_unit, storage_minimum_quantity, id")
        return {"project": project, "quotation": quotation, "storage_lines": storage_lines}

    @api.model
    def get_storage_charge_configuration(self, filters=None):
        quotation_data = self.get_active_storage_quotation_data(filters)
        quotation = quotation_data["quotation"]
        storage_lines = quotation_data["storage_lines"]
        direct_lines = storage_lines.filtered(lambda line: line.storage_charge_role == "direct_pallet")
        if direct_lines:
            raise ValidationError(_("The active storage quotation uses Direct Pallet Fee; use the direct pallet storage charge report."))
        base_line = storage_lines.filtered(lambda line: line.storage_charge_role == "reserved_capacity")[:1]
        excess_lines = storage_lines.filtered(lambda line: line.storage_charge_role == "excess")
        billing_unit = excess_lines[:1].storage_billing_unit
        return {
            "project_id": quotation_data["project"].id,
            "quotation_id": quotation.id,
            "currency_id": quotation.currency_id.id,
            "currency_name": quotation.currency_id.name,
            "reserved_pallet_count": base_line.storage_reserved_pallet_count,
            "base_fee": base_line.unit_price,
            "billing_unit": billing_unit,
            "tier_lines": [{"quotation_line_id": line.id, "minimum_quantity": line.storage_minimum_quantity, "maximum_quantity": line.storage_maximum_quantity or False, "unit_price": line.unit_price} for line in excess_lines.sorted(key=lambda line: (line.storage_minimum_quantity, line.id))],
        }

    @api.model
    def get_direct_storage_charge_configuration(self, filters=None):
        quotation_data = self.get_active_storage_quotation_data(filters)
        quotation = quotation_data["quotation"]
        storage_lines = quotation_data["storage_lines"]
        direct_lines = storage_lines.filtered(lambda line: line.storage_charge_role == "direct_pallet").sorted(key=lambda line: (line.storage_minimum_quantity, line.id))
        if not direct_lines or storage_lines.filtered(lambda line: line.storage_charge_role in ("reserved_capacity", "excess")):
            raise ValidationError(_("The active storage quotation is not configured for Direct Pallet Fee."))
        return {"project_id": quotation_data["project"].id, "quotation_id": quotation.id, "currency_id": quotation.currency_id.id, "currency_name": quotation.currency_id.name, "billing_unit": direct_lines[0].storage_billing_unit, "price_mode": direct_lines[0].storage_price_mode, "unit_price": direct_lines[0].unit_price if direct_lines[0].storage_price_mode == "fixed" else False, "tier_lines": [{"quotation_line_id": line.id, "minimum_quantity": line.storage_minimum_quantity, "maximum_quantity": line.storage_maximum_quantity or False, "unit_price": line.unit_price} for line in direct_lines]}

    @api.model
    def get_direct_pallet_storage_detail(self, lifecycle, period_from, billing_unit, configuration):
        if billing_unit == "pallet_day":
            cumulative_quantity = (period_from - lifecycle["actual_inbound_date"]).days + 1
        else:
            inbound_week_monday = lifecycle["actual_inbound_date"] - timedelta(days=lifecycle["actual_inbound_date"].weekday())
            cumulative_quantity = (period_from - inbound_week_monday).days // 7 + 1
        if configuration["price_mode"] == "fixed":
            price_line = configuration["tier_lines"][0]
        else:
            price_line = self.get_storage_tier(configuration["tier_lines"], cumulative_quantity)
            if not price_line:
                raise ValidationError(_("No direct storage price tier matches the pallet's cumulative billing quantity."))
        tier_label = _("Fixed Rate") if configuration["price_mode"] == "fixed" else "%s%s %s" % (price_line["minimum_quantity"], "-%s" % price_line["maximum_quantity"] if price_line["maximum_quantity"] else "+", "Days" if billing_unit == "pallet_day" else "Weeks")
        return {"package_id": lifecycle["package_id"], "lifecycle_key": lifecycle["lifecycle_key"], "actual_inbound_datetime": lifecycle["actual_inbound_datetime"], "actual_outbound_datetime": lifecycle["actual_outbound_datetime"], "lifecycle_start_move_line_id": lifecycle["lifecycle_start_move_line_id"], "cumulative_quantity": cumulative_quantity, "tier_quotation_line_id": price_line["quotation_line_id"] if configuration["price_mode"] == "tiered" else False, "tier_name": tier_label, "unit_price": price_line["unit_price"], "amount": price_line["unit_price"]}

    @api.model
    def get_direct_pallet_storage_charge_data(self, filters=None):
        filters = filters or {}
        configuration = self.get_direct_storage_charge_configuration(filters)
        billing_unit = configuration["billing_unit"]
        if billing_unit == "pallet_day":
            lifecycle_result = self.get_storage_lifecycle_data(dict(filters, timezone=STORAGE_TIMEZONE_NAME))
            source_lines = []
            total_amount = 0.0
            current_date = lifecycle_result["date_from"]
            while current_date <= lifecycle_result["date_to"]:
                active_lifecycles = sorted([lifecycle for lifecycle in lifecycle_result["lifecycle_data"] if any(interval["date_from"] <= current_date <= interval["date_to"] for interval in lifecycle["scope_intervals"])], key=lambda lifecycle: (lifecycle["actual_inbound_datetime"], lifecycle["lifecycle_start_move_line_id"]), reverse=True)
                unique_lifecycles = {}
                for lifecycle in active_lifecycles:
                    unique_lifecycles.setdefault(lifecycle["package_id"], lifecycle)
                details = [self.get_direct_pallet_storage_detail(lifecycle, current_date, billing_unit, configuration) for lifecycle in unique_lifecycles.values()]
                amount = sum(detail["amount"] for detail in details)
                total_amount += amount
                source_lines.append({"date": current_date, "period_from": current_date, "period_to": current_date, "pallet_count": len(unique_lifecycles), "direct_fee": amount, "details": details})
                current_date += timedelta(days=1)
            return {"quotation_id": configuration["quotation_id"], "currency_id": configuration["currency_id"], "currency_name": configuration["currency_name"], "billing_unit": billing_unit, "price_mode": configuration["price_mode"], "tier_lines": configuration["tier_lines"], "direct_fee": total_amount, "total_amount": total_amount, "lines": source_lines}

        date_from = fields.Date.to_date(filters.get("date_from"))
        date_to = fields.Date.to_date(filters.get("date_to"))
        if not date_from or not date_to or date_from.day != 1 or date_to != date_from.replace(day=calendar.monthrange(date_from.year, date_from.month)[1]):
            raise ValidationError(_("Pallet-week storage charge calculation requires one complete natural month."))
        week_options = self.env["storage.charge.report"].get_available_billing_weeks(date_from, date_to)
        available_week_ranges = [(fields.Date.to_date(option["value"]), fields.Date.to_date(option["week_to"])) for option in week_options]
        selected_week_from = fields.Date.to_date(filters.get("week_from")) if filters.get("week_from") else False
        selected_week_to = fields.Date.to_date(filters.get("week_to")) if filters.get("week_to") else False
        available_week_starts = {week_monday for week_monday, _week_sunday in available_week_ranges}
        if (selected_week_from and selected_week_from not in available_week_starts) or (selected_week_to and selected_week_to not in available_week_starts):
            raise ValidationError(_("The selected week range is not available for the selected month."))
        if selected_week_from and selected_week_to and selected_week_from > selected_week_to:
            raise ValidationError(_("Week From must not be later than Week To."))
        if selected_week_from or selected_week_to:
            week_ranges = [(week_monday, week_sunday) for week_monday, week_sunday in available_week_ranges if (not selected_week_from or week_monday >= selected_week_from) and (not selected_week_to or week_monday <= selected_week_to)]
        else:
            week_ranges = [(week_monday, week_sunday) for week_monday, week_sunday in available_week_ranges if week_sunday.year == date_from.year and week_sunday.month == date_from.month]
        if not week_ranges:
            raise ValidationError(_("The selected billing week range is empty."))
        source_filters = dict(filters, date_from=week_ranges[0][0], date_to=week_ranges[-1][1], timezone=STORAGE_TIMEZONE_NAME)
        lifecycle_result = self.get_storage_lifecycle_data(source_filters)
        source_lines = []
        total_amount = 0.0
        for week_monday, week_sunday in week_ranges:
            active_lifecycles = sorted([lifecycle for lifecycle in lifecycle_result["lifecycle_data"] if any(interval["date_from"] <= week_sunday and interval["date_to"] >= week_monday for interval in lifecycle["scope_intervals"])], key=lambda lifecycle: (lifecycle["actual_inbound_datetime"], lifecycle["lifecycle_start_move_line_id"]), reverse=True)
            unique_lifecycles = {}
            for lifecycle in active_lifecycles:
                unique_lifecycles.setdefault(lifecycle["package_id"], lifecycle)
            details = [self.get_direct_pallet_storage_detail(lifecycle, week_monday, billing_unit, configuration) for lifecycle in unique_lifecycles.values()]
            amount = sum(detail["amount"] for detail in details)
            total_amount += amount
            source_lines.append({"week_monday": week_monday, "week_sunday": week_sunday, "period_from": week_monday, "period_to": week_sunday, "pallet_count": len(unique_lifecycles), "direct_fee": amount, "details": details})
        return {"quotation_id": configuration["quotation_id"], "currency_id": configuration["currency_id"], "currency_name": configuration["currency_name"], "billing_unit": billing_unit, "price_mode": configuration["price_mode"], "tier_lines": configuration["tier_lines"], "direct_fee": total_amount, "total_amount": total_amount, "lines": source_lines}

    @api.model
    def get_storage_lifecycle_data(self, filters=None):
        filters = filters or {}
        date_from = fields.Date.to_date(filters.get("date_from"))
        date_to = fields.Date.to_date(filters.get("date_to"))
        project_id = filters.get("project_id")
        warehouse_id = filters.get("warehouse_id")
        location_id = filters.get("location_id")
        timezone_name = filters.get("timezone") or self.env.context.get("tz") or self.env.user.tz or "UTC"
        if not project_id or not date_from or not date_to:
            raise ValidationError(_("Project, Date From, and Date To are required for storage lifecycle calculation."))
        if date_from > date_to:
            raise ValidationError(_("Date From must not be later than Date To."))
        project = self.env["project.project"].sudo().browse(project_id).exists()
        warehouse = self.env["stock.warehouse"].sudo().browse(warehouse_id).exists() if warehouse_id else self.env["stock.warehouse"]
        location = self.env["stock.location"].sudo().browse(location_id).exists() if location_id else warehouse.view_location_id
        if not project or warehouse_id and not warehouse or location_id and not location:
            raise ValidationError(_("Project, warehouse, or location was not found."))
        if not project.category:
            raise ValidationError(_("The project must have a product category for storage charge calculation."))
        if location and location.usage not in ("internal", "view"):
            raise ValidationError(_("Storage charge location must be an internal location."))
        use_actual_datetime = project.stock_report_date_mode == "business"
        source_filters = {"product_category_id": project.category.id, "storage_date_mode": project.stock_report_date_mode, "warehouse_id": warehouse.id or False, "date_from": date_from, "date_to": date_to, "timezone": timezone_name, "use_actual_datetime": use_actual_datetime}
        global_data = self.sudo().get_package_lifecycle_data(source_filters)
        scope_data = global_data
        if location:
            scope_location_ids = set(self.env["stock.location"].sudo().search([("id", "child_of", location.id)]).ids)
            scope_package_lifecycle_data = []
            for package_data in global_data["package_lifecycle_data"]:
                scope_quantity_map = defaultdict(float)
                active_product_lot_count = 0
                scope_events = []
                opening_active = False
                opening_captured = False
                for global_event in package_data["events"]:
                    source_inside = global_event["source_location_id"] in scope_location_ids
                    destination_inside = global_event["destination_location_id"] in scope_location_ids
                    clears_scope = any(clearance_quantity["location_id"] in scope_location_ids for clearance_quantity in global_event.get("clearance_quantity_data", []))
                    if not source_inside and not destination_inside and not clears_scope:
                        continue
                    scope_event = dict(global_event, source_inside=source_inside, destination_inside=destination_inside)
                    if scope_event.get("clearance_snapshot_quantity_map"):
                        scope_quantity_map.clear()
                        scope_quantity_map.update(scope_event["clearance_snapshot_quantity_map"])
                        active_product_lot_count = sum(1 for quantity in scope_quantity_map.values() if quantity > 0.000001)
                    before_active = active_product_lot_count > 0
                    if not opening_captured and scope_event["event_date"] >= date_from:
                        opening_active = before_active
                        opening_captured = True
                    scope_quantity = 0.0
                    if scope_event.get("is_virtual_clearance"):
                        for clearance_quantity in scope_event["clearance_quantity_data"]:
                            if clearance_quantity["location_id"] in scope_location_ids:
                                quantity_key = (clearance_quantity["product_id"], clearance_quantity["lot_id"])
                                old_quantity = scope_quantity_map[quantity_key]
                                new_quantity = old_quantity - clearance_quantity["quantity"]
                                if old_quantity > 0.000001 and new_quantity <= 0.000001:
                                    active_product_lot_count -= 1
                                elif old_quantity <= 0.000001 and new_quantity > 0.000001:
                                    active_product_lot_count += 1
                                scope_quantity_map[quantity_key] = new_quantity
                    elif scope_event["is_source_package"] and source_inside:
                        scope_quantity -= scope_event["move_quantity"]
                    if not scope_event.get("is_virtual_clearance") and scope_event["is_destination_package"] and destination_inside:
                        scope_quantity += scope_event["move_quantity"]
                    quantity_key = (scope_event["product_id"], scope_event["lot_id"])
                    old_quantity = scope_quantity_map[quantity_key]
                    new_quantity = old_quantity + scope_quantity
                    if old_quantity > 0.000001 and new_quantity <= 0.000001:
                        active_product_lot_count -= 1
                    elif old_quantity <= 0.000001 and new_quantity > 0.000001:
                        active_product_lot_count += 1
                    scope_quantity_map[quantity_key] = new_quantity
                    if scope_event.get("force_clear"):
                        scope_quantity_map.clear()
                        active_product_lot_count = 0
                    after_active = active_product_lot_count > 0
                    scope_event.update({"quantity": scope_quantity, "before_active": before_active, "after_active": after_active})
                    scope_events.append(scope_event)
                closing_active = active_product_lot_count > 0
                if not opening_captured:
                    opening_active = closing_active
                if scope_events and (opening_active or closing_active or any(scope_event["event_date"] >= date_from for scope_event in scope_events)):
                    scope_package_lifecycle_data.append({"package_id": package_data["package_id"], "events": scope_events})
            scope_data = {"package_lifecycle_data": scope_package_lifecycle_data}
        global_lifecycle_map = defaultdict(list)
        for package_data in global_data["package_lifecycle_data"]:
            current_lifecycle = False
            for event in package_data["events"]:
                if not event["before_active"] and event["after_active"]:
                    current_lifecycle = {"package_id": package_data["package_id"], "lifecycle_start_move_line_id": event["move_line_id"], "actual_inbound_datetime": event["event_datetime"], "actual_outbound_datetime": False}
                elif event["before_active"] and not event["after_active"] and current_lifecycle:
                    current_lifecycle["actual_outbound_datetime"] = event["event_datetime"]
                    global_lifecycle_map[package_data["package_id"]].append(current_lifecycle)
                    current_lifecycle = False
            if current_lifecycle:
                global_lifecycle_map[package_data["package_id"]].append(current_lifecycle)
        lifecycle_map = {}
        for package_data in scope_data["package_lifecycle_data"]:
            scope_start_event = False
            for event in package_data["events"]:
                if not event["before_active"] and event["after_active"]:
                    scope_start_event = event
                elif event["before_active"] and not event["after_active"] and scope_start_event:
                    matching_lifecycles = [lifecycle for lifecycle in global_lifecycle_map[package_data["package_id"]] if lifecycle["actual_inbound_datetime"] <= scope_start_event["event_datetime"] and (not lifecycle["actual_outbound_datetime"] or scope_start_event["event_datetime"] <= lifecycle["actual_outbound_datetime"])]
                    if matching_lifecycles:
                        lifecycle = matching_lifecycles[-1]
                        lifecycle_key = "%s-%s" % (lifecycle["package_id"], lifecycle["lifecycle_start_move_line_id"])
                        lifecycle_map.setdefault(lifecycle_key, dict(lifecycle, scope_intervals=[]))["scope_intervals"].append({"date_from": scope_start_event["event_date"], "date_to": event["event_date"], "datetime_from": fields.Datetime.context_timestamp(self.with_context(tz=timezone_name), scope_start_event["event_datetime"]).replace(tzinfo=None), "datetime_to": fields.Datetime.context_timestamp(self.with_context(tz=timezone_name), event["event_datetime"]).replace(tzinfo=None)})
                    scope_start_event = False
            if scope_start_event:
                matching_lifecycles = [lifecycle for lifecycle in global_lifecycle_map[package_data["package_id"]] if lifecycle["actual_inbound_datetime"] <= scope_start_event["event_datetime"] and (not lifecycle["actual_outbound_datetime"] or scope_start_event["event_datetime"] <= lifecycle["actual_outbound_datetime"])]
                if matching_lifecycles:
                    lifecycle = matching_lifecycles[-1]
                    lifecycle_key = "%s-%s" % (lifecycle["package_id"], lifecycle["lifecycle_start_move_line_id"])
                    lifecycle_map.setdefault(lifecycle_key, dict(lifecycle, scope_intervals=[]))["scope_intervals"].append({"date_from": scope_start_event["event_date"], "date_to": date_to, "datetime_from": fields.Datetime.context_timestamp(self.with_context(tz=timezone_name), scope_start_event["event_datetime"]).replace(tzinfo=None), "datetime_to": datetime.combine(date_to + timedelta(days=1), time.min)})
        package_ids = list({lifecycle["package_id"] for lifecycle in lifecycle_map.values()})
        package_name_map = {package.id: package.name for package in self.env["stock.quant.package"].sudo().browse(package_ids).exists()}
        lifecycle_data = []
        for lifecycle_key, lifecycle in lifecycle_map.items():
            inbound_date = fields.Datetime.context_timestamp(self.with_context(tz=timezone_name), lifecycle["actual_inbound_datetime"]).date()
            lifecycle_data.append(dict(lifecycle, lifecycle_key=lifecycle_key, package_name=package_name_map.get(lifecycle["package_id"], ""), actual_inbound_date=inbound_date))
        lifecycle_data.sort(key=lambda lifecycle: (lifecycle["actual_inbound_datetime"], lifecycle["lifecycle_start_move_line_id"]), reverse=True)
        return {"project_id": project.id, "warehouse_id": warehouse.id or False, "location_id": location.id or False, "date_from": date_from, "date_to": date_to, "timezone_name": timezone_name, "lifecycle_data": lifecycle_data}

    @api.model
    def get_storage_tier(self, tier_lines, quantity):
        for tier_line in tier_lines:
            maximum_quantity = tier_line["maximum_quantity"]
            if tier_line["minimum_quantity"] <= quantity and (not maximum_quantity or quantity <= maximum_quantity):
                return tier_line
        raise ValidationError(_("No storage price tier matches cumulative quantity %s.") % quantity)

    @api.model
    def get_storage_capacity_assignment_data(self, lifecycle_data, reserved_pallet_count, date_from, date_to):
        lifecycle_by_key = {lifecycle["lifecycle_key"]: lifecycle for lifecycle in lifecycle_data}
        interval_dates = [interval["date_from"] for lifecycle in lifecycle_data for interval in lifecycle["scope_intervals"]]
        current_date = min(interval_dates) if interval_dates else date_from
        assignment_status_map = {}
        flow_start_datetime_map = {}
        daily_lines = []
        while current_date <= date_to:
            checkpoint_datetime = datetime.combine(current_date, time.min)
            next_checkpoint_datetime = checkpoint_datetime + timedelta(days=1)
            active_lifecycles = sorted([lifecycle for lifecycle in lifecycle_data if any(interval["datetime_from"] <= checkpoint_datetime < interval["datetime_to"] for interval in lifecycle["scope_intervals"])], key=lambda lifecycle: (lifecycle["actual_inbound_datetime"], lifecycle["lifecycle_start_move_line_id"]))
            reserved_candidates = [lifecycle for lifecycle in active_lifecycles if assignment_status_map.get(lifecycle["lifecycle_key"]) == "reserved"]
            flow_candidates = [lifecycle for lifecycle in active_lifecycles if assignment_status_map.get(lifecycle["lifecycle_key"]) == "flow"]
            new_candidates = [lifecycle for lifecycle in active_lifecycles if lifecycle not in reserved_candidates and lifecycle not in flow_candidates]
            flow_candidates.sort(key=lambda lifecycle: (flow_start_datetime_map.get(lifecycle["lifecycle_key"], lifecycle["actual_inbound_datetime"]), lifecycle["actual_inbound_datetime"], lifecycle["lifecycle_start_move_line_id"]))
            reserved_lifecycles = reserved_candidates[:reserved_pallet_count]
            available_capacity = max(reserved_pallet_count - len(reserved_lifecycles), 0)
            reserved_lifecycles += (flow_candidates + new_candidates)[:available_capacity]
            reserved_lifecycle_keys = {lifecycle["lifecycle_key"] for lifecycle in reserved_lifecycles}
            active_lifecycle_keys = {lifecycle["lifecycle_key"] for lifecycle in active_lifecycles}
            flow_lifecycle_keys = set()
            for lifecycle in active_lifecycles:
                lifecycle_key = lifecycle["lifecycle_key"]
                if lifecycle_key in reserved_lifecycle_keys:
                    assignment_status_map[lifecycle_key] = "reserved"
                    flow_start_datetime_map.pop(lifecycle_key, None)
                else:
                    assignment_status_map[lifecycle_key] = "flow"
                    flow_start_datetime_map.setdefault(lifecycle_key, checkpoint_datetime)
                    flow_lifecycle_keys.add(lifecycle_key)
            day_events = []
            for lifecycle in lifecycle_data:
                for interval in lifecycle["scope_intervals"]:
                    if checkpoint_datetime < interval["datetime_to"] < next_checkpoint_datetime:
                        day_events.append((interval["datetime_to"], 0, lifecycle["actual_inbound_datetime"], lifecycle["lifecycle_start_move_line_id"], lifecycle["lifecycle_key"]))
                    if checkpoint_datetime < interval["datetime_from"] < next_checkpoint_datetime:
                        day_events.append((interval["datetime_from"], 1, lifecycle["actual_inbound_datetime"], lifecycle["lifecycle_start_move_line_id"], lifecycle["lifecycle_key"]))
            for event_datetime, event_type, inbound_datetime, move_line_id, lifecycle_key in sorted(day_events):
                if event_type == 0:
                    active_lifecycle_keys.discard(lifecycle_key)
                    continue
                active_lifecycle_keys.add(lifecycle_key)
                active_reserved_count = sum(1 for active_lifecycle_key in active_lifecycle_keys if active_lifecycle_key != lifecycle_key and assignment_status_map.get(active_lifecycle_key) == "reserved")
                has_active_flow = any(active_lifecycle_key != lifecycle_key and assignment_status_map.get(active_lifecycle_key) == "flow" for active_lifecycle_key in active_lifecycle_keys)
                previous_status = assignment_status_map.get(lifecycle_key)
                if previous_status == "flow" or active_reserved_count >= reserved_pallet_count or has_active_flow:
                    assignment_status_map[lifecycle_key] = "flow"
                    flow_start_datetime_map.setdefault(lifecycle_key, event_datetime)
                    reserved_lifecycle_keys.discard(lifecycle_key)
                    flow_lifecycle_keys.add(lifecycle_key)
                else:
                    assignment_status_map[lifecycle_key] = "reserved"
                    flow_start_datetime_map.pop(lifecycle_key, None)
                    reserved_lifecycle_keys.add(lifecycle_key)
            daily_lines.append({"date": current_date, "pallet_count": len(active_lifecycle_keys), "reserved_pallet_count": reserved_pallet_count, "reserved_lifecycle_keys": reserved_lifecycle_keys, "flow_lifecycle_keys": flow_lifecycle_keys, "active_lifecycle_keys": active_lifecycle_keys})
            current_date += timedelta(days=1)
        return {"lifecycle_by_key": lifecycle_by_key, "daily_lines": daily_lines}

    @api.model
    def get_reserved_capacity_pallet_day_charge_data(self, filters=None):
        filters = filters or {}
        configuration = self.get_storage_charge_configuration(filters)
        if configuration["billing_unit"] != "pallet_day":
            raise ValidationError(_("The active storage quotation is not configured for pallet-day excess charges."))
        lifecycle_result = self.get_storage_lifecycle_data(dict(filters, timezone=STORAGE_TIMEZONE_NAME))
        daily_lines = []
        excess_amount_total = 0.0
        current_date = lifecycle_result["date_from"]
        while current_date <= lifecycle_result["date_to"]:
            active_lifecycles = sorted([lifecycle for lifecycle in lifecycle_result["lifecycle_data"] if any(interval["date_from"] <= current_date <= interval["date_to"] for interval in lifecycle["scope_intervals"])], key=lambda lifecycle: (lifecycle["actual_inbound_datetime"], lifecycle["lifecycle_start_move_line_id"]), reverse=True)
            unique_lifecycles = {}
            for lifecycle in active_lifecycles:
                unique_lifecycles.setdefault(lifecycle["package_id"], lifecycle)
            active_lifecycles = list(unique_lifecycles.values())
            excess_lifecycles = active_lifecycles[:max(len(active_lifecycles) - configuration["reserved_pallet_count"], 0)]
            excess_details = []
            excess_amount = 0.0
            for lifecycle in excess_lifecycles:
                cumulative_days = (current_date - lifecycle["actual_inbound_date"]).days + 1
                tier_line = self.get_storage_tier(configuration["tier_lines"], cumulative_days)
                excess_amount += tier_line["unit_price"]
                excess_details.append({"lifecycle_key": lifecycle["lifecycle_key"], "package_id": lifecycle["package_id"], "package_name": lifecycle["package_name"], "actual_inbound_datetime": lifecycle["actual_inbound_datetime"], "actual_outbound_datetime": lifecycle["actual_outbound_datetime"], "lifecycle_start_move_line_id": lifecycle["lifecycle_start_move_line_id"], "cumulative_days": cumulative_days, "tier_quotation_line_id": tier_line["quotation_line_id"], "unit_price": tier_line["unit_price"], "amount": tier_line["unit_price"]})
            excess_amount_total += excess_amount
            daily_lines.append({"date": current_date, "pallet_count": len(active_lifecycles), "reserved_pallet_count": configuration["reserved_pallet_count"], "excess_pallet_count": len(excess_lifecycles), "excess_amount": excess_amount, "excess_details": excess_details})
            current_date += timedelta(days=1)
        return {"quotation_id": configuration["quotation_id"], "currency_id": configuration["currency_id"], "currency_name": configuration["currency_name"], "base_fee": configuration["base_fee"], "excess_amount": excess_amount_total, "total_amount": configuration["base_fee"] + excess_amount_total, "daily_lines": daily_lines, "lifecycle_data": lifecycle_result["lifecycle_data"]}

    @api.model
    def get_reserved_capacity_pallet_week_charge_data(self, filters=None):
        filters = filters or {}
        date_from = fields.Date.to_date(filters.get("date_from"))
        date_to = fields.Date.to_date(filters.get("date_to"))
        if not date_from or not date_to or date_from.day != 1 or date_to != date_from.replace(day=calendar.monthrange(date_from.year, date_from.month)[1]):
            raise ValidationError(_("Pallet-week storage charge calculation requires one complete natural month."))
        configuration = self.get_storage_charge_configuration(filters)
        if configuration["billing_unit"] != "pallet_week":
            raise ValidationError(_("The active storage quotation is not configured for pallet-week excess charges."))
        week_options = self.env["storage.charge.report"].get_available_billing_weeks(date_from, date_to)
        available_week_ranges = [(fields.Date.to_date(option["value"]), fields.Date.to_date(option["week_to"])) for option in week_options]
        selected_week_from = fields.Date.to_date(filters.get("week_from")) if filters.get("week_from") else False
        selected_week_to = fields.Date.to_date(filters.get("week_to")) if filters.get("week_to") else False
        available_week_starts = {week_monday for week_monday, _week_sunday in available_week_ranges}
        if (selected_week_from and selected_week_from not in available_week_starts) or (selected_week_to and selected_week_to not in available_week_starts):
            raise ValidationError(_("The selected week range is not available for the selected month."))
        if selected_week_from and selected_week_to and selected_week_from > selected_week_to:
            raise ValidationError(_("Week From must not be later than Week To."))
        if selected_week_from or selected_week_to:
            week_ranges = [(week_monday, week_sunday) for week_monday, week_sunday in available_week_ranges if (not selected_week_from or week_monday >= selected_week_from) and (not selected_week_to or week_monday <= selected_week_to)]
        else:
            week_ranges = [(week_monday, week_sunday) for week_monday, week_sunday in available_week_ranges if week_sunday.year == date_from.year and week_sunday.month == date_from.month]
        source_filters = dict(filters, date_from=week_ranges[0][0], date_to=week_ranges[-1][1], timezone=STORAGE_TIMEZONE_NAME)
        lifecycle_result = self.get_storage_lifecycle_data(source_filters)
        assignment_data = self.get_storage_capacity_assignment_data(lifecycle_result["lifecycle_data"], configuration["reserved_pallet_count"], lifecycle_result["date_from"], lifecycle_result["date_to"])
        weekly_lines = []
        excess_amount_total = 0.0
        for week_monday, week_sunday in week_ranges:
            week_assignment_lines = [assignment_line for assignment_line in assignment_data["daily_lines"] if week_monday <= assignment_line["date"] <= week_sunday]
            active_lifecycle_keys = {lifecycle_key for assignment_line in week_assignment_lines for lifecycle_key in assignment_line["active_lifecycle_keys"]}
            flow_lifecycle_keys = {lifecycle_key for assignment_line in week_assignment_lines for lifecycle_key in assignment_line["flow_lifecycle_keys"]}
            excess_lifecycles = [assignment_data["lifecycle_by_key"][lifecycle_key] for lifecycle_key in flow_lifecycle_keys]
            excess_details = []
            excess_amount = 0.0
            for lifecycle in excess_lifecycles:
                inbound_week_monday = lifecycle["actual_inbound_date"] - timedelta(days=lifecycle["actual_inbound_date"].weekday())
                cumulative_weeks = (week_monday - inbound_week_monday).days // 7 + 1
                tier_line = self.get_storage_tier(configuration["tier_lines"], cumulative_weeks)
                excess_amount += tier_line["unit_price"]
                excess_details.append({"lifecycle_key": lifecycle["lifecycle_key"], "package_id": lifecycle["package_id"], "package_name": lifecycle["package_name"], "actual_inbound_datetime": lifecycle["actual_inbound_datetime"], "actual_outbound_datetime": lifecycle["actual_outbound_datetime"], "lifecycle_start_move_line_id": lifecycle["lifecycle_start_move_line_id"], "cumulative_weeks": cumulative_weeks, "tier_quotation_line_id": tier_line["quotation_line_id"], "unit_price": tier_line["unit_price"], "amount": tier_line["unit_price"]})
            excess_amount_total += excess_amount
            weekly_lines.append({"week_monday": week_monday, "week_sunday": week_sunday, "pallet_week_count": len(active_lifecycle_keys), "reserved_pallet_count": configuration["reserved_pallet_count"], "excess_pallet_week_count": len(excess_lifecycles), "excess_amount": excess_amount, "excess_details": excess_details})
        return {"quotation_id": configuration["quotation_id"], "currency_id": configuration["currency_id"], "currency_name": configuration["currency_name"], "base_fee": configuration["base_fee"], "excess_amount": excess_amount_total, "total_amount": configuration["base_fee"] + excess_amount_total, "weekly_lines": weekly_lines, "lifecycle_data": lifecycle_result["lifecycle_data"]}
