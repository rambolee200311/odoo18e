import json
import logging
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase
from odoo.tests import tagged

from ..models.agent_access import AgentObjectAccessError
from ..models.agent_runtime import WdAgentRuntime
from ..models.runtime_logging import log_function_failure
from ..models.view_generator_utils import AgentInternalAccessError


@tagged("cc01")
class TestWdAgentFunctionFailureLogging(TransactionCase):
    def test_owner_view_group_membership_is_not_resource_ownership(self):
        partner_model = self.env["res.partner"].sudo()
        user_model = self.env["res.users"].sudo()
        group_model = self.env["res.groups"].sudo()
        partners = partner_model.search([
            ("user_ids", "=", False), ("company_id", "=", False),
        ], limit=2, order="id")
        if len(partners) < 2:
            self.skipTest("Two unassigned test contacts are required to exercise view-group membership.")
        user_group_id = self.env.ref("base.group_user").id
        owner = user_model.create({
            "name": "Synthetic Agent View Owner",
            "login": f"wd-agent-view-owner-{uuid.uuid4().hex}",
            "partner_id": partners[0].id,
            "groups_id": [Command.set([user_group_id])],
        })
        other = user_model.create({
            "name": "Synthetic Agent View Other",
            "login": f"wd-agent-view-other-{uuid.uuid4().hex}",
            "partner_id": partners[1].id,
            "groups_id": [Command.set([user_group_id])],
        })
        group = group_model.create({
            "name": f"BeeSmart Agent View User {owner.id}",
            "users": [Command.set([owner.id, other.id])],
        })

        resolved = self.env["wd.agent.view.generator"]._owner_group(owner.id)
        self.assertEqual(resolved, group)
        self.assertEqual(set(group.users.ids), {owner.id, other.id})

    def test_function_exception_logs_error_traceback_ids_permission_and_redacted_parameters(self):
        thread = self.env["wd.agent.thread"].create({"name": "Function logging test"})
        message = self.env["wd.agent.message"].create({
            "thread_id": thread.id,
            "role": "user",
            "body": "Synthetic logging probe",
        })
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("wd_agent.openai_api_key", "test-api-key")
        params.set_param("wd_agent.model_id", "logging-test-model")

        call_response = SimpleNamespace(
            id="resp-function-failure-test",
            usage=None,
            output=[SimpleNamespace(
                type="function_call",
                name="search_records",
                call_id="call-function-failure-test",
                arguments=json.dumps({
                    "model": "res.partner",
                    "fields": ["name", "email"],
                    "domain": [["name", "ilike", "Sensitive Customer Name"]],
                    "api_key": "sk-test-sensitive-value-12345",
                }),
            )],
        )
        final_response = SimpleNamespace(id="resp-function-final-test", usage=None, output=[])
        responses = [call_response, final_response]
        client = SimpleNamespace(
            conversations=SimpleNamespace(create=lambda: SimpleNamespace(id="conv-function-log-test")),
            files=SimpleNamespace(delete=lambda _file_id: None),
        )

        def fake_stream(_runtime, _client, **_kwargs):
            response = responses.pop(0)
            if False:
                yield None
            return response

        def fail_function(*_args, **_kwargs):
            raise AgentObjectAccessError(
                "object_agent_denied",
                "Agent Object Access denied this operation.",
                model_name="res.partner",
                field_name="email",
                operation="read",
                check_layer="agent_object_access_grant",
                denial_reason="operation_not_granted",
                permission_condition="active Agent grant has perm_read=false",
            )

        runtime_module = __import__(
            "odoo.addons.wd_agent.models.agent_runtime",
            fromlist=["WdAgentRuntime"],
        )
        manifest = {"manifest_sha256": "manifest-test", "knowledge_block_sha256": "block-test"}
        user_input = [{"role": "user", "content": [{"type": "input_text", "text": message.body}]}]

        with patch("openai.OpenAI", return_value=client), \
             patch.object(WdAgentRuntime, "_prepare_user_input_with_manifest", return_value=(user_input, manifest, {}, "")), \
             patch.object(WdAgentRuntime, "_stream_response", new=fake_stream), \
             patch.object(WdAgentRuntime, "_execute_tool", new=fail_function), \
             patch.object(WdAgentRuntime, "_download_output_files", return_value=[]), \
             self.assertLogs(runtime_module.__name__, level="ERROR") as captured:
            events = list(self.env["wd.agent.runtime"].run_turn(thread, message))

        self.assertTrue(any(kind == "complete" for kind, _value in events))
        log_text = "\n".join(captured.output)
        self.assertNotIn("Traceback (most recent call last)", log_text)
        self.assertIn("AgentObjectAccessError", log_text)
        self.assertNotIn("Sensitive Customer Name", log_text)
        self.assertNotIn("sk-test-sensitive-value-12345", log_text)
        self.assertNotIn("test-api-key", log_text)
        payload_text = log_text.split("WD_AGENT_FUNCTION_FAILED ", 1)[1].splitlines()[0]
        payload = json.loads(payload_text)
        self.assertEqual(payload["thread_id"], thread.id)
        self.assertEqual(payload["task_id"], payload["run_id"])
        self.assertEqual(payload["message_id"], message.id)
        self.assertEqual(payload["response_id"], "resp-function-failure-test")
        self.assertEqual(payload["function_call_id"], "call-function-failure-test")
        self.assertEqual(payload["user_id"], self.env.uid)
        self.assertEqual(payload["function_name"], "search_records")
        self.assertEqual(payload["parameters"]["model"], "res.partner")
        self.assertEqual(payload["parameters"]["fields"], ["name", "email"])
        self.assertEqual(payload["parameters"]["domain"]["conditions"][0], {
            "field": "name", "operator": "ilike", "value_type": "str",
        })
        self.assertEqual(payload["permission_check"]["check_layer"], "agent_object_access_grant")
        self.assertEqual(payload["permission_check"]["model"], "res.partner")
        self.assertEqual(payload["permission_check"]["field"], "email")
        self.assertEqual(payload["permission_check"]["operation"], "read")
        self.assertEqual(payload["permission_check"]["denial_reason"], "operation_not_granted")

    def test_unexpected_program_exception_keeps_error_traceback(self):
        runtime_module = __import__(
            "odoo.addons.wd_agent.models.runtime_logging",
            fromlist=["log_function_failure"],
        )
        try:
            raise RuntimeError("synthetic program failure")
        except RuntimeError as exc:
            with self.assertLogs(runtime_module.__name__, level="ERROR") as captured:
                log_function_failure(
                    logging.getLogger(runtime_module.__name__),
                    exc,
                    {"event": "function_call_failed", "thread_id": 1, "user_id": self.env.uid},
                    include_traceback=True,
                )
        self.assertIn("Traceback (most recent call last)", "\n".join(captured.output))
