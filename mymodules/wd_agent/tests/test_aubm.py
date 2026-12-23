import uuid
from datetime import timedelta
from decimal import Decimal

from odoo import Command, SUPERUSER_ID, api, fields
from odoo.exceptions import AccessError, UserError
from odoo.modules.registry import Registry
from odoo.osv import expression
from odoo.tests.common import TransactionCase
from odoo.tests import tagged

from ..models.budget import _month_start, _month_utc_bounds
from ..models.pricing import _amsterdam_date, _decimal_sum, _decimal_text


@tagged("cc01")
class TestWdAgentAubm(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = cls.env.ref("base.user_admin")

    def setUp(self):
        super().setUp()
        self._run_ids = []
        self._model_keys = []
        self._budget_ids = []

    def tearDown(self):
        if self._run_ids or self._model_keys or self._budget_ids:
            with Registry(self.env.cr.dbname).cursor() as cleanup_cr:
                run_ids = list(set(self._run_ids))
                if run_ids:
                    cleanup_cr.execute(
                        "DELETE FROM wd_agent_usage_cost_line WHERE snapshot_id IN "
                        "(SELECT id FROM wd_agent_usage_cost_snapshot WHERE response_id IN "
                        "(SELECT id FROM wd_agent_usage_response WHERE run_id = ANY(%s)))",
                        (run_ids,),
                    )
                    cleanup_cr.execute(
                        "DELETE FROM wd_agent_usage_cost_snapshot WHERE response_id IN "
                        "(SELECT id FROM wd_agent_usage_response WHERE run_id = ANY(%s))",
                        (run_ids,),
                    )
                    cleanup_cr.execute(
                        "DELETE FROM wd_agent_usage_ci_session WHERE first_response_id IN "
                        "(SELECT id FROM wd_agent_usage_response WHERE run_id = ANY(%s))",
                        (run_ids,),
                    )
                    cleanup_cr.execute("DELETE FROM wd_agent_usage_response WHERE run_id = ANY(%s)", (run_ids,))
                    cleanup_cr.execute("DELETE FROM wd_agent_usage_run WHERE run_id = ANY(%s)", (run_ids,))
                if self._budget_ids:
                    cleanup_cr.execute(
                        "DELETE FROM wd_agent_budget_alert WHERE budget_id = ANY(%s)",
                        (list(set(self._budget_ids)),),
                    )
                    cleanup_cr.execute(
                        "DELETE FROM wd_agent_budget_adjustment WHERE budget_id = ANY(%s)",
                        (list(set(self._budget_ids)),),
                    )
                    cleanup_cr.execute(
                        "DELETE FROM wd_agent_budget WHERE id = ANY(%s)",
                        (list(set(self._budget_ids)),),
                    )
                if self._model_keys:
                    cleanup_cr.execute(
                        "DELETE FROM wd_agent_price WHERE model_key = ANY(%s)",
                        (list(set(self._model_keys)),),
                    )
                cleanup_cr.commit()
        super().tearDown()

    def _new_key(self):
        value = "aubm-test-" + uuid.uuid4().hex
        self._model_keys.append(value)
        return value

    def _create_price(self, model, rate, *, metric="input_uncached", valid_from=None):
        valid_from = valid_from or (_amsterdam_date(fields.Datetime.now()) - timedelta(days=2))
        with Registry(self.env.cr.dbname).cursor() as price_cr:
            price_env = api.Environment(price_cr, SUPERUSER_ID, {})
            price = price_env["wd.agent.price"].create({
                "provider": "openai",
                "model_key": model,
                "condition_key": "standard",
                "metric": metric,
                "currency": "USD",
                "rate_usd_decimal": rate,
                "unit_divisor_decimal": "1",
                "unit_label": "token",
                "valid_from": valid_from,
                "source_url": "https://example.invalid/cc-aubm-03-test-rate",
                "checked_by": self.admin.id,
            })
            price_id = price.id
            price_cr.commit()
        return price_id

    def _create_budget(self, limit, *, user=None, period_start=None):
        user = user or self.admin
        period_start = period_start or _month_start()
        with Registry(self.env.cr.dbname).cursor() as budget_cr:
            budget_env = api.Environment(budget_cr, SUPERUSER_ID, {})
            budget = budget_env["wd.agent.budget"].create({
                "user_id": user.id,
                "company_id": user.company_id.id,
                "period_start": period_start,
                "initial_limit_usd_decimal": str(limit),
            })
            budget_id = budget.id
            budget_cr.commit()
        self._budget_ids.append(budget_id)
        return budget_id

    def _fresh(self, callback, *, user_id=None, commit=False):
        with Registry(self.env.cr.dbname).cursor() as fresh_cr:
            fresh_env = api.Environment(fresh_cr, user_id or self.admin.id, {})
            try:
                result = callback(fresh_env)
                if commit:
                    fresh_cr.commit()
                else:
                    fresh_cr.rollback()
                return result
            except Exception:
                fresh_cr.rollback()
                raise

    def _financial_summary(self, budget_id):
        return self._fresh(
            lambda env: env["wd.agent.budget"].browse(budget_id)._financial_summary(),
        )

    def _known_spend(self, period_start=None):
        period_start = period_start or _month_start()
        utc_start, utc_end = _month_utc_bounds(period_start)
        time_domain = expression.OR([
            [("response_received_at", ">=", fields.Datetime.to_string(utc_start)),
             ("response_received_at", "<", fields.Datetime.to_string(utc_end))],
            [("request_started_at", ">=", fields.Datetime.to_string(utc_start)),
             ("request_started_at", "<", fields.Datetime.to_string(utc_end))],
        ])

        def calculate(env):
            responses = env["wd.agent.usage.response"].search(expression.AND([
                [("run_record_id.user_id", "=", self.admin.id),
                 ("run_record_id.company_id", "=", self.admin.company_id.id)],
                time_domain,
            ]))
            values = []
            for response in responses:
                timestamp = response.response_received_at or response.request_started_at
                if _amsterdam_date(timestamp).replace(day=1) != period_start:
                    continue
                snapshot = response.latest_cost_snapshot_id
                if snapshot:
                    values.append(Decimal(snapshot.known_subtotal_usd_decimal or "0"))
            return _decimal_sum(values)

        return self._fresh(calculate)

    def _assert_allowed(self):
        return self._fresh(
            lambda env: env["wd.agent.budget"]._assert_submission_allowed(self.admin.company_id.id),
        )

    def _new_run(self, *, user=None, hosted_ci=False):
        user = user or self.admin
        run_id = "aubm-" + uuid.uuid4().hex
        self._run_ids.append(run_id)
        self.env["wd.agent.usage.ledger"].start_run(
            run_id=run_id,
            user_id=user.id,
            company_id=user.company_id.id,
            thread_id=980031,
            message_id=990031,
            task_kind="conversation",
        )
        if hosted_ci:
            self.env["wd.agent.usage.ledger"].update_run_metadata(run_id, hosted_ci_enabled=True)
        return run_id

    def _finish_response(self, run_id, seq, model, *, input_tokens=1, output_tokens=0, ci_refs=None):
        ledger = self.env["wd.agent.usage.ledger"]
        ledger.start_response(run_id, seq, model)
        return ledger.finish_response(
            run_id,
            seq,
            response_status="completed",
            response_id="resp-" + uuid.uuid4().hex,
            actual_model=model,
            usage_details={
                "usage_received": True,
                "input_tokens": input_tokens,
                "cached_input_tokens": 0,
                "cache_write_input_tokens": 0,
                "output_tokens": output_tokens,
            },
            function_call_count=0,
            function_call_elapsed_ms=0,
            function_elapsed_complete=True,
            hosted_ci_call_count=len(ci_refs or []),
            hosted_ci_container_refs=ci_refs or [],
        )

    def test_no_budget_and_unknown_usage_do_not_block_new_tasks(self):
        baseline = self._known_spend()
        self.assertTrue(self._assert_allowed())
        budget_id = self._create_budget("1")
        model = self._new_key()
        run_id = self._new_run()
        self.env["wd.agent.usage.ledger"].start_response(run_id, 1, model)
        self.assertTrue(self._assert_allowed())
        self.assertEqual(self._financial_summary(budget_id)["consumed"], baseline)

    def test_partial_known_cost_blocks_at_limit_and_top_up_resumes(self):
        baseline = self._known_spend()
        model = self._new_key()
        self._create_price(model, "1", metric="input_uncached")
        budget_id = self._create_budget(_decimal_text(baseline + 1))
        run_id = self._new_run()
        self._finish_response(run_id, 1, model, input_tokens=1, output_tokens=1)
        self.assertEqual(self._financial_summary(budget_id)["consumed"], baseline + 1)
        self.assertFalse(self._financial_summary(budget_id)["complete"])
        with self.assertRaises(UserError):
            self._assert_allowed()

        self._fresh(lambda env: env["wd.agent.budget.adjustment"].create({
            "budget_id": budget_id,
            "delta_usd_decimal": "1",
            "reason": "Approved top-up test",
        }), commit=True)
        self.assertEqual(self._financial_summary(budget_id)["remaining"], 1)
        self.assertTrue(self._assert_allowed())

    def test_negative_remaining_is_preserved_and_blocks_new_task(self):
        baseline = self._known_spend()
        model = self._new_key()
        self._create_price(model, "1", metric="input_uncached")
        budget_id = self._create_budget("0.5")
        run_id = self._new_run()
        self._finish_response(run_id, 1, model, input_tokens=1)
        self.assertEqual(
            self._financial_summary(budget_id)["remaining"],
            Decimal("0.5") - baseline - Decimal("1"),
        )
        with self.assertRaises(UserError):
            self._assert_allowed()

    def test_alert_thresholds_are_once_per_user_month_across_company_budgets(self):
        baseline = self._known_spend()
        budget_id = self._create_budget(_decimal_text(baseline + 1))
        period_start = _month_start()
        model_a = self._new_key()
        model_b = self._new_key()
        self._create_price(model_a, "0.8", metric="input_uncached")
        self._create_price(model_b, "0.2", metric="input_uncached")
        self._finish_response(self._new_run(), 1, model_a)
        alerts = self._fresh(lambda env: env["wd.agent.budget.alert"].sudo().search([
            ("user_id", "=", self.admin.id), ("period_start", "=", period_start),
        ]).mapped("threshold"))
        self.assertEqual(alerts, ["80"])

        self._finish_response(self._new_run(), 1, model_b)
        alerts = self._fresh(lambda env: env["wd.agent.budget.alert"].sudo().search([
            ("user_id", "=", self.admin.id), ("period_start", "=", period_start),
        ], order="threshold").mapped("threshold"))
        self.assertEqual(sorted(alerts), ["100", "80"])

    def test_analytics_and_budget_use_only_latest_snapshot_with_exact_decimals(self):
        period = _month_start()
        baseline = self._known_spend(period)
        model = self._new_key()
        self._create_price(model, "0.12345678901234567890123456789", metric="input_uncached", valid_from=period)
        budget_id = self._create_budget("10")
        run_id = self._new_run()
        self._finish_response(run_id, 1, model, input_tokens=1, output_tokens=1)
        self._create_price(model, "0.00000000000000000000000000011", metric="output", valid_from=period)
        self.env["wd.agent.usage.cost.service"]._recalculate_missing_rates()
        analytics, exact_consumed = self._fresh(lambda env: (
            env["wd.agent.analytics.service"].get_dashboard_data({
                "date_from": fields.Date.to_string(period),
                "date_to": fields.Date.to_string(_amsterdam_date(fields.Datetime.now())),
                "run_id": run_id,
            }),
            env["wd.agent.budget"].browse(budget_id)._financial_summary()["consumed"],
        ))
        self.assertEqual(
            analytics["kpis"]["known_cost_usd_decimal"],
            _decimal_text(exact_consumed - baseline),
        )
        self.assertEqual(analytics["kpis"]["responses"], 1)

    def test_historical_repricing_keeps_original_month_and_does_not_alert(self):
        current = _month_start()
        previous = current - timedelta(days=1)
        previous_month = previous.replace(day=1)
        baseline = self._known_spend(previous_month)
        budget_id = self._create_budget(_decimal_text(baseline + 1), period_start=previous_month)
        model = self._new_key()
        self._create_price(model, "0.8", metric="input_uncached", valid_from=previous_month)
        run_id = self._new_run()
        self._finish_response(run_id, 1, model, input_tokens=1, output_tokens=1)
        with Registry(self.env.cr.dbname).cursor() as usage_cr:
            usage_env = api.Environment(usage_cr, SUPERUSER_ID, {})
            response = usage_env["wd.agent.usage.response"].search([("run_id", "=", run_id)], limit=1)
            past_stamp = fields.Datetime.to_datetime(f"{previous.isoformat()} 12:00:00")
            response.write({"response_received_at": past_stamp})
            usage_cr.commit()

        self._create_price(model, "0.2", metric="output", valid_from=previous_month)
        self.env["wd.agent.usage.cost.service"]._recalculate_missing_rates()
        self.assertEqual(self._financial_summary(budget_id)["consumed"], baseline + 1)
        alerts = self._fresh(lambda env: env["wd.agent.budget.alert"].sudo().search([
            ("user_id", "=", self.admin.id), ("period_start", "=", previous_month),
        ]).ids)
        self.assertFalse(alerts)

    def test_regular_user_cannot_request_other_user_analytics(self):
        self.env.cr.execute("""
            SELECT is_nullable FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'res_partner'
              AND column_name = 'autopost_bills'
        """)
        legacy_column = self.env.cr.fetchone()
        if legacy_column and legacy_column[0] == "NO":
            self.env.cr.execute("ALTER TABLE res_partner ALTER COLUMN autopost_bills SET DEFAULT 'ask'")
        partner = self.env["res.partner"].sudo().create({
            "name": "AUBM dashboard privacy test",
        })
        ordinary = self.env["res.users"].sudo().create({
            "name": "AUBM dashboard privacy test",
            "login": "aubm-privacy-" + uuid.uuid4().hex,
            "partner_id": partner.id,
            "company_id": self.admin.company_id.id,
            "company_ids": [(6, 0, [self.admin.company_id.id])],
            "groups_id": [Command.set([self.env.ref("base.group_user").id])],
        })
        with self.assertRaises(AccessError):
            self.env["wd.agent.analytics.service"].with_user(ordinary)._normalize_filters({
                "user_id": self.admin.id,
            })
        dashboard = self.env["wd.agent.analytics.service"].with_user(ordinary).get_dashboard_data({})
        self.assertEqual(dashboard["scope_label"], "My data")
        self.assertEqual(dashboard["kpis"]["task_count"], 0)
