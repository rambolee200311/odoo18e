import uuid
from datetime import timedelta, datetime
from unittest.mock import patch

from odoo import SUPERUSER_ID, api, fields
from odoo.exceptions import AccessError, UserError
from odoo.modules.registry import Registry
from odoo.tests.common import TransactionCase
from odoo.tests import tagged

from ..models.pricing import _amsterdam_date
from ..models.pricing import WdAgentUsageCostService


@tagged("cc01")
class TestWdAgentPricing(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = cls.env.ref("base.user_admin")

    def setUp(self):
        super().setUp()
        self._run_ids = []
        self._model_keys = []

    def tearDown(self):
        if self._run_ids or self._model_keys:
            with Registry(self.env.cr.dbname).cursor() as cleanup_cr:
                run_ids = list(set(self._run_ids))
                if run_ids:
                    cleanup_cr.execute(
                        """DELETE FROM wd_agent_usage_cost_line
                           WHERE snapshot_id IN (
                               SELECT id FROM wd_agent_usage_cost_snapshot
                               WHERE response_id IN (
                                   SELECT id FROM wd_agent_usage_response WHERE run_id = ANY(%s)
                               )
                           )""",
                        (run_ids,),
                    )
                    cleanup_cr.execute(
                        """DELETE FROM wd_agent_usage_cost_snapshot
                           WHERE response_id IN (
                               SELECT id FROM wd_agent_usage_response WHERE run_id = ANY(%s)
                           )""",
                        (run_ids,),
                    )
                    cleanup_cr.execute(
                        """DELETE FROM wd_agent_usage_ci_session
                           WHERE first_response_id IN (
                               SELECT id FROM wd_agent_usage_response WHERE run_id = ANY(%s)
                           )""",
                        (run_ids,),
                    )
                    cleanup_cr.execute(
                        "DELETE FROM wd_agent_usage_response WHERE run_id = ANY(%s)", (run_ids,),
                    )
                    cleanup_cr.execute(
                        "DELETE FROM wd_agent_usage_run WHERE run_id = ANY(%s)", (run_ids,),
                    )
                if self._model_keys:
                    cleanup_cr.execute(
                        """DELETE FROM wd_agent_price
                           WHERE model_key = ANY(%s)
                              OR (model_key = 'hosted-ci'
                                  AND source_url = 'https://example.invalid/cc-aubm-02-test-rate')""",
                        (list(set(self._model_keys)),),
                    )
                cleanup_cr.commit()
        super().tearDown()

    def _key(self):
        value = "cc02-test-" + uuid.uuid4().hex
        self._model_keys.append(value)
        return value

    def _new_run(self, *, user=None, hosted_ci=False):
        run_id = "cc02-" + uuid.uuid4().hex
        self._run_ids.append(run_id)
        user = user or self.admin
        self.assertTrue(self.env["wd.agent.usage.ledger"].start_run(
            run_id=run_id,
            user_id=user.id,
            company_id=user.company_id.id,
            thread_id=980001,
            message_id=990001,
            task_kind="conversation",
        ))
        if hosted_ci:
            self.env["wd.agent.usage.ledger"].update_run_metadata(
                run_id, hosted_ci_enabled=True,
            )
        return run_id

    def _create_price(self, *, provider="openai", model, metric="input_uncached",
                      rate="1", divisor="1000000", valid_from=None, valid_to=None,
                      condition="standard"):
        valid_from = valid_from or (_amsterdam_date(fields.Datetime.now()) - timedelta(days=2))
        values = {
            "provider": provider,
            "model_key": model,
            "condition_key": condition,
            "metric": metric,
            "currency": "USD",
            "rate_usd_decimal": rate,
            "unit_divisor_decimal": divisor,
            "unit_label": "session" if metric == "hosted_ci_session" else "1M tokens",
            "valid_from": valid_from,
            "valid_to": valid_to,
            "source_url": "https://example.invalid/cc-aubm-02-test-rate",
            "checked_by": self.admin.id,
        }
        with Registry(self.env.cr.dbname).cursor() as ledger_cr:
            ledger_env = api.Environment(ledger_cr, SUPERUSER_ID, {})
            price = ledger_env["wd.agent.price"].create(values)
            price_id = price.id
            ledger_cr.commit()
        return price_id

    def _finish_response(self, run_id, seq, *, requested_model, actual_model=None,
                         input_tokens=0, cached_tokens=0, output_tokens=0,
                         cache_write_tokens=0, hosted_ci_calls=0, container_refs=None):
        ledger = self.env["wd.agent.usage.ledger"]
        ledger.start_response(run_id, seq, requested_model)
        return ledger.finish_response(
            run_id,
            seq,
            response_status="completed",
            response_id="resp-" + uuid.uuid4().hex,
            actual_model=actual_model or requested_model,
            usage_details={
                "usage_received": True,
                "input_tokens": input_tokens,
                "cached_input_tokens": cached_tokens,
                "cache_write_input_tokens": cache_write_tokens,
                "output_tokens": output_tokens,
            },
            function_call_count=0,
            function_call_elapsed_ms=0,
            function_elapsed_complete=True,
            hosted_ci_call_count=hosted_ci_calls,
            hosted_ci_container_refs=container_refs if container_refs is not None else [],
        )

    def _read_run_and_lines(self, run_id):
        with Registry(self.env.cr.dbname).cursor() as ledger_cr:
            ledger_env = api.Environment(ledger_cr, SUPERUSER_ID, {})
            run = ledger_env["wd.agent.usage.run"].search([("run_id", "=", run_id)], limit=1)
            responses = ledger_env["wd.agent.usage.response"].search(
                [("run_record_id", "=", run.id)], order="request_seq",
            )
            response_info = []
            for response in responses:
                snapshots = ledger_env["wd.agent.usage.cost.snapshot"].search(
                    [("response_id", "=", response.id)], order="generation",
                )
                latest = response.latest_cost_snapshot_id
                response_info.append({
                    "snapshots": [{
                        "generation": item.generation,
                        "trigger": item.trigger,
                        "status": item.status,
                        "subtotal": item.known_subtotal_usd_decimal,
                    } for item in snapshots],
                    "lines": [{
                        "metric": line.metric,
                        "status": line.status,
                        "quantity": line.quantity,
                        "amount": line.amount_usd_decimal,
                        "price_id": line.price_id.id,
                        "ci_claim_id": line.ci_session_claim_id.id,
                    } for line in latest.line_ids],
                })
            return {
                "cost_status": run.cost_status,
                "subtotal": run.cost_known_subtotal_usd_decimal,
                "responses": response_info,
            }

    def test_amsterdam_business_date_converts_utc_across_midnight_and_dst(self):
        self.assertEqual(
            _amsterdam_date(datetime(2026, 12, 14, 23, 30)),
            datetime(2026, 12, 15).date(),
        )
        self.assertEqual(
            _amsterdam_date(datetime(2026, 6, 30, 22, 30)),
            datetime(2026, 7, 1).date(),
        )

    def test_actual_model_and_effective_revision_select_correct_price(self):
        actual_model = self._key()
        requested_model = self._key()
        today = _amsterdam_date(fields.Datetime.now())
        prior_id = self._create_price(model=actual_model, rate="1", valid_from=today - timedelta(days=30))
        effective_id = self._create_price(model=actual_model, rate="2", valid_from=today - timedelta(days=1))
        self._create_price(model=requested_model, rate="99", valid_from=today - timedelta(days=30))

        run_id = self._new_run()
        self._finish_response(
            run_id, 1, requested_model=requested_model, actual_model=actual_model,
            input_tokens=10,
        )
        result = self._read_run_and_lines(run_id)
        input_line = next(line for line in result["responses"][0]["lines"]
                          if line["metric"] == "input_uncached")
        self.assertEqual(input_line["price_id"], effective_id)
        self.assertNotEqual(input_line["price_id"], prior_id)
        self.assertEqual(input_line["amount"], "0.00002")
        with Registry(self.env.cr.dbname).cursor() as ledger_cr:
            ledger_env = api.Environment(ledger_cr, SUPERUSER_ID, {})
            prior = ledger_env["wd.agent.price"].browse(prior_id)
            self.assertFalse(prior.valid_to)
        with self.assertRaises(UserError):
            self.env["wd.agent.price"].browse(effective_id).write({"rate_usd_decimal": "99"})

    def test_valid_to_is_inclusive_and_expired_price_does_not_fall_back(self):
        model = self._key()
        today = _amsterdam_date(fields.Datetime.now())
        expiry = today - timedelta(days=1)
        price_id = self._create_price(
            model=model, rate="3", valid_from=today - timedelta(days=4), valid_to=expiry,
        )
        with Registry(self.env.cr.dbname).cursor() as ledger_cr:
            ledger_env = api.Environment(ledger_cr, SUPERUSER_ID, {})
            service = ledger_env["wd.agent.usage.cost.service"]
            inclusive = service._find_price("openai", model, "input_uncached", "standard", expiry)
            expired = service._find_price("openai", model, "input_uncached", "standard", today)
            self.assertEqual(inclusive.id, price_id)
            self.assertFalse(expired)

        replacement_id = self._create_price(model=model, rate="4", valid_from=today)
        with Registry(self.env.cr.dbname).cursor() as ledger_cr:
            ledger_env = api.Environment(ledger_cr, SUPERUSER_ID, {})
            replacement = ledger_env["wd.agent.usage.cost.service"]._find_price(
                "openai", model, "input_uncached", "standard", today,
            )
            self.assertEqual(replacement.id, replacement_id)

    def test_cached_input_is_split_and_exact_response_amounts_are_summed_before_display_rounding(self):
        model = self._key()
        self._create_price(model=model, metric="input_uncached", rate="2", divisor="1000000")
        self._create_price(model=model, metric="input_cached", rate="1", divisor="1000000")
        run_id = self._new_run()
        self._finish_response(
            run_id, 1, requested_model=model, input_tokens=100, cached_tokens=60,
        )
        result = self._read_run_and_lines(run_id)
        first = result["responses"][0]
        amounts = {line["metric"]: line["amount"] for line in first["lines"]}
        self.assertEqual(amounts["input_uncached"], "0.00008")
        self.assertEqual(amounts["input_cached"], "0.00006")
        self.assertEqual(result["subtotal"], "0.00014")

        precise_model = self._key()
        self._create_price(model=precise_model, rate="0.015", divisor="1")
        precise_run = self._new_run()
        self._finish_response(run_id=precise_run, seq=1, requested_model=precise_model, input_tokens=1)
        self._finish_response(run_id=precise_run, seq=2, requested_model=precise_model, input_tokens=1)
        precise = self._read_run_and_lines(precise_run)
        self.assertEqual(
            [row["snapshots"][-1]["subtotal"] for row in precise["responses"]],
            ["0.015", "0.015"],
        )
        self.assertEqual(precise["subtotal"], "0.03")

    def test_cache_write_tokens_are_split_from_input_and_priced_once(self):
        model = self._key()
        self._create_price(model=model, metric="input_uncached", rate="2", divisor="1000000")
        self._create_price(model=model, metric="input_cached", rate="1", divisor="1000000")
        self._create_price(model=model, metric="cache_write", rate="4", divisor="1000000")
        run_id = self._new_run()
        self._finish_response(
            run_id, 1, requested_model=model,
            input_tokens=100, cached_tokens=20, cache_write_tokens=30,
        )
        result = self._read_run_and_lines(run_id)
        lines = {line["metric"]: line for line in result["responses"][0]["lines"]}
        self.assertEqual(lines["input_uncached"]["amount"], "0.0001")
        self.assertEqual(lines["input_cached"]["amount"], "0.00002")
        self.assertEqual(lines["cache_write"]["amount"], "0.00012")
        self.assertEqual(result["subtotal"], "0.00024")

    def test_unknown_cache_write_does_not_price_full_input_as_uncached(self):
        model = self._key()
        self._create_price(model=model, metric="input_uncached", rate="2", divisor="1000000")
        self._create_price(model=model, metric="input_cached", rate="1", divisor="1000000")
        run_id = self._new_run()
        self._finish_response(
            run_id, 1, requested_model=model,
            input_tokens=100, cached_tokens=20, cache_write_tokens=None,
        )
        result = self._read_run_and_lines(run_id)
        lines = {line["metric"]: line for line in result["responses"][0]["lines"]}
        self.assertEqual(lines["input_uncached"]["status"], "pending_usage")
        self.assertEqual(lines["input_cached"]["amount"], "0.00002")
        self.assertEqual(lines["cache_write"]["status"], "pending_usage")
        self.assertEqual(result["subtotal"], "0.00002")

    def test_known_partial_cost_is_retained_then_missing_rate_recalculation_appends(self):
        model = self._key()
        self._create_price(model=model, metric="input_uncached", rate="0.5", divisor="1")
        run_id = self._new_run()
        self._finish_response(
            run_id, 1, requested_model=model, input_tokens=100, output_tokens=5,
        )
        before = self._read_run_and_lines(run_id)
        self.assertEqual(before["cost_status"], "partial")
        self.assertEqual(before["subtotal"], "50")
        old_snapshot = before["responses"][0]["snapshots"][-1]
        self.assertTrue(any(line["status"] == "rate_missing" for line in before["responses"][0]["lines"]))

        self._create_price(model=model, metric="output", rate="2", divisor="1")
        recalculated = self.env["wd.agent.usage.cost.service"]._recalculate_missing_rates()
        self.assertGreaterEqual(recalculated, 1)
        after = self._read_run_and_lines(run_id)
        self.assertEqual(after["cost_status"], "complete")
        self.assertEqual(after["subtotal"], "60")
        self.assertEqual(len(after["responses"][0]["snapshots"]), 3)
        self.assertEqual(after["responses"][0]["snapshots"][1], old_snapshot)
        self.assertEqual(after["responses"][0]["snapshots"][-1]["trigger"], "missing_rate_recalculation")

    def test_hosted_ci_container_is_charged_once_across_runs(self):
        model_a = self._key()
        model_b = self._key()
        self._create_price(provider="hosted_ci", model="hosted-ci", metric="hosted_ci_session",
                           rate="0.25", divisor="1")
        first_run = self._new_run(hosted_ci=True)
        second_run = self._new_run(hosted_ci=True)
        self._finish_response(first_run, 1, requested_model=model_a, hosted_ci_calls=1,
                              container_refs=["reuse-across-workers"])
        self._finish_response(second_run, 1, requested_model=model_b, hosted_ci_calls=0,
                              container_refs=["reuse-across-workers"])
        first = self._read_run_and_lines(first_run)
        second = self._read_run_and_lines(second_run)
        first_ci = next(line for line in first["responses"][0]["lines"]
                        if line["metric"] == "hosted_ci_session")
        second_ci = next(line for line in second["responses"][0]["lines"]
                         if line["metric"] == "hosted_ci_session")
        self.assertEqual((first_ci["status"], first_ci["amount"]), ("priced", "0.25"))
        self.assertEqual((second_ci["status"], second_ci["amount"]), ("duplicate_session", "0"))
        self.assertEqual(first_ci["ci_claim_id"], second_ci["ci_claim_id"])

    def test_missing_usage_and_missing_rate_keep_separate_pending_states(self):
        model = self._key()
        run_id = self._new_run()
        ledger = self.env["wd.agent.usage.ledger"]
        ledger.start_response(run_id, 1, model)
        result = self._read_run_and_lines(run_id)
        self.assertEqual(result["cost_status"], "pending")
        self.assertEqual(result["responses"][0]["snapshots"][0]["status"], "pending")

        self._finish_response(run_id, 1, requested_model=model, input_tokens=4)
        result = self._read_run_and_lines(run_id)
        self.assertEqual(result["cost_status"], "partial")
        self.assertTrue(any(line["status"] == "rate_missing" for line in result["responses"][0]["lines"]))

    def test_cost_calculation_failure_does_not_rollback_final_usage(self):
        model = self._key()
        run_id = self._new_run()
        ledger = self.env["wd.agent.usage.ledger"]
        ledger.start_response(run_id, 1, model)
        with patch.object(
            WdAgentUsageCostService, "_record_finalized",
            side_effect=RuntimeError("simulated cost calculation failure"),
        ):
            ledger.finish_response(
                run_id, 1, response_status="completed", response_id="resp-cost-failure",
                actual_model=model,
                usage_details={
                    "usage_received": True,
                    "input_tokens": 3,
                    "cached_input_tokens": 0,
                    "cache_write_input_tokens": 0,
                    "output_tokens": 1,
                },
                function_call_count=0, function_call_elapsed_ms=0,
                function_elapsed_complete=True, hosted_ci_call_count=0,
                hosted_ci_container_refs=[],
            )
        with Registry(self.env.cr.dbname).cursor() as ledger_cr:
            ledger_env = api.Environment(ledger_cr, SUPERUSER_ID, {})
            response = ledger_env["wd.agent.usage.response"].search([
                ("run_id", "=", run_id), ("request_seq", "=", 1),
            ], limit=1)
            self.assertEqual(response.response_status, "completed")
            self.assertTrue(response.usage_received)
            self.assertEqual(response.input_tokens, 3)
        self.assertEqual(self._read_run_and_lines(run_id)["cost_status"], "pending")

    def test_ordinary_users_only_read_own_cost_rows_and_cannot_create_prices(self):
        users = self.env["res.users"].search([("share", "=", False)], order="id").filtered(
            lambda user: user.has_group("base.group_user")
            and not user.has_group("base.group_system")
        )[:2]
        if len(users) < 2:
            self.skipTest("Two ordinary internal users are required for cost access tests.")
        owner, other_user = users
        model = self._key()
        run_id = self._new_run(user=owner)
        self._finish_response(run_id, 1, requested_model=model, input_tokens=1)
        with Registry(self.env.cr.dbname).cursor() as ledger_cr:
            owner_env = api.Environment(ledger_cr, owner.id, {})
            other_env = api.Environment(ledger_cr, other_user.id, {})
            own_count = owner_env["wd.agent.usage.cost.snapshot"].search_count([
                ("run_id", "=", run_id),
            ])
            other_count = other_env["wd.agent.usage.cost.snapshot"].search_count([
                ("run_id", "=", run_id),
            ])
            self.assertGreater(own_count, 0)
            self.assertEqual(other_count, 0)
        with self.assertRaises(AccessError):
            self.env["wd.agent.price"].with_user(owner).create({
                "provider": "openai", "model_key": model, "metric": "input_uncached",
                "rate_usd_decimal": "1", "unit_divisor_decimal": "1",
                "unit_label": "token", "valid_from": fields.Date.today(),
                "source_url": "https://example.invalid/no-access",
            })
