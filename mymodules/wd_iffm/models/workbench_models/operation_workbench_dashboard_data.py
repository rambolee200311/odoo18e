from odoo import api, fields, models
from odoo.exceptions import ValidationError
from datetime import datetime, timedelta, time

class OperationWorkbenchDashboardData(models.Model):
    _name = "operation.workbench.dashboard.data"
    _description = "Operation Workbench Dashboard Data"
    _order = "id desc"
    _sql_constraints = [("uniq_lane_code", "unique(lane_code)", "Lane must be unique.")]

    name = fields.Char(string="Name", required=True, index=True, copy=False)
    lane_code = fields.Selection([("waybill", "Waybill"), ("handover", "Handover"), ("clearance", "Clearance")], string="Lane", required=True, index=True)
    near_due_count = fields.Integer(string="Near Due Count", default=0)
    overdue_count = fields.Integer(string="Overdue Count", default=0)
    record_ids_text = fields.Char(string="Record IDs (CSV)", help="Example: 11,12,13")

    @api.model
    def get_dashboard_counts(self, filters=None):
        filters = filters or {}
        waybill_domain = [("state", "!=", "cancel")] + self.get_waybill_filter_domain(filters)
        waybill_all_count = self.env["world.depot.waybill"].sudo().search_count(waybill_domain)

        waybill_near = self.get_lane_record_ids("waybill", "near", filters).get("filtered_count", 0)
        handover_near = self.get_lane_record_ids("handover", "near", filters).get("filtered_count", 0)
        clearance_near = self.get_lane_record_ids("clearance", "near", filters).get("filtered_count", 0)

        waybill_overdue = self.get_lane_record_ids("waybill", "overdue", filters).get("filtered_count", 0)
        handover_overdue = self.get_lane_record_ids("handover", "overdue", filters).get("filtered_count", 0)
        clearance_overdue = self.get_lane_record_ids("clearance", "overdue", filters).get("filtered_count", 0)

        return {
            "waybill": {"near_due_count": waybill_near, "overdue_count": waybill_overdue},
            "handover": {"near_due_count": handover_near, "overdue_count": handover_overdue},
            "clearance": {"near_due_count": clearance_near, "overdue_count": clearance_overdue},
            "total": {
                "waybill_all_count": waybill_all_count,
                "near_due_count": waybill_near + handover_near + clearance_near,
                "overdue_count": waybill_overdue + handover_overdue + clearance_overdue,
            },
        }

    @api.model
    def get_filter_options(self):
        waybills = self.env["world.depot.waybill"].sudo().search([("state", "!=", "cancel")], order="id desc")
        projects = waybills.mapped("project").sorted("display_name")
        shipping_companies = waybills.mapped("shipping").sorted("display_name")
        return {
            "project_options": [{"id": rec.id, "name": rec.display_name} for rec in projects],
            "shipping_company_options": [{"id": rec.id, "name": rec.display_name} for rec in shipping_companies],
        }

    @api.model
    def get_waybill_filter_domain(self, filters):
        filters = filters or {}
        domain = []
        project_id = filters.get("project_id")
        shipping_company_id = filters.get("shipping_company_id")
        eta_date_from = filters.get("eta_date_from")
        eta_date_to = filters.get("eta_date_to")
        if project_id:
            domain.append(("project", "=", int(project_id)))
        if shipping_company_id:
            domain.append(("shipping", "=", int(shipping_company_id)))
        if eta_date_from:
            domain.append(("eta", ">=", eta_date_from))
        if eta_date_to:
            domain.append(("eta", "<=", eta_date_to))
        return domain

    @api.model
    def get_lane_record_ids(self, lane_code, alert_type="overdue", filters=None):
        filters = filters or {}
        if lane_code not in ("waybill", "handover", "clearance"):
            raise ValidationError("Unsupported lane code.")
        if alert_type not in ("near", "overdue", "all"):
            raise ValidationError("Unsupported alert type.")

        if lane_code == "waybill":
            near_ids = self.get_waybill_near_ids()
            overdue_ids = self.get_waybill_overdue_ids()
            model_name = "world.depot.waybill"
        elif lane_code == "handover":
            near_ids = self.get_handover_near_ids()
            overdue_ids = self.get_handover_overdue_ids()
            model_name = "operation.order.handover"
        else:
            near_ids = self.get_clearance_near_ids()
            overdue_ids = self.get_clearance_overdue_ids()
            model_name = "operation.order.clearance"

        if alert_type == "near":
            candidate_ids = near_ids
        elif alert_type == "overdue":
            candidate_ids = overdue_ids
        else:
            candidate_ids = list(set(near_ids + overdue_ids))

        if lane_code == "waybill":
            filter_domain = self.get_waybill_filter_domain(filters)
        else:
            filter_domain = [("waybill_id.%s" % field_name, operator, value) for field_name, operator, value in self.get_waybill_filter_domain(filters)]

        env_model = self.env[model_name]
        domain = [("id", "in", candidate_ids)] + filter_domain
        records = env_model.sudo().search(domain, order="id desc")
        final_ids = records.mapped("waybill_id").ids if lane_code in ("handover", "clearance") else records.ids

        return {
            "lane_code": lane_code,
            "alert_type": alert_type,
            "near_due_count": len(near_ids),
            "overdue_count": len(overdue_ids),
            "filtered_count": len(final_ids),
            "ids": final_ids,
        }

    @api.model
    def to_date_value(self, value):
        if not value:
            return False
        if isinstance(value, str):
            return fields.Date.from_string(value)
        return value

    @api.model
    def to_datetime_value(self, value):
        if not value:
            return False
        if isinstance(value, str):
            return fields.Datetime.from_string(value)
        return value

    @api.model
    def get_now_datetime(self):
        now_value = fields.Datetime.now()
        return self.to_datetime_value(now_value)

    @api.model
    def get_base_datetime_from_waybill(self, waybill):
        base_date = self.to_date_value(waybill.ata) or self.to_date_value(waybill.eta)
        if not base_date:
            return False
        return datetime.combine(base_date, time(23, 59, 59))

    @api.model
    def get_alert_rule_values(self):
        env_rule = self.env["operation.workbench.alert.rule"]
        return env_rule.get_rule_values(company_id=self.env.company.id)

    @api.model
    def get_waybill_near_ids(self):
        env_waybill = self.env["world.depot.waybill"]
        rule = self.get_alert_rule_values()
        now_dt = self.get_now_datetime()
        near_hours = rule["arrival_near_hours"]

        rows = env_waybill.sudo().search([
            ("eta", "!=", False),
            ("ata", "=", False),
            ("state", "not in", ["new","done", "cancel"]),
        ], order="id desc")

        ids_list = []
        for rec in rows:
            eta_date = self.to_date_value(rec.eta)
            if not eta_date:
                continue
            eta_dt = datetime.combine(eta_date, time(23, 59, 59))
            near_start = eta_dt - timedelta(hours=near_hours)
            if near_start <= now_dt < eta_dt:
                ids_list.append(rec.id)
        return ids_list

    @api.model
    def get_handover_near_ids(self):
        env_handover = self.env["operation.order.handover"]
        rule = self.get_alert_rule_values()
        now_dt = self.get_now_datetime()

        available_days = rule["handover_available_days"]
        near_hours = rule["handover_near_hours"]
        done_states = ["released", "close", "cancelled"]

        rows = env_handover.sudo().search([
            ("waybill_id", "!=", False),
            ("state", "not in", done_states),
        ], order="id desc")

        ids_list = []
        for rec in rows:
            base_dt = self.get_base_datetime_from_waybill(rec.waybill_id)
            if not base_dt:
                continue
            due_dt = base_dt + timedelta(days=available_days)
            near_start = due_dt - timedelta(hours=near_hours)
            if near_start <= now_dt < due_dt:
                ids_list.append(rec.id)
        return ids_list

    @api.model
    def get_clearance_near_ids(self):
        env_clearance = self.env["operation.order.clearance"]
        rule = self.get_alert_rule_values()
        now_dt = self.get_now_datetime()

        available_days = rule["clearance_available_days"]
        near_hours = rule["clearance_near_hours"]
        done_states = ["clearanced", "close", "cancelled"]

        rows = env_clearance.sudo().search([
            ("waybill_id", "!=", False),
            ("state", "not in", done_states),
        ], order="id desc")

        ids_list = []
        for rec in rows:
            base_dt = self.get_base_datetime_from_waybill(rec.waybill_id)
            if not base_dt:
                continue
            due_dt = base_dt + timedelta(days=available_days)
            near_start = due_dt - timedelta(hours=near_hours)
            if near_start <= now_dt < due_dt:
                ids_list.append(rec.id)
        return ids_list


    @api.model
    def get_waybill_overdue_ids(self):
        env_waybill = self.env["world.depot.waybill"]
        now_dt = self.get_now_datetime()

        rows = env_waybill.sudo().search([
            ("eta", "!=", False),
            ("state", "not in", ["new", "done", "cancel"]),
        ], order="id desc")

        ids_list = []
        for rec in rows:
            eta_date = self.to_date_value(rec.eta)
            if not eta_date:
                continue
            eta_dt = datetime.combine(eta_date, time(23, 59, 59))

            ata_date = self.to_date_value(rec.ata)
            if ata_date:
                ata_dt = datetime.combine(ata_date, time(23, 59, 59))
                if ata_dt > eta_dt:
                    ids_list.append(rec.id)
            else:
                if now_dt >= eta_dt:
                    ids_list.append(rec.id)
        return ids_list

    @api.model
    def get_handover_overdue_ids(self):
        env_handover = self.env["operation.order.handover"]
        rule = self.get_alert_rule_values()
        now_dt = self.get_now_datetime()

        available_days = rule["handover_available_days"]

        rows = env_handover.sudo().search([
            ("waybill_id", "!=", False),
            ("state", "!=", "cancelled"),
        ], order="id desc")

        ids_list = []
        for rec in rows:
            base_dt = self.get_base_datetime_from_waybill(rec.waybill_id)
            if not base_dt:
                continue
            due_dt = base_dt + timedelta(days=available_days)
            compare_dt = self.to_datetime_value(rec.do_issue_datetime) or now_dt
            if compare_dt  >= due_dt:
                ids_list.append(rec.id)
        return ids_list

    @api.model
    def get_clearance_overdue_ids(self):
        env_clearance = self.env["operation.order.clearance"]
        rule = self.get_alert_rule_values()
        now_dt = self.get_now_datetime()

        available_days = rule["clearance_available_days"]



        rows = env_clearance.sudo().search([
            ("waybill_id", "!=", False),
            ("state", "!=", "cancelled"),
        ], order="id desc")

        ids_list = []
        for rec in rows:
            base_dt = self.get_base_datetime_from_waybill(rec.waybill_id)
            if not base_dt:
                continue

            finish_dt = self.to_datetime_value(rec.clearance_finish_datetime)

            if rec.state in ("clearanced", "close") and not finish_dt:
                continue

            compare_dt = finish_dt or now_dt
            due_dt = base_dt + timedelta(days=available_days)

            if compare_dt >= due_dt:
                ids_list.append(rec.id)

        return ids_list

