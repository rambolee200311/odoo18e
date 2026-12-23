import uuid
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from odoo import SUPERUSER_ID, api
from odoo.exceptions import UserError
from odoo.modules.registry import Registry
from odoo.tests.common import TransactionCase
from odoo.tests import tagged

from ..models import agent_runtime as runtime_module
from ..models.runtime_logging import response_usage_details
from ..models.usage_ledger import WdAgentUsageLedger


class _RollbackTaskCursor(Exception):
    pass


@tagged("cc01")
class TestWdAgentUsageLedger(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = cls.env.ref("base.user_admin")

    def setUp(self):
        super().setUp()
        self._run_ids = []

    def tearDown(self):
        if self._run_ids:
            with Registry(self.env.cr.dbname).cursor() as ledger_cr:
                ledger_env = api.Environment(ledger_cr, SUPERUSER_ID, {})
                ledger_env["wd.agent.usage.run"].search([
                    ("run_id", "in", list(set(self._run_ids))),
                ]).unlink()
                ledger_cr.commit()
        super().tearDown()

    def _new_run(self, run_id=None, *, user=None, thread_id=910001, message_id=920001):
        run_id = run_id or uuid.uuid4().hex
        self._run_ids.append(run_id)
        user = user or self.admin
        result = self.env["wd.agent.usage.ledger"].start_run(
            run_id=run_id,
            user_id=user.id,
            company_id=user.company_id.id,
            thread_id=thread_id,
            message_id=message_id,
            task_kind="conversation",
        )
        self.assertTrue(result)
        return run_id

    def _read_run(self, run_id):
        with Registry(self.env.cr.dbname).cursor() as ledger_cr:
            ledger_env = api.Environment(ledger_cr, SUPERUSER_ID, {})
            run = ledger_env["wd.agent.usage.run"].search([("run_id", "=", run_id)], limit=1)
            if not run:
                return None
            return {
                "id": run.id,
                "user_id": run.user_id.id,
                "company_id": run.company_id.id,
                "thread_id": run.thread_id,
                "message_id": run.message_id,
                "task_status": run.task_status,
                "usage_status": run.usage_status,
                "response_count": run.response_count,
                "elapsed_ms": run.elapsed_ms,
                "elapsed_ms_known": run.elapsed_ms_known,
                "input_tokens": run.input_tokens,
                "input_tokens_known": run.input_tokens_known,
                "input_tokens_complete": run.input_tokens_complete,
                "cached_input_tokens": run.cached_input_tokens,
                "cached_input_tokens_known": run.cached_input_tokens_known,
                "cached_input_tokens_complete": run.cached_input_tokens_complete,
                "output_tokens": run.output_tokens,
                "output_tokens_known": run.output_tokens_known,
                "output_tokens_complete": run.output_tokens_complete,
                "function_call_count": run.function_call_count,
                "function_call_count_known": run.function_call_count_known,
                "function_call_count_complete": run.function_call_count_complete,
                "function_call_elapsed_ms": run.function_call_elapsed_ms,
                "function_call_elapsed_known": run.function_call_elapsed_known,
                "function_call_elapsed_complete": run.function_call_elapsed_complete,
                "hosted_ci_call_count": run.hosted_ci_call_count,
                "hosted_ci_call_count_complete": run.hosted_ci_call_count_complete,
                "hosted_ci_call_count_known": run.hosted_ci_call_count_known,
                "hosted_ci_session_count": run.hosted_ci_session_count,
                "hosted_ci_session_count_known": run.hosted_ci_session_count_known,
                "hosted_ci_session_count_complete": run.hosted_ci_session_count_complete,
                "manifest_sha256": run.knowledge_manifest_sha256,
            }

    def _read_responses(self, run_id):
        with Registry(self.env.cr.dbname).cursor() as ledger_cr:
            ledger_env = api.Environment(ledger_cr, SUPERUSER_ID, {})
            run = ledger_env["wd.agent.usage.run"].search([("run_id", "=", run_id)], limit=1)
            if not run:
                return []
            rows = ledger_env["wd.agent.usage.response"].search(
                [("run_record_id", "=", run.id)], order="request_seq",
            )
            return [{
                "run_id": row.run_id,
                "request_seq": row.request_seq,
                "response_id": row.response_id,
                "response_status": row.response_status,
                "usage_received": row.usage_received,
                "input_tokens": row.input_tokens,
                "input_tokens_known": row.input_tokens_known,
                "cached_input_tokens": row.cached_input_tokens,
                "cached_input_tokens_known": row.cached_input_tokens_known,
                "output_tokens": row.output_tokens,
                "output_tokens_known": row.output_tokens_known,
                "function_call_count": row.function_call_count,
                "function_call_count_known": row.function_call_count_known,
                "function_call_elapsed_ms": row.function_call_elapsed_ms,
                "function_call_elapsed_known": row.function_call_elapsed_known,
                "function_elapsed_complete": row.function_elapsed_complete,
                "hosted_ci_call_count": row.hosted_ci_call_count,
                "hosted_ci_call_count_known": row.hosted_ci_call_count_known,
                "hosted_ci_session_count_known": row.hosted_ci_session_count_known,
                "hosted_ci_container_refs_json": row.hosted_ci_container_refs_json,
            } for row in rows]

    def _count_as_user(self, model_name, user_id, run_id):
        with Registry(self.env.cr.dbname).cursor() as ledger_cr:
            ledger_env = api.Environment(ledger_cr, user_id, {})
            return ledger_env[model_name].search_count([("run_id", "=", run_id)])

    @contextmanager
    def _temporary_provider_key(self):
        params = self.env["ir.config_parameter"].sudo()
        old_value = params.get_param("wd_agent.openai_api_key")
        params.set_param("wd_agent.openai_api_key", "unit-test-only")
        try:
            yield
        finally:
            if old_value:
                params.set_param("wd_agent.openai_api_key", old_value)
            else:
                params.search([("key", "=", "wd_agent.openai_api_key")]).unlink()

    @staticmethod
    def _provider_response(response_id="resp-ledger-test", *, usage=None, output=None, status="completed"):
        if usage is None:
            usage = SimpleNamespace(
                input_tokens=12,
                output_tokens=5,
                total_tokens=17,
                input_tokens_details=SimpleNamespace(cached_tokens=0, cache_write_tokens=None),
                output_tokens_details=SimpleNamespace(reasoning_tokens=0),
            )
        return SimpleNamespace(
            id=response_id,
            model="gpt-6-luna-2026-12-01",
            status=status,
            usage=usage,
            output=list(output or []),
            incomplete_details=None,
        )

    def _run_with_fake_provider(self, thread, message, *, response=None, provider_error=None,
                                terminal_event_type="response.completed", fail_ledger=False):
        response = response or self._provider_response()
        run_id = uuid.uuid4().hex
        self._run_ids.append(run_id)

        class FakeOpenAI:
            def __init__(self, *args, **kwargs):
                self.conversations = SimpleNamespace(
                    create=lambda: SimpleNamespace(id="conv-usage-ledger-test"),
                )
                self.files = SimpleNamespace(delete=lambda _file_id: None)

                def create(**_payload):
                    if provider_error:
                        raise provider_error
                    return iter([SimpleNamespace(type=terminal_event_type, response=response)])

                self.responses = SimpleNamespace(create=create)

        uuid_patch = patch.object(runtime_module.uuid, "uuid4", return_value=SimpleNamespace(hex=run_id))
        openai_patch = patch("openai.OpenAI", FakeOpenAI)
        ledger_patch = patch.object(WdAgentUsageLedger, "_write_independently", return_value=False)

        def consume():
            try:
                return list(self.env["wd.agent.runtime"].run_turn(thread, message))
            except UserError as exc:
                return [("error", {"message": str(exc)})]

        with self._temporary_provider_key(), uuid_patch, openai_patch:
            if fail_ledger:
                with ledger_patch:
                    events = consume()
            else:
                events = consume()
        return run_id, events

    def test_nullable_usage_known_zero_partial_and_request_idempotency(self):
        known_zero_run = self._new_run()
        ledger = self.env["wd.agent.usage.ledger"]
        ledger.start_response(known_zero_run, 1, "gpt-6-luna")
        ledger.start_response(known_zero_run, 1, "gpt-6-luna")
        known_zero = {
            "usage_received": True,
            "input_tokens": 0,
            "cached_input_tokens": 0,
            "output_tokens": 0,
        }
        ledger.finish_response(
            known_zero_run, 1, response_status="completed", response_id="resp-zero",
            actual_model="gpt-6-luna-2026-12-01", usage_details=known_zero,
            function_call_count=0, function_call_elapsed_ms=0, function_elapsed_complete=True,
            hosted_ci_call_count=0, hosted_ci_container_refs=[],
        )
        ledger.finish_response(
            known_zero_run, 1, response_status="completed", response_id="resp-zero",
            actual_model="gpt-6-luna-2026-12-01", usage_details=known_zero,
            function_call_count=0, function_call_elapsed_ms=0, function_elapsed_complete=True,
            hosted_ci_call_count=0, hosted_ci_container_refs=[],
        )
        ledger.finish_run(known_zero_run, "completed", 25)
        known_zero_result = self._read_run(known_zero_run)
        self.assertEqual(known_zero_result["response_count"], 1)
        self.assertEqual(known_zero_result["input_tokens"], 0)
        self.assertTrue(known_zero_result["input_tokens_known"])
        self.assertTrue(known_zero_result["input_tokens_complete"])
        self.assertEqual(known_zero_result["cached_input_tokens"], 0)
        self.assertTrue(known_zero_result["cached_input_tokens_known"])
        self.assertEqual(known_zero_result["usage_status"], "complete")

        unknown_run = self._new_run()
        ledger.start_response(unknown_run, 1, "gpt-6-luna")
        ledger.finish_response(
            unknown_run, 1, response_status="completed", response_id="resp-no-usage",
            actual_model="gpt-6-luna-2026-12-01", usage_details=response_usage_details(None),
            function_call_count=0, function_call_elapsed_ms=0, function_elapsed_complete=True,
            hosted_ci_call_count=0, hosted_ci_container_refs=[],
        )
        ledger.finish_run(unknown_run, "completed", 30)
        unknown_result = self._read_run(unknown_run)
        self.assertEqual(unknown_result["input_tokens"], 0)
        self.assertFalse(unknown_result["input_tokens_known"])
        self.assertEqual(unknown_result["usage_status"], "unavailable")
        self.assertFalse(self._read_responses(unknown_run)[0]["usage_received"])
        self.assertFalse(self._read_responses(unknown_run)[0]["input_tokens_known"])

        partial_run = self._new_run()
        ledger.start_response(partial_run, 1, "gpt-6-luna")
        ledger.finish_response(
            partial_run, 1, response_status="completed", usage_details={
                "usage_received": True, "input_tokens": 50,
                "cached_input_tokens": 10, "output_tokens": 3,
            }, function_call_count=0, function_call_elapsed_ms=0,
            function_elapsed_complete=True, hosted_ci_call_count=0, hosted_ci_container_refs=[],
        )
        ledger.start_response(partial_run, 2, "gpt-6-luna")
        ledger.finish_response(
            partial_run, 2, response_status="completed", usage_details={
                "usage_received": True, "input_tokens": 20,
                "cached_input_tokens": None, "output_tokens": 4,
            }, function_call_count=0, function_call_elapsed_ms=0,
            function_elapsed_complete=True, hosted_ci_call_count=0, hosted_ci_container_refs=[],
        )
        ledger.finish_run(partial_run, "completed", 55)
        partial_result = self._read_run(partial_run)
        self.assertEqual(partial_result["input_tokens"], 70)
        self.assertTrue(partial_result["input_tokens_known"])
        self.assertTrue(partial_result["input_tokens_complete"])
        self.assertEqual(partial_result["cached_input_tokens"], 10)
        self.assertTrue(partial_result["cached_input_tokens_known"])
        self.assertFalse(partial_result["cached_input_tokens_complete"])
        self.assertEqual(partial_result["output_tokens"], 7)
        self.assertEqual(partial_result["usage_status"], "partial")

    def test_pending_response_survives_as_pending_verification(self):
        run_id = self._new_run()
        ledger = self.env["wd.agent.usage.ledger"]
        ledger.start_response(run_id, 1, "gpt-6-luna")
        ledger.finish_run(run_id, "failed", 100)
        self.assertEqual(self._read_run(run_id)["usage_status"], "pending_verification")
        self.assertEqual(self._read_responses(run_id)[0]["response_status"], "pending")

    def test_abrupt_worker_exit_leaves_durable_pending_run_and_response(self):
        run_id = self._new_run()
        self.env["wd.agent.usage.ledger"].start_response(run_id, 1, "gpt-6-luna")
        # 这是 Provider 调用前已持久化的边界；不写入终态
        # 用于模拟进程来不及报告结果即结束。
        run = self._read_run(run_id)
        response = self._read_responses(run_id)[0]
        self.assertEqual(run["task_status"], "running")
        self.assertEqual(run["usage_status"], "pending_verification")
        self.assertEqual(response["response_status"], "pending")
        self.assertFalse(response["usage_received"])

    def test_deleting_thread_does_not_delete_usage_run(self):
        run_id = uuid.uuid4().hex
        self._run_ids.append(run_id)
        with Registry(self.env.cr.dbname).cursor() as setup_cr:
            setup_env = api.Environment(setup_cr, self.admin.id, {})
            thread = setup_env["wd.agent.thread"].create({"name": "Usage Ledger retention test"})
            message = setup_env["wd.agent.message"].create({
                "thread_id": thread.id,
                "role": "user",
                "body": "test-only",
            })
            thread_id, message_id = thread.id, message.id
            setup_cr.commit()

        self.env["wd.agent.usage.ledger"].start_run(
            run_id=run_id,
            user_id=self.admin.id,
            company_id=self.admin.company_id.id,
            thread_id=thread_id,
            message_id=message_id,
            task_kind="conversation",
        )
        with Registry(self.env.cr.dbname).cursor() as delete_cr:
            delete_env = api.Environment(delete_cr, SUPERUSER_ID, {})
            delete_env["wd.agent.thread"].browse(thread_id).unlink()
            delete_cr.commit()

        run = self._read_run(run_id)
        self.assertEqual(run["thread_id"], thread_id)
        self.assertEqual(run["message_id"], message_id)
        with Registry(self.env.cr.dbname).cursor() as verify_cr:
            verify_env = api.Environment(verify_cr, SUPERUSER_ID, {})
            self.assertFalse(verify_env["wd.agent.thread"].browse(thread_id).exists())
            self.assertFalse(verify_env["wd.agent.message"].browse(message_id).exists())

    def test_function_and_hosted_ci_usage_facts_are_aggregated(self):
        run_id = self._new_run()
        ledger = self.env["wd.agent.usage.ledger"]
        ledger.update_run_metadata(run_id, hosted_ci_enabled=True)
        ledger.start_response(run_id, 1, "gpt-6-luna")

        function_call = SimpleNamespace(type="function_call")
        ci_call_a = SimpleNamespace(type="code_interpreter_call", container_id="ci-session-a")
        ci_call_b = SimpleNamespace(type="code_interpreter_call", container_id="ci-session-a")
        function_count, ci_count, container_refs = runtime_module._response_usage_call_facts(
            SimpleNamespace(output=[function_call, function_call, ci_call_a, ci_call_b]),
        )
        self.assertEqual((function_count, ci_count, container_refs), (2, 2, ["ci-session-a"]))

        ledger.finish_response(
            run_id,
            1,
            response_status="completed",
            response_id="resp-tools",
            actual_model="gpt-6-luna-2026-12-01",
            usage_details={
                "usage_received": True,
                "input_tokens": 10,
                "cached_input_tokens": 0,
                "output_tokens": 5,
            },
            function_call_count=function_count,
            function_call_elapsed_ms=42,
            function_elapsed_complete=True,
            hosted_ci_call_count=ci_count,
            hosted_ci_container_refs=container_refs,
        )
        ledger.finish_run(run_id, "completed", 123)

        run = self._read_run(run_id)
        self.assertEqual(run["elapsed_ms"], 123)
        self.assertTrue(run["elapsed_ms_known"])
        self.assertEqual(run["function_call_count"], 2)
        self.assertTrue(run["function_call_count_complete"])
        self.assertEqual(run["function_call_elapsed_ms"], 42)
        self.assertTrue(run["function_call_elapsed_complete"])
        self.assertEqual(run["hosted_ci_call_count"], 2)
        self.assertTrue(run["hosted_ci_call_count_complete"])
        self.assertEqual(run["hosted_ci_session_count"], 1)
        self.assertTrue(run["hosted_ci_session_count_complete"])
        response = self._read_responses(run_id)[0]
        self.assertEqual(response["hosted_ci_container_refs_json"], '["ci-session-a"]')

    def test_new_thread_first_task_and_followup_survive_main_cursor_rollback(self):
        config = self.env["ir.config_parameter"].sudo()
        old_value = config.get_param("wd_agent.openai_api_key")
        config.set_param("wd_agent.openai_api_key", "unit-test-only")
        task_refs = []
        try:
            try:
                with self.env.cr.savepoint():
                    thread = self.env["wd.agent.thread"].create({"name": "Usage Ledger rollback test"})
                    first_message = self.env["wd.agent.message"].create({
                        "thread_id": thread.id, "role": "user", "body": "Synthetic task one",
                    })
                    first_run_id, first_events = self._run_with_fake_provider(thread, first_message)
                    task_refs.append((thread.id, first_message.id, first_run_id))
                    self.assertTrue(any(kind == "complete" for kind, _data in first_events))
                    first_result = self._read_run(first_run_id)
                    self.assertEqual(first_result["thread_id"], thread.id)
                    self.assertEqual(first_result["message_id"], first_message.id)
                    self.assertEqual(first_result["task_status"], "completed")
                    self.assertEqual(first_result["usage_status"], "complete")

                    second_message = self.env["wd.agent.message"].create({
                        "thread_id": thread.id, "role": "user", "body": "Synthetic follow-up",
                    })
                    second_run_id, second_events = self._run_with_fake_provider(
                        thread, second_message, response=self._provider_response("resp-ledger-followup"),
                    )
                    task_refs.append((thread.id, second_message.id, second_run_id))
                    self.assertTrue(any(kind == "complete" for kind, _data in second_events))
                    second_result = self._read_run(second_run_id)
                    self.assertEqual(second_result["thread_id"], thread.id)
                    self.assertEqual(second_result["message_id"], second_message.id)
                    raise _RollbackTaskCursor()
            except _RollbackTaskCursor:
                pass
        finally:
            if old_value:
                config.set_param("wd_agent.openai_api_key", old_value)
            else:
                config.search([("key", "=", "wd_agent.openai_api_key")]).unlink()

        thread_id = task_refs[0][0]
        self.env["wd.agent.thread"].invalidate_model()
        self.env["wd.agent.message"].invalidate_model()
        self.assertFalse(self.env["wd.agent.thread"].browse(thread_id).exists())
        for _thread_id, message_id, run_id in task_refs:
            self.assertFalse(self.env["wd.agent.message"].browse(message_id).exists())
            self.assertIsNotNone(self._read_run(run_id))
        with Registry(self.env.cr.dbname).cursor() as ledger_cr:
            ledger_env = api.Environment(ledger_cr, SUPERUSER_ID, {})
            runs = ledger_env["wd.agent.usage.run"].search([("thread_id", "=", thread_id)])
            self.assertEqual(len(runs), 2)

    def test_runtime_continues_when_ledger_writer_fails(self):
        thread = self.env["wd.agent.thread"].create({"name": "Usage writer failure test"})
        message = self.env["wd.agent.message"].create({
            "thread_id": thread.id, "role": "user", "body": "Synthetic task",
        })
        run_id, events = self._run_with_fake_provider(thread, message, fail_ledger=True)
        self.assertTrue(any(kind == "complete" for kind, _data in events))
        self.assertFalse(self._read_run(run_id))

    def test_provider_timeout_keeps_attempted_response_unknown(self):
        thread = self.env["wd.agent.thread"].create({"name": "Usage timeout test"})
        message = self.env["wd.agent.message"].create({
            "thread_id": thread.id, "role": "user", "body": "Synthetic task",
        })
        run_id = uuid.uuid4().hex
        self._run_ids.append(run_id)

        class FakeOpenAI:
            def __init__(self, *args, **kwargs):
                self.conversations = SimpleNamespace(create=lambda: SimpleNamespace(id="conv-timeout-test"))
                self.files = SimpleNamespace(delete=lambda _file_id: None)
                self.responses = SimpleNamespace(create=lambda **_payload: (_ for _ in ()).throw(TimeoutError()))

        with self._temporary_provider_key(), \
             patch.object(runtime_module.uuid, "uuid4", return_value=SimpleNamespace(hex=run_id)), \
             patch("openai.OpenAI", FakeOpenAI):
            with self.assertRaises(UserError):
                list(self.env["wd.agent.runtime"].run_turn(thread, message))

        run = self._read_run(run_id)
        response = self._read_responses(run_id)[0]
        self.assertEqual(run["task_status"], "failed")
        self.assertEqual(run["usage_status"], "pending_verification")
        self.assertEqual(response["response_status"], "pending_verification")
        self.assertFalse(response["usage_received"])
        self.assertFalse(response["input_tokens_known"])

    def test_incomplete_response_usage_is_kept_separate_from_task_status(self):
        thread = self.env["wd.agent.thread"].create({"name": "Usage incomplete test"})
        message = self.env["wd.agent.message"].create({
            "thread_id": thread.id, "role": "user", "body": "Synthetic incomplete task",
        })
        response = self._provider_response("resp-ledger-incomplete", status="incomplete")
        response.incomplete_details = SimpleNamespace(reason="max_output_tokens")
        run_id, events = self._run_with_fake_provider(
            thread, message, response=response, terminal_event_type="response.incomplete",
        )
        run = self._read_run(run_id)
        ledger_response = self._read_responses(run_id)[0]
        self.assertTrue(any(kind == "incomplete" for kind, _data in events))
        self.assertEqual(run["task_status"], "incomplete")
        self.assertEqual(run["usage_status"], "complete")
        self.assertEqual(ledger_response["response_status"], "incomplete")
        self.assertTrue(ledger_response["usage_received"])

    def test_provider_failed_response_keeps_final_usage(self):
        thread = self.env["wd.agent.thread"].create({"name": "Usage provider failure test"})
        message = self.env["wd.agent.message"].create({
            "thread_id": thread.id, "role": "user", "body": "Synthetic provider failure",
        })
        response = self._provider_response("resp-ledger-failed", status="failed")
        run_id, _events = self._run_with_fake_provider(
            thread, message, response=response, terminal_event_type="response.failed",
        )
        run = self._read_run(run_id)
        ledger_response = self._read_responses(run_id)[0]
        self.assertEqual(run["task_status"], "failed")
        self.assertEqual(run["usage_status"], "complete")
        self.assertEqual(ledger_response["response_status"], "failed")
        self.assertTrue(ledger_response["usage_received"])

    def test_ordinary_users_only_read_their_own_usage_rows(self):
        users = self.env["res.users"].search([("share", "=", False)], order="id").filtered(
            lambda user: user.has_group("base.group_user")
            and not user.has_group("base.group_system")
        )[:2]
        if len(users) < 2:
            self.skipTest("Two ordinary internal users are required for Usage Ledger access tests.")
        owner, other_user = users
        run_id = self._new_run(user=owner)
        self.env["wd.agent.usage.ledger"].start_response(run_id, 1, "gpt-6-luna")
        self.env["wd.agent.usage.ledger"].finish_response(
            run_id, 1, response_status="completed", usage_details={
                "usage_received": True, "input_tokens": 2,
                "cached_input_tokens": 0, "output_tokens": 1,
            }, function_call_count=0, function_call_elapsed_ms=0,
            function_elapsed_complete=True, hosted_ci_call_count=0, hosted_ci_container_refs=[],
        )
        self.assertEqual(self._count_as_user("wd.agent.usage.run", owner.id, run_id), 1)
        self.assertEqual(self._count_as_user("wd.agent.usage.run", other_user.id, run_id), 0)
        self.assertEqual(self._count_as_user("wd.agent.usage.response", other_user.id, run_id), 0)
