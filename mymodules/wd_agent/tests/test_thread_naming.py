from types import SimpleNamespace
from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase
from odoo.tests import tagged

from ..models.agent_runtime import _ThreadTitleStreamFilter
from ..models.agent_thread import _DEFAULT_THREAD_NAME, WdAgentThread
from ..models.agent_runtime import WdAgentRuntime


@tagged("cc01")
class TestWdAgentThreadNaming(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.other_internal_user = cls.env["res.users"].search([
            ("id", "!=", cls.env.uid), ("share", "=", False),
        ], order="id").filtered(
            lambda user: user.has_group("base.group_user") and not user.has_group("base.group_system")
        )[:1]

    def setUp(self):
        super().setUp()
        self.threads = self.env["wd.agent.thread"]

    def test_new_thread_uses_default_and_pending_state(self):
        thread = self.threads.create({})
        self.assertEqual(thread.name, _DEFAULT_THREAD_NAME)
        self.assertEqual(thread.title_state, "pending")

    def test_manual_create_and_rename_lock_out_automatic_title(self):
        created_with_name = self.threads.create({"name": "Existing name"})
        self.assertEqual(created_with_name.title_state, "manual")

        thread = self.threads.create({})
        thread.write({"name": "User-maintained name"})
        self.assertEqual(thread.title_state, "manual")
        self.assertFalse(thread._finish_first_title_attempt("Generated title"))
        self.assertEqual(thread.name, "User-maintained name")
        self.assertEqual(thread.title_state, "manual")

    def test_manual_default_name_is_still_locked(self):
        thread = self.threads.create({})
        thread.write({"name": _DEFAULT_THREAD_NAME})
        self.assertEqual(thread.title_state, "manual")
        self.assertFalse(thread._finish_first_title_attempt("Generated title"))
        self.assertEqual(thread.name, _DEFAULT_THREAD_NAME)

    def test_auto_title_and_missing_title_have_terminal_states(self):
        titled = self.threads.create({})
        self.assertTrue(titled._finish_first_title_attempt("  Sunrise stock  "))
        self.assertEqual(titled.name, "Sunrise stock")
        self.assertEqual(titled.title_state, "auto")
        self.assertFalse(titled._finish_first_title_attempt("Second title"))
        self.assertEqual(titled.name, "Sunrise stock")

        attempted = self.threads.create({})
        self.assertFalse(attempted._finish_first_title_attempt(None))
        self.assertEqual(attempted.name, _DEFAULT_THREAD_NAME)
        self.assertEqual(attempted.title_state, "attempted")

    def test_public_write_cannot_set_title_state(self):
        thread = self.threads.create({})
        with self.assertRaises(AccessError):
            thread.write({"title_state": "auto"})

    def test_thread_title_filter_strips_marker_across_deltas(self):
        titles = []
        parser = _ThreadTitleStreamFilter(True, titles.append)
        visible = "".join([
            parser.feed("[[WD_AGENT_THREAD_TITLE:Sunrise "),
            parser.feed("current stock]]\nThe inventory view is ready."),
            parser.finish(),
        ])
        self.assertEqual(titles, ["Sunrise current stock"])
        self.assertEqual(visible, "The inventory view is ready.")

    def test_thread_title_filter_preserves_normal_or_incomplete_text(self):
        titles = []
        normal = _ThreadTitleStreamFilter(True, titles.append)
        visible = normal.feed("The requested view is ready.") + normal.finish()
        self.assertEqual(visible, "The requested view is ready.")
        self.assertFalse(titles)

        incomplete = _ThreadTitleStreamFilter(True, titles.append)
        visible = incomplete.feed("[[WD_AGENT_THREAD_TITLE:unfinished") + incomplete.finish()
        self.assertEqual(visible, "[[WD_AGENT_THREAD_TITLE:unfinished")

    def test_runtime_title_uses_same_responses_chain_and_keeps_user_text_clean(self):
        thread = self.threads.create({})
        message = self.env["wd.agent.message"].create({
            "thread_id": thread.id,
            "role": "user",
            "body": "查询 Sunrise 当前库存",
        })
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("wd_agent.openai_api_key", "test-api-key")
        params.set_param("wd_agent.model_id", "gpt-6-luna")

        first_response = SimpleNamespace(
            id="response-title-and-tool",
            usage=SimpleNamespace(
                input_tokens=10, output_tokens=4,
                input_tokens_details=SimpleNamespace(cached_tokens=1),
            ),
            output=[SimpleNamespace(
                type="function_call", name="describe_model", call_id="call-1", arguments="{}",
            )],
        )
        final_response = SimpleNamespace(
            id="response-final",
            usage=SimpleNamespace(
                input_tokens=12, output_tokens=3,
                input_tokens_details=SimpleNamespace(cached_tokens=2),
            ),
            output=[],
        )
        client = SimpleNamespace(
            conversations=SimpleNamespace(create=lambda: SimpleNamespace(id="conv-thread-title-test")),
            files=SimpleNamespace(delete=lambda file_id: None),
        )
        requests = []
        function_outputs = []

        def fake_stream(runtime, _client, **kwargs):
            requests.append(kwargs)
            title_filter = kwargs["title_filter"]
            deltas = (
                ("[[WD_AGENT_THREAD_TITLE:Sunrise inventory", first_response),
                ("]]\nChecking local stock.", final_response),
            ) if len(requests) == 1 else (("Inventory view is ready.", final_response),)
            for delta, _response in deltas:
                visible_delta = title_filter.feed(delta)
                if visible_delta:
                    kwargs["on_text"](visible_delta)
                    yield ("text", {"delta": visible_delta})
            remainder = title_filter.finish()
            if remainder:
                kwargs["on_text"](remainder)
                yield ("text", {"delta": remainder})
            return first_response if len(requests) == 1 else final_response

        def fake_execute(runtime, tool_name, arguments, *args, **kwargs):
            function_outputs.append((tool_name, arguments))
            return {"ok": True}

        input_items = [{"role": "user", "content": [{"type": "input_text", "text": message.body}]}]
        manifest = {"manifest_sha256": "manifest-test", "knowledge_block_sha256": "block-test"}
        with patch("openai.OpenAI", return_value=client), \
             patch.object(WdAgentRuntime, "_prepare_user_input_with_manifest", return_value=(input_items, manifest, {}, "")), \
             patch.object(WdAgentRuntime, "_stream_response", new=fake_stream), \
             patch.object(WdAgentRuntime, "_execute_tool", new=fake_execute), \
             patch.object(WdAgentRuntime, "_download_output_files", return_value=[]):
            events = list(self.env["wd.agent.runtime"].run_turn(thread, message))

        complete = next(data for kind, data in events if kind == "complete")
        self.assertEqual(complete["usage"]["responses_requests"], 2)
        self.assertEqual(complete["usage"]["function_calls"], 1)
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0]["instructions"], requests[1]["instructions"])
        self.assertNotIn("thread_title", [tool.get("name") for tool in self.env["wd.agent.runtime"]._tool_definitions(include_ci=False)])
        self.assertEqual(function_outputs, [("describe_model", {})])
        self.assertEqual(complete["text"], "Checking local stock.Inventory view is ready.")
        self.assertNotIn("WD_AGENT_THREAD_TITLE", complete["text"])
        self.assertEqual(thread.name, "Sunrise inventory")
        self.assertEqual(thread.title_state, "auto")

    def test_thread_record_rule_still_prevents_another_user_renaming(self):
        if not self.other_internal_user:
            self.skipTest("The database has no internal non-administrator user.")
        thread = self.threads.create({"name": "Owner only"})
        other_user_thread = thread.with_user(self.other_internal_user)
        with self.assertRaises(AccessError):
            other_user_thread.check_access("write")

    def test_title_write_failure_does_not_block_normal_task_completion(self):
        thread = self.threads.create({})
        message = self.env["wd.agent.message"].create({
            "thread_id": thread.id,
            "role": "user",
            "body": "Do a normal task",
        })
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("wd_agent.openai_api_key", "test-api-key")
        params.set_param("wd_agent.model_id", "gpt-6-luna")
        response = SimpleNamespace(
            id="response-title-write-failure",
            usage=SimpleNamespace(
                input_tokens=5, output_tokens=2,
                input_tokens_details=SimpleNamespace(cached_tokens=0),
            ),
            output=[],
        )
        client = SimpleNamespace(
            conversations=SimpleNamespace(create=lambda: SimpleNamespace(id="conv-title-write-failure")),
            files=SimpleNamespace(delete=lambda file_id: None),
        )

        def fake_stream(runtime, _client, **kwargs):
            visible = kwargs["title_filter"].feed(
                "[[WD_AGENT_THREAD_TITLE:Normal task]]\nThe task completed."
            )
            if visible:
                kwargs["on_text"](visible)
                yield ("text", {"delta": visible})
            remainder = kwargs["title_filter"].finish()
            if remainder:
                kwargs["on_text"](remainder)
                yield ("text", {"delta": remainder})
            return response

        def fail_title_write(*_args, **_kwargs):
            raise RuntimeError("synthetic title write failure")

        input_items = [{"role": "user", "content": [{"type": "input_text", "text": message.body}]}]
        manifest = {"manifest_sha256": "manifest-test", "knowledge_block_sha256": "block-test"}
        with patch("openai.OpenAI", return_value=client), \
             patch.object(WdAgentRuntime, "_prepare_user_input_with_manifest", return_value=(input_items, manifest, {}, "")), \
             patch.object(WdAgentRuntime, "_stream_response", new=fake_stream), \
             patch.object(WdAgentRuntime, "_download_output_files", return_value=[]), \
             patch.object(WdAgentThread, "_finish_first_title_attempt", new=fail_title_write):
            events = list(self.env["wd.agent.runtime"].run_turn(thread, message))

        complete = next(data for kind, data in events if kind == "complete")
        self.assertEqual(complete["text"], "The task completed.")
        self.assertEqual(complete["usage"]["responses_requests"], 1)
        self.assertEqual(thread.name, _DEFAULT_THREAD_NAME)
