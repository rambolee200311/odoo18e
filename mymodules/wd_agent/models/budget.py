"""Monthly budgets, append-only adjustments, and in-app alerts."""

import logging
from datetime import date, datetime, time, timedelta
from decimal import Decimal, localcontext
from functools import partial

import pytz

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.modules.registry import Registry
from odoo.osv import expression

from .pricing import _AMSTERDAM, _UTC, _as_decimal, _decimal_text, _float_projection
from .runtime_logging import log_runtime_event


_logger = logging.getLogger(__name__)
_ZERO = Decimal("0")
_ALERT_THRESHOLDS = (("80", Decimal("0.8")), ("100", Decimal("1")))


class BudgetSubmissionBlocked(UserError):
    """The configured monthly allowance is exhausted for a new task submission."""


def _amsterdam_today():
    return datetime.now(_UTC).astimezone(_AMSTERDAM).date()


def _month_start(value=None):
    day = value or _amsterdam_today()
    return date(day.year, day.month, 1)


def _next_month(value):
    return date(value.year + (1 if value.month == 12 else 0),
                1 if value.month == 12 else value.month + 1, 1)


def _month_utc_bounds(month_start):
    local_start = _AMSTERDAM.localize(datetime.combine(month_start, time.min), is_dst=None)
    local_end = _AMSTERDAM.localize(datetime.combine(_next_month(month_start), time.min), is_dst=None)
    return (
        local_start.astimezone(_UTC).replace(tzinfo=None),
        local_end.astimezone(_UTC).replace(tzinfo=None),
    )


def _decimal_sum(values):
    with localcontext() as context:
        context.prec = 50
        return sum(values, _ZERO)


def _deliver_budget_alert(dbname, alert_id):
    """Deliver an already-committed alert; notification failure cannot roll back Usage."""
    try:
        with Registry(dbname).cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            alert = env["wd.agent.budget.alert"].browse(alert_id).exists()
            if not alert or alert.delivery_status != "pending":
                return
            user = alert.budget_id.user_id
            env["bus.bus"]._sendone(user.partner_id, "simple_notification", {
                "type": "warning" if alert.threshold == "80" else "danger",
                "title": _("Agent budget: %(threshold)s%%", threshold=alert.threshold),
                "message": alert.message,
            })
            alert.write({
                "delivery_status": "sent",
                "sent_at": fields.Datetime.now(),
            })
            cr.commit()
    except Exception as exc:
        _logger.warning("BeeSmart budget notification delivery failed (%s)", type(exc).__name__)
        try:
            with Registry(dbname).cursor() as cr:
                alert = api.Environment(cr, SUPERUSER_ID, {})["wd.agent.budget.alert"].browse(alert_id).exists()
                if alert and alert.delivery_status == "pending":
                    alert.write({
                        "delivery_status": "failed",
                        "failure_type": type(exc).__name__,
                    })
                    cr.commit()
        except Exception as update_exc:
            log_runtime_event(_logger, {
                "event": "budget_alert_status_write_failed",
                "alert_id": alert_id,
                "exception_type": type(update_exc).__name__,
            })


class WdAgentBudget(models.Model):
    _name = "wd.agent.budget"
    _description = "BeeSmart Agent Monthly Budget"
    _order = "period_start desc, user_id, company_id"

    user_id = fields.Many2one("res.users", required=True, index=True, ondelete="restrict")
    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="restrict")
    period_start = fields.Date(required=True, index=True, default=lambda self: _month_start())
    currency = fields.Selection([("USD", "USD")], required=True, default="USD", readonly=True)
    initial_limit_usd_decimal = fields.Char(required=True)
    created_by = fields.Many2one("res.users", required=True, readonly=True, ondelete="restrict")
    created_at = fields.Datetime(required=True, readonly=True)
    adjustment_ids = fields.One2many("wd.agent.budget.adjustment", "budget_id")
    alert_ids = fields.One2many("wd.agent.budget.alert", "budget_id")
    current_limit_usd_decimal = fields.Char(compute="_compute_amounts")
    known_consumed_usd_decimal = fields.Char(compute="_compute_amounts")
    remaining_usd_decimal = fields.Char(compute="_compute_amounts")
    cost_status = fields.Selection(
        [("complete", "Complete"), ("partial", "Partial")], compute="_compute_amounts",
    )
    pending_item_count = fields.Integer(compute="_compute_amounts")
    rate_missing_count = fields.Integer(compute="_compute_amounts")

    _sql_constraints = [
        (
            "wd_agent_budget_user_company_month_unique",
            "unique(user_id, company_id, period_start)",
            "Only one Agent budget may exist for each user, company and month.",
        ),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        self.env["wd.agent.access"]._check_agent_capability("budget.manage")
        prepared = []
        for incoming in vals_list:
            values = dict(incoming)
            values["created_by"] = self.env.uid
            values["created_at"] = fields.Datetime.now()
            values["currency"] = "USD"
            period = fields.Date.to_date(values.get("period_start") or _month_start())
            if not period or period.day != 1:
                raise ValidationError(_("Budget period must start on the first day of an Amsterdam month."))
            values["period_start"] = period
            limit = _as_decimal(values.get("initial_limit_usd_decimal"), _("Initial USD budget"))
            if limit < _ZERO:
                raise ValidationError(_("The initial USD budget cannot be negative."))
            values["initial_limit_usd_decimal"] = _decimal_text(limit)
            prepared.append(values)
        records = super().create(prepared)
        records._evaluate_alerts_for_current_month()
        return records

    def write(self, vals):
        raise UserError(_("Monthly budget identity and initial limits are immutable; use an adjustment."))

    def unlink(self):
        raise UserError(_("Budget and audit records are retained under the enterprise data policy."))

    @api.depends("initial_limit_usd_decimal", "adjustment_ids.delta_usd_decimal")
    def _compute_amounts(self):
        for budget in self:
            summary = budget._financial_summary()
            budget.current_limit_usd_decimal = _decimal_text(summary["limit"])
            budget.known_consumed_usd_decimal = _decimal_text(summary["consumed"])
            budget.remaining_usd_decimal = _decimal_text(summary["remaining"])
            budget.cost_status = "complete" if summary["complete"] else "partial"
            budget.pending_item_count = summary["pending_count"]
            budget.rate_missing_count = summary["rate_missing_count"]

    def _financial_summary(self):
        self.ensure_one()
        limit = _decimal_sum([
            _as_decimal(self.initial_limit_usd_decimal or "0", _("Initial USD budget")),
            *(_as_decimal(adjustment.delta_usd_decimal, _("Budget adjustment"))
              for adjustment in self.adjustment_ids),
        ])

        utc_start, utc_end = _month_utc_bounds(fields.Date.to_date(self.period_start))
        time_domain = expression.OR([
            [("response_received_at", ">=", fields.Datetime.to_string(utc_start)),
             ("response_received_at", "<", fields.Datetime.to_string(utc_end))],
            [("request_started_at", ">=", fields.Datetime.to_string(utc_start)),
             ("request_started_at", "<", fields.Datetime.to_string(utc_end))],
        ])
        response_domain = expression.AND([
            [("run_record_id.user_id", "=", self.user_id.id),
             ("run_record_id.company_id", "=", self.company_id.id)],
            time_domain,
        ])
        responses = self.env["wd.agent.usage.response"].search(response_domain)
        consumed_values = []
        complete = True
        pending_count = 0
        rate_missing_count = 0
        for response in responses:
            timestamp = response.response_received_at or response.request_started_at
            local_timestamp = timestamp if timestamp.tzinfo else _UTC.localize(timestamp)
            local_date = local_timestamp.astimezone(_AMSTERDAM).date()
            if local_date.year != self.period_start.year or local_date.month != self.period_start.month:
                continue
            snapshot = response.latest_cost_snapshot_id
            if not snapshot:
                complete = False
                pending_count += 1
                continue
            consumed_values.append(_as_decimal(
                snapshot.known_subtotal_usd_decimal or "0", _("Known USD spend"),
            ))
            if snapshot.status != "complete" or response.response_status in {"pending", "pending_verification"}:
                complete = False
            if snapshot.status == "pending":
                pending_count += 1
            pending_count += len(snapshot.line_ids.filtered(lambda line: line.status == "pending_usage"))
            rate_missing_count += len(snapshot.line_ids.filtered(lambda line: line.status == "rate_missing"))
        consumed = _decimal_sum(consumed_values)
        return {
            "limit": limit,
            "consumed": consumed,
            "remaining": _decimal_sum([limit, -consumed]),
            "complete": complete,
            "pending_count": pending_count,
            "rate_missing_count": rate_missing_count,
        }

    @api.model
    def _assert_submission_allowed(self, company_id):
        """Enforce only the approved monthly rule; uncertain metering never blocks a task."""
        self.env["wd.agent.access"]._check_agent_capability("budget.submit")
        if company_id not in self.env.companies.ids:
            raise AccessError(_("The requested company is not available to this user."))
        period = _month_start()
        try:
            with self.env.cr.savepoint():
                budget = self.search([
                    ("user_id", "=", self.env.uid),
                    ("company_id", "=", company_id),
                    ("period_start", "=", fields.Date.to_string(period)),
                ], limit=1)
                if not budget:
                    return True
                summary = budget._financial_summary()
                if summary["consumed"] >= summary["limit"]:
                    raise BudgetSubmissionBlocked(_(
                        "The Agent's known spend has reached this month's budget, so new task submissions are paused. "
                        "An administrator can add budget; submissions resume when the remaining amount is greater than zero."
                    ))
                return True
        except BudgetSubmissionBlocked:
            raise
        except Exception as exc:
# 用量计量缺口或告警/摘要计算暂不可用，不能变成未声明的任务限制；
# 用量记录仍按独立的尽力写入策略处理。
            log_runtime_event(_logger, {
                "event": "budget_submission_check_unavailable",
                "user_id": self.env.uid,
                "company_id": company_id,
                "exception_type": type(exc).__name__,
            })
            return True

    @api.model
    def add_adjustment(self, budget_id, delta_usd_decimal, reason):
        budget = self.browse(budget_id).exists()
        if not budget:
            raise UserError(_("Budget not found."))
        budget.check_access_rights("write")
        budget.check_access_rule("write")
        adjustment = self.env["wd.agent.budget.adjustment"].create({
            "budget_id": budget.id,
            "delta_usd_decimal": delta_usd_decimal,
            "reason": reason,
        })
        return adjustment.id

    def _evaluate_alerts_for_current_month(self):
        current_period = _month_start()
        for budget in self:
            if fields.Date.to_date(budget.period_start) != current_period:
                continue
            summary = budget._financial_summary()
            limit = summary["limit"]
            if limit <= _ZERO:
                continue
            consumed = summary["consumed"]
            for threshold, ratio in _ALERT_THRESHOLDS:
                with localcontext() as decimal_context:
                    decimal_context.prec = 50
                    threshold_amount = limit * ratio
                if consumed < threshold_amount:
                    continue
                existing = self.env["wd.agent.budget.alert"].search([
                    ("user_id", "=", budget.user_id.id),
                    ("period_start", "=", fields.Date.to_string(budget.period_start)),
                    ("threshold", "=", threshold),
                ], limit=1)
                if existing:
                    continue
                message = _(
                    "Your known BeeSmart Agent spend has reached %(threshold)s%% of this month's budget (%(spent)s / %(limit)s USD).",
                    threshold=threshold,
                    spent=_decimal_text(consumed),
                    limit=_decimal_text(limit),
                )
                try:
                    with self.env.cr.savepoint():
                        alert = self.env["wd.agent.budget.alert"].sudo().create({
                            "budget_id": budget.id,
                            "user_id": budget.user_id.id,
                            "period_start": budget.period_start,
                            "threshold": threshold,
                            "message": message,
                            "delivery_status": "pending",
                        })
                except Exception as exc:
                    log_runtime_event(_logger, {
                        "event": "budget_alert_create_failed",
                        "budget_id": budget.id,
                        "threshold": threshold,
                        "exception_type": type(exc).__name__,
                    })
                    continue
                self.env.cr.postcommit.add(partial(
                    _deliver_budget_alert, self.env.cr.dbname, alert.id,
                ))

    @api.model
    def _evaluate_alerts_for_response(self, response):
        timestamp = response.response_received_at or response.request_started_at
        if not timestamp:
            return 0
        local_timestamp = timestamp if timestamp.tzinfo else _UTC.localize(timestamp)
        usage_date = local_timestamp.astimezone(_AMSTERDAM).date()
        current_period = _month_start()
        if (usage_date.year, usage_date.month) != (current_period.year, current_period.month):
            return 0
        budget = self.search([
            ("user_id", "=", response.run_record_id.user_id.id),
            ("company_id", "=", response.run_record_id.company_id.id),
            ("period_start", "=", fields.Date.to_string(current_period)),
        ], limit=1)
        if budget:
            budget._evaluate_alerts_for_current_month()
        return 1 if budget else 0


class WdAgentBudgetAdjustment(models.Model):
    _name = "wd.agent.budget.adjustment"
    _description = "BeeSmart Agent Budget Adjustment"
    _order = "created_at desc, id desc"

    budget_id = fields.Many2one("wd.agent.budget", required=True, index=True, ondelete="restrict")
    delta_usd_decimal = fields.Char(required=True)
    reason = fields.Text(required=True)
    actor_id = fields.Many2one("res.users", required=True, readonly=True, ondelete="restrict")
    created_at = fields.Datetime(required=True, readonly=True, index=True)

    @api.model_create_multi
    def create(self, vals_list):
        self.env["wd.agent.access"]._check_agent_capability("budget.manage")
        prepared = []
        budgets = self.env["wd.agent.budget"]
        for incoming in vals_list:
            values = dict(incoming)
            budget = budgets.browse(values.get("budget_id")).exists()
            if not budget:
                raise ValidationError(_("A valid budget is required."))
            budget.check_access_rights("write")
            budget.check_access_rule("write")
            delta = _as_decimal(values.get("delta_usd_decimal"), _("Budget adjustment"))
            reason = (values.get("reason") or "").strip()
            if not delta or not reason:
                raise ValidationError(_("A nonzero adjustment and reason are required."))
            self.env.cr.execute(
                "SELECT id FROM wd_agent_budget WHERE id = %s FOR UPDATE", [budget.id],
            )
            budget.invalidate_recordset(["adjustment_ids"])
            current_limit = _decimal_sum([
                _as_decimal(budget.initial_limit_usd_decimal, _("Initial USD budget")),
                *(_as_decimal(value, _("Budget adjustment"))
                  for value in budget.adjustment_ids.mapped("delta_usd_decimal")),
            ])
            if _decimal_sum([current_limit, delta]) < _ZERO:
                raise ValidationError(_("A budget adjustment cannot make the monthly limit negative."))
            values.update({
                "budget_id": budget.id,
                "delta_usd_decimal": _decimal_text(delta),
                "reason": reason,
                "actor_id": self.env.uid,
                "created_at": fields.Datetime.now(),
            })
            prepared.append(values)
        records = super().create(prepared)
        records.mapped("budget_id")._evaluate_alerts_for_current_month()
        return records

    def write(self, vals):
        raise UserError(_("Budget adjustment history is append-only."))

    def unlink(self):
        raise UserError(_("Budget adjustment history is retained and cannot be deleted."))


class WdAgentBudgetAlert(models.Model):
    _name = "wd.agent.budget.alert"
    _description = "BeeSmart Agent Budget Alert"
    _order = "created_at desc, id desc"

    budget_id = fields.Many2one("wd.agent.budget", required=True, index=True, ondelete="restrict")
    user_id = fields.Many2one("res.users", required=True, index=True, ondelete="restrict")
    period_start = fields.Date(required=True, index=True)
    threshold = fields.Selection([("80", "80%"), ("100", "100%")], required=True, index=True)
    message = fields.Char(required=True)
    delivery_status = fields.Selection(
        [("pending", "Pending"), ("sent", "Sent"), ("failed", "Failed")],
        required=True,
        default="pending",
        index=True,
    )
    created_at = fields.Datetime(required=True, default=fields.Datetime.now, readonly=True)
    sent_at = fields.Datetime(readonly=True)
    failure_type = fields.Char(readonly=True)

    _sql_constraints = [
        (
            "wd_agent_budget_alert_threshold_unique",
            "unique(user_id, period_start, threshold)",
            "Each user budget threshold can be notified at most once per month.",
        ),
    ]

    def write(self, vals):
        if set(vals) - {"delivery_status", "sent_at", "failure_type"}:
            raise UserError(_("Budget alerts are immutable audit records."))
        if not self.env.su:
            raise AccessError(_("Budget alert delivery state is system-managed."))
        return super().write(vals)

    def unlink(self):
        raise UserError(_("Budget alert history is retained and cannot be deleted."))
