from collections import defaultdict
from datetime import datetime, time, timedelta

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.osv import expression


def format_product_template_name(product_template):
    if not product_template:
        return ""
    standard_product = product_template.product_variant_ids.filtered(lambda product: "Standard Packaging" in product.product_template_attribute_value_ids.mapped("name"))[:1]
    product_code = standard_product.barcode or standard_product.default_code or product_template.barcode or product_template.default_code or ""
    product_name = product_template.name or ""
    return "[%s] %s" % (product_code, product_name) if product_code and product_name else product_code or product_name


class StockMoveLineHistorySummary(models.Model):
    _inherit = "stock.move.line"

    @api.model
    def get_package_lifecycle_data(self, filters=None):
        filters = filters or {}
        use_actual_datetime = bool(filters.get("use_actual_datetime"))
        picking_model = self.env["stock.picking"].sudo()
        has_blind_stock_count = {"is_blind_stock_count_clearance", "is_blind_stock_count_receipt", "blind_stock_count_work_package_id"}.issubset(picking_model._fields)
        date_from = fields.Date.to_date(filters.get("date_from"))
        date_to = fields.Date.to_date(filters.get("date_to"))
        if not date_from or not date_to:
            raise ValidationError(_("Date From and Date To are required."))
        if date_from > date_to:
            raise ValidationError(_("Date From must not be later than Date To."))
        location_id = filters.get("location_id")
        if location_id:
            try:
                location_id = int(location_id)
            except (TypeError, ValueError):
                raise ValidationError(_("Location must be a valid record."))
        warehouse_id = filters.get("warehouse_id")
        if warehouse_id:
            try:
                warehouse_id = int(warehouse_id)
            except (TypeError, ValueError):
                raise ValidationError(_("Warehouse must be a valid record."))
        product_category_id = filters.get("product_category_id")
        if product_category_id:
            try:
                product_category_id = int(product_category_id)
            except (TypeError, ValueError):
                raise ValidationError(_("Product category must be a valid record."))
        storage_date_mode = filters.get("storage_date_mode")
        if storage_date_mode and storage_date_mode not in ("business", "validation"):
            raise ValidationError(_("Storage date mode is invalid."))
        filter_location_ids = filters.get("location_ids")
        if filter_location_ids is not None and not isinstance(filter_location_ids, (list, tuple, set)):
            raise ValidationError(_("Locations must be a valid record list."))
        timezone_name = filters.get("timezone") or self.env.context.get("tz") or self.env.user.tz or "UTC"
        try:
            timezone = pytz.timezone(timezone_name)
        except pytz.UnknownTimeZoneError:
            raise ValidationError(_("Timezone is invalid."))
        date_from_datetime = timezone.localize(datetime.combine(date_from, time.min)).astimezone(pytz.UTC).replace(tzinfo=None)
        date_to_datetime = timezone.localize(datetime.combine(date_to + timedelta(days=1), time.min)).astimezone(pytz.UTC).replace(tzinfo=None)
        move_line_model = self.sudo()
        outbound_product_model = self.env["world.depot.outbound.order.product"].sudo()
        project_model = self.env["project.project"].sudo()
        if product_category_id:
            project_ids = set()
        elif "project_ids" in filters:
            if not filters["project_ids"]:
                return {"date_from": date_from, "date_to": date_to, "timezone_name": timezone_name, "package_lifecycle_data": []}
            project_ids = set(filters["project_ids"])
        elif filters.get("project_id"):
            project_ids = {filters["project_id"]}
        else:
            project_ids = set(project_model.search([]).ids)
        business_project_ids = set(project_model.search([("id", "in", list(project_ids)), ("stock_report_date_mode", "=", "business")]).ids) if not storage_date_mode else set()
        validation_project_ids = project_ids - business_project_ids
        blind_move_lines = move_line_model.browse()
        blind_clearance_pickings = picking_model
        if has_blind_stock_count:
            project_category_ids = [product_category_id] if product_category_id else project_model.search([("id", "in", list(project_ids))]).mapped("category").ids
            if project_category_ids:
                blind_clearance_domain = [("state", "=", "done"), ("date_done", "<", date_to_datetime), ("is_blind_stock_count_clearance", "=", True), ("blind_stock_count_work_package_id.category_id", "in", project_category_ids)]
                if location_id:
                    blind_clearance_domain.append(("location_id", "child_of", location_id))
                blind_clearance_pickings = picking_model.search(blind_clearance_domain, order="date_done asc, id asc")
                blind_domain = [("state", "=", "done"), ("date", "<", date_to_datetime), ("picking_id.blind_stock_count_work_package_id.category_id", "in", project_category_ids), "|", ("package_id", "!=", False), ("result_package_id", "!=", False)]
                blind_type_domain = expression.OR([[("picking_id.is_blind_stock_count_clearance", "=", True)], [("picking_id.is_blind_stock_count_receipt", "=", True)]])
                if location_id:
                    blind_type_domain = expression.OR([[("picking_id.is_blind_stock_count_clearance", "=", True), ("location_id", "child_of", location_id)], [("picking_id.is_blind_stock_count_receipt", "=", True), ("location_dest_id", "child_of", location_id)]])
                blind_move_lines = move_line_model.search(expression.AND([blind_domain, blind_type_domain]), order="date asc, id asc")
        inbound_domain = [
            ("state", "=", "done"),
            ("result_package_id", "!=", False),
            ("picking_id.inbound_order_id", "!=", False),
            ("picking_id.picking_type_id.code", "=", "incoming"),
        ]
        if product_category_id:
            inbound_domain.append(("product_id.categ_id", "=", product_category_id))
        if warehouse_id:
            warehouse_location_id = self.env["stock.warehouse"].sudo().browse(warehouse_id).view_location_id.id
            warehouse_domain = expression.OR([[("picking_id.inbound_order_id.warehouse", "=", warehouse_id)], [("picking_id.inbound_order_id.warehouse", "=", False), ("location_dest_id", "child_of", warehouse_location_id)]])
            inbound_domain = expression.AND([inbound_domain, warehouse_domain])
        if filters.get("owner_id"):
            inbound_domain.append(("picking_id.inbound_order_id.owner", "=", filters["owner_id"]))
        cprojectid = str(filters.get("cprojectid") or "").strip()
        if cprojectid:
            inbound_pallets = self.env["world.depot.inbound.order.products.pallet"].sudo().search([("cprojectid", "ilike", cprojectid)])
            inbound_order_ids = inbound_pallets.mapped("inbound_order_product_id.inbound_order_id").ids
            inbound_domain.append(("picking_id.inbound_order_id", "in", inbound_order_ids))
        if storage_date_mode == "business":
            inbound_business_datetime_field = "actual_inbound_datetime" if use_actual_datetime else "actual_inbound_date"
            missing_inbound_move_line = move_line_model.search(inbound_domain + [("date", "<", date_to_datetime), ("picking_id.inbound_order_id.%s" % inbound_business_datetime_field, "=", False)], limit=1)
            if missing_inbound_move_line:
                field_name = _("Actual Inbound Time") if use_actual_datetime else _("Manual Inbound Date")
                raise ValidationError(_("%(field_name)s is required for inbound order %(order_name)s.") % {"field_name": field_name, "order_name": missing_inbound_move_line.picking_id.inbound_order_id.display_name})
        elif business_project_ids:
            inbound_business_datetime_field = "actual_inbound_datetime" if use_actual_datetime else "actual_inbound_date"
            missing_inbound_domain = [
                ("state", "=", "done"),
                ("date", "<", date_to_datetime),
                ("result_package_id", "!=", False),
                ("picking_id.inbound_order_id", "!=", False),
                ("picking_id.picking_type_id.code", "=", "incoming"),
                ("picking_id.inbound_order_id.%s" % inbound_business_datetime_field, "=", False),
                ("picking_id.inbound_order_id.project", "in", list(business_project_ids)),
            ]
            if filters.get("owner_id"):
                missing_inbound_domain.append(("picking_id.inbound_order_id.owner", "=", filters["owner_id"]))
            if cprojectid:
                missing_inbound_domain.append(("picking_id.inbound_order_id", "in", inbound_order_ids))
            if warehouse_id:
                missing_inbound_domain = expression.AND([missing_inbound_domain, warehouse_domain])
            missing_inbound_move_line = move_line_model.search(missing_inbound_domain, limit=1)
            if missing_inbound_move_line:
                field_name = _("Actual Inbound Time") if use_actual_datetime else _("Manual Inbound Date")
                raise ValidationError(_("%(field_name)s is required for inbound order %(order_name)s.") % {"field_name": field_name, "order_name": missing_inbound_move_line.picking_id.inbound_order_id.display_name})
        inbound_move_lines = move_line_model.browse()
        if storage_date_mode == "business":
            inbound_business_date_domain = ("picking_id.inbound_order_id.actual_inbound_datetime", "<", date_to_datetime) if use_actual_datetime else ("picking_id.inbound_order_id.actual_inbound_date", "<=", date_to)
            inbound_move_lines |= move_line_model.search(inbound_domain + [inbound_business_date_domain], order="date asc, id asc")
        elif storage_date_mode == "validation":
            inbound_move_lines |= move_line_model.search(inbound_domain + [("date", "<", date_to_datetime)], order="date asc, id asc")
        elif business_project_ids:
            inbound_business_date_domain = ("picking_id.inbound_order_id.actual_inbound_datetime", "<", date_to_datetime) if use_actual_datetime else ("picking_id.inbound_order_id.actual_inbound_date", "<=", date_to)
            inbound_move_lines |= move_line_model.search(inbound_domain + [("picking_id.inbound_order_id.project", "in", list(business_project_ids)), inbound_business_date_domain], order="date asc, id asc")
        if validation_project_ids:
            inbound_move_lines |= move_line_model.search(inbound_domain + [("picking_id.inbound_order_id.project", "in", list(validation_project_ids)), ("date", "<", date_to_datetime)], order="date asc, id asc")
        inbound_move_lines = inbound_move_lines.sorted(key=lambda move_line: (move_line.date, move_line.id))
        unlinked_move_lines = move_line_model.browse()
        if product_category_id and not filters.get("owner_id") and not cprojectid:
            unlinked_domain = [("state", "=", "done"), ("date", "<", date_to_datetime), ("product_id.categ_id", "=", product_category_id), ("result_package_id", "!=", False), ("picking_id.inbound_order_id", "=", False), ("location_dest_id.usage", "=", "internal")]
            if warehouse_id:
                unlinked_domain.append(("location_dest_id", "child_of", warehouse_location_id))
            elif location_id:
                unlinked_domain.append(("location_dest_id", "child_of", location_id))
            unlinked_move_lines = move_line_model.search(unlinked_domain, order="date asc, id asc")
        if not inbound_move_lines and not blind_move_lines and not unlinked_move_lines:
            return {"date_from": date_from, "date_to": date_to, "timezone_name": timezone_name, "package_lifecycle_data": []}
        selected_segment_map = {}
        selected_package_ids = set()
        for move_line in inbound_move_lines:
            inbound_order = move_line.picking_id.inbound_order_id
            package = move_line.result_package_id
            use_business_date = storage_date_mode == "business" if storage_date_mode else inbound_order.project.id in business_project_ids
            inbound_datetime = inbound_order.actual_inbound_datetime if use_business_date and use_actual_datetime else datetime.combine(inbound_order.actual_inbound_date, time.min) if use_business_date else move_line.date
            segment_key = (inbound_order.id, package.id)
            segment = selected_segment_map.setdefault(segment_key, {
                "inbound_order_id": inbound_order.id,
                "inbound_order_name": inbound_order.display_name,
                "first_inbound_datetime": inbound_datetime,
                "use_business_date": use_business_date,
                "cproject_ids": set(),
                "batch_names": set(),
                "is_selected": True,
            })
            selected_package_ids.add(package.id)
            if inbound_datetime < segment["first_inbound_datetime"]:
                segment["first_inbound_datetime"] = inbound_datetime
            pallet_detail = move_line.inbound_order_product_pallet_id
            if pallet_detail and pallet_detail.cprojectid:
                segment["cproject_ids"].add(pallet_detail.cprojectid)
            batch_name = (pallet_detail.lot_name if pallet_detail else "") or move_line.lot_id.name or move_line.lot_name or ""
            if batch_name:
                segment["batch_names"].add(batch_name)
        blind_clearance_line_map = {}
        for move_line in blind_move_lines:
            picking = move_line.picking_id
            package = move_line.result_package_id if picking.is_blind_stock_count_receipt else move_line.package_id
            if not package:
                continue
            selected_package_ids.add(package.id)
            if picking.is_blind_stock_count_clearance:
                blind_clearance_line_map.setdefault(package.id, move_line)
                continue
            segment_key = (-picking.id, package.id)
            segment = selected_segment_map.setdefault(segment_key, {"inbound_order_id": -picking.id, "inbound_order_name": picking.origin or picking.name, "first_inbound_datetime": move_line.date, "use_business_date": False, "cproject_ids": set(), "batch_names": set(), "is_selected": True})
            if move_line.date < segment["first_inbound_datetime"]:
                segment["first_inbound_datetime"] = move_line.date
            batch_name = move_line.lot_id.name or move_line.lot_name or ""
            if batch_name:
                segment["batch_names"].add(batch_name)
        selected_segment_package_ids = {package_id for inbound_order_id, package_id in selected_segment_map}
        for package_id, move_line in blind_clearance_line_map.items():
            if package_id in selected_segment_package_ids:
                continue
            picking = move_line.picking_id
            selected_segment_map[(-picking.id, package_id)] = {"inbound_order_id": -picking.id, "inbound_order_name": picking.origin or picking.name, "first_inbound_datetime": move_line.date, "use_business_date": False, "cproject_ids": set(), "batch_names": set(), "is_selected": True}
        selected_segment_package_ids = {package_id for inbound_order_id, package_id in selected_segment_map}
        unlinked_package_lines = unlinked_move_lines.filtered(lambda move_line: move_line.result_package_id.id not in selected_segment_package_ids)
        if unlinked_package_lines and len(project_model.with_context(active_test=False).search([("category", "=", product_category_id)])) != 1:
            raise ValidationError(_("Unlinked pallet movements cannot be assigned to a unique project for this product category."))
        for move_line in unlinked_package_lines:
            package = move_line.result_package_id
            selected_package_ids.add(package.id)
            selected_segment_map.setdefault((0, package.id), {"inbound_order_id": False, "inbound_order_name": move_line.picking_id.name or "", "first_inbound_datetime": move_line.date, "use_business_date": False, "cproject_ids": set(), "batch_names": set(), "is_selected": True})
        move_line_domain = [
            ("state", "=", "done"),
            "|",
            ("package_id", "in", list(selected_package_ids)),
            ("result_package_id", "in", list(selected_package_ids)),
        ]
        move_lines = move_line_model.search(move_line_domain, order="date asc, id asc")
        location_model = self.env["stock.location"].sudo()
        location_ids = False
        if location_id:
            location_ids = set(location_model.search([("id", "child_of", location_id)]).ids)
            if not location_ids:
                return {"date_from": date_from, "date_to": date_to, "timezone_name": timezone_name, "package_lifecycle_data": []}
        elif filter_location_ids is not None:
            try:
                location_ids = set(location_model.search([("id", "in", [int(filter_location_id) for filter_location_id in filter_location_ids])]).ids)
            except (TypeError, ValueError):
                raise ValidationError(_("Locations must be a valid record list."))
            if not location_ids:
                return {"date_from": date_from, "date_to": date_to, "timezone_name": timezone_name, "package_lifecycle_data": []}
        package_segment_map = defaultdict(dict)
        for (inbound_order_id, package_id), selected_segment in selected_segment_map.items():
            package_segment_map[package_id][inbound_order_id] = dict(selected_segment, cproject_ids=set(selected_segment["cproject_ids"]), batch_names=set(selected_segment["batch_names"]))
        package_event_map = defaultdict(list)
        for move_line in move_lines:
            source_inside = move_line.location_id.id in location_ids if location_ids is not False else move_line.location_id.usage == "internal"
            destination_inside = move_line.location_dest_id.id in location_ids if location_ids is not False else move_line.location_dest_id.usage == "internal"
            picking = move_line.picking_id
            inbound_order = picking.inbound_order_id
            outbound_product = outbound_product_model.browse(move_line.move_id.outbound_order_product_id)
            outbound_order = picking.outbound_order_id or outbound_product.outbound_order_id
            if outbound_order and outbound_order.state == "cancel":
                continue
            event_datetime = move_line.date
            event_date = fields.Datetime.context_timestamp(self.with_context(tz=timezone_name), move_line.date).date()
            is_actual_inbound = move_line.location_id.usage != "internal" and move_line.location_dest_id.usage == "internal"
            is_actual_outbound = move_line.location_id.usage == "internal" and move_line.location_dest_id.usage != "internal"
            use_business_date = storage_date_mode == "business" and bool(inbound_order or outbound_order) if storage_date_mode else inbound_order.project.id in business_project_ids if inbound_order else outbound_order.project.id in business_project_ids if outbound_order else False
            event_uses_business_date = use_business_date and (is_actual_inbound or is_actual_outbound)
            if event_uses_business_date:
                business_datetime = inbound_order.actual_inbound_datetime if inbound_order else outbound_order.actual_outbound_datetime if outbound_order else False
                business_date = fields.Datetime.context_timestamp(self.with_context(tz=timezone_name), business_datetime).date() if use_actual_datetime and business_datetime else inbound_order.actual_inbound_date if inbound_order else outbound_order.o_date if outbound_order else False
                if use_actual_datetime and not business_datetime:
                    business_date = False
                if not business_date:
                    if move_line.date < date_to_datetime:
                        field_name = _("Actual Inbound Time") if inbound_order and use_actual_datetime else _("Actual Outbound Datetime") if use_actual_datetime else _("Manual Inbound Date") if inbound_order else _("Outbound Date")
                        order_name = inbound_order.display_name if inbound_order else outbound_order.display_name
                        raise ValidationError(_("%(field_name)s is required for order %(order_name)s.") % {"field_name": field_name, "order_name": order_name})
                    continue
                event_datetime = business_datetime if use_actual_datetime else datetime.combine(business_date, time.min)
                event_date = business_date
            if event_uses_business_date and event_date > date_to:
                continue
            if not event_uses_business_date and event_datetime >= date_to_datetime:
                continue
            package = move_line.result_package_id
            if package.id in selected_package_ids and inbound_order and move_line.picking_id.picking_type_id.code == "incoming" and move_line.location_id.usage != "internal" and move_line.location_dest_id.usage == "internal":
                segment = package_segment_map[package.id].setdefault(inbound_order.id, {
                    "inbound_order_id": inbound_order.id,
                    "inbound_order_name": inbound_order.display_name,
                    "first_inbound_datetime": event_datetime,
                    "use_business_date": use_business_date,
                    "cproject_ids": set(),
                    "batch_names": set(),
                    "is_selected": False,
                })
                if event_datetime < segment["first_inbound_datetime"]:
                    segment["first_inbound_datetime"] = event_datetime
            if location_ids is not False and not source_inside and not destination_inside:
                continue
            source_package_id = move_line.package_id.id
            destination_package_id = move_line.result_package_id.id
            package_quantity_map = defaultdict(float)
            touched_package_ids = set()
            if source_package_id in selected_package_ids:
                touched_package_ids.add(source_package_id)
                if source_inside:
                    package_quantity_map[source_package_id] -= move_line.quantity
            if destination_package_id in selected_package_ids:
                touched_package_ids.add(destination_package_id)
                if destination_inside:
                    package_quantity_map[destination_package_id] += move_line.quantity
            for package_id in touched_package_ids:
                if source_inside and not destination_inside:
                    direction = "outbound"
                elif destination_inside and not source_inside:
                    direction = "inbound"
                else:
                    direction = "internal"
                outbound_product = outbound_product_model.browse(move_line.move_id.outbound_order_product_id)
                outbound_cproject_ids = (outbound_product.cprojectid or "").strip()
                package_event_map[package_id].append({
                    "move_line_id": move_line.id,
                    "event_datetime": event_datetime,
                    "event_date": event_date,
                    "product_id": move_line.product_id.id,
                    "lot_id": move_line.lot_id.id,
                    "quantity": package_quantity_map[package_id],
                    "move_quantity": move_line.quantity,
                    "direction": direction,
                    "source_location_id": move_line.location_id.id,
                    "source_location_name": move_line.location_id.complete_name or move_line.location_id.display_name or "",
                    "destination_location_id": move_line.location_dest_id.id,
                    "destination_location_name": move_line.location_dest_id.complete_name or move_line.location_dest_id.display_name or "",
                    "source_inside": source_inside,
                    "destination_inside": destination_inside,
                    "is_source_package": source_package_id == package_id,
                    "is_destination_package": destination_package_id == package_id,
                    "picking_id": move_line.picking_id.id,
                    "picking_state": move_line.picking_id.state,
                    "picking_type_code": move_line.picking_id.picking_type_id.code,
                    "is_outbound": source_inside and not destination_inside,
                    "is_actual_outbound": source_inside and move_line.location_dest_id.usage != "internal" and move_line.picking_id.picking_type_id.code == "outgoing",
                    "outbound_cproject_ids": outbound_cproject_ids,
                    "blind_clearance_group_id": picking.blind_stock_count_work_package_id.id if has_blind_stock_count and picking.is_blind_stock_count_clearance else False,
                })
        if blind_clearance_pickings and package_event_map:
            current_package_quantities = defaultdict(lambda: defaultdict(float))
            for quant in self.env["stock.quant"].sudo().search([("package_id", "in", list(package_event_map)), ("location_id.usage", "=", "internal"), ("quantity", "!=", 0)]):
                current_package_quantities[quant.package_id.id][(quant.product_id.id, quant.lot_id.id, quant.location_id.id)] += quant.quantity
            clearance_location_ids = blind_clearance_pickings.mapped("location_id").ids
            event_location_ids = {location_id for package_events in package_event_map.values() for event in package_events for location_id in (event["source_location_id"], event["destination_location_id"])}
            location_parent_path_map = {location_data["id"]: location_data["parent_path"] for location_data in location_model.search([("id", "in", list(set(clearance_location_ids) | event_location_ids))]).read(["parent_path"])}
            blind_clearance_data = []
            for picking in blind_clearance_pickings:
                clearance_move_line = picking.move_line_ids[:1]
                clearance_location = picking.location_id
                clearance_parent_path = location_parent_path_map.get(clearance_location.id)
                if not clearance_move_line or not clearance_parent_path:
                    continue
                blind_clearance_data.append({"picking_id": picking.id, "move_line_id": clearance_move_line.id, "event_datetime": picking.date_done, "event_date": fields.Datetime.context_timestamp(self.with_context(tz=timezone_name), picking.date_done).date(), "product_id": clearance_move_line.product_id.id, "lot_id": clearance_move_line.lot_id.id, "source_location_id": clearance_location.id, "source_location_name": clearance_location.complete_name or clearance_location.display_name or "", "picking_state": picking.state, "picking_type_code": picking.picking_type_id.code, "clearance_parent_path": clearance_parent_path})
            if blind_clearance_data:
                current_datetime = fields.Datetime.now()
                move_line_model.flush_model(["state", "package_id", "result_package_id", "product_id", "lot_id", "location_id", "location_dest_id", "date", "quantity_product_uom"])
                location_model.flush_model(["usage"])
                self.env.cr.execute("DROP TABLE IF EXISTS pg_temp.stock_report_package_future_move")
                self.env.cr.execute("""
                    CREATE TEMP TABLE stock_report_package_future_move ON COMMIT DROP AS
                    WITH selected_package_ids AS MATERIALIZED (
                        SELECT unnest(%s::integer[]) AS package_id
                    )
                    SELECT move_line.package_id AS package_id, move_line.product_id AS product_id, move_line.lot_id AS lot_id, move_line.location_id AS location_id, move_line.date AS move_datetime, -move_line.quantity_product_uom AS move_quantity
                    FROM stock_move_line move_line
                    JOIN selected_package_ids package_filter ON package_filter.package_id = move_line.package_id
                    JOIN stock_location location ON location.id = move_line.location_id
                    WHERE move_line.state = 'done' AND location.usage = 'internal' AND move_line.date <= %s
                    UNION ALL
                    SELECT move_line.result_package_id AS package_id, move_line.product_id AS product_id, move_line.lot_id AS lot_id, move_line.location_dest_id AS location_id, move_line.date AS move_datetime, move_line.quantity_product_uom AS move_quantity
                    FROM stock_move_line move_line
                    JOIN selected_package_ids package_filter ON package_filter.package_id = move_line.result_package_id
                    JOIN stock_location location ON location.id = move_line.location_dest_id
                    WHERE move_line.state = 'done' AND location.usage = 'internal' AND move_line.date <= %s
                """, (list(package_event_map), current_datetime, current_datetime))
                self.env.cr.execute("CREATE INDEX stock_report_package_future_move_idx ON pg_temp.stock_report_package_future_move (package_id, product_id, (COALESCE(lot_id, 0)), location_id, move_datetime)")
                self.env.cr.execute("ANALYZE pg_temp.stock_report_package_future_move")
            clearance_picking_ids = {clearance_data["picking_id"] for clearance_data in blind_clearance_data}
            for package_id, package_events in package_event_map.items():
                package_events.sort(key=lambda event: (event["event_datetime"], event["move_line_id"]))
                location_quantity_map = defaultdict(float)
                package_event_index = 0
                direct_clearance_picking_ids = {event["picking_id"] for event in package_events if event["picking_id"] in clearance_picking_ids and event["is_source_package"]}
                for clearance_data in blind_clearance_data:
                    while package_event_index < len(package_events) and package_events[package_event_index]["event_datetime"] <= clearance_data["event_datetime"]:
                        package_event = package_events[package_event_index]
                        if package_event["is_source_package"] and package_event["source_inside"]:
                            location_quantity_map[(package_event["product_id"], package_event["lot_id"], package_event["source_location_id"])] -= package_event["move_quantity"]
                        if package_event["is_destination_package"] and package_event["destination_inside"]:
                            location_quantity_map[(package_event["product_id"], package_event["lot_id"], package_event["destination_location_id"])] += package_event["move_quantity"]
                        package_event_index += 1
                    if clearance_data["picking_id"] in direct_clearance_picking_ids:
                        continue
                    clearance_quantity_data = []
                    candidate_quantities = [(product_id, lot_id, event_location_id, quantity) for (product_id, lot_id, event_location_id), quantity in location_quantity_map.items() if quantity > 0.000001 and location_parent_path_map.get(event_location_id, "").startswith(clearance_data["clearance_parent_path"])]
                    future_quantity_map = {}
                    if candidate_quantities:
                        self.env.cr.execute("""
                            SELECT candidate.product_id, candidate.lot_id, candidate.location_id, COALESCE(SUM(future_move.move_quantity), 0)
                            FROM unnest(%s::integer[], %s::integer[], %s::integer[]) AS candidate(product_id, lot_id, location_id)
                            LEFT JOIN pg_temp.stock_report_package_future_move future_move
                                ON future_move.package_id = %s
                                AND future_move.product_id = candidate.product_id
                                AND COALESCE(future_move.lot_id, 0) = COALESCE(candidate.lot_id, 0)
                                AND future_move.location_id = candidate.location_id
                                AND future_move.move_datetime > %s
                            GROUP BY candidate.product_id, candidate.lot_id, candidate.location_id
                        """, ([key[0] for key in candidate_quantities], [key[1] or None for key in candidate_quantities], [key[2] for key in candidate_quantities], package_id, clearance_data["event_datetime"]))
                        future_quantity_map = {(product_id, lot_id or False, event_location_id): future_quantity for product_id, lot_id, event_location_id, future_quantity in self.env.cr.fetchall()}
                    for product_id, lot_id, event_location_id, quantity in candidate_quantities:
                        quantity_key = (product_id, lot_id, event_location_id)
                        snapshot_quantity = current_package_quantities[package_id][quantity_key] - future_quantity_map.get(quantity_key, 0.0)
                        if snapshot_quantity > 0.000001:
                            continue
                        clearance_quantity_data.append({"product_id": product_id, "lot_id": lot_id, "location_id": event_location_id, "quantity": quantity})
                    if not clearance_quantity_data:
                        continue
                    for clearance_quantity in clearance_quantity_data:
                        location_key = (clearance_quantity["product_id"], clearance_quantity["lot_id"], clearance_quantity["location_id"])
                        location_quantity_map[location_key] -= clearance_quantity["quantity"]
                    package_events.append(dict(clearance_data, quantity=0.0, move_quantity=0.0, direction="outbound", destination_location_id=False, destination_location_name="", source_inside=True, destination_inside=False, is_source_package=False, is_destination_package=False, is_outbound=True, is_actual_outbound=False, outbound_cproject_ids="", blind_clearance_group_id=False, is_virtual_clearance=True, clearance_quantity_data=clearance_quantity_data, event_sort_order=1))
        for package_events in package_event_map.values():
            package_events.sort(key=lambda event: (event["event_datetime"], event.get("event_sort_order", 0), event["move_line_id"]))
            blind_clearance_event_map = defaultdict(list)
            for event in package_events:
                if event["blind_clearance_group_id"]:
                    blind_clearance_event_map[event["blind_clearance_group_id"]].append(event)
            for blind_clearance_events in blind_clearance_event_map.values():
                clearance_snapshot_quantity_map = defaultdict(float)
                for event in blind_clearance_events:
                    clearance_snapshot_quantity_map[(event["product_id"], event["lot_id"])] += event["move_quantity"]
                blind_clearance_events[0]["clearance_snapshot_quantity_map"] = dict(clearance_snapshot_quantity_map)
                blind_clearance_events[-1]["force_clear"] = True
        package_lifecycle_data = []
        for package_id in selected_package_ids:
            segments = sorted(package_segment_map[package_id].values(), key=lambda segment: (segment["first_inbound_datetime"], segment["inbound_order_id"]))
            if not segments:
                continue
            quantity_map = defaultdict(float)
            active_product_lot_count = 0
            segment_index = 0
            current_inbound_order_id = False
            opening_captured = False
            opening_inbound_order_id = False
            opening_active = False
            location_quantity_map = defaultdict(float)
            location_last_sequence_map = {}
            location_name_map = {}
            events = []
            for event_sequence, event in enumerate(package_event_map[package_id]):
                if event.get("clearance_snapshot_quantity_map"):
                    quantity_map.clear()
                    quantity_map.update(event["clearance_snapshot_quantity_map"])
                    active_product_lot_count = sum(1 for quantity in quantity_map.values() if quantity > 0.000001)
                    location_quantity_map.clear()
                if not opening_captured and event["event_date"] >= date_from:
                    opening_inbound_order_id = current_inbound_order_id
                    opening_active = active_product_lot_count > 0
                    opening_captured = True
                while segment_index < len(segments) and segments[segment_index]["first_inbound_datetime"] <= event["event_datetime"]:
                    current_inbound_order_id = segments[segment_index]["inbound_order_id"]
                    segment_index += 1
                before_active = active_product_lot_count > 0
                if event.get("is_virtual_clearance"):
                    for clearance_quantity in event["clearance_quantity_data"]:
                        quantity_key = (clearance_quantity["product_id"], clearance_quantity["lot_id"])
                        old_quantity = quantity_map[quantity_key]
                        new_quantity = old_quantity - clearance_quantity["quantity"]
                        if old_quantity > 0.000001 and new_quantity <= 0.000001:
                            active_product_lot_count -= 1
                        elif old_quantity <= 0.000001 and new_quantity > 0.000001:
                            active_product_lot_count += 1
                        quantity_map[quantity_key] = new_quantity
                        location_quantity_map[(clearance_quantity["product_id"], clearance_quantity["lot_id"], clearance_quantity["location_id"])] -= clearance_quantity["quantity"]
                else:
                    quantity_key = (event["product_id"], event["lot_id"])
                    old_quantity = quantity_map[quantity_key]
                    new_quantity = old_quantity + event["quantity"]
                    if old_quantity > 0.000001 and new_quantity <= 0.000001:
                        active_product_lot_count -= 1
                    elif old_quantity <= 0.000001 and new_quantity > 0.000001:
                        active_product_lot_count += 1
                    quantity_map[quantity_key] = new_quantity
                if event.get("force_clear"):
                    quantity_map.clear()
                    active_product_lot_count = 0
                after_active = active_product_lot_count > 0
                if event["is_source_package"] and event["source_inside"]:
                    location_key = (event["product_id"], event["lot_id"], event["source_location_id"])
                    location_quantity_map[location_key] -= event["move_quantity"]
                    location_last_sequence_map[event["source_location_id"]] = event_sequence * 2
                    location_name_map[event["source_location_id"]] = event["source_location_name"]
                if event["is_destination_package"] and event["destination_inside"]:
                    location_key = (event["product_id"], event["lot_id"], event["destination_location_id"])
                    location_quantity_map[location_key] += event["move_quantity"]
                    location_last_sequence_map[event["destination_location_id"]] = event_sequence * 2 + 1
                    location_name_map[event["destination_location_id"]] = event["destination_location_name"]
                if event.get("force_clear"):
                    location_quantity_map.clear()
                event.update({"inbound_order_id": current_inbound_order_id, "before_active": before_active, "after_active": after_active})
                events.append(event)
            if not opening_captured:
                opening_inbound_order_id = current_inbound_order_id
                opening_active = active_product_lot_count > 0
            closing_active = active_product_lot_count > 0
            closing_location_quantity_map = defaultdict(float)
            for location_key, quantity in location_quantity_map.items():
                closing_location_quantity_map[location_key[2]] += quantity
            closing_location_ids = [closing_location_id for closing_location_id, quantity in closing_location_quantity_map.items() if quantity > 0.000001]
            closing_location_id = max(closing_location_ids, key=lambda closing_location_id: (location_last_sequence_map.get(closing_location_id, -1), closing_location_id)) if closing_location_ids else False
            if not opening_active and not closing_active and not any(event["event_date"] >= date_from for event in events):
                continue
            package_lifecycle_data.append({
                "package_id": package_id,
                "segments": [{
                    "inbound_order_id": segment["inbound_order_id"],
                    "inbound_order_name": segment["inbound_order_name"],
                    "first_inbound_datetime": segment["first_inbound_datetime"],
                    "use_business_date": segment["use_business_date"],
                    "cproject_ids": sorted(segment["cproject_ids"]),
                    "batch_names": sorted(segment["batch_names"]),
                    "is_selected": segment["is_selected"],
                } for segment in segments],
                "events": events,
                "opening_inbound_order_id": opening_inbound_order_id,
                "opening_active": opening_active,
                "closing_inbound_order_id": current_inbound_order_id,
                "closing_active": closing_active,
                "closing_location_id": closing_location_id,
                "closing_location_name": location_name_map.get(closing_location_id, ""),
            })
        return {"date_from": date_from, "date_to": date_to, "timezone_name": timezone_name, "package_lifecycle_data": package_lifecycle_data}

    @api.model
    def get_package_movement_history(self, filters=None):
        filters = filters or {}
        use_actual_datetime = bool(filters.get("use_actual_datetime"))
        storage_date_mode = filters.get("storage_date_mode")
        picking_model = self.env["stock.picking"].sudo()
        has_blind_stock_count = {"is_blind_stock_count_clearance", "is_blind_stock_count_receipt", "blind_stock_count_work_package_id"}.issubset(picking_model._fields)
        lifecycle_result = self.get_package_lifecycle_data(filters)
        location_id = filters.get("location_id")
        if not location_id:
            return dict(lifecycle_result, movement_rows=[])
        warehouse_id = filters.get("warehouse_id")
        if warehouse_id:
            try:
                warehouse_id = int(warehouse_id)
            except (TypeError, ValueError):
                raise ValidationError(_("Warehouse must be a valid record."))
        project_ids = filters.get("project_ids") or []
        if not project_ids and filters.get("project_id"):
            project_ids = [filters["project_id"]]
        product_category_id = filters.get("product_category_id")
        if product_category_id:
            try:
                product_category_id = int(product_category_id)
            except (TypeError, ValueError):
                raise ValidationError(_("Product category must be a valid record."))
        if not project_ids and not product_category_id:
            return dict(lifecycle_result, movement_rows=[])
        date_from = lifecycle_result["date_from"]
        date_to = lifecycle_result["date_to"]
        timezone = pytz.timezone(lifecycle_result["timezone_name"])
        date_to_datetime = timezone.localize(datetime.combine(date_to + timedelta(days=1), time.min)).astimezone(pytz.UTC).replace(tzinfo=None)
        location_model = self.env["stock.location"].sudo()
        try:
            location_id = int(location_id)
        except (TypeError, ValueError):
            raise ValidationError(_("Location must be a valid record."))
        location_ids = set(location_model.search([("id", "child_of", location_id)]).ids)
        loose_location_domain = ["|", ("location_id", "child_of", location_id), ("location_dest_id", "child_of", location_id)]
        if not location_ids:
            return dict(lifecycle_result, movement_rows=[])
        blind_stock_count_reset_datetime = False
        project_category_ids = []
        if has_blind_stock_count:
            project_category_ids = [product_category_id] if product_category_id else self.env["project.project"].sudo().search([("id", "in", project_ids)]).mapped("category").ids
            if project_category_ids:
                reset_picking_domain = [("state", "=", "done"), ("date_done", "<", date_to_datetime), ("is_blind_stock_count_clearance", "=", True), ("blind_stock_count_work_package_id.category_id", "in", project_category_ids), ("location_id", "child_of", location_id)]
                blind_stock_count_reset_datetime = picking_model.search(reset_picking_domain, order="date_done desc, id desc", limit=1).date_done

        lifecycle_move_line_ids = {
            event["move_line_id"]
            for package_data in lifecycle_result["package_lifecycle_data"]
            for event in package_data["events"]
        }
        move_line_model = self.sudo()
        loose_reset_by_location = {}
        if has_blind_stock_count and project_category_ids and storage_date_mode != "business" and "blind.stock.count.clearance.batch" in self.env and "blind_stock_count_clearance_batch_id" in picking_model._fields:
            batch_model = self.env["blind.stock.count.clearance.batch"].sudo()
            batches = batch_model.search([("state", "=", "done"), ("work_package_id.category_id", "in", project_category_ids), ("write_date", "<", date_to_datetime)])
            internal_location_ids = set(location_model.search([("id", "in", list(location_ids)), ("usage", "=", "internal")]).ids)
            for batch in batches:
                clearance_pickings = picking_model.search([("blind_stock_count_clearance_batch_id", "=", batch.id), ("is_blind_stock_count_clearance", "=", True)])
                if not clearance_pickings or any(picking.state != "done" or not picking.date_done for picking in clearance_pickings):
                    continue
                reset_datetime = max(clearance_pickings.mapped("date_done"))
                reset_date = fields.Datetime.context_timestamp(self.with_context(tz=lifecycle_result["timezone_name"]), reset_datetime).date()
                if reset_date >= date_from or reset_datetime <= batch.write_date:
                    continue
                scope_ids = internal_location_ids & set(batch.work_package_id.location_line_ids.ids) if batch.work_package_id.location_line_ids else internal_location_ids
                if not scope_ids:
                    continue
                interference_domain = [("state", "=", "done"), ("date", ">=", batch.write_date), ("date", "<=", reset_datetime), ("product_id.categ_id", "child_of", batch.work_package_id.category_id.id), ("picking_id", "not in", clearance_pickings.ids), "|", ("location_id", "in", list(scope_ids)), ("location_dest_id", "in", list(scope_ids)), "|", ("create_date", "!=", batch.write_date), "|", ("picking_id", "!=", False), ("location_id.usage", "!=", "inventory")]
                if move_line_model.search(interference_domain, limit=1):
                    continue
                for scope_id in scope_ids:
                    loose_reset_by_location[scope_id] = max(loose_reset_by_location.get(scope_id, reset_datetime), reset_datetime)
        loose_reset_quantities = defaultdict(float)
        if loose_reset_by_location:
            reset_location_ids = list(loose_reset_by_location)
            loose_quant_domain = [("package_id", "=", False), ("location_id", "in", reset_location_ids), ("product_id.categ_id", "in", project_category_ids), ("quantity", "!=", 0)]
            for quant in self.env["stock.quant"].sudo().search(loose_quant_domain):
                loose_reset_quantities[(quant.location_id.id, quant.owner_id.id, quant.product_id.id, quant.lot_id.id)] += quant.quantity
            future_loose_domain = [("state", "=", "done"), ("date", ">", min(loose_reset_by_location.values())), ("date", "<=", fields.Datetime.now()), ("product_id.categ_id", "in", project_category_ids), "|", ("location_id", "in", reset_location_ids), ("location_dest_id", "in", reset_location_ids), "|", ("package_id", "=", False), ("result_package_id", "=", False)]
            for move_line in move_line_model.search(future_loose_domain):
                quantity = move_line.quantity_product_uom
                if not move_line.package_id and move_line.location_id.id in loose_reset_by_location and move_line.date > loose_reset_by_location[move_line.location_id.id]:
                    loose_reset_quantities[(move_line.location_id.id, move_line.owner_id.id, move_line.product_id.id, move_line.lot_id.id)] += quantity
                if not move_line.result_package_id and move_line.location_dest_id.id in loose_reset_by_location and move_line.date > loose_reset_by_location[move_line.location_dest_id.id]:
                    loose_reset_quantities[(move_line.location_dest_id.id, move_line.owner_id.id, move_line.product_id.id, move_line.lot_id.id)] -= quantity
        outbound_product_model = self.env["world.depot.outbound.order.product"].sudo()
        lifecycle_move_lines = move_line_model.search([("id", "in", list(lifecycle_move_line_ids))], order="date asc, id asc") if lifecycle_move_line_ids else move_line_model
        move_line_by_id = {move_line.id: move_line for move_line in lifecycle_move_lines}
        package_event_map = defaultdict(list)
        package_lifecycle_map = {package_data["package_id"]: package_data for package_data in lifecycle_result["package_lifecycle_data"]}
        package_model = self.env["stock.quant.package"].sudo()
        for package_data in lifecycle_result["package_lifecycle_data"]:
            package = package_model.browse(package_data["package_id"])
            for lifecycle_event in package_data["events"]:
                if not lifecycle_event["quantity"]:
                    continue
                move_line = move_line_by_id.get(lifecycle_event["move_line_id"])
                if not move_line:
                    continue
                package_event_map[package.id].append({
                    "package": package,
                    "is_loose": False,
                    "move_line": move_line,
                    "event_datetime": lifecycle_event["event_datetime"],
                    "event_date": lifecycle_event["event_date"],
                    "direction": ("inbound" if lifecycle_event["quantity"] > 0 else "outbound") if lifecycle_event["direction"] == "internal" else lifecycle_event["direction"],
                    "signed_quantity": lifecycle_event["quantity"],
                    "inside_location": move_line.location_dest_id if lifecycle_event["quantity"] > 0 else move_line.location_id,
                    "clearance_snapshot_quantity_map": lifecycle_event.get("clearance_snapshot_quantity_map"),
                    "force_clear": lifecycle_event.get("force_clear"),
                    "is_virtual_clearance": lifecycle_event.get("is_virtual_clearance"),
                    "clearance_quantity_data": lifecycle_event.get("clearance_quantity_data", []),
                })
        if product_category_id:
            project_move_line_domain = [("product_id.categ_id", "=", product_category_id)]
        else:
            inbound_project_domain = [("picking_id.inbound_order_id.project", "in", project_ids)]
            outbound_project_domain = [("picking_id.outbound_order_id.project", "in", project_ids)]
            if warehouse_id:
                inbound_project_domain.append(("picking_id.inbound_order_id.warehouse", "=", warehouse_id))
                outbound_project_domain.append(("picking_id.outbound_order_id.warehouse", "=", warehouse_id))
            project_move_line_domain = expression.OR([inbound_project_domain, outbound_project_domain])
        if has_blind_stock_count and project_category_ids:
            blind_loose_project_domain = expression.AND([[("picking_id.blind_stock_count_work_package_id.category_id", "in", project_category_ids)], expression.OR([[("picking_id.is_blind_stock_count_clearance", "=", True)], [("picking_id.is_blind_stock_count_receipt", "=", True)]])])
            project_move_line_domain = expression.OR([project_move_line_domain, blind_loose_project_domain])
        loose_domain = [("state", "=", "done"), "|", ("package_id", "=", False), ("result_package_id", "=", False)] + loose_location_domain
        if storage_date_mode == "validation":
            loose_domain.append(("date", "<", date_to_datetime))
        loose_move_lines = move_line_model.search(expression.AND([loose_domain, project_move_line_domain]), order="date asc, id asc")
        loose_reset_anchored_keys = set()
        for move_line in loose_move_lines:
            picking = move_line.picking_id
            inbound_order = picking.inbound_order_id
            outbound_product = outbound_product_model.browse(move_line.move_id.outbound_order_product_id)
            outbound_order = picking.outbound_order_id or outbound_product.outbound_order_id
            if outbound_order and outbound_order.state == "cancel":
                continue
            use_business_date = storage_date_mode == "business" if storage_date_mode else inbound_order.project.stock_report_date_mode == "business" if inbound_order else outbound_order.project.stock_report_date_mode == "business" if outbound_order else False
            event_datetime = move_line.date
            event_date = fields.Datetime.context_timestamp(self.with_context(tz=lifecycle_result["timezone_name"]), move_line.date).date()
            is_actual_inbound = move_line.location_id.usage != "internal" and move_line.location_dest_id.usage == "internal"
            is_actual_outbound = move_line.location_id.usage == "internal" and move_line.location_dest_id.usage != "internal"
            event_uses_business_date = use_business_date and bool(inbound_order or outbound_order) and (is_actual_inbound or is_actual_outbound)
            if event_uses_business_date:
                business_datetime = inbound_order.actual_inbound_datetime if inbound_order else outbound_order.actual_outbound_datetime if outbound_order else False
                business_date = fields.Datetime.context_timestamp(self.with_context(tz=lifecycle_result["timezone_name"]), business_datetime).date() if use_actual_datetime and business_datetime else inbound_order.actual_inbound_date if inbound_order else outbound_order.o_date if outbound_order else False
                if use_actual_datetime and not business_datetime:
                    business_date = False
                if not business_date:
                    if move_line.date < date_to_datetime:
                        field_name = _("Actual Inbound Time") if inbound_order and use_actual_datetime else _("Actual Outbound Datetime") if use_actual_datetime else _("Manual Inbound Date") if inbound_order else _("Outbound Date")
                        order_name = inbound_order.display_name if inbound_order else outbound_order.display_name
                        raise ValidationError(_("%(field_name)s is required for order %(order_name)s.") % {"field_name": field_name, "order_name": order_name})
                    continue
                event_datetime = business_datetime if use_actual_datetime else datetime.combine(business_date, time.min)
                event_date = business_date
            if event_uses_business_date and event_date > date_to:
                continue
            if not event_uses_business_date and event_datetime >= date_to_datetime:
                continue
            source_inside = move_line.location_id.id in location_ids
            destination_inside = move_line.location_dest_id.id in location_ids
            lot_key = move_line.lot_id.id or move_line.lot_name or False
            quantity = move_line.product_uom_id._compute_quantity(move_line.quantity, move_line.product_id.uom_id)
            loose_changes = []
            if source_inside and not move_line.package_id:
                loose_changes.append((move_line.location_id, -quantity))
            if destination_inside and not move_line.result_package_id:
                loose_changes.append((move_line.location_dest_id, quantity))
            if len(loose_changes) == 2 and loose_changes[0][0] == loose_changes[1][0]:
                continue
            for inside_location, signed_quantity in loose_changes:
                if not signed_quantity:
                    continue
                package_key = ("loose", move_line.product_id.id, lot_key, move_line.product_id.uom_id.id, inside_location.id, move_line.owner_id.id)
                reset_datetime = loose_reset_by_location.get(inside_location.id)
                if reset_datetime and package_key not in loose_reset_anchored_keys:
                    loose_reset_anchored_keys.add(package_key)
                    reset_quantity = loose_reset_quantities[(inside_location.id, move_line.owner_id.id, move_line.product_id.id, move_line.lot_id.id)]
                    if abs(reset_quantity) > 0.000001:
                        reset_date = fields.Datetime.context_timestamp(self.with_context(tz=lifecycle_result["timezone_name"]), reset_datetime).date()
                        package_event_map[package_key].append({"package": False, "is_loose": True, "move_line": move_line, "event_datetime": reset_datetime, "event_date": reset_date, "direction": "inbound" if reset_quantity > 0 else "outbound", "signed_quantity": reset_quantity, "inside_location": inside_location})
                if reset_datetime and event_datetime <= reset_datetime:
                    continue
                package_event_map[package_key].append({"package": False, "is_loose": True, "move_line": move_line, "event_datetime": event_datetime, "event_date": event_date, "direction": "inbound" if signed_quantity > 0 else "outbound", "signed_quantity": signed_quantity, "inside_location": inside_location})

        rows = []
        package_ids = []
        for package_events in package_event_map.values():
            package_events.sort(key=lambda package_event: (package_event["event_datetime"], package_event["move_line"].date, package_event["move_line"].id))
            package = package_events[0]["package"]
            is_loose = package_events[0]["is_loose"]
            first_move_line = package_events[0]["move_line"]
            product_data_map = {}
            quantity_map = defaultdict(float)
            opening_quantity_map = {}
            operation_line_ids = []
            inbound_order_names = []
            outbound_order_names = []
            inbound_picking_names = []
            outbound_picking_names = []
            picking_state_map = defaultdict(int)
            lot_names = []
            lot_name_set = set()
            opening_pallet_count = 0
            inbound_pallet_count = 0
            outbound_pallet_count = 0
            lifecycle_start_datetime = False
            lifecycle_start_inbound_order_id = False
            consumed_datetime = False
            closing_location = False
            opening_set = False
            opening_has_stock = False
            period_has_event = False
            period_interval_start = False
            period_intervals = []
            pallet_no = package.original_pallet_no or "" if package else ""

            for package_event in package_events:
                move_line = package_event["move_line"]
                event_datetime = package_event["event_datetime"]
                event_date = package_event["event_date"]
                product = move_line.product_id
                lot = move_line.lot_id
                uom = product.uom_id if is_loose else move_line.product_uom_id
                product_display_name = format_product_template_name(product.product_tmpl_id)
                product_key = (product.id, lot.id, uom.id)
                product_data = product_data_map.setdefault(product_key, {
                    "product_id": product.id,
                    "product_name": product_display_name,
                    "product_code": product.barcode or product.default_code or "",
                    "lot_id": lot.id if lot else False,
                    "lot_name": lot.name if lot else move_line.lot_name or "",
                    "uom_name": uom.name or "",
                    "opening_quantity": 0.0,
                    "inbound_quantity": 0.0,
                    "outbound_quantity": 0.0,
                    "on_hand_quantity": 0.0,
                    "closing_location_name": "",
                })
                if product_data["lot_name"] and product_data["lot_name"] not in lot_name_set:
                    lot_name_set.add(product_data["lot_name"])
                    lot_names.append(product_data["lot_name"])
                if not is_loose and not pallet_no and move_line.inbound_order_product_pallet_id:
                    pallet_no = move_line.inbound_order_product_pallet_id.inbound_order_product_id.pallet_no or ""

                if package_event.get("clearance_snapshot_quantity_map"):
                    quantity_map.clear()
                    quantity_map.update(package_event["clearance_snapshot_quantity_map"])
                if not opening_set and event_date >= date_from:
                    if has_blind_stock_count:
                        opening_quantity_map = dict(quantity_map)
                    else:
                        for product_key_value, quantity in quantity_map.items():
                            if product_key_value in product_data_map:
                                product_data_map[product_key_value]["opening_quantity"] = quantity
                    opening_has_stock = any(quantity > 0.000001 for quantity in quantity_map.values())
                    opening_pallet_count = 1 if not is_loose and opening_has_stock else 0
                    opening_set = True
                    if opening_has_stock:
                        period_interval_start = date_from

                before_active = any(quantity > 0.000001 for quantity in quantity_map.values())
                if package_event.get("is_virtual_clearance"):
                    for clearance_quantity in package_event["clearance_quantity_data"]:
                        quantity_map[(clearance_quantity["product_id"], clearance_quantity["lot_id"])] -= clearance_quantity["quantity"]
                else:
                    quantity_map[product_key] += package_event["signed_quantity"]
                if package_event.get("force_clear"):
                    for product_key_value in quantity_map:
                        quantity_map[product_key_value] = 0.0
                product_data["closing_location_name"] = package_event["inside_location"].complete_name or package_event["inside_location"].display_name or ""
                closing_location = package_event["inside_location"]
                after_active = any(quantity > 0.000001 for quantity in quantity_map.values())
                if not before_active and after_active:
                    lifecycle_start_datetime = event_datetime
                    lifecycle_start_inbound_order_id = move_line.picking_id.inbound_order_id.id if move_line.picking_id.inbound_order_id else False
                    consumed_datetime = False
                elif before_active and not after_active:
                    consumed_datetime = event_datetime

                if event_date < date_from:
                    continue
                period_has_event = True
                if package_event["direction"] == "inbound":
                    product_data["inbound_quantity"] += abs(package_event["signed_quantity"])
                    if not before_active and after_active:
                        if not is_loose:
                            inbound_pallet_count += 1
                        period_interval_start = event_datetime.date()
                else:
                    product_data["outbound_quantity"] += abs(package_event["signed_quantity"])
                    if before_active and not after_active:
                        if not is_loose:
                            outbound_pallet_count += 1
                        if period_interval_start:
                            period_intervals.append((period_interval_start, event_datetime.date()))
                            period_interval_start = False

                picking = move_line.picking_id
                inbound_order = picking.inbound_order_id if picking else False
                outbound_product = outbound_product_model.browse(move_line.move_id.outbound_order_product_id)
                outbound_order = picking.outbound_order_id if picking else False
                outbound_order = outbound_order or outbound_product.outbound_order_id
                if package_event["direction"] == "inbound":
                    if inbound_order:
                        inbound_order_names.append(inbound_order.billno or inbound_order.reference or str(inbound_order.id))
                    if picking:
                        inbound_picking_names.append(picking.name)
                else:
                    if outbound_order:
                        outbound_order_names.append(outbound_order.billno or outbound_order.reference or str(outbound_order.id))
                    if picking:
                        outbound_picking_names.append(picking.name)
                if picking:
                    picking_state_map[picking.state] += 1
                operation_line_ids.append({
                    "direction": package_event["direction"],
                    "inbound_order_id": inbound_order.id if inbound_order else False,
                    "inbound_order_name": inbound_order.display_name if inbound_order else "",
                    "outbound_order_id": outbound_order.id if outbound_order else False,
                    "outbound_order_name": outbound_order.display_name if outbound_order else "",
                    "picking_id": picking.id if picking else False,
                    "picking_name": picking.name if picking else "",
                    "picking_state": picking.state if picking else "",
                    "product_id": product.id,
                    "product_name": product_display_name,
                    "product_code": product.barcode or product.default_code or "",
                    "lot_id": lot.id if lot else False,
                    "lot_name": lot.name if lot else move_line.lot_name or "",
                    "planned_quantity": move_line.move_id.product_uom_qty,
                    "reserved_quantity": 0.0,
                    "done_quantity": abs(package_event["signed_quantity"]),
                    "uom_name": uom.name or "",
                    "operation_datetime": fields.Datetime.to_string(event_datetime),
                    "source_location_name": move_line.location_id.complete_name or move_line.location_id.display_name or "",
                    "destination_location_name": move_line.location_dest_id.complete_name or move_line.location_dest_id.display_name or "",
                })

            if not opening_set:
                if has_blind_stock_count:
                    opening_quantity_map = dict(quantity_map)
                else:
                    for product_key_value, quantity in quantity_map.items():
                        if product_key_value in product_data_map:
                            product_data_map[product_key_value]["opening_quantity"] = quantity
                opening_has_stock = any(quantity > 0.000001 for quantity in quantity_map.values())
                opening_pallet_count = 1 if not is_loose and opening_has_stock else 0
                if opening_has_stock:
                    period_interval_start = date_from
            if not any(abs(quantity) > 0.000001 for quantity in opening_quantity_map.values()) and not any(abs(data["opening_quantity"]) > 0.000001 for data in product_data_map.values()) and not opening_has_stock and not period_has_event:
                continue
            if any(quantity > 0.000001 for quantity in quantity_map.values()) and period_interval_start:
                period_intervals.append((period_interval_start, date_to))
            merged_intervals = []
            for interval_start, interval_end in period_intervals:
                if not merged_intervals or interval_start > merged_intervals[-1][1]:
                    merged_intervals.append([interval_start, interval_end])
                elif interval_end > merged_intervals[-1][1]:
                    merged_intervals[-1][1] = interval_end
            period_stock_days = sum((interval_end - interval_start).days + 1 for interval_start, interval_end in merged_intervals)
            closing_has_stock = any(quantity > 0.000001 for quantity in quantity_map.values())
            closing_pallet_count = 1 if not is_loose and closing_has_stock else 0
            closing_age_end = date_to if closing_has_stock else consumed_datetime.date() if consumed_datetime else False
            closing_age_days = (closing_age_end - lifecycle_start_datetime.date()).days + 1 if lifecycle_start_datetime and closing_age_end else 0

            stock_line_ids = []
            summary_map = {
                "opening_product_summary": defaultdict(float),
                "inbound_product_summary": defaultdict(float),
                "outbound_product_summary": defaultdict(float),
                "closing_product_summary": defaultdict(float),
            }
            for product_key, product_data in product_data_map.items():
                if has_blind_stock_count:
                    product_data["opening_quantity"] = opening_quantity_map.get(product_key, 0.0)
                product_data["on_hand_quantity"] = quantity_map[product_key]
                if not any(abs(product_data[field_name]) > 0.000001 for field_name in ("opening_quantity", "inbound_quantity", "outbound_quantity", "on_hand_quantity")):
                    continue
                product_data["reserved_quantity"] = 0.0
                product_data["available_quantity"] = product_data["on_hand_quantity"]
                product_data["reservation_note"] = "Reserved quantity is available for the current date only." if date_to != fields.Date.context_today(self) else ""
                stock_line_ids.append(product_data)
                summary_map["opening_product_summary"][product_data["uom_name"]] += product_data["opening_quantity"]
                summary_map["inbound_product_summary"][product_data["uom_name"]] += product_data["inbound_quantity"]
                summary_map["outbound_product_summary"][product_data["uom_name"]] += product_data["outbound_quantity"]
                summary_map["closing_product_summary"][product_data["uom_name"]] += product_data["on_hand_quantity"]
            if not stock_line_ids and not operation_line_ids:
                continue
            loose_product = first_move_line.product_id
            loose_product_name = format_product_template_name(loose_product.product_tmpl_id)
            row = {
                "row_type": "loose" if is_loose else "package",
                "package_id": package.id if package else False,
                "package_name": "No Pallet" if is_loose else package.name or "",
                "loose_location_id": package_events[0]["inside_location"].id if is_loose else False,
                "loose_owner_id": first_move_line.owner_id.id if is_loose else False,
                "pallet_no": pallet_no,
                "product_id": first_move_line.product_id.id if is_loose else False,
                "product_name": loose_product_name if is_loose else "",
                "lot_name": (first_move_line.lot_id.name or first_move_line.lot_name or "") if is_loose else "",
                "uom_name": first_move_line.product_uom_id.name or "" if is_loose else "",
                "lot_summary": ", ".join(lot_names),
                "closing_location_name": (closing_location.complete_name or closing_location.display_name or "") if closing_location else "",
                "lifecycle_state": "active" if closing_has_stock else "consumed",
                "lifecycle_start_datetime": fields.Datetime.to_string(lifecycle_start_datetime) if lifecycle_start_datetime else "",
                "first_inbound_order_id": lifecycle_start_inbound_order_id,
                "consumed_datetime": fields.Datetime.to_string(consumed_datetime) if consumed_datetime else "",
                "anomaly_message": _("Negative stock in movement history requires verification.") if any(quantity < -0.000001 for quantity in quantity_map.values()) else _("No verified pre-period clearance baseline; historical loose stock requires verification.") if is_loose and not loose_reset_by_location.get(package_events[0]["inside_location"].id) else "",
                "inbound_order_names": ", ".join(dict.fromkeys(inbound_order_names)),
                "outbound_order_names": ", ".join(dict.fromkeys(outbound_order_names)),
                "inbound_picking_names": ", ".join(dict.fromkeys(inbound_picking_names)),
                "outbound_picking_names": ", ".join(dict.fromkeys(outbound_picking_names)),
                "picking_state_summary": ", ".join("%s: %s" % (state, count) for state, count in sorted(picking_state_map.items())),
                "opening_pallet_count": opening_pallet_count,
                "inbound_pallet_count": inbound_pallet_count,
                "outbound_pallet_count": outbound_pallet_count,
                "closing_pallet_count": closing_pallet_count,
                "period_stock_days": period_stock_days,
                "closing_age_days": closing_age_days,
                "stock_line_ids": sorted(stock_line_ids, key=lambda line: (line["product_name"], line["lot_name"], line["uom_name"])),
                "operation_line_ids": sorted(operation_line_ids, key=lambda line: line["operation_datetime"], reverse=True),
            }
            if package:
                package_lifecycle = package_lifecycle_map[package.id]
                period_events = [event for event in package_lifecycle["events"] if event["event_date"] >= date_from]
                row["opening_pallet_count"] = int(package_lifecycle["opening_active"])
                row["inbound_pallet_count"] = sum(not event["before_active"] and event["after_active"] for event in period_events)
                row["outbound_pallet_count"] = sum(event["before_active"] and not event["after_active"] for event in period_events)
                row["closing_pallet_count"] = int(package_lifecycle["closing_active"])
                if any(event.get("is_virtual_clearance") for event in package_lifecycle["events"]):
                    row["anomaly_message"] = _("Pallet history contains an inferred clearance; product quantities require verification.")
            for summary_name, summary_by_uom in summary_map.items():
                row[summary_name] = ", ".join(
                    "%s %s" % ("%g" % quantity, uom_name)
                    for uom_name, quantity in summary_by_uom.items()
                    if abs(quantity) > 0.000001
                )
            rows.append(row)
            if package:
                package_ids.append(package.id)

        if date_to == fields.Date.context_today(self.with_context(tz=lifecycle_result["timezone_name"])):
            current_quantity_map = defaultdict(float)
            reserved_quantity_map = defaultdict(float)
            loose_current_quantity_map = defaultdict(float)
            loose_reserved_quantity_map = defaultdict(float)
            loose_quant_by_key = {}
            if package_ids and filters.get("reconcile_current_quant"):
                current_quant_domain = [("quantity", "!=", 0), ("package_id", "in", package_ids)]
                if location_id:
                    current_quant_domain.append(("location_id", "child_of", location_id))
                current_quants = self.env["stock.quant"].sudo().search(current_quant_domain)
                for quant in current_quants:
                    current_quantity_map[(quant.package_id.id, quant.product_id.id, quant.lot_id.id)] += quant.quantity
            if package_ids:
                reserved_quant_domain = [("reserved_quantity", "!=", 0), ("package_id", "in", package_ids)]
                if location_id:
                    reserved_quant_domain.append(("location_id", "child_of", location_id))
                reserved_quants = self.env["stock.quant"].sudo().search(reserved_quant_domain)
                for quant in reserved_quants:
                    reserved_quantity_map[(quant.package_id.id, quant.product_id.id, quant.lot_id.id)] += quant.reserved_quantity
            if product_category_id or project_category_ids:
                loose_quant_domain = [("package_id", "=", False), ("product_id.categ_id", "in", [product_category_id] if product_category_id else project_category_ids), ("location_id", "in", list(location_ids)), "|", ("quantity", "!=", 0), ("reserved_quantity", "!=", 0)]
                for quant in self.env["stock.quant"].sudo().search(loose_quant_domain):
                    quant_key = (quant.location_id.id, quant.owner_id.id, quant.product_id.id, quant.lot_id.id)
                    loose_current_quantity_map[quant_key] += quant.quantity
                    loose_reserved_quantity_map[quant_key] += quant.reserved_quantity
                    loose_quant_by_key[quant_key] = quant
            seen_loose_keys = set()
            for row in rows:
                if not row["package_id"]:
                    for stock_line in row["stock_line_ids"]:
                        quant_key = (row["loose_location_id"], row["loose_owner_id"], stock_line["product_id"], stock_line["lot_id"])
                        seen_loose_keys.add(quant_key)
                        current_quantity = loose_current_quantity_map[quant_key]
                        if filters.get("reconcile_current_quant"):
                            if abs(stock_line["on_hand_quantity"] - current_quantity) > 0.000001:
                                row["anomaly_message"] = _("Current quant differs from loose movement history.")
                            stock_line["on_hand_quantity"] = current_quantity
                        stock_line["reserved_quantity"] = loose_reserved_quantity_map[quant_key]
                        stock_line["available_quantity"] = stock_line["on_hand_quantity"] - stock_line["reserved_quantity"]
                        stock_line["reservation_note"] = ""
                    if filters.get("reconcile_current_quant"):
                        row["lifecycle_state"] = "active" if any(stock_line["on_hand_quantity"] > 0.000001 for stock_line in row["stock_line_ids"]) else "consumed"
                    continue
                current_quant_differs = False
                movement_quantity_map = {}
                for stock_line in row["stock_line_ids"]:
                    if filters.get("reconcile_current_quant"):
                        movement_quantity_map[(stock_line["product_id"], stock_line["lot_id"])] = stock_line["on_hand_quantity"]
                        current_quantity = current_quantity_map[(row["package_id"], stock_line["product_id"], stock_line["lot_id"])]
                        current_quant_differs = current_quant_differs or abs(stock_line["on_hand_quantity"] - current_quantity) > 0.000001
                        stock_line["on_hand_quantity"] = current_quantity
                    stock_line["reserved_quantity"] = reserved_quantity_map[(row["package_id"], stock_line["product_id"], stock_line["lot_id"])]
                    stock_line["available_quantity"] = stock_line["on_hand_quantity"] - stock_line["reserved_quantity"]
                    stock_line["reservation_note"] = ""
                if filters.get("reconcile_current_quant") and current_quant_differs:
                    row["anomaly_message"] = _("Current quant differs from package movement history.")
                if filters.get("reconcile_current_quant") and not any(stock_line["on_hand_quantity"] > 0.000001 for stock_line in row["stock_line_ids"]):
                    row["closing_pallet_count"] = 0
                    row["closing_location_name"] = ""
                    row["lifecycle_state"] = "consumed"
                    lifecycle_start_datetime = fields.Datetime.to_datetime(row["lifecycle_start_datetime"]) if row["lifecycle_start_datetime"] else False
                    if blind_stock_count_reset_datetime and lifecycle_start_datetime and lifecycle_start_datetime < blind_stock_count_reset_datetime:
                        blind_stock_count_reset_date = fields.Datetime.context_timestamp(self.with_context(tz=lifecycle_result["timezone_name"]), blind_stock_count_reset_datetime).date()
                        if date_from > blind_stock_count_reset_date:
                            row["exclude_after_blind_stock_count_reset"] = True
                        else:
                            for stock_line in row["stock_line_ids"]:
                                movement_quantity = movement_quantity_map.get((stock_line["product_id"], stock_line["lot_id"]), 0.0)
                                if movement_quantity > 0.000001:
                                    stock_line["outbound_quantity"] += movement_quantity
                            row["outbound_pallet_count"] += 1
                        row["consumed_datetime"] = fields.Datetime.to_string(blind_stock_count_reset_datetime)
                        row["anomaly_message"] = _("Blind stock count reset time was used.")
            if filters.get("reconcile_current_quant"):
                for quant_key in set(loose_quant_by_key) - seen_loose_keys:
                    quant = loose_quant_by_key[quant_key]
                    current_quantity = loose_current_quantity_map[quant_key]
                    reserved_quantity = loose_reserved_quantity_map[quant_key]
                    if not current_quantity and not reserved_quantity:
                        continue
                    product_name = format_product_template_name(quant.product_id.product_tmpl_id)
                    uom_name = quant.product_id.uom_id.name or ""
                    location_name = quant.location_id.complete_name or quant.location_id.display_name or ""
                    stock_line = {"product_id": quant.product_id.id, "product_name": product_name, "product_code": quant.product_id.barcode or quant.product_id.default_code or "", "lot_id": quant.lot_id.id, "lot_name": quant.lot_id.name or "", "uom_name": uom_name, "opening_quantity": 0.0, "inbound_quantity": 0.0, "outbound_quantity": 0.0, "on_hand_quantity": current_quantity, "reserved_quantity": reserved_quantity, "available_quantity": current_quantity - reserved_quantity, "reservation_note": "", "closing_location_name": location_name}
                    rows.append({"row_type": "loose", "package_id": False, "package_name": "No Pallet", "loose_location_id": quant.location_id.id, "loose_owner_id": quant.owner_id.id, "pallet_no": "", "product_id": quant.product_id.id, "product_name": product_name, "lot_name": quant.lot_id.name or "", "uom_name": uom_name, "lot_summary": quant.lot_id.name or "", "closing_location_name": location_name, "lifecycle_state": "active" if current_quantity > 0.000001 else "consumed", "lifecycle_start_datetime": "", "first_inbound_order_id": False, "consumed_datetime": "", "anomaly_message": _("Current loose stock has no matching movement history; opening and period quantities require verification."), "inbound_order_names": "", "outbound_order_names": "", "inbound_picking_names": "", "outbound_picking_names": "", "picking_state_summary": "", "opening_pallet_count": 0, "inbound_pallet_count": 0, "outbound_pallet_count": 0, "closing_pallet_count": 0, "period_stock_days": 0, "closing_age_days": 0, "opening_product_summary": "", "inbound_product_summary": "", "outbound_product_summary": "", "closing_product_summary": "%g %s" % (current_quantity, uom_name), "stock_line_ids": [stock_line], "operation_line_ids": []})
        rows = [row for row in rows if not row.get("exclude_after_blind_stock_count_reset")]
        return dict(lifecycle_result, movement_rows=sorted(rows, key=lambda row: (row["lifecycle_start_datetime"], row["package_name"]), reverse=True))

    @api.model
    def get_inbound_pallet_summary(self, filters=None):
        filters = filters or {}
        lifecycle_result = self.get_package_lifecycle_data(filters)
        inbound_data_map = {}
        for package_data in lifecycle_result["package_lifecycle_data"]:
            selected_inbound_order_ids = set()
            segment_map = {segment["inbound_order_id"]: segment for segment in package_data["segments"]}
            for segment in package_data["segments"]:
                if not segment["is_selected"]:
                    continue
                selected_inbound_order_ids.add(segment["inbound_order_id"])
                inbound_data = inbound_data_map.setdefault(segment["inbound_order_id"], {
                    "first_inbound_datetime": segment["first_inbound_datetime"],
                    "inbound_order_id": segment["inbound_order_id"],
                    "inbound_order_name": segment["inbound_order_name"],
                    "use_business_date": segment["use_business_date"],
                    "cproject_ids": set(),
                    "outbound_cproject_ids": set(),
                    "opening_pallet_count": 0,
                    "inbound_pallet_count": 0,
                    "outbound_pallet_count": 0,
                    "closing_pallet_count": 0,
                    "closing_location_map": defaultdict(int),
                    "outbound_lines": defaultdict(lambda: {"pallet_count": 0, "outbound_cproject_ids": set()}),
                })
                if segment["first_inbound_datetime"] < inbound_data["first_inbound_datetime"]:
                    inbound_data["first_inbound_datetime"] = segment["first_inbound_datetime"]
                inbound_data["cproject_ids"].update(segment["cproject_ids"])
            if package_data["opening_active"] and package_data["opening_inbound_order_id"] in selected_inbound_order_ids:
                inbound_data_map[package_data["opening_inbound_order_id"]]["opening_pallet_count"] += 1
            if package_data["closing_active"] and package_data["closing_inbound_order_id"] in selected_inbound_order_ids:
                inbound_data = inbound_data_map[package_data["closing_inbound_order_id"]]
                inbound_data["closing_pallet_count"] += 1
                if package_data["closing_location_name"]:
                    inbound_data["closing_location_map"][package_data["closing_location_name"]] += 1
            for event in package_data["events"]:
                if event["event_date"] >= lifecycle_result["date_from"] and event["direction"] == "inbound" and not event["before_active"] and event["after_active"] and event["inbound_order_id"] in selected_inbound_order_ids:
                    inbound_data_map[event["inbound_order_id"]]["inbound_pallet_count"] += 1
                if event["event_date"] >= lifecycle_result["date_from"] and event["is_actual_outbound"] and event["before_active"] and not event["after_active"] and event["inbound_order_id"] in selected_inbound_order_ids:
                    inbound_data = inbound_data_map[event["inbound_order_id"]]
                    inbound_data["outbound_pallet_count"] += 1
                    outbound_segment = segment_map.get(event["inbound_order_id"], {})
                    cproject_ids = ", ".join(outbound_segment.get("cproject_ids", []))
                    batch_names = ", ".join(outbound_segment.get("batch_names", []))
                    outbound_line = inbound_data["outbound_lines"][(event["event_date"], cproject_ids, batch_names)]
                    outbound_line["pallet_count"] += 1
                    if event["outbound_cproject_ids"]:
                        inbound_data["outbound_cproject_ids"].add(event["outbound_cproject_ids"])
                        outbound_line["outbound_cproject_ids"].add(event["outbound_cproject_ids"])
        result = []
        for inbound_data in inbound_data_map.values():
            first_inbound_local_datetime = fields.Datetime.context_timestamp(self.with_context(tz=lifecycle_result["timezone_name"]), inbound_data["first_inbound_datetime"])
            first_inbound_date = inbound_data["first_inbound_datetime"].date() if inbound_data["use_business_date"] else first_inbound_local_datetime.date()
            closing_pallet_count = inbound_data["closing_pallet_count"]
            remain_period_start_date = max(lifecycle_result["date_from"], first_inbound_date)
            result.append({
                "first_inbound_date": fields.Date.to_string(first_inbound_date) if inbound_data["use_business_date"] else fields.Datetime.to_string(first_inbound_local_datetime),
                "first_inbound_datetime": fields.Datetime.to_string(inbound_data["first_inbound_datetime"]),
                "inbound_order_id": inbound_data["inbound_order_id"],
                "inbound_order_name": inbound_data["inbound_order_name"],
                "cproject_ids": ", ".join(sorted(inbound_data["cproject_ids"])),
                "outbound_cproject_ids": ", ".join(sorted(inbound_data["outbound_cproject_ids"])),
                "opening_pallet_count": inbound_data["opening_pallet_count"],
                "inbound_pallet_count": inbound_data["inbound_pallet_count"],
                "outbound_pallet_count": inbound_data["outbound_pallet_count"],
                "closing_pallet_count": closing_pallet_count,
                "closing_location_summary": "; ".join("%s: %s" % (location_name, pallet_count) for location_name, pallet_count in sorted(inbound_data["closing_location_map"].items())),
                "remain_period_age_days": (lifecycle_result["date_to"] - remain_period_start_date).days + 1 if closing_pallet_count else 0,
                "remain_total_age_days": (lifecycle_result["date_to"] - first_inbound_date).days + 1 if closing_pallet_count else 0,
                "outbound_lines": [{
                    "outbound_date": fields.Date.to_string(outbound_date),
                    "cproject_ids": cproject_ids,
                    "outbound_cproject_ids": ", ".join(sorted(outbound_line["outbound_cproject_ids"])),
                    "batch_names": batch_names,
                    "pallet_count": outbound_line["pallet_count"],
                    "stock_days": (outbound_date - lifecycle_result["date_from"]).days + 1,
                } for (outbound_date, cproject_ids, batch_names), outbound_line in sorted(inbound_data["outbound_lines"].items())],
            })
        return sorted(result, key=lambda inbound_data: (inbound_data["first_inbound_date"], inbound_data["inbound_order_id"]))
