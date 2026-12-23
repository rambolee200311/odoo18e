"""Durable, transaction-independent usage facts for Agent Runtime runs."""

import json
import logging

from odoo import SUPERUSER_ID, api, fields, models
from odoo.modules.registry import Registry

from .runtime_logging import log_runtime_event


_logger = logging.getLogger(__name__)


class WdAgentUsageRun(models.Model):
    _name = "wd.agent.usage.run"
    _description = "BeeSmart Agent Usage Run"
    _order = "started_at desc, id desc"

    run_id = fields.Char(required=True, index=True, copy=False)
    user_id = fields.Many2one("res.users", required=True, index=True, ondelete="restrict")
    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="restrict")
    # Thread 与 Message 是逻辑引用，刻意不建立外键以保留独立账本生命周期。
    thread_id = fields.Integer(required=True, index=True, copy=False)
    message_id = fields.Integer(required=True, index=True, copy=False)
    task_kind = fields.Selection(
        [("conversation", "Conversation"), ("create_skill", "Create Skill")],
        required=True,
        default="conversation",
        index=True,
    )
    configured_model = fields.Char(index=True)
    model_id = fields.Char(index=True)
    started_at = fields.Datetime(required=True, default=fields.Datetime.now, index=True)
    ended_at = fields.Datetime()
    elapsed_ms = fields.Integer()
    elapsed_ms_known = fields.Boolean(default=False)
    task_status = fields.Selection(
        [
            ("running", "Running"),
            ("completed", "Completed"),
            ("incomplete", "Incomplete"),
            ("failed", "Failed"),
            ("interrupted", "Interrupted"),
            ("unknown", "Unknown"),
        ],
        required=True,
        default="running",
        index=True,
    )
    usage_status = fields.Selection(
        [
            ("complete", "Complete"),
            ("partial", "Partial"),
            ("pending_verification", "Pending Verification"),
            ("unavailable", "Unavailable"),
        ],
        required=True,
        default="pending_verification",
        index=True,
    )
    response_count = fields.Integer(default=0)
    input_tokens = fields.Integer()
    input_tokens_known = fields.Boolean(default=False)
    input_tokens_complete = fields.Boolean(default=False)
    cached_input_tokens = fields.Integer()
    cached_input_tokens_known = fields.Boolean(default=False)
    cached_input_tokens_complete = fields.Boolean(default=False)
    output_tokens = fields.Integer()
    output_tokens_known = fields.Boolean(default=False)
    output_tokens_complete = fields.Boolean(default=False)
    reasoning_tokens = fields.Integer()
    reasoning_tokens_known = fields.Boolean(default=False)
    reasoning_tokens_complete = fields.Boolean(default=False)
    total_tokens = fields.Integer()
    total_tokens_known = fields.Boolean(default=False)
    total_tokens_complete = fields.Boolean(default=False)
    cache_write_input_tokens = fields.Integer()
    cache_write_input_tokens_known = fields.Boolean(default=False)
    cache_write_input_tokens_complete = fields.Boolean(default=False)
    function_call_count = fields.Integer()
    function_call_count_known = fields.Boolean(default=False)
    function_call_count_complete = fields.Boolean(default=False)
    function_call_elapsed_ms = fields.Integer()
    function_call_elapsed_known = fields.Boolean(default=False)
    function_call_elapsed_complete = fields.Boolean(default=False)
    hosted_ci_enabled = fields.Boolean(default=False)
    hosted_ci_call_count = fields.Integer()
    hosted_ci_call_count_known = fields.Boolean(default=False)
    hosted_ci_call_count_complete = fields.Boolean(default=False)
    hosted_ci_session_count = fields.Integer()
    hosted_ci_session_count_known = fields.Boolean(default=False)
    hosted_ci_session_count_complete = fields.Boolean(default=False)
    knowledge_manifest_sha256 = fields.Char(index=True, copy=False)
    response_ids = fields.One2many("wd.agent.usage.response", "run_record_id", readonly=True)
    last_known_event = fields.Char(copy=False)
    last_known_event_at = fields.Datetime(copy=False)
    cost_status = fields.Selection(
        [("pending", "Pending"), ("partial", "Partial"), ("complete", "Complete")],
        required=True,
        default="pending",
        index=True,
    )
    cost_known_subtotal_usd_decimal = fields.Char(default="0")
    # 此字段仅用于显示和查询；精确十进制字符串仍是权威金额来源。
    cost_known_subtotal_usd = fields.Float(digits=(32, 16))

    _sql_constraints = [
        ("usage_run_id_unique", "unique(run_id)", "Usage Run IDs must be unique."),
    ]


class WdAgentUsageResponse(models.Model):
    _name = "wd.agent.usage.response"
    _description = "BeeSmart Agent Usage Response"
    _order = "request_started_at, request_seq"

    run_record_id = fields.Many2one(
        "wd.agent.usage.run", required=True, index=True, ondelete="cascade",
    )
    run_id = fields.Char(required=True, index=True, copy=False)
    request_seq = fields.Integer(required=True, index=True)
    request_started_at = fields.Datetime(required=True, default=fields.Datetime.now, index=True)
    response_received_at = fields.Datetime()
    elapsed_ms = fields.Integer()
    elapsed_ms_known = fields.Boolean(default=False)
    requested_model = fields.Char(index=True)
    model_id = fields.Char(index=True)
    response_id = fields.Char(index=True, copy=False)
    response_status = fields.Selection(
        [
            ("pending", "Pending"),
            ("pending_verification", "Pending Verification"),
            ("completed", "Completed"),
            ("incomplete", "Incomplete"),
            ("failed", "Failed"),
        ],
        required=True,
        default="pending",
        index=True,
    )
    incomplete_reason = fields.Char()
    usage_received = fields.Boolean(default=False, index=True)
    input_tokens = fields.Integer()
    input_tokens_known = fields.Boolean(default=False)
    cached_input_tokens = fields.Integer()
    cached_input_tokens_known = fields.Boolean(default=False)
    cache_write_input_tokens = fields.Integer()
    cache_write_input_tokens_known = fields.Boolean(default=False)
    output_tokens = fields.Integer()
    output_tokens_known = fields.Boolean(default=False)
    reasoning_tokens = fields.Integer()
    reasoning_tokens_known = fields.Boolean(default=False)
    total_tokens = fields.Integer()
    total_tokens_known = fields.Boolean(default=False)
    function_call_count = fields.Integer()
    function_call_count_known = fields.Boolean(default=False)
    function_call_elapsed_ms = fields.Integer()
    function_call_elapsed_known = fields.Boolean(default=False)
    function_elapsed_complete = fields.Boolean(default=False)
    hosted_ci_call_count = fields.Integer()
    hosted_ci_call_count_known = fields.Boolean(default=False)
    # Provider 实际返回时记录为不透明容器引用的 JSON 数组。
    hosted_ci_container_refs_json = fields.Text()
    hosted_ci_session_count_known = fields.Boolean(default=False)
    latest_cost_snapshot_id = fields.Many2one(
        "wd.agent.usage.cost.snapshot", index=True, copy=False, ondelete="set null",
    )

    _sql_constraints = [
        (
            "usage_response_run_seq_unique",
            "unique(run_id, request_seq)",
            "A Usage Run can only contain one row per Responses request sequence.",
        ),
    ]


class WdAgentUsageLedger(models.AbstractModel):
    _name = "wd.agent.usage.ledger"
    _description = "BeeSmart Agent transaction-independent Usage writer"

    @api.model
    def _write_independently(self, operation, run_id, callback):
        """Commit one ledger transition on a separate cursor; never touch the task cursor."""
        try:
            with Registry(self.env.cr.dbname).cursor() as ledger_cr:
                ledger_env = api.Environment(ledger_cr, SUPERUSER_ID, {})
                result = callback(ledger_env)
                ledger_cr.commit()
                return result
        except Exception as exc:
            log_runtime_event(_logger, {
                "event": "usage_ledger_write_failed",
                "operation": operation,
                "run_id": run_id,
                "exception_type": type(exc).__name__,
            })
            return False

    @api.model
    def start_run(self, *, run_id, user_id, company_id, thread_id, message_id, task_kind):
        def write(env):
            runs = env["wd.agent.usage.run"]
            existing = runs.search([("run_id", "=", run_id)], limit=1)
            if existing:
                return existing.id
            run = runs.create({
                "run_id": run_id,
                "user_id": user_id,
                "company_id": company_id,
                "thread_id": thread_id,
                "message_id": message_id,
                "task_kind": task_kind,
                "task_status": "running",
                "usage_status": "pending_verification",
                "last_known_event": "task_started",
                "last_known_event_at": fields.Datetime.now(),
            })
            return run.id

        return self._write_independently("start_run", run_id, write)

    @api.model
    def update_run_metadata(self, run_id, *, configured_model=None, manifest_sha256=None,
                            hosted_ci_enabled=None, event=None):
        def write(env):
            run = env["wd.agent.usage.run"].search([("run_id", "=", run_id)], limit=1)
            if not run:
                raise LookupError("Usage Run is unavailable.")
            values = {}
            if configured_model is not None:
                values["configured_model"] = configured_model
            if manifest_sha256 is not None:
                values["knowledge_manifest_sha256"] = manifest_sha256
            if hosted_ci_enabled is not None:
                values["hosted_ci_enabled"] = bool(hosted_ci_enabled)
            if event:
                values.update({
                    "last_known_event": event,
                    "last_known_event_at": fields.Datetime.now(),
                })
            if values:
                run.write(values)
            self._refresh_run_aggregates(env, run)
            return True

        return self._write_independently("update_run_metadata", run_id, write)

    @api.model
    def start_response(self, run_id, request_seq, requested_model):
        def write(env):
            run = env["wd.agent.usage.run"].search([("run_id", "=", run_id)], limit=1)
            if not run:
                raise LookupError("Usage Run is unavailable.")
            responses = env["wd.agent.usage.response"]
            response = responses.search([
                ("run_record_id", "=", run.id), ("request_seq", "=", request_seq),
            ], limit=1)
            if not response:
                response = responses.create({
                    "run_record_id": run.id,
                    "run_id": run_id,
                    "request_seq": request_seq,
                    "requested_model": requested_model,
                    "response_status": "pending",
                })
                run.write({
                    "last_known_event": "responses_request_started",
                    "last_known_event_at": fields.Datetime.now(),
                })
                self._nonblocking_cost_operation(
                    env, "create_pending_cost_snapshot",
                    lambda: env["wd.agent.usage.cost.service"]._create_pending(response),
                    run_id,
                )
            self._refresh_run_aggregates(env, run)
            return response.id

        return self._write_independently("start_response", run_id, write)

    @api.model
    def finish_response(self, run_id, request_seq, *, response_status, response_id=None,
                        actual_model=None, elapsed_ms=None, usage_details=None,
                        incomplete_reason=None, function_call_count=None,
                        function_call_elapsed_ms=None, function_elapsed_complete=False,
                        hosted_ci_call_count=None, hosted_ci_container_refs=None, event=None):
        usage_details = usage_details or {}

        def write(env):
            run = env["wd.agent.usage.run"].search([("run_id", "=", run_id)], limit=1)
            if not run:
                raise LookupError("Usage Run is unavailable.")
            response = env["wd.agent.usage.response"].search([
                ("run_record_id", "=", run.id), ("request_seq", "=", request_seq),
            ], limit=1)
            if not response:
                raise LookupError("Pending Usage Response is unavailable.")
            if (response.response_status in {"completed", "incomplete", "failed"}
                    and response.response_status != response_status):
                # 重复回调不得覆盖已经观测到的 Provider 终态结果。
                return True
            values = {
                "response_status": response_status,
                "usage_received": bool(usage_details.get("usage_received")),
                "function_elapsed_complete": bool(function_elapsed_complete),
            }
            if response_status in {"completed", "incomplete"} or response_id:
                values["response_received_at"] = fields.Datetime.now()
            if response_id is not None:
                values["response_id"] = response_id
            if actual_model is not None:
                values["model_id"] = actual_model
                run.model_id = actual_model
            elapsed_value = self._nullable_nonnegative_int(elapsed_ms)
            values["elapsed_ms"] = elapsed_value or 0
            values["elapsed_ms_known"] = elapsed_value is not None
            if incomplete_reason is not None:
                values["incomplete_reason"] = str(incomplete_reason)[:255]
            metric_fields = (
                "input_tokens", "cached_input_tokens", "cache_write_input_tokens",
                "output_tokens", "reasoning_tokens", "total_tokens",
            )
            for key in metric_fields:
                normalized = self._nullable_nonnegative_int(usage_details.get(key))
                values[key] = normalized or 0
                values[f"{key}_known"] = normalized is not None
            function_count = self._nullable_nonnegative_int(function_call_count)
            values["function_call_count"] = function_count or 0
            values["function_call_count_known"] = function_count is not None
            function_elapsed = self._nullable_nonnegative_int(function_call_elapsed_ms)
            values["function_call_elapsed_ms"] = function_elapsed or 0
            values["function_call_elapsed_known"] = function_elapsed is not None
            if hosted_ci_container_refs is None:
                values["hosted_ci_container_refs_json"] = False
                values["hosted_ci_session_count_known"] = False
            else:
                normalized_refs = list(dict.fromkeys(
                    str(item) for item in hosted_ci_container_refs if item
                ))
                values["hosted_ci_container_refs_json"] = json.dumps(
                    normalized_refs,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                values["hosted_ci_session_count_known"] = True
            ci_call_count = self._nullable_nonnegative_int(hosted_ci_call_count)
            values["hosted_ci_call_count"] = ci_call_count or 0
            values["hosted_ci_call_count_known"] = ci_call_count is not None
            response.write(values)
            self._nonblocking_cost_operation(
                env, "price_finalized_response",
                lambda: env["wd.agent.usage.cost.service"]._record_finalized(response),
                run_id,
            )
            run.write({
                "last_known_event": event or f"responses_request_{response_status}",
                "last_known_event_at": fields.Datetime.now(),
            })
            self._refresh_run_aggregates(env, run, alert_response=response)
            return True

        return self._write_independently("finish_response", run_id, write)

    @api.model
    def record_function_elapsed(self, run_id, request_seq, elapsed_ms, *, complete=False):
        def write(env):
            run = env["wd.agent.usage.run"].search([("run_id", "=", run_id)], limit=1)
            if not run:
                raise LookupError("Usage Run is unavailable.")
            response = env["wd.agent.usage.response"].search([
                ("run_record_id", "=", run.id), ("request_seq", "=", request_seq),
            ], limit=1)
            if not response:
                raise LookupError("Usage Response is unavailable.")
            response.write({
                "function_call_elapsed_ms": self._nullable_nonnegative_int(elapsed_ms) or 0,
                "function_call_elapsed_known": self._nullable_nonnegative_int(elapsed_ms) is not None,
                "function_elapsed_complete": bool(complete)
                and self._nullable_nonnegative_int(elapsed_ms) is not None,
            })
            run.write({
                "last_known_event": "function_calls_completed" if complete else "function_call_observed",
                "last_known_event_at": fields.Datetime.now(),
            })
            self._refresh_run_aggregates(env, run)
            return True

        return self._write_independently("record_function_elapsed", run_id, write)

    @api.model
    def finish_run(self, run_id, task_status, elapsed_ms, *, event=None):
        def write(env):
            run = env["wd.agent.usage.run"].search([("run_id", "=", run_id)], limit=1)
            if not run:
                raise LookupError("Usage Run is unavailable.")
            if run.task_status != "running" and run.task_status != task_status:
                return True
            normalized_elapsed = self._nullable_nonnegative_int(elapsed_ms)
            run.write({
                "task_status": task_status,
                "ended_at": fields.Datetime.now(),
                "elapsed_ms": normalized_elapsed or 0,
                "elapsed_ms_known": normalized_elapsed is not None,
                "last_known_event": event or f"task_{task_status}",
                "last_known_event_at": fields.Datetime.now(),
            })
            self._refresh_run_aggregates(env, run)
            return True

        return self._write_independently("finish_run", run_id, write)

    @api.model
    def _nullable_nonnegative_int(self, value):
        if isinstance(value, bool):
            return None
        try:
            number = int(value) if value is not None else None
        except (TypeError, ValueError, OverflowError):
            return None
        return number if number is None or number >= 0 else None

    @api.model
    def _refresh_run_aggregates(self, env, run, alert_response=None):
        responses = env["wd.agent.usage.response"].search(
            [("run_record_id", "=", run.id)], order="request_seq, id",
        )
        values = {"response_count": len(responses)}
        token_fields = (
            "input_tokens", "cached_input_tokens", "cache_write_input_tokens",
            "output_tokens", "reasoning_tokens", "total_tokens",
        )
        for field_name in token_fields:
            known_rows = [row for row in responses if getattr(row, f"{field_name}_known")]
            values[field_name] = sum(getattr(row, field_name) for row in known_rows)
            values[f"{field_name}_known"] = bool(known_rows)
            values[f"{field_name}_complete"] = (
                bool(responses) and len(known_rows) == len(responses)
            )

        terminal_rows = [
            row for row in responses
            if row.response_status not in {"pending", "pending_verification"}
        ]
        known_function_rows = [row for row in responses if row.function_call_count_known]
        function_counts_complete = bool(responses) and len(terminal_rows) == len(responses) and all(
            row.function_call_count_known for row in terminal_rows
        )
        values["function_call_count"] = sum(row.function_call_count for row in known_function_rows)
        values["function_call_count_known"] = (
            bool(known_function_rows) or (not responses and run.task_status != "running")
        )
        values["function_call_count_complete"] = (
            function_counts_complete or (not responses and run.task_status != "running")
        )

        known_function_duration_rows = [row for row in responses if row.function_call_elapsed_known]
        function_durations_complete = bool(responses) and len(terminal_rows) == len(responses) and all(
            row.function_elapsed_complete for row in terminal_rows
        )
        values["function_call_elapsed_ms"] = sum(
            row.function_call_elapsed_ms for row in known_function_duration_rows
        )
        values["function_call_elapsed_known"] = (
            bool(known_function_duration_rows) or (not responses and run.task_status != "running")
        )
        values["function_call_elapsed_complete"] = (
            function_durations_complete or (not responses and run.task_status != "running")
        )

        pending = any(row.response_status in {"pending", "pending_verification"} for row in responses)
        known_usage_rows = [row for row in responses if row.usage_received]
        primary_metrics_complete = bool(responses) and all(
            row.usage_received and row.input_tokens_known and row.output_tokens_known
            and row.cached_input_tokens_known for row in responses
        )
        known_token_metric = any(
            getattr(row, f"{name}_known")
            for row in known_usage_rows
            for name in ("input_tokens", "cached_input_tokens", "output_tokens")
        )
        if pending or (not responses and run.task_status == "running"):
            usage_status = "pending_verification"
        elif not responses or not known_usage_rows or not known_token_metric:
            usage_status = "unavailable"
        elif primary_metrics_complete:
            usage_status = "complete"
        else:
            usage_status = "partial"
        values["usage_status"] = usage_status

        if not run.hosted_ci_enabled:
            values["hosted_ci_call_count"] = 0
            values["hosted_ci_call_count_known"] = True
            values["hosted_ci_call_count_complete"] = True
            values["hosted_ci_session_count"] = 0
            values["hosted_ci_session_count_known"] = True
            values["hosted_ci_session_count_complete"] = True
        else:
            ci_rows = terminal_rows
            ci_facts_complete = bool(responses) and len(ci_rows) == len(responses) and all(
                row.hosted_ci_call_count_known
                for row in ci_rows
            )
            known_ci_rows = [row for row in responses if row.hosted_ci_call_count_known]
            values["hosted_ci_call_count"] = sum(row.hosted_ci_call_count for row in known_ci_rows)
            values["hosted_ci_call_count_known"] = bool(known_ci_rows)
            values["hosted_ci_call_count_complete"] = ci_facts_complete
            if ci_facts_complete:
                unknown_session_ref = any(
                    row.hosted_ci_call_count and not row.hosted_ci_session_count_known
                    for row in ci_rows
                )
                if unknown_session_ref:
                    values["hosted_ci_session_count"] = 0
                    values["hosted_ci_session_count_known"] = False
                else:
                    refs = set()
                    for row in ci_rows:
                        if not row.hosted_ci_container_refs_json:
                            continue
                        try:
                            refs.update(json.loads(row.hosted_ci_container_refs_json))
                        except (TypeError, ValueError):
                            unknown_session_ref = True
                    values["hosted_ci_session_count"] = len(refs) if not unknown_session_ref else 0
                    values["hosted_ci_session_count_known"] = not unknown_session_ref
                values["hosted_ci_session_count_complete"] = (
                    not unknown_session_ref and len(ci_rows) == len(responses)
                )
            else:
                values["hosted_ci_session_count"] = 0
                values["hosted_ci_session_count_known"] = False
                values["hosted_ci_session_count_complete"] = False
        run.write(values)
        self._nonblocking_cost_operation(
            env, "refresh_run_cost_summary",
            lambda: env["wd.agent.usage.cost.service"]._refresh_run_summary(run),
            run.run_id,
        )
        if alert_response:
            self._nonblocking_cost_operation(
                env, "evaluate_monthly_budget_alerts",
                lambda: env["wd.agent.budget"]._evaluate_alerts_for_response(alert_response),
                run.run_id,
            )

    @api.model
    def _nonblocking_cost_operation(self, env, operation, callback, run_id):
        """Cost persistence is supplementary; keep final Usage facts durable on failure."""
        try:
            with env.cr.savepoint():
                callback()
        except Exception as exc:
            log_runtime_event(_logger, {
                "event": "usage_cost_write_failed",
                "operation": operation,
                "run_id": run_id,
                "exception_type": type(exc).__name__,
            })

