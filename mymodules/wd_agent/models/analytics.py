"""Server-side, permission-scoped Analytics aggregation for the OWL workbench."""

import json
from collections import defaultdict
from datetime import datetime, time
from decimal import Decimal, localcontext

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.osv import expression

from .budget import _amsterdam_today, _month_start
from .pricing import _AMSTERDAM, _UTC, _as_decimal, _decimal_text


_ZERO = Decimal("0")
_METRICS = {
    "spend", "responses", "input_tokens", "cached_input_tokens", "output_tokens",
    "function_calls", "hosted_ci_sessions", "active_users",
}
_GROUPS = {"day", "model", "user", "status", "skill"}


def _date_value(value, label):
    try:
        result = fields.Date.to_date(value)
    except (TypeError, ValueError):
        result = None
    if not result:
        raise ValidationError(_("Invalid %(label)s date.", label=label))
    return result


def _utc_bounds(date_from, date_to):
    local_start = _AMSTERDAM.localize(datetime.combine(date_from, time.min), is_dst=None)
    local_end = _AMSTERDAM.localize(datetime.combine(date_to, time.min), is_dst=None)
    return (
        local_start.astimezone(_UTC).replace(tzinfo=None),
        local_end.astimezone(_UTC).replace(tzinfo=None),
    )


def _response_date(response):
    timestamp = response.response_received_at or response.request_started_at
    return _local_date(timestamp)


def _local_date(timestamp):
    if not timestamp:
        return False
    if timestamp.tzinfo is None:
        timestamp = _UTC.localize(timestamp)
    return timestamp.astimezone(_AMSTERDAM).date()


def _number_sum(values):
    with localcontext() as context:
        context.prec = 50
        return sum(values, _ZERO)


class WdAgentAnalyticsService(models.AbstractModel):
    _name = "wd.agent.analytics.service"
    _description = "BeeSmart Agent Analytics aggregation service"

    @api.model
    def get_dashboard_data(self, raw_filters=None):
        self._check_internal_user()
        filters = self._normalize_filters(raw_filters or {})
        is_admin = self.env["wd.agent.access"]._has_agent_capability("analytics.view_all")
        run_model = self.env["wd.agent.usage.run"]
        run_model.check_access_rights("read")

        base_domain = self._run_base_domain(filters, is_admin)
        all_runs = run_model.search(base_domain, order="started_at desc, id desc")
        manifest_map = self._manifest_items_by_run(all_runs)
        if filters["skill_id"] or filters["skill_version_id"]:
            selected_run_ids = [
                run.id for run in all_runs
                if self._manifest_matches(
                    manifest_map.get(run.id, []),
                    filters["skill_id"], filters["skill_version_id"],
                )
            ]
            all_runs = run_model.browse(selected_run_ids)

        period_start = filters["date_from"]
        period_end = filters["date_to"]
        runs_in_window = all_runs.filtered(lambda run: self._date_in_range(run.started_at, period_start, period_end))
        selected_run_ids = all_runs.ids
        response_domain = [("run_record_id", "in", selected_run_ids)] if selected_run_ids else [("id", "=", 0)]
        if filters["model_id"]:
            response_domain = expression.AND([response_domain, [
                "|", ("model_id", "=", filters["model_id"]),
                ("requested_model", "=", filters["model_id"]),
            ]])
        response_model = self.env["wd.agent.usage.response"]
        response_model.check_access_rights("read")
        responses = response_model.search(response_domain, order="request_started_at, request_seq")
        responses = responses.filtered(
            lambda row: self._date_in_range(_response_date(row), period_start, period_end)
        )

        data = self._aggregate(runs_in_window, responses, manifest_map, filters, is_admin)
        data["filters"] = {
            "date_from": fields.Date.to_string(period_start),
            "date_to": fields.Date.to_string(period_end),
            "model_id": filters["model_id"],
            "user_id": filters["user_id"] or False,
            "thread_id": filters["thread_id"] or False,
            "run_id": filters["run_id"] or False,
            "task_status": filters["task_status"],
            "skill_id": filters["skill_id"] or False,
            "skill_version_id": filters["skill_version_id"] or False,
            "group_by": filters["group_by"],
            "metric": filters["metric"],
        }
        data["options"] = self._filter_options(all_runs, manifest_map, is_admin)
        data["is_admin"] = is_admin
        data["scope_label"] = _("All users") if is_admin and not filters["user_id"] else _("My data")
        data["budget"] = self._budget_summary(filters, is_admin)
        return data

    @api.model
    def _check_internal_user(self):
        self.env["wd.agent.access"]._check_agent_capability("analytics.view_self")

    @api.model
    def _normalize_filters(self, raw):
        if not isinstance(raw, dict):
            raise ValidationError(_("Analytics filters must be an object."))
        today = _amsterdam_today()
        default_start = _month_start()
        date_from = _date_value(raw.get("date_from") or default_start, _("start"))
        date_to = _date_value(raw.get("date_to") or today, _("end"))
        if date_from > date_to:
            raise ValidationError(_("Start date must not be after end date."))
        metric = raw.get("metric") or "spend"
        group_by = raw.get("group_by") or "day"
        if metric not in _METRICS or group_by not in _GROUPS:
            raise ValidationError(_("Unsupported Analytics metric or grouping."))
        is_admin = self.env["wd.agent.access"]._has_agent_capability("analytics.view_all")
        user_id = raw.get("user_id") or False
        if user_id and not is_admin:
            raise AccessError(_("Only system administrators can filter Analytics by user."))
        try:
            user_id = int(user_id) if user_id else False
            thread_id = int(raw.get("thread_id")) if raw.get("thread_id") else False
            skill_id = int(raw.get("skill_id")) if raw.get("skill_id") else False
            skill_version_id = int(raw.get("skill_version_id")) if raw.get("skill_version_id") else False
        except (TypeError, ValueError):
            raise ValidationError(_("Analytics identifiers must be integers."))
        if any(value < 1 for value in (user_id, thread_id, skill_id, skill_version_id) if value):
            raise ValidationError(_("Analytics identifiers must be positive."))
        task_status = raw.get("task_status") or False
        if task_status and task_status not in {"running", "completed", "incomplete", "failed", "interrupted", "unknown"}:
            raise ValidationError(_("Unsupported Task status filter."))
        usage_status = raw.get("usage_status") or False
        if usage_status and usage_status not in {"complete", "partial", "pending_verification", "unavailable"}:
            raise ValidationError(_("Unsupported Usage status filter."))
        model_id = raw.get("model_id") or False
        if model_id and (not isinstance(model_id, str) or len(model_id) > 128):
            raise ValidationError(_("Invalid Model filter."))
        run_id = raw.get("run_id") or False
        if run_id and (not isinstance(run_id, str) or len(run_id) > 64):
            raise ValidationError(_("Invalid Task ID filter."))
        return {
            "date_from": date_from,
            "date_to": date_to,
            "user_id": user_id,
            "thread_id": thread_id,
            "skill_id": skill_id,
            "skill_version_id": skill_version_id,
            "task_status": task_status,
            "usage_status": usage_status,
            "model_id": model_id,
            "run_id": run_id,
            "metric": metric,
            "group_by": group_by,
        }

    @api.model
    def _run_base_domain(self, filters, is_admin):
        domain = []
        if not is_admin:
            domain.append(("user_id", "=", self.env.uid))
            domain.append(("company_id", "in", self.env.companies.ids))
        elif filters["user_id"]:
            domain.append(("user_id", "=", filters["user_id"]))
        if filters["thread_id"]:
            domain.append(("thread_id", "=", filters["thread_id"]))
        if filters["run_id"]:
            domain.append(("run_id", "=", filters["run_id"]))
        if filters["task_status"]:
            domain.append(("task_status", "=", filters["task_status"]))
        if filters["usage_status"]:
            domain.append(("usage_status", "=", filters["usage_status"]))
        if filters["model_id"]:
            matching_responses = self.env["wd.agent.usage.response"].search([
                "|", ("model_id", "=", filters["model_id"]),
                ("requested_model", "=", filters["model_id"]),
            ])
            domain.append(("id", "in", matching_responses.mapped("run_record_id").ids))
        return domain

    @api.model
    def _date_in_range(self, value, date_from, date_to):
        if not value:
            return False
        if isinstance(value, datetime):
            dt = value if value.tzinfo else _UTC.localize(value)
            value = dt.astimezone(_AMSTERDAM).date()
        return date_from <= value <= date_to

    @api.model
    def _manifest_items_by_run(self, runs):
        message_ids = list(dict.fromkeys(run.message_id for run in runs if run.message_id))
        messages = self.env["wd.agent.message"]
        manifest_by_message = {}
        for offset in range(0, len(message_ids), 500):
            batch_ids = message_ids[offset:offset + 500]
            for message in messages.search([("id", "in", batch_ids), ("role", "=", "user")]):
                try:
                    manifest = json.loads(message.knowledge_manifest_json or "{}")
                except (TypeError, ValueError):
                    manifest = {}
                items = manifest.get("documents") if isinstance(manifest, dict) else []
                manifest_by_message[message.id] = items if isinstance(items, list) else []
        return {run.id: manifest_by_message.get(run.message_id, []) for run in runs}

    @api.model
    def _manifest_matches(self, items, skill_id=False, version_id=False):
        for item in items:
            if not isinstance(item, dict):
                continue
            if skill_id and item.get("document_id") != skill_id:
                continue
            if version_id and item.get("version_id") != version_id:
                continue
            if skill_id or version_id:
                return True
        return not (skill_id or version_id)

    @api.model
    def _filter_options(self, runs, manifest_map, is_admin):
        response_model = self.env["wd.agent.usage.response"]
        run_ids = runs.ids
        responses = response_model.search([("run_record_id", "in", run_ids)]) if run_ids else response_model
        models = sorted({row.model_id or row.requested_model for row in responses
                         if row.model_id or row.requested_model})
        skills = {}
        for items in manifest_map.values():
            for item in items:
                if not isinstance(item, dict) or item.get("kind") != "skill":
                    continue
                document_id = item.get("document_id")
                version_id = item.get("version_id")
                if not document_id or not version_id:
                    continue
                key = (int(document_id), int(version_id))
                skills[key] = {
                    "document_id": key[0],
                    "version_id": key[1],
                    "label": "%s (v%s)" % (item.get("code") or "Skill", item.get("version_no") or "?"),
                }
        result = {"models": models, "skills": sorted(skills.values(), key=lambda item: item["label"])}
        if is_admin:
            result["users"] = [{"id": row.id, "name": row.name} for row in self.env["res.users"].search(
                [("share", "=", False)], order="name, id",
            )]
        else:
            result["users"] = []
        return result

    @api.model
    def _aggregate(self, task_runs, responses, manifest_map, filters, is_admin):
        metric_fields = {
            "input_tokens": "input_tokens",
            "cached_input_tokens": "cached_input_tokens",
            "output_tokens": "output_tokens",
            "function_calls": "function_call_count",
            "hosted_ci_calls": "hosted_ci_call_count",
        }
        totals = {key: 0 for key in metric_fields}
        known = {key: 0 for key in metric_fields}
        complete = {key: True for key in metric_fields}
        cost_values = []
        cost_complete = True
        pending_items = 0
        rate_missing_items = 0
        hosted_refs = set()
        hosted_unknown = False
        paired_input_total = 0
        paired_cached_total = 0
        by_metric_group = defaultdict(lambda: {"value": _ZERO, "refs": set(), "count": 0})

        for response in responses:
            run = response.run_record_id
            day = _response_date(response)
            snapshot = response.latest_cost_snapshot_id
            if snapshot:
                amount = _as_decimal(snapshot.known_subtotal_usd_decimal or "0", _("Known USD spend"))
                cost_values.append(amount)
                cost_complete = cost_complete and snapshot.status == "complete"
                lines = snapshot.line_ids
                pending_items += len(lines.filtered(lambda line: line.status == "pending_usage"))
                rate_missing_items += len(lines.filtered(lambda line: line.status == "rate_missing"))
            else:
                amount = _ZERO
                cost_complete = False
                pending_items += 1
            if response.response_status in {"pending", "pending_verification"}:
                cost_complete = False

            response_values = {
                "spend": amount,
                "responses": 1,
                "input_tokens": response.input_tokens if response.input_tokens_known else None,
                "cached_input_tokens": response.cached_input_tokens if response.cached_input_tokens_known else None,
                "output_tokens": response.output_tokens if response.output_tokens_known else None,
                "function_calls": response.function_call_count if response.function_call_count_known else None,
                "hosted_ci_sessions": None,
            }
            refs = []
            if response.hosted_ci_container_refs_json:
                try:
                    refs = json.loads(response.hosted_ci_container_refs_json)
                except (TypeError, ValueError):
                    refs = []
                    hosted_unknown = True
            hosted_refs.update(refs)
            if run.hosted_ci_enabled and response.hosted_ci_call_count and not refs:
                hosted_unknown = True
            response_values["hosted_ci_sessions"] = len(set(refs)) if response.hosted_ci_session_count_known else None

            for key, field_name in metric_fields.items():
                if getattr(response, f"{field_name}_known"):
                    totals[key] += getattr(response, field_name)
                    known[key] += 1
                else:
                    complete[key] = False
            if response.input_tokens_known and response.cached_input_tokens_known:
                paired_input_total += response.input_tokens
                paired_cached_total += response.cached_input_tokens

            groups = self._group_values(
                run, day, manifest_map.get(run.id, []), filters["group_by"], is_admin,
                response.model_id or response.requested_model,
            )
            for group in groups:
                slot = by_metric_group[(group, "spend")]
                slot["value"] = _number_sum([slot["value"], amount])
                slot["count"] += 1
                for metric in (
                    "responses", "input_tokens", "cached_input_tokens", "output_tokens", "function_calls",
                ):
                    value = response_values[metric]
                    if value is not None:
                        target = by_metric_group[(group, metric)]
                        target["value"] = _number_sum([target["value"], Decimal(value)])
                    by_metric_group[(group, metric)]["count"] += 1
                for ref in refs:
                    by_metric_group[(group, "hosted_ci_sessions")]["refs"].add(ref)
                by_metric_group[(group, "hosted_ci_sessions")]["count"] += 1

        total_cost = _number_sum(cost_values)
        all_runs_for_task_metrics = task_runs
        task_counts = defaultdict(int)
        for run in all_runs_for_task_metrics:
            task_counts[run.task_status] += 1

        task_costs = [
            _as_decimal(run.cost_known_subtotal_usd_decimal or "0", _("Task known USD cost"))
            for run in all_runs_for_task_metrics if run.cost_status == "complete"
        ]
        task_durations = [run.elapsed_ms for run in all_runs_for_task_metrics if run.elapsed_ms_known]
        with localcontext() as context:
            context.prec = 50
            average_task_cost = (_number_sum(task_costs) / len(task_costs)) if task_costs else None
            average_task_seconds = (
                Decimal(sum(task_durations)) / Decimal(len(task_durations)) / Decimal(1000)
                if task_durations else None
            )
        with localcontext() as context:
            context.prec = 50
            cached_ratio = (
                Decimal(paired_cached_total) / Decimal(paired_input_total)
                if paired_input_total else None
            )
            tasks_per_active_user = (
                Decimal(len(all_runs_for_task_metrics))
                / Decimal(len(set(run.user_id.id for run in all_runs_for_task_metrics)))
                if all_runs_for_task_metrics else None
            )

        metric = filters["metric"]
        if metric == "active_users":
            total_value = len(set(run.user_id.id for run in all_runs_for_task_metrics))
            daily_users = defaultdict(set)
            for run in all_runs_for_task_metrics:
                local_day = _local_date(run.started_at)
                if local_day:
                    daily_users[fields.Date.to_string(local_day)].add(run.user_id.id)
            chart_values = [
                (day, Decimal(len(users))) for day, users in daily_users.items()
            ] if filters["group_by"] == "day" else [("Selected range", Decimal(total_value))]
        elif metric == "hosted_ci_sessions":
            total_value = len(hosted_refs)
        elif metric == "responses":
            total_value = len(responses)
        elif metric == "spend":
            total_value = total_cost
        else:
            total_value = totals[metric]
        chart_groups = []
        selected_groups = [(key[0], value) for key, value in by_metric_group.items() if key[1] == metric]
        if metric == "active_users":
            pass
        elif metric == "hosted_ci_sessions":
            chart_values = [(group, Decimal(len(value["refs"]))) for group, value in selected_groups]
        else:
            chart_values = [(group, value["value"]) for group, value in selected_groups]
        maximum = max((value for _, value in chart_values), default=_ZERO)
        with localcontext() as context:
            context.prec = 50
            for group, value in sorted(chart_values, key=lambda item: (item[0] or "")):
                share = (value / maximum * Decimal(100)) if maximum else _ZERO
                chart_groups.append({
                    "key": group,
                    "value": _decimal_text(value),
                    "share_percent": _decimal_text(share),
                })

        if metric == "spend" and filters["group_by"] == "skill":
            chart_note = _("Skill associated spend is non-additive when a task uses multiple Skills.")
        elif metric == "hosted_ci_sessions" and hosted_unknown:
            chart_note = _("Some Hosted CI calls have no observed container reference; sessions remain unknown.")
        else:
            chart_note = False

        return {
            "kpis": {
                "task_count": len(all_runs_for_task_metrics),
                "active_users": len(set(run.user_id.id for run in all_runs_for_task_metrics)),
                "tasks_per_active_user_decimal": (
                    _decimal_text(tasks_per_active_user) if tasks_per_active_user is not None else False
                ),
                "responses": len(responses),
                "input_tokens": totals["input_tokens"],
                "input_tokens_known_responses": known["input_tokens"],
                "input_tokens_complete": complete["input_tokens"],
                "cached_input_tokens": totals["cached_input_tokens"],
                "cached_input_known_responses": known["cached_input_tokens"],
                "output_tokens": totals["output_tokens"],
                "output_tokens_known_responses": known["output_tokens"],
                "function_calls": totals["function_calls"],
                "function_calls_known_responses": known["function_calls"],
                "hosted_ci_calls": totals["hosted_ci_calls"],
                "hosted_ci_sessions": len(hosted_refs),
                "hosted_ci_sessions_complete": not hosted_unknown,
                "known_cost_usd_decimal": _decimal_text(total_cost),
                "cost_complete": cost_complete,
                "pending_items": pending_items,
                "rate_missing_items": rate_missing_items,
                "average_complete_task_cost_usd_decimal": _decimal_text(average_task_cost) if average_task_cost is not None else False,
                "average_complete_task_cost_denominator": len(task_costs),
                "average_task_seconds_decimal": _decimal_text(average_task_seconds) if average_task_seconds is not None else False,
                "average_task_seconds_denominator": len(task_durations),
                "cached_input_ratio_decimal": _decimal_text(cached_ratio) if cached_ratio is not None else False,
                "task_status_counts": dict(task_counts),
            },
            "chart": {
                "metric": metric,
                "group_by": filters["group_by"],
                "total": _decimal_text(total_value),
                "groups": chart_groups,
                "note": chart_note,
            },
        }

    @api.model
    def _group_values(self, run, day, manifest_items, group_by, is_admin, response_model=False):
        if group_by == "day":
            return [fields.Date.to_string(day) if day else _("Unavailable date")]
        if group_by == "model":
            return [response_model or run.model_id or run.configured_model or _("Unknown model")]
        if group_by == "status":
            return [run.task_status or _("Unknown status")]
        if group_by == "user":
            return [run.user_id.display_name if is_admin else _("My data")]
        if group_by == "skill":
            labels = []
            for item in manifest_items:
                if isinstance(item, dict) and item.get("kind") == "skill":
                    labels.append("%s (v%s)" % (item.get("code") or "Skill", item.get("version_no") or "?"))
            return list(dict.fromkeys(labels)) or [_ ("No Skill")]
        return [_ ("Other")]

    @api.model
    def _budget_summary(self, filters, is_admin):
        period = _month_start()
        domain = [("period_start", "=", fields.Date.to_string(period))]
        if not is_admin:
            domain.append(("user_id", "=", self.env.uid))
            domain.append(("company_id", "in", self.env.companies.ids))
        elif filters["user_id"]:
            domain.append(("user_id", "=", filters["user_id"]))
        budgets = self.env["wd.agent.budget"].search(domain)
        summaries = [budget._financial_summary() for budget in budgets]
        limit = _number_sum(summary["limit"] for summary in summaries)
        consumed = _number_sum(summary["consumed"] for summary in summaries)
        remaining = _number_sum([limit, -consumed])
        return {
            "configured": bool(budgets),
            "currency": "USD",
            "period_start": fields.Date.to_string(period),
            "limit_usd_decimal": _decimal_text(limit),
            "known_consumed_usd_decimal": _decimal_text(consumed),
            "remaining_usd_decimal": _decimal_text(remaining),
            "cost_complete": all(summary["complete"] for summary in summaries),
            "pending_items": sum(summary["pending_count"] for summary in summaries),
            "rate_missing_items": sum(summary["rate_missing_count"] for summary in summaries),
            "budget_count": len(budgets),
            "budgets": [{
                "id": budget.id,
                "user": budget.user_id.display_name if is_admin else _("Me"),
                "company": budget.company_id.display_name,
                "limit_usd_decimal": _decimal_text(summary["limit"]),
                "known_consumed_usd_decimal": _decimal_text(summary["consumed"]),
                "remaining_usd_decimal": _decimal_text(summary["remaining"]),
                "complete": summary["complete"],
            } for budget, summary in zip(budgets, summaries)],
        }
