"""Effective-dated local pricing and immutable per-Response cost snapshots."""

import hashlib
import json
import logging
from decimal import Decimal, InvalidOperation, localcontext

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .runtime_logging import log_runtime_event


_logger = logging.getLogger(__name__)
_AMSTERDAM = pytz.timezone("Europe/Amsterdam")
_UTC = pytz.UTC
_ZERO = Decimal("0")


def _as_decimal(value, label):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError(_("%s must be a valid decimal number.") % label)
    if not number.is_finite():
        raise ValidationError(_("%s must be finite.") % label)
    return number


def _decimal_text(value):
    number = value if isinstance(value, Decimal) else Decimal(str(value))
    if not number:
        return "0"
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in {"-0", ""} else text


def _decimal_sum(values):
    with localcontext() as context:
        context.prec = 50
        return sum(values, _ZERO)


def _float_projection(value):
    return float(value) if value is not None else 0.0


def _amsterdam_date(utc_value):
    """Convert Odoo's naive UTC datetime into the fixed business date."""
    if not utc_value:
        return False
    value = fields.Datetime.to_datetime(utc_value)
    if value.tzinfo is None:
        value = _UTC.localize(value)
    return value.astimezone(_AMSTERDAM).date()


class WdAgentPrice(models.Model):
    _name = "wd.agent.price"
    _description = "BeeSmart Agent Price Revision"
    _order = "provider, model_key, metric, valid_from desc, revision desc"

    name = fields.Char(compute="_compute_name", store=True)
    provider = fields.Selection(
        [("openai", "OpenAI"), ("hosted_ci", "Hosted CI")],
        required=True,
        index=True,
    )
    model_key = fields.Char(required=True, index=True)
    condition_key = fields.Char(required=True, default="standard", index=True)
    metric = fields.Selection(
        [
            ("input_uncached", "Uncached Input Token"),
            ("input_cached", "Cached Input Token"),
            ("cache_write", "Cache Write Input Token"),
            ("output", "Output Token"),
            ("hosted_ci_session", "Hosted CI Session"),
        ],
        required=True,
        index=True,
    )
    currency = fields.Selection([("USD", "USD")], required=True, default="USD")
    rate_usd_decimal = fields.Char(required=True)
    unit_divisor_decimal = fields.Char(required=True, default="1000000")
    unit_label = fields.Char(required=True, default="1M tokens")
    valid_from = fields.Date(required=True, index=True)
    valid_to = fields.Date(index=True)
    source_url = fields.Char(required=True)
    checked_at = fields.Datetime(required=True, default=fields.Datetime.now)
    checked_by = fields.Many2one(
        "res.users", required=True, default=lambda self: self.env.user, ondelete="restrict",
    )
    revision = fields.Integer(required=True, readonly=True, copy=False, index=True)

    _sql_constraints = [
        (
            "wd_agent_price_revision_unique",
            "unique(provider, model_key, condition_key, metric, revision)",
            "Price revision numbers must be unique for a pricing key.",
        ),
    ]

    @api.depends("provider", "model_key", "metric", "revision")
    def _compute_name(self):
        for record in self:
            record.name = "%s / %s / %s / r%s" % (
                record.provider or "",
                record.model_key or "",
                record.metric or "",
                record.revision or 0,
            )

    @api.model_create_multi
    def create(self, vals_list):
        self.env["wd.agent.access"]._check_agent_capability("pricing.manage")
        prepared = []
        for incoming in vals_list:
            values = dict(incoming)
            values.setdefault("condition_key", "standard")
            values.setdefault("currency", "USD")
            metric = values.get("metric")
            values.setdefault("unit_divisor_decimal", "1" if metric == "hosted_ci_session" else "1000000")
            values.setdefault("unit_label", "session" if metric == "hosted_ci_session" else "1M tokens")
            values["checked_at"] = fields.Datetime.now()
            values["checked_by"] = self.env.uid
            values["model_key"] = (values.get("model_key") or "").strip()
            values["condition_key"] = (values.get("condition_key") or "").strip()
            values["source_url"] = (values.get("source_url") or "").strip()
            if not values["model_key"] or not values["condition_key"] or not values["source_url"]:
                raise ValidationError(_("Model, billing condition and price source are required."))
            rate = _as_decimal(values.get("rate_usd_decimal"), _("USD rate"))
            divisor = _as_decimal(values.get("unit_divisor_decimal"), _("Unit divisor"))
            if rate < _ZERO or divisor <= _ZERO:
                raise ValidationError(_("USD rate must be nonnegative and unit divisor positive."))
            if values.get("currency", "USD") != "USD":
                raise ValidationError(_("Only USD prices are supported in this release."))
            start = fields.Date.to_date(values.get("valid_from"))
            end = fields.Date.to_date(values.get("valid_to")) if values.get("valid_to") else None
            if not start or (end and end < start):
                raise ValidationError(_("Price effective dates are invalid."))

            domain = [
                ("provider", "=", values.get("provider")),
                ("model_key", "=", values["model_key"]),
                ("condition_key", "=", values["condition_key"]),
                ("metric", "=", values.get("metric")),
            ]
            revisions = self.search(domain, order="revision desc, id desc")
            if any(fields.Date.to_date(row.valid_from) == start for row in revisions):
                raise ValidationError(_("A price revision already exists for this effective date."))
            values["revision"] = (revisions[:1].revision or 0) + 1 if revisions else 1

            values["rate_usd_decimal"] = _decimal_text(rate)
            values["unit_divisor_decimal"] = _decimal_text(divisor)
            prepared.append(values)
        return super().create(prepared)

    def write(self, vals):
        raise UserError(_("Price revisions cannot be edited. Create a new effective-dated revision."))

    def unlink(self):
        raise UserError(_("Price revisions are retained as historical calculation evidence."))

    def action_recalculate_missing_rates(self):
        self.env["wd.agent.access"]._check_agent_capability("pricing.manage")
        count = self.env["wd.agent.usage.cost.service"]._recalculate_missing_rates()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Spend Recalculation"),
                "message": _("Appended recalculation snapshots for %s Responses.") % (count or 0),
                "type": "success",
                "sticky": False,
            },
        }


class WdAgentUsageCostSnapshot(models.Model):
    _name = "wd.agent.usage.cost.snapshot"
    _description = "BeeSmart Agent Response Cost Snapshot"
    _order = "response_id, generation desc"

    response_id = fields.Many2one(
        "wd.agent.usage.response", required=True, index=True, ondelete="cascade",
    )
    run_id = fields.Char(related="response_id.run_id", store=True, index=True)
    generation = fields.Integer(required=True, index=True)
    trigger = fields.Selection(
        [("pending", "Request Started"), ("response_finalized", "Response Finalized"),
         ("missing_rate_recalculation", "Missing Rate Recalculation"),
         ("calculation_correction", "Calculation Correction")],
        required=True,
    )
    created_at = fields.Datetime(required=True, default=fields.Datetime.now, index=True)
    status = fields.Selection(
        [("pending", "Pending"), ("partial", "Partial"), ("complete", "Complete")],
        required=True,
        default="pending",
        index=True,
    )
    source_signature = fields.Char(index=True, copy=False)
    known_subtotal_usd_decimal = fields.Char(required=True, default="0")
    known_subtotal_usd = fields.Float(digits=(32, 16))
    line_ids = fields.One2many("wd.agent.usage.cost.line", "snapshot_id")

    _sql_constraints = [
        (
            "wd_agent_cost_snapshot_generation_unique",
            "unique(response_id, generation)",
            "Cost snapshot generations must be unique per Response.",
        ),
    ]

    def write(self, vals):
        raise UserError(_("Cost snapshots are immutable; append a new calculation generation."))

    def unlink(self):
        raise UserError(_("Cost snapshots are retained as historical calculation evidence."))


class WdAgentUsageCostLine(models.Model):
    _name = "wd.agent.usage.cost.line"
    _description = "BeeSmart Agent Response Cost Component"
    _order = "snapshot_id, id"

    snapshot_id = fields.Many2one(
        "wd.agent.usage.cost.snapshot", required=True, index=True, ondelete="cascade",
    )
    response_id = fields.Many2one(
        "wd.agent.usage.response", related="snapshot_id.response_id", store=True, index=True,
    )
    name = fields.Char(required=True)
    metric = fields.Selection(
        [
            ("input_uncached", "Uncached Input Token"),
            ("input_cached", "Cached Input Token"),
            ("cache_write", "Cache Write Input Token"),
            ("output", "Output Token"),
            ("hosted_ci_session", "Hosted CI Session"),
        ],
        required=True,
        index=True,
    )
    status = fields.Selection(
        [("pending_usage", "Pending Usage"), ("rate_missing", "Rate Missing"),
         ("priced", "Priced"), ("not_applicable", "Not Applicable"),
         ("duplicate_session", "Duplicate Session")],
        required=True,
        index=True,
    )
    quantity = fields.Integer()
    quantity_known = fields.Boolean(default=False)
    unit_label = fields.Char()
    price_id = fields.Many2one("wd.agent.price", index=True, ondelete="restrict")
    price_revision = fields.Integer()
    rate_usd_decimal = fields.Char()
    unit_divisor_decimal = fields.Char()
    source_url = fields.Char()
    effective_date = fields.Date()
    amount_usd_decimal = fields.Char()
    # 该字段仅用于显示投影；所有金额汇总必须以精确的 `amount_usd_decimal` 为准。
    amount_usd = fields.Float(digits=(32, 16))
    ci_session_claim_id = fields.Many2one(
        "wd.agent.usage.ci.session", index=True, ondelete="restrict", groups="base.group_system",
    )

    def write(self, vals):
        raise UserError(_("Cost lines are immutable; append a new calculation generation."))

    def unlink(self):
        raise UserError(_("Cost lines are retained as historical calculation evidence."))


class WdAgentUsageCiSession(models.Model):
    _name = "wd.agent.usage.ci.session"
    _description = "BeeSmart Agent Hosted CI Session Claim"
    _order = "id"

    provider = fields.Char(required=True, default="hosted_ci", index=True)
    container_ref_sha256 = fields.Char(required=True, index=True)
    first_response_id = fields.Many2one(
        "wd.agent.usage.response", required=True, index=True, ondelete="cascade",
    )

    _sql_constraints = [
        (
            "wd_agent_ci_session_unique",
            "unique(provider, container_ref_sha256)",
            "A Hosted CI container reference can be charged only once.",
        ),
    ]


class WdAgentUsageCostService(models.AbstractModel):
    _name = "wd.agent.usage.cost.service"
    _description = "BeeSmart Agent Usage cost calculator"

    @api.model
    def _create_pending(self, response):
        if response.latest_cost_snapshot_id:
            return response.latest_cost_snapshot_id.id
        return self._create_snapshot(response, "pending", None, [], _ZERO, "pending")

    @api.model
    def _record_finalized(self, response):
        signature = self._usage_signature(response)
        latest = response.latest_cost_snapshot_id
        if latest and latest.source_signature == signature:
            return latest.id
        lines = self._calculate_lines(response)
        statuses = {line["status"] for line in lines}
        incomplete = bool(statuses & {"pending_usage", "rate_missing"})
        status = "partial" if incomplete else "complete"
        subtotal = _decimal_sum(
            (_as_decimal(line.get("amount_usd_decimal") or "0", _("Cost amount"))
             for line in lines if line.get("amount_usd_decimal") is not None),
        )
        return self._create_snapshot(response, "response_finalized", signature, lines, subtotal, status)

    @api.model
    def _recalculate_missing_rates(self):
        self.env["wd.agent.access"]._check_agent_capability("pricing.manage")

        def recalculate(env):
            service = env["wd.agent.usage.cost.service"]
            lines = env["wd.agent.usage.cost.line"].search([("status", "=", "rate_missing")])
            response_ids = lines.mapped("snapshot_id.response_id").ids
            responses = env["wd.agent.usage.response"].browse(response_ids).exists()
            recalculated = 0
            for response in responses:
                latest = response.latest_cost_snapshot_id
                if not latest or not latest.line_ids.filtered(lambda row: row.status == "rate_missing"):
                    continue
                previous_missing_count = len(latest.line_ids.filtered(
                    lambda row: row.status == "rate_missing"
                ))
                signature = service._usage_signature(response)
                lines_data = service._calculate_lines(response)
                next_missing_count = sum(line["status"] == "rate_missing" for line in lines_data)
                if next_missing_count >= previous_missing_count:
                    continue
                statuses = {line["status"] for line in lines_data}
                status = "partial" if statuses & {"pending_usage", "rate_missing"} else "complete"
                subtotal = _decimal_sum(
                    (_as_decimal(line.get("amount_usd_decimal") or "0", _("Cost amount"))
                     for line in lines_data if line.get("amount_usd_decimal") is not None),
                )
                service._create_snapshot(
                    response, "missing_rate_recalculation", signature, lines_data, subtotal, status,
                )
                recalculated += 1
                env["wd.agent.usage.ledger"]._refresh_run_aggregates(
                    env, response.run_record_id, alert_response=response,
                )
            return recalculated

        return self.env["wd.agent.usage.ledger"]._write_independently(
            "recalculate_missing_costs", "pricing", recalculate,
        )

    @api.model
    def _refresh_run_summary(self, run):
        responses = self.env["wd.agent.usage.response"].search([
            ("run_record_id", "=", run.id),
        ])
        snapshots = responses.mapped("latest_cost_snapshot_id")
        if not snapshots:
            run.write({
                "cost_status": "pending",
                "cost_known_subtotal_usd_decimal": "0",
                "cost_known_subtotal_usd": 0.0,
            })
            return
        subtotal = _decimal_sum(
            (_as_decimal(snapshot.known_subtotal_usd_decimal or "0", _("Known subtotal"))
             for snapshot in snapshots),
        )
        statuses = set(snapshots.mapped("status"))
        if statuses == {"complete"}:
            status = "complete"
        elif statuses == {"pending"}:
            status = "pending"
        else:
            status = "partial"
        run.write({
            "cost_status": status,
            "cost_known_subtotal_usd_decimal": _decimal_text(subtotal),
            "cost_known_subtotal_usd": _float_projection(subtotal),
        })

    @api.model
    def _create_snapshot(self, response, trigger, signature, lines, subtotal, status):
        latest = response.latest_cost_snapshot_id
        generation = (latest.generation or 0) + 1 if latest else 1
        snapshot = self.env["wd.agent.usage.cost.snapshot"].create({
            "response_id": response.id,
            "generation": generation,
            "trigger": trigger,
            "source_signature": signature or False,
            "status": status,
            "known_subtotal_usd_decimal": _decimal_text(subtotal),
            "known_subtotal_usd": _float_projection(subtotal),
        })
        for line in lines:
            line["snapshot_id"] = snapshot.id
            self.env["wd.agent.usage.cost.line"].create(line)
        response.latest_cost_snapshot_id = snapshot
        return snapshot.id

    @api.model
    def _usage_signature(self, response):
        run = response.run_record_id
        values = {
            "model": response.model_id or response.requested_model or "",
            "response_status": response.response_status,
            "timestamp": fields.Datetime.to_string(
                response.response_received_at or response.request_started_at
            ),
            "usage_received": response.usage_received,
            "input": [response.input_tokens, response.input_tokens_known],
            "cached": [response.cached_input_tokens, response.cached_input_tokens_known],
            "cache_write": [response.cache_write_input_tokens,
                            response.cache_write_input_tokens_known],
            "output": [response.output_tokens, response.output_tokens_known],
            "ci_calls": [response.hosted_ci_call_count, response.hosted_ci_call_count_known],
            "ci_refs": response.hosted_ci_container_refs_json or "",
            "ci_enabled": run.hosted_ci_enabled,
        }
        encoded = json.dumps(values, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @api.model
    def _calculate_lines(self, response):
        run = response.run_record_id
        model_key = response.model_id or response.requested_model
        usage_date = _amsterdam_date(response.response_received_at or response.request_started_at)
        lines = []

        input_known = response.input_tokens_known
        cached_known = response.cached_input_tokens_known
        cache_write_known = response.cache_write_input_tokens_known
        if input_known and cached_known and cache_write_known:
            cached = response.cached_input_tokens
            cache_write = response.cache_write_input_tokens
            if cached + cache_write <= response.input_tokens:
                uncached = response.input_tokens - cached - cache_write
                lines.append(self._priced_line(
                    response, "input_uncached", uncached, True, "tokens", model_key, usage_date,
                ))
                lines.append(self._priced_line(
                    response, "input_cached", cached, True, "tokens", model_key, usage_date,
                ))
                lines.append(self._priced_line(
                    response, "cache_write", cache_write, True, "tokens", model_key, usage_date,
                ))
            else:
        # Provider 返回的输入用量拆分不一致，不能将同一输入重复计费。
                lines.extend([
                    self._pending_line("input_uncached", "Uncached Input Tokens"),
                    self._pending_line("input_cached", "Cached Input Tokens"),
                    self._pending_line("cache_write", "Cache Write Input Tokens"),
                ])
        else:
        # Input 总量同时包含缓存读写。若缺少任一缓存拆分值，无法可靠推导普通输入，
        # 以免重复计费。
            lines.append(self._pending_line("input_uncached", "Uncached Input Tokens"))
            if cached_known:
                lines.append(self._priced_line(
                    response, "input_cached", response.cached_input_tokens, True, "tokens",
                    model_key, usage_date,
                ))
            else:
                lines.append(self._pending_line("input_cached", "Cached Input Tokens"))
            if cache_write_known:
                lines.append(self._priced_line(
                    response, "cache_write", response.cache_write_input_tokens, True, "tokens",
                    model_key, usage_date,
                ))
            else:
                lines.append(self._pending_line("cache_write", "Cache Write Input Tokens"))

        if response.output_tokens_known:
            lines.append(self._priced_line(
                response, "output", response.output_tokens, True, "tokens", model_key, usage_date,
            ))
        else:
            lines.append(self._pending_line("output", "Output Tokens"))

        refs = []
        try:
            refs = json.loads(response.hosted_ci_container_refs_json or "[]")
        except (TypeError, ValueError):
            refs = []
        refs = list(dict.fromkeys(str(ref) for ref in refs if ref))
        if refs:
            for ref in refs:
                lines.append(self._ci_session_line(response, ref, usage_date))
        elif not run.hosted_ci_enabled or (
            response.hosted_ci_call_count_known and response.hosted_ci_call_count == 0
        ):
            lines.append({
                "name": "Hosted CI Session", "metric": "hosted_ci_session",
                "status": "not_applicable", "quantity": 0, "quantity_known": True,
                "amount_usd_decimal": "0", "amount_usd": 0.0,
            })
        else:
        # 未观测到容器的调用不能推定为可计费的会话。
            lines.append(self._pending_line("hosted_ci_session", "Hosted CI Session"))
        return lines

    @api.model
    def _pending_line(self, metric, label):
        return {
            "name": label, "metric": metric, "status": "pending_usage",
            "quantity_known": False,
        }

    @api.model
    def _priced_line(self, response, metric, quantity, quantity_known, unit_label,
                     model_key, usage_date, provider="openai"):
        label = dict(self.env["wd.agent.usage.cost.line"]._fields["metric"].selection).get(metric, metric)
        values = {
            "name": label,
            "metric": metric,
            "quantity": quantity or 0,
            "quantity_known": bool(quantity_known),
            "unit_label": unit_label,
        }
        if not quantity:
            values.update({"status": "not_applicable", "amount_usd_decimal": "0", "amount_usd": 0.0})
            return values
        price = self._find_price(provider, model_key, metric, "standard", usage_date)
        if not price:
            values["status"] = "rate_missing"
            return values
        rate = _as_decimal(price.rate_usd_decimal, _("USD rate"))
        divisor = _as_decimal(price.unit_divisor_decimal, _("Unit divisor"))
        with localcontext() as context:
            context.prec = 50
            amount = Decimal(int(quantity)) * rate / divisor
        values.update({
            "status": "priced",
            "price_id": price.id,
            "price_revision": price.revision,
            "rate_usd_decimal": price.rate_usd_decimal,
            "unit_divisor_decimal": price.unit_divisor_decimal,
            "unit_label": price.unit_label,
            "source_url": price.source_url,
            "effective_date": usage_date,
            "amount_usd_decimal": _decimal_text(amount),
            "amount_usd": _float_projection(amount),
        })
        return values

    @api.model
    def _find_price(self, provider, model_key, metric, condition, usage_date):
        if not model_key or not usage_date:
            return self.env["wd.agent.price"].browse()
        price = self.env["wd.agent.price"].search([
            ("provider", "=", provider),
            ("model_key", "=", model_key),
            ("metric", "=", metric),
            ("condition_key", "=", condition),
            ("valid_from", "<=", fields.Date.to_string(usage_date)),
        ], order="valid_from desc, revision desc, id desc", limit=1)
        if price and price.valid_to and fields.Date.to_date(price.valid_to) < usage_date:
            return self.env["wd.agent.price"].browse()
        return price

    @api.model
    def _ci_session_line(self, response, container_ref, usage_date):
        digest = hashlib.sha256(container_ref.encode("utf-8")).hexdigest()
        claims = self.env["wd.agent.usage.ci.session"]
        claim = claims.search([
            ("provider", "=", "hosted_ci"), ("container_ref_sha256", "=", digest),
        ], limit=1)
        if not claim:
            try:
                with self.env.cr.savepoint():
                    claim = claims.create({
                        "provider": "hosted_ci",
                        "container_ref_sha256": digest,
                        "first_response_id": response.id,
                    })
            except Exception:
        # 并发 Response 可能已认领同一容器。唯一索引是幂等边界；
        # 回滚后重新读取最终获胜的归属记录。
                claim = claims.search([
                    ("provider", "=", "hosted_ci"),
                    ("container_ref_sha256", "=", digest),
                ], limit=1)
                if not claim:
                    raise
        if claim.first_response_id != response:
            return {
                "name": "Hosted CI Session (duplicate)",
                "metric": "hosted_ci_session",
                "status": "duplicate_session",
                "quantity": 0,
                "quantity_known": True,
                "amount_usd_decimal": "0",
                "amount_usd": 0.0,
                "ci_session_claim_id": claim.id,
            }
        values = self._priced_line(
            response, "hosted_ci_session", 1, True, "session", "hosted-ci", usage_date,
            provider="hosted_ci",
        )
        values["ci_session_claim_id"] = claim.id
        return values
