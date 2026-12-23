import base64
import hashlib
import json
import uuid
from types import SimpleNamespace
from unittest.mock import Mock, patch

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase
from odoo.tests import tagged

from ..controllers.main import _validate_knowledge_selection
from ..models.agent_message import WdAgentMessage
from ..models.agent_runtime import (
    _REFERENCE_KNOWLEDGE_INSTRUCTION,
    _USER_SELECTED_SKILL_INSTRUCTION,
    WdAgentRuntime,
)


@tagged("cc01", "ccsec01")
class TestWdAgentRuntimeKnowledge(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = cls.env.ref("base.user_admin")
        cls.regular_user = cls.env["res.users"].search([("share", "=", False)], order="id").filtered(
            lambda user: user.has_group("base.group_user") and not user.has_group("base.group_system")
        )[:1]

    def setUp(self):
        super().setUp()
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("wd_agent.hosted_ci_runtime_enabled", "True")
        params.set_param("wd_agent.local_data_workspace_enabled", "True")
        self.documents = self.env["wd.agent.knowledge.document"].with_user(self.admin)
        self.versions = self.env["wd.agent.knowledge.version"].with_user(self.admin)
        self.runtime = self.env["wd.agent.runtime"].with_user(self.admin)

    def _document(self, kind, body, *, aliases="", model_hints="", mapping_ids=None, active=True, publish=True, code=None):
        code = code or f"test.{kind}.{uuid.uuid4().hex}"
        document = self.documents.create({
            "code": code,
            "name": code,
            "kind": kind,
            "active": active,
            "aliases": aliases,
            "model_hints": model_hints,
            "mapping_ids": [(6, 0, mapping_ids or [])],
        })
        version = self.versions.create({
            "document_id": document.id,
            "markdown_body": body,
            "change_summary": "Runtime knowledge test fixture",
        })
        if publish:
            version.action_publish()
        return document

    def _message(self, body, *, mode="auto", selected=None, context=None):
        thread = self.env["wd.agent.thread"].with_user(self.admin).create({
            "name": "Runtime knowledge test",
        })
        return self.env["wd.agent.message"].with_user(self.admin).create({
            "thread_id": thread.id,
            "role": "user",
            "body": body,
            "knowledge_mode": mode,
            "knowledge_selection_ids": [(6, 0, selected.ids if selected else [])],
            "context_snapshot": json.dumps(context or {}, ensure_ascii=False),
        })

    def test_auto_selects_catalog_metadata_and_loads_skill_mappings_once(self):
        mapping = self._document("mapping", "Mapping body", aliases="alpha phrase")
        skill = self._document("skill", "Skill body", aliases="skill phrase", mapping_ids=[mapping.id])
        message = self._message("alpha phrase plus skill phrase")

        selected, warnings = self.runtime._resolve_knowledge_documents(message)

        by_code = {item["document"].code: item for item in selected}
        self.assertEqual(set(by_code), {mapping.code, skill.code})
        self.assertFalse(warnings)
        mapping_sources = {item["source"] for item in by_code[mapping.code]["sources"]}
        self.assertEqual(mapping_sources, {"skill_association"})
        skill_sources = {item["source"] for item in by_code[skill.code]["sources"]}
        self.assertEqual(skill_sources, {"auto"})

    def test_manual_selects_skills_and_ignores_legacy_mapping_ids(self):
        mapping = self._document("mapping", "Manual body", aliases="not in this request")
        related_skill = self._document("skill", "Related skill body", aliases="unmatched skill", mapping_ids=[mapping.id])
        message = self._message("unrelated task", mode="manual", selected=mapping)

        selected, warnings = self.runtime._resolve_knowledge_documents(message)

        self.assertFalse(selected)
        self.assertEqual(warnings, [{
            "type": "manual_mapping_selection_ignored",
            "document_id": mapping.id,
        }])

        selected_skill = self._message("unrelated task", mode="manual", selected=related_skill)
        selected, warnings = self.runtime._resolve_knowledge_documents(selected_skill)
        self.assertEqual({item["document"].id for item in selected}, {mapping.id, related_skill.id})
        self.assertFalse(warnings)
        skill_sources = next(item["sources"] for item in selected if item["document"].id == related_skill.id)
        self.assertEqual(skill_sources[0]["source"], "manual")
        mapping_sources = next(item["sources"] for item in selected if item["document"].id == mapping.id)
        self.assertEqual({item["source"] for item in mapping_sources}, {"skill_association"})

    def test_auto_plus_manual_unions_and_all_uses_only_readable_published_documents(self):
        auto_document = self._document("mapping", "Auto body", aliases="auto beacon")
        manual_mapping = self._document("mapping", "Manual mapping body")
        manual_document = self._document("skill", "Manual body", aliases="never matched", mapping_ids=[manual_mapping.id])
        message = self._message("auto beacon", mode="auto_plus_manual", selected=manual_document)
        selected, warnings = self.runtime._resolve_knowledge_documents(message)
        selected_ids = {item["document"].id for item in selected}
        self.assertEqual(selected_ids, {auto_document.id, manual_document.id, manual_mapping.id})
        self.assertFalse(warnings)

        all_message = self._message("no matching terms", mode="all")
        all_selected, all_warnings = self.runtime._resolve_knowledge_documents(all_message)
        all_ids = {item["document"].id for item in all_selected}
        available = self.documents.search([
            ("active", "=", True), ("current_published_version_id", "!=", False),
        ])
        skills = available.filtered(lambda document: document.kind == "skill")
        expected_ids = set(skills.ids)
        expected_ids.update(
            mapping.id for skill in skills for mapping in skill.mapping_ids if mapping in available
        )
        self.assertEqual(all_ids, expected_ids)
        self.assertFalse(all_warnings)
        self.assertTrue(all(item["document"].current_published_version_id for item in all_selected))

    def test_auto_keeps_mapping_discovery_when_only_linked_skill_is_unavailable(self):
        disabled_mapping = self._document("mapping", "Disabled skill fallback", aliases="fallback marker")
        self._document(
            "skill", "Disabled skill body", aliases="fallback skill marker",
            mapping_ids=[disabled_mapping.id], active=False,
        )
        unpublished_mapping = self._document("mapping", "Unpublished skill fallback", aliases="fallback marker")
        self._document(
            "skill", "Unpublished skill body", aliases="fallback skill marker",
            mapping_ids=[unpublished_mapping.id], publish=False,
        )
        unavailable_mapping = self._document(
            "mapping", "Unavailable mapping", aliases="fallback marker", active=False,
        )
        message = self._message("fallback marker")

        selected, warnings = self.runtime._resolve_knowledge_documents(message)

        self.assertEqual(
            {item["document"].id for item in selected},
            {disabled_mapping.id, unpublished_mapping.id},
        )
        self.assertNotIn(unavailable_mapping.id, {item["document"].id for item in selected})
        self.assertTrue(all(item["document"].kind == "mapping" for item in selected))
        self.assertFalse(warnings)

    def test_auto_no_match_stays_empty_and_legacy_order_route_remains_narrow(self):
        empty_message = self._message("unmatched synthetic phrase")
        empty, warnings = self.runtime._resolve_knowledge_documents(empty_message)
        self.assertFalse(empty)
        self.assertFalse(warnings)

        self.documents._backfill_legacy_skill_selection_metadata()
        generic_order = self._message("show all orders")
        selected, warnings = self.runtime._resolve_knowledge_documents(generic_order)
        codes = {item["document"].code for item in selected}
        self.assertTrue({
            "mapping.inbound_order", "mapping.outbound_order",
            "skill.inbound_order", "skill.outbound_order",
        }.issubset(codes))
        self.assertFalse(warnings)

    def test_specific_order_skill_prevents_generic_order_fallback(self):
        legacy_pairs = (
            ("test.mapping.inbound_route", "test.skill.inbound_route"),
            ("test.mapping.outbound_route", "test.skill.outbound_route"),
        )
        inbound_mapping = self._document(
            "mapping", "Inbound map", code=legacy_pairs[0][0],
        )
        inbound_skill = self._document(
            "skill", "Inbound skill", model_hints="test.inbound.order.model",
            mapping_ids=[inbound_mapping.id], code=legacy_pairs[0][1],
        )
        outbound_mapping = self._document(
            "mapping", "Outbound map", code=legacy_pairs[1][0],
        )
        outbound_skill = self._document(
            "skill", "Outbound skill", aliases="outbound-only marker",
            mapping_ids=[outbound_mapping.id], code=legacy_pairs[1][1],
        )
        runtime_module = __import__(
            "odoo.addons.wd_agent.models.agent_runtime",
            fromlist=["_LEGACY_ORDER_KNOWLEDGE_PAIRS"],
        )

        with patch.object(runtime_module, "_LEGACY_ORDER_KNOWLEDGE_PAIRS", legacy_pairs):
            specific_message = self._message(
                "show orders", context={"active_model": "test.inbound.order.model"},
            )
            specific, specific_warnings = self.runtime._resolve_knowledge_documents(specific_message)
            specific_ids = {item["document"].id for item in specific}
            self.assertTrue({inbound_mapping.id, inbound_skill.id}.issubset(specific_ids))
            self.assertNotIn(outbound_skill.id, specific_ids)
            self.assertFalse(specific_warnings)

            generic_message = self._message("show all orders")
            generic, generic_warnings = self.runtime._resolve_knowledge_documents(generic_message)
            generic_ids = {item["document"].id for item in generic}
            self.assertTrue(
                {inbound_mapping.id, inbound_skill.id, outbound_mapping.id, outbound_skill.id}.issubset(generic_ids)
            )
            self.assertFalse(generic_warnings)

    def test_active_model_matches_catalog_model_hints(self):
        mapping = self._document("mapping", "Model context body", model_hints="x.test.model")
        message = self._message("unrelated request", context={"active_model": "x.test.model"})
        selected, warnings = self.runtime._resolve_knowledge_documents(message)
        self.assertEqual([item["document"].id for item in selected], [mapping.id])
        self.assertIn("active_model matched: x.test.model", selected[0]["sources"][0]["reason"])
        self.assertFalse(warnings)

    def test_unpublished_manual_selection_is_not_injected_for_regular_user(self):
        if not self.regular_user:
            self.skipTest("The database has no internal non-administrator user.")
        hidden = self._document("mapping", "Must not be injected", aliases="hidden marker", publish=False)
        inactive = self._document("mapping", "Also must not be injected", aliases="inactive marker", active=False)
        user_env = self.env["wd.agent.knowledge.document"].with_user(self.regular_user).env
        selected_ids, diagnostics = _validate_knowledge_selection(
            user_env, [hidden.id, inactive.id, 999999999],
        )
        self.assertEqual(selected_ids, [hidden.id])
        self.assertEqual(
            {item["type"] for item in diagnostics},
            {
                "manual_selection_without_current_published_version",
                "manual_selection_unavailable",
            },
        )
        thread = self.env["wd.agent.thread"].with_user(self.regular_user).create({"name": "Knowledge ACL test"})
        message = self.env["wd.agent.message"].with_user(self.regular_user).create({
            "thread_id": thread.id,
            "role": "user",
            "body": "hidden marker",
            "knowledge_mode": "manual",
            "knowledge_selection_ids": [(6, 0, selected_ids)],
        })
        runtime = self.env["wd.agent.runtime"].with_user(self.regular_user)
        selected, warnings = runtime._resolve_knowledge_documents(message, selection_diagnostics=diagnostics)
        self.assertFalse(selected)
        self.assertEqual(warnings, diagnostics)

    def test_manifest_hashes_match_the_exact_catalog_input_and_are_saved(self):
        body = "Exact UTF-8 body: 数据\nline two"
        mapping = self._document("mapping", body, aliases="manifest marker")
        message = self._message("manifest marker")
        runtime_module = __import__("odoo.addons.wd_agent.models.agent_runtime", fromlist=["log_runtime_event"])
        with patch.object(runtime_module, "log_runtime_event", return_value=True):
            input_items, manifest, evidence, knowledge_block = self.runtime._prepare_user_input_with_manifest(
                message, [], run_id="stable-run-id",
            )

        content = input_items[0]["content"]
        segment = f"[BUSINESS MAPPING REFERENCE: {mapping.code} | v{mapping.current_published_version_id.version_no}]\n{body}"
        expected_block = "Automatically loaded business knowledge — reference:\n\n" + segment
        expected_body_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
        expected_block_hash = hashlib.sha256(expected_block.encode("utf-8")).hexdigest()
        self.assertNotIn(expected_block, content)
        self.assertEqual(knowledge_block, expected_block)
        self.assertIn(message.body, content)
        self.assertEqual(manifest["knowledge_block_sha256"], expected_block_hash)
        self.assertEqual(manifest["documents"][0]["content_sha256"], expected_body_hash)
        self.assertEqual(manifest["documents"][0]["block_segment_sha256"], hashlib.sha256(segment.encode("utf-8")).hexdigest())
        hash_input = dict(manifest)
        actual_manifest_hash = hash_input.pop("manifest_sha256")
        canonical = json.dumps(hash_input, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        self.assertEqual(actual_manifest_hash, hashlib.sha256(canonical.encode("utf-8")).hexdigest())
        self.assertTrue(evidence["knowledge_manifest_persisted"])
        self.assertTrue(evidence["knowledge_manifest_event_logged"])
        saved_manifest = json.loads(message.knowledge_manifest_json)
        self.assertEqual(saved_manifest, manifest)
        self.assertNotIn(body, message.knowledge_manifest_json)

    def test_manifest_separates_user_selected_skills_from_associated_references(self):
        mapping = self._document("mapping", "Mapping reference body")
        selected_skill = self._document(
            "skill", "User selected guidance body", mapping_ids=[mapping.id],
        )
        message = self._message("manual task", mode="manual", selected=selected_skill)
        with patch(
            "odoo.addons.wd_agent.models.agent_runtime.log_runtime_event", return_value=True,
        ):
            _, manifest, _evidence, knowledge_block = self.runtime._prepare_user_input_with_manifest(
                message, [], run_id="manual-section-test",
            )

        self.assertIn("User-selected task Skills — execution guidance:", knowledge_block)
        self.assertIn(
            f"[USER-SELECTED SKILL — EXECUTION GUIDANCE: {selected_skill.code} | v1]",
            knowledge_block,
        )
        self.assertIn("Automatically loaded business knowledge — reference:", knowledge_block)
        self.assertIn(f"[BUSINESS MAPPING REFERENCE: {mapping.code} | v1]", knowledge_block)
        self.assertLess(
            knowledge_block.index("USER-SELECTED SKILL — EXECUTION GUIDANCE"),
            knowledge_block.index("BUSINESS MAPPING REFERENCE"),
        )
        self.assertEqual(manifest["selection_mode"], "manual")
        manifest_by_code = {item["code"]: item for item in manifest["documents"]}
        self.assertEqual(manifest_by_code[selected_skill.code]["sources"][0]["source"], "manual")
        self.assertEqual(
            {source["source"] for source in manifest_by_code[mapping.code]["sources"]},
            {"skill_association"},
        )

    def test_multiple_user_selected_skills_conflict_is_delegated_to_user_in_instructions(self):
        self.assertIn("materially conflict", _USER_SELECTED_SKILL_INSTRUCTION)
        self.assertIn("ask the user which business approach", _USER_SELECTED_SKILL_INSTRUCTION)
        self.assertIn("do not choose based on Skill order", _USER_SELECTED_SKILL_INSTRUCTION)
        self.assertNotIn("conflict_detector", _USER_SELECTED_SKILL_INSTRUCTION)

    def test_manifest_savepoint_failure_does_not_poison_transaction(self):
        mapping = self._document("mapping", "Savepoint body", aliases="savepoint marker")
        message = self._message("savepoint marker")
        original_write = WdAgentMessage.write

        def write_then_raise(records, values):
            original_write(records, values)
            raise RuntimeError("injected diagnostic write failure")

        runtime_module = __import__("odoo.addons.wd_agent.models.agent_runtime", fromlist=["log_runtime_event"])
        with patch.object(WdAgentMessage, "write", new=write_then_raise), patch.object(
            runtime_module, "log_runtime_event", return_value=True,
        ):
            _, manifest, evidence, knowledge_block = self.runtime._prepare_user_input_with_manifest(
                message, [], run_id="savepoint-run",
            )
        message.invalidate_recordset(["knowledge_manifest_json"])
        self.assertFalse(message.knowledge_manifest_json)
        self.assertFalse(evidence["knowledge_manifest_persisted"])
        self.assertTrue(evidence["knowledge_manifest_event_logged"])
        self.assertFalse(evidence["knowledge_manifest_evidence_missing"])
        self.assertTrue(manifest["documents"])
        self.assertIn("Savepoint body", knowledge_block)
        self.assertTrue(self.env["wd.agent.thread"].search_count([("id", "=", message.thread_id.id)]))
        self.env["wd.agent.thread"].with_user(self.admin).create({"name": "Transaction remains usable"})

    def _run_fake_response(
        self, *, manifest_logger_result=True, fail_manifest_message_write=False,
        thread=None, body="provider marker", include_function_call=False,
        model_id="gpt-6-luna", base_url="", knowledge_mode="auto",
        selected_skills=None,
    ):
        document = self._document("mapping", "Provider-captured knowledge", aliases="provider marker")
        if thread:
            message = self.env["wd.agent.message"].with_user(self.admin).create({
                "thread_id": thread.id,
                "role": "user",
                "body": body,
                "knowledge_mode": knowledge_mode,
                "knowledge_selection_ids": [(6, 0, selected_skills.ids if selected_skills else [])],
            })
        else:
            message = self._message(
                body, mode=knowledge_mode, selected=selected_skills,
            )
            thread = message.thread_id
        self.env["ir.config_parameter"].sudo().set_param("wd_agent.openai_api_key", "test-api-key")
        self.env["ir.config_parameter"].sudo().set_param("wd_agent.model_id", model_id)
        self.env["ir.config_parameter"].sudo().set_param("wd_agent.openai_base_url", base_url)
        request_payloads = []
        client_init_kwargs = []
        logged_events = []

        class FakeResponse:
            id = "resp-test"
            output = []
            usage = None

        fake_response = FakeResponse()
        responses_to_return = [fake_response]
        if include_function_call:
            call_response = FakeResponse()
            call_response.id = "resp-tool-call"
            call_response.output = [SimpleNamespace(
                type="function_call",
                name="describe_model",
                arguments=json.dumps({"model": "res.partner", "fields": ["name"]}),
                call_id="call-test-instructions",
            )]
            responses_to_return = [call_response, fake_response]

        class FakeClient:
            def __init__(self):
                self.conversation_id = f"conv-{uuid.uuid4().hex}"
                self.conversations = SimpleNamespace(
                    create=lambda: SimpleNamespace(id=self.conversation_id),
                )
                self.responses = SimpleNamespace(create=self.create_response)
                self.files = SimpleNamespace(delete=lambda _file_id: None)

            def create_response(_self, **payload):
                request_payloads.append(payload)
                response = responses_to_return[min(len(request_payloads) - 1, len(responses_to_return) - 1)]
                return [SimpleNamespace(type="response.completed", response=response)]

        fake_client = FakeClient()
        runtime_module = __import__("odoo.addons.wd_agent.models.agent_runtime", fromlist=["log_runtime_event"])

        def fake_openai(*args, **kwargs):
            client_init_kwargs.append({"args": args, "kwargs": kwargs})
            return fake_client

        def fake_log(_logger, event):
            logged_events.append(event)
            if event.get("event") == "knowledge_manifest_resolved":
                return manifest_logger_result
            return True

        original_write = WdAgentMessage.write

        def write_then_raise(records, values):
            original_write(records, values)
            raise RuntimeError("injected manifest database failure")

        write_patch = patch.object(WdAgentMessage, "write", new=write_then_raise) if fail_manifest_message_write else patch(
            "odoo.addons.wd_agent.models.agent_message.WdAgentMessage.write", new=original_write,
        )
        with write_patch, patch.object(runtime_module, "log_runtime_event", side_effect=fake_log), patch(
            "openai.OpenAI", side_effect=fake_openai,
        ):
            events = list(self.runtime.run_turn(thread, message))

        self._last_openai_client_init = client_init_kwargs
        return message, request_payloads, logged_events, events

    def test_manual_and_auto_plus_manual_share_user_selected_skill_instructions(self):
        selected_skill = self._document(
            "skill", "Use the linked picking relation", aliases="provider marker",
        )

        manual_message, manual_requests, _manual_logs, _manual_events = self._run_fake_response(
            knowledge_mode="manual", selected_skills=selected_skill,
        )
        combined_message, combined_requests, _combined_logs, _combined_events = self._run_fake_response(
            knowledge_mode="auto_plus_manual", selected_skills=selected_skill,
        )

        self.assertEqual(len(manual_requests), 1)
        self.assertEqual(len(combined_requests), 1)
        self.assertIn(_USER_SELECTED_SKILL_INSTRUCTION, manual_requests[0]["instructions"])
        self.assertIn(_USER_SELECTED_SKILL_INSTRUCTION, combined_requests[0]["instructions"])
        self.assertIn("[USER-SELECTED SKILL — EXECUTION GUIDANCE:", manual_requests[0]["instructions"])
        self.assertIn("[USER-SELECTED SKILL — EXECUTION GUIDANCE:", combined_requests[0]["instructions"])
        self.assertIn("[BUSINESS MAPPING REFERENCE:", combined_requests[0]["instructions"])
        self.assertNotIn("[BUSINESS MAPPING REFERENCE:", manual_requests[0]["instructions"])
        self.assertEqual(manual_requests[0]["instructions"].count(_USER_SELECTED_SKILL_INSTRUCTION), 1)
        self.assertEqual(combined_requests[0]["instructions"].count(_USER_SELECTED_SKILL_INSTRUCTION), 1)
        self.assertEqual(manual_message.knowledge_mode, "manual")
        self.assertEqual(combined_message.knowledge_mode, "auto_plus_manual")

    def test_auto_and_all_keep_loaded_knowledge_as_reference(self):
        for mode in ("auto", "all"):
            with self.subTest(mode=mode):
                _message, requests, _logs, _events = self._run_fake_response(
                    knowledge_mode=mode,
                )
                self.assertEqual(len(requests), 1)
                instructions = requests[0]["instructions"]
                self.assertIn(_REFERENCE_KNOWLEDGE_INSTRUCTION, instructions)
                self.assertNotIn(_USER_SELECTED_SKILL_INSTRUCTION, instructions)
                self.assertIn("[BUSINESS MAPPING REFERENCE:", instructions)

    def test_manual_without_selected_skill_does_not_claim_user_selected_guidance(self):
        _message, requests, _logs, _events = self._run_fake_response(knowledge_mode="manual")

        self.assertEqual(len(requests), 1)
        self.assertNotIn(_USER_SELECTED_SKILL_INSTRUCTION, requests[0]["instructions"])

    def test_configured_model_and_custom_base_url_reach_client_and_responses_verbatim(self):
        model_id = "proxy-custom-model-2026"
        base_url = "https://proxy.example.test/v1"

        _message, requests, _logs, _events = self._run_fake_response(
            model_id=model_id, base_url=base_url,
        )

        self.assertTrue(requests)
        self.assertEqual(requests[0]["model"], model_id)
        self.assertEqual(self._last_openai_client_init[0]["kwargs"], {
            "api_key": "test-api-key",
            "base_url": base_url,
            "timeout": 180,
            "max_retries": 0,
        })

    def test_blank_base_url_uses_sdk_default_and_keeps_configured_model(self):
        model_id = "organization-arbitrary-model-name"

        _message, requests, _logs, _events = self._run_fake_response(
            model_id=model_id, base_url="",
        )

        self.assertTrue(requests)
        self.assertEqual(requests[0]["model"], model_id)
        self.assertEqual(self._last_openai_client_init[0]["kwargs"], {
            "api_key": "test-api-key",
            "timeout": 180,
            "max_retries": 0,
        })

    def test_missing_model_id_fails_without_selecting_or_calling_a_model(self):
        message = self._message("provider marker")
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("wd_agent.openai_api_key", "test-api-key")
        params.search([("key", "=", "wd_agent.model_id")]).unlink()
        openai_mock = Mock()

        with patch("openai.OpenAI", openai_mock):
            with self.assertRaisesRegex(UserError, "尚未配置 OpenAI Model ID"):
                list(self.runtime.run_turn(message.thread_id, message))

        openai_mock.assert_not_called()

    def test_incomplete_response_retains_partial_text_usage_and_reason_without_app_output_cap(self):
        message = self._message("provider marker")
        self.env["ir.config_parameter"].sudo().set_param("wd_agent.openai_api_key", "test-api-key")
        self.env["ir.config_parameter"].sudo().set_param("wd_agent.model_id", "gpt-6-luna")
        request_payloads = []
        logged_events = []
        response = SimpleNamespace(
            id="resp-incomplete-test",
            status="incomplete",
            incomplete_details=SimpleNamespace(reason="max_output_tokens"),
            output=[SimpleNamespace(
                type="message",
                content=[SimpleNamespace(type="output_text", text="Partial answer completed from snapshot.")],
            )],
            usage=SimpleNamespace(
                input_tokens=48,
                output_tokens=1024,
                input_tokens_details=SimpleNamespace(cached_tokens=9),
            ),
        )

        class FakeResponses:
            @staticmethod
            def create(**payload):
                request_payloads.append(payload)
                return [
                    SimpleNamespace(type="response.output_text.delta", delta="Partial answer"),
                    SimpleNamespace(type="response.incomplete", response=response),
                ]

        client = SimpleNamespace(
            conversations=SimpleNamespace(create=lambda: SimpleNamespace(id="conv-incomplete-test")),
            responses=FakeResponses(),
            files=SimpleNamespace(delete=lambda _file_id: None),
        )
        runtime_module = __import__("odoo.addons.wd_agent.models.agent_runtime", fromlist=["log_runtime_event"])
        partial_attachment = {
            "name": "partial.xlsx", "mimetype": "application/octet-stream", "content": b"partial",
        }
        with patch.object(runtime_module, "log_runtime_event", side_effect=lambda _logger, event: logged_events.append(event) or True), \
             patch("openai.OpenAI", return_value=client), \
             patch.object(runtime_module.WdAgentRuntime, "_download_output_files", return_value=[partial_attachment]):
            outcomes = list(self.runtime.run_turn(message.thread_id, message))

        incomplete = next(data for kind, data in outcomes if kind == "incomplete")
        self.assertNotIn("max_output_tokens", request_payloads[0])
        self.assertEqual(incomplete["status"], "incomplete")
        self.assertEqual(incomplete["response_id"], "resp-incomplete-test")
        self.assertEqual(incomplete["incomplete_reason"], "max_output_tokens")
        self.assertTrue(incomplete["text"].startswith("Partial answer completed from snapshot."))
        self.assertIn("reaching its output limit", incomplete["text"])
        self.assertIn("send 'Continue'", incomplete["text"])
        self.assertEqual(incomplete["attachments"], [partial_attachment])
        self.assertEqual(incomplete["usage"]["input_tokens"], 48)
        self.assertEqual(incomplete["usage"]["output_tokens"], 1024)
        self.assertEqual(incomplete["usage"]["cached_input_tokens"], 9)
        self.assertEqual(incomplete["usage"]["responses_requests"], 1)
        self.assertFalse(any(kind == "complete" for kind, _data in outcomes))

        request_event = next(event for event in logged_events if event.get("event") == "responses_request_incomplete")
        self.assertEqual(request_event["response_id"], "resp-incomplete-test")
        self.assertEqual(request_event["response_status"], "incomplete")
        self.assertEqual(request_event["incomplete_reason"], "max_output_tokens")
        self.assertEqual(request_event["usage"]["output_tokens"], 1024)
        self.assertTrue(request_event["output"])
        self.assertFalse(any(event.get("event") == "responses_request_failed" for event in logged_events))
        task_event = next(event for event in logged_events if event.get("event") == "task_incomplete")
        self.assertEqual(task_event["incomplete_reason"], "max_output_tokens")
        self.assertEqual(task_event["usage"]["cached_input_tokens"], 9)

    def test_user_continue_message_after_incomplete_starts_fresh_conversation(self):
        message = self._message("Write a long synthetic explanation")
        thread = message.thread_id
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("wd_agent.openai_api_key", "test-api-key")
        params.set_param("wd_agent.model_id", "gpt-6-luna")
        requests = []
        conversation_creations = []
        incomplete_response = SimpleNamespace(
            id="resp-before-continue",
            status="incomplete",
            incomplete_details=SimpleNamespace(reason="max_output_tokens"),
            output=[SimpleNamespace(
                type="message",
                content=[SimpleNamespace(type="output_text", text="Partial answer")],
            )],
            usage=SimpleNamespace(
                input_tokens=10, output_tokens=40,
                input_tokens_details=SimpleNamespace(cached_tokens=0),
            ),
        )
        completed_response = SimpleNamespace(
            id="resp-after-continue",
            status="completed",
            output=[SimpleNamespace(
                type="message",
                content=[SimpleNamespace(type="output_text", text="Completed continuation")],
            )],
            usage=SimpleNamespace(
                input_tokens=14, output_tokens=7,
                input_tokens_details=SimpleNamespace(cached_tokens=4),
            ),
        )

        class FakeConversations:
            def create(_self):
                conversation_creations.append(True)
                return SimpleNamespace(id=f"conv-incomplete-continue-{len(conversation_creations)}")

        class FakeResponses:
            @staticmethod
            def create(**payload):
                requests.append(payload)
                if len(requests) == 1:
                    return [
                        SimpleNamespace(type="response.output_text.delta", delta="Partial answer"),
                        SimpleNamespace(type="response.incomplete", response=incomplete_response),
                    ]
                return [
                    SimpleNamespace(type="response.output_text.delta", delta="Completed continuation"),
                    SimpleNamespace(type="response.completed", response=completed_response),
                ]

        client = SimpleNamespace(
            conversations=FakeConversations(),
            responses=FakeResponses(),
            files=SimpleNamespace(delete=lambda _file_id: None),
        )
        with patch("openai.OpenAI", return_value=client), \
             patch.object(WdAgentRuntime, "_download_output_files", return_value=[]):
            first_events = list(self.runtime.run_turn(thread, message))
            follow_up = self.env["wd.agent.message"].create({
                "thread_id": thread.id, "role": "user", "body": "继续",
            })
            second_events = list(self.runtime.run_turn(thread, follow_up))

        self.assertEqual(next(kind for kind, _data in first_events if kind == "incomplete"), "incomplete")
        self.assertEqual(second_events[-1][0], "complete")
        self.assertEqual(len(conversation_creations), 2)
        self.assertEqual(requests[0]["conversation"], "conv-incomplete-continue-1")
        self.assertEqual(requests[1]["conversation"], "conv-incomplete-continue-2")
        self.assertNotEqual(requests[1]["conversation"], requests[0]["conversation"])
        self.assertIn("继续", json.dumps(requests[1]["input"], ensure_ascii=False))
        self.assertNotIn("max_output_tokens", requests[0])
        self.assertNotIn("max_output_tokens", requests[1])

    def test_responses_request_uses_catalog_and_carries_stable_manifest_hash(self):
        message, requests, events, stream_events = self._run_fake_response()
        self.assertEqual(len(requests), 1)
        self.assertEqual(stream_events[-1][0], "complete")
        self.assertNotIn("include", requests[0])
        manifest = json.loads(message.knowledge_manifest_json)
        self.assertEqual(manifest["run_id"], events[0]["run_id"])
        self.assertTrue(any(
            item["event"] == "responses_request_started"
            and item.get("manifest_sha256") == manifest["manifest_sha256"]
            and item.get("knowledge_block_sha256") == manifest["knowledge_block_sha256"]
            for item in events
        ))
        self.assertNotIn("Provider-captured knowledge", requests[0]["input"][0]["content"])
        self.assertIn("Provider-captured knowledge", requests[0]["instructions"])
        instructions_hash = hashlib.sha256(requests[0]["instructions"].encode("utf-8")).hexdigest()
        started = next(item for item in events if item.get("event") == "responses_request_started")
        self.assertEqual(started["instructions_sha256"], instructions_hash)
        self.assertEqual(started["instructions_characters"], len(requests[0]["instructions"]))
        self.assertEqual(started["request"]["instructions"], requests[0]["instructions"])
        self.assertEqual(started["knowledge_block_sha256"], manifest["knowledge_block_sha256"])
        self.assertEqual(events[-1]["event"], "task_completed")

    def test_same_run_function_call_continuation_reuses_exact_instructions(self):
        message, requests, events, stream_events = self._run_fake_response(include_function_call=True)

        self.assertEqual(len(requests), 2)
        self.assertEqual(stream_events[-1][0], "complete")
        self.assertEqual(requests[0]["instructions"], requests[1]["instructions"])
        self.assertEqual(requests[0]["conversation"], requests[1]["conversation"])
        request_events = [item for item in events if item.get("event") == "responses_request_started"]
        self.assertEqual(len(request_events), 2)
        self.assertEqual(requests[0]["instructions"], request_events[0]["request"]["instructions"])
        self.assertEqual(requests[1]["instructions"], request_events[1]["request"]["instructions"])
        self.assertEqual(requests[1]["input"][0]["type"], "function_call_output")
        self.assertEqual(
            request_events[0]["instructions_sha256"],
            request_events[1]["instructions_sha256"],
        )
        self.assertTrue(any(item.get("event") == "function_call_completed" for item in events))

    def test_followup_message_starts_fresh_conversation_and_has_its_own_manifest(self):
        first_message, first_requests, _, _ = self._run_fake_response()
        thread = first_message.thread_id
        first_manifest = json.loads(first_message.knowledge_manifest_json)
        second_message, second_requests, second_events, second_stream = self._run_fake_response(
            thread=thread, body="provider marker follow-up",
        )
        second_manifest = json.loads(second_message.knowledge_manifest_json)
        self.assertNotEqual(first_requests[0]["conversation"], second_requests[0]["conversation"])
        self.assertEqual(thread.openai_conversation_id, second_requests[0]["conversation"])
        self.assertNotEqual(first_message.id, second_message.id)
        self.assertNotEqual(first_manifest["message_id"], second_manifest["message_id"])
        self.assertEqual(second_stream[-1][0], "complete")
        self.assertTrue(any(
            event.get("event") == "responses_request_started"
            and event.get("manifest_sha256") == second_manifest["manifest_sha256"]
            for event in second_events
        ))

    def test_new_run_does_not_replay_history_or_old_attachments_to_provider(self):
        thread = self.env["wd.agent.thread"].with_user(self.admin).create({
            "name": "History remains visible to owner",
        })
        thread.openai_conversation_id = "conv-old-with-internal-results"
        old_attachment = self.env["ir.attachment"].with_user(self.admin).create({
            "name": "old-internal-export.xlsx",
            "mimetype": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "datas": base64.b64encode(b"old internal export sentinel"),
        })
        self.env["wd.agent.message"].with_user(self.admin).create({
            "thread_id": thread.id,
            "role": "user",
            "body": "Earlier task with OLD-HISTORY-SENTINEL",
            "attachment_ids": [(6, 0, [old_attachment.id])],
            "context_snapshot": '{"secret":"OLD-CONTEXT-SENTINEL"}',
        })
        self.env["wd.agent.message"].with_user(self.admin).create({
            "thread_id": thread.id,
            "role": "assistant",
            "body": "Previously delivered OLD-ASSISTANT-SENTINEL",
        })
        current = self.env["wd.agent.message"].with_user(self.admin).create({
            "thread_id": thread.id,
            "role": "user",
            "body": "Current task only CURRENT-TASK-SENTINEL",
        })
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("wd_agent.openai_api_key", "test-api-key")
        params.set_param("wd_agent.model_id", "gpt-6-luna")

        requests = []
        uploads = []
        completed_response = SimpleNamespace(
            id="resp-history-isolation",
            output=[SimpleNamespace(
                type="message",
                content=[SimpleNamespace(type="output_text", text="Current response")],
            )],
            usage=SimpleNamespace(
                input_tokens=8, output_tokens=3,
                input_tokens_details=SimpleNamespace(cached_tokens=0),
            ),
        )

        class FakeResponses:
            @staticmethod
            def create(**payload):
                requests.append(payload)
                return [SimpleNamespace(type="response.completed", response=completed_response)]

        client = SimpleNamespace(
            conversations=SimpleNamespace(create=lambda: SimpleNamespace(id="conv-fresh-run")),
            responses=FakeResponses(),
            files=SimpleNamespace(
                create=lambda **_kwargs: uploads.append("unexpected upload") or SimpleNamespace(id="file-old"),
                delete=lambda _file_id: None,
            ),
        )
        runtime_module = __import__("odoo.addons.wd_agent.models.agent_runtime", fromlist=["log_runtime_event"])
        with patch("openai.OpenAI", return_value=client), \
             patch.object(runtime_module, "log_runtime_event", return_value=True), \
             patch.object(runtime_module.WdAgentRuntime, "_download_output_files", return_value=[]):
            list(self.runtime.run_turn(thread, current))

        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["conversation"], "conv-fresh-run")
        self.assertEqual(thread.openai_conversation_id, "conv-fresh-run")
        serialized_request = json.dumps(requests[0], ensure_ascii=False)
        self.assertIn("CURRENT-TASK-SENTINEL", serialized_request)
        self.assertNotIn("OLD-HISTORY-SENTINEL", serialized_request)
        self.assertNotIn("OLD-CONTEXT-SENTINEL", serialized_request)
        self.assertNotIn("OLD-ASSISTANT-SENTINEL", serialized_request)
        self.assertNotIn("file-old", serialized_request)
        self.assertEqual(uploads, [])
        self.assertEqual(old_attachment.name, "old-internal-export.xlsx")
        self.assertTrue(any(
            "OLD-ASSISTANT-SENTINEL" in body for body in thread.message_ids.mapped("body")
        ))

    def test_manifest_write_and_logger_failures_do_not_block_first_responses_request(self):
        message, requests, events, stream_events = self._run_fake_response(
            manifest_logger_result=False, fail_manifest_message_write=True,
        )
        self.assertEqual(len(requests), 1)
        self.assertEqual(stream_events[-1][0], "complete")
        started = next(item for item in events if item.get("event") == "responses_request_started")
        self.assertTrue(started["knowledge_manifest_evidence_missing"])
        self.assertFalse(started["knowledge_manifest_persisted"])
        self.assertFalse(started["knowledge_manifest_event_logged"])
        message.invalidate_recordset(["knowledge_manifest_json"])
        self.assertFalse(message.knowledge_manifest_json)
        self.assertTrue(any(item.get("event") == "task_completed" for item in events))

    def test_code_interpreter_outputs_are_requested_and_captured_in_runtime_trace(self):
        runtime_module = __import__("odoo.addons.wd_agent.models.agent_runtime", fromlist=["log_runtime_event"])
        logged_events = []
        request_payloads = []
        failed_ci_call = {
            "type": "code_interpreter_call",
            "id": "ci-test",
            "container_id": "cntr-test",
            "code": "open('/mnt/data/missing.xlsx')",
            "status": "failed",
            "outputs": [{
                "type": "logs",
                "logs": "Traceback (most recent call last):\nFileNotFoundError: missing.xlsx",
            }],
        }
        response = SimpleNamespace(id="resp-ci-test", output=[failed_ci_call], usage=None)

        class FakeResponses:
            @staticmethod
            def create(**payload):
                request_payloads.append(payload)
                return [
                    SimpleNamespace(type="response.code_interpreter_call.in_progress"),
                    SimpleNamespace(type="response.completed", response=response),
                ]

        fake_client = SimpleNamespace(responses=FakeResponses())
        with patch.object(runtime_module, "log_runtime_event", side_effect=lambda _logger, event: logged_events.append(event) or True):
            list(self.runtime._stream_response(
                fake_client,
                model="gpt-6-luna",
                conversation_id="conv-test",
                instructions="test instructions",
                instructions_sha256="instructions-hash",
                input_items=[{"type": "message", "role": "user", "content": "test"}],
                tools=[{"type": "code_interpreter", "container": {"type": "auto"}}],
                file_ids=["file-test"],
                on_text=lambda _text: None,
                run_id="run-test",
                thread_id=1,
                message_id=2,
                request_seq=1,
                knowledge_manifest_sha256="manifest-hash",
                knowledge_block_sha256="block-hash",
                manifest_evidence={},
            ))

        self.assertEqual(request_payloads[0]["include"], ["code_interpreter_call.outputs"])
        self.assertEqual(request_payloads[0]["tools"][-1]["container"]["file_ids"], ["file-test"])
        started = next(event for event in logged_events if event.get("event") == "responses_request_started")
        completed = next(event for event in logged_events if event.get("event") == "responses_request_completed")
        self.assertEqual(started["request"]["include"], ["code_interpreter_call.outputs"])
        trace_output = completed["output"][0]
        self.assertEqual(trace_output["code"], failed_ci_call["code"])
        self.assertEqual(trace_output["status"], "failed")
        self.assertEqual(trace_output["outputs"][0]["logs"], failed_ci_call["outputs"][0]["logs"])
