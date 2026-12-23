import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from odoo.tests.common import TransactionCase
from odoo.tests import tagged
from odoo.exceptions import AccessError

from ..controllers.main import _decode_generated_skill_draft


@tagged("cc01", "ccsec01")
class TestWdAgentCreateSkill(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = cls.env.ref("base.user_admin")
        cls.users = cls.env["res.users"].search(
            [("share", "=", False)], order="id",
        ).filtered(
            lambda user: user.has_group("base.group_user")
            and not user.has_group("base.group_system")
        )[:2]
        if len(cls.users) < 2:
            cls.skipTest("Two ordinary internal users are required for Create Skill access tests.")

    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_param(
            "wd_agent.hosted_ci_runtime_enabled", "True",
        )

    def _published_public_document(self, kind, name, body):
        document = self.env["wd.agent.knowledge.document"].with_user(self.admin).create({
            "code": f"test.create_skill.{kind}.{uuid.uuid4().hex}",
            "name": name,
            "kind": kind,
            "visibility": "public",
        })
        version = self.env["wd.agent.knowledge.version"].with_user(self.admin).create({
            "document_id": document.id,
            "markdown_body": body,
            "change_summary": "Create Skill test fixture",
        })
        version.action_publish()
        return document

    def test_generated_draft_maps_all_fields_references_and_reuses_existing_lifecycle(self):
        owner, other_user = self.users
        mapping = self._published_public_document("mapping", "Test Mapping", "Mapping body")
        public_skill = self._published_public_document("skill", "Test Public Skill", "Public body")
        hidden_private = self.env["wd.agent.knowledge.document"].with_user(other_user).create({
            "name": "Other user's Private Skill",
            "kind": "skill",
            "visibility": "private",
            "owner_id": other_user.id,
        })
        generated = {
            "name": "Generated CMR Skill",
            "description": "Reusable CMR task scope",
            "markdown_content": "# CMR procedure\n\nReusable steps.",
            "public_skill_codes": [public_skill.code, hidden_private.code],
            "mapping_codes": [mapping.code, public_skill.code],
        }

        document, version, unresolved = self.env[
            "wd.agent.knowledge.document"
        ].with_user(owner)._create_generated_private_skill_draft(generated)

        self.assertEqual(document.name, generated["name"])
        self.assertEqual(document.scope, generated["description"])
        self.assertEqual(document.kind, "skill")
        self.assertEqual(document.visibility, "private")
        self.assertEqual(document.owner_id, owner)
        self.assertEqual(document.public_skill_ids, public_skill)
        self.assertEqual(document.mapping_ids, mapping)
        self.assertTrue(document.code.startswith(f"private.skill.{owner.id}."))
        self.assertEqual(version.state, "draft")
        self.assertEqual(version.markdown_body, generated["markdown_content"])
        self.assertEqual(unresolved, {
            "public_skill_codes": [hidden_private.code],
            "mapping_codes": [public_skill.code],
        })

        # Owner 可以通过现有文档和版本表单编辑生成的各字段。
        document.write({
            "name": "Edited CMR Skill",
            "scope": "Edited scope",
            "mapping_ids": [(6, 0, [mapping.id])],
            "public_skill_ids": [(6, 0, [public_skill.id])],
        })
        version.write({"markdown_body": "# Edited procedure", "change_summary": "User edits"})
        version.action_publish()
        self.assertEqual(document.current_published_version_id, version)

        # 验证现有解析器会在另一个 Thread 中加载已发布的 Private Skill。
        thread = self.env["wd.agent.thread"].with_user(owner).create({"name": "New reuse Thread"})
        message = self.env["wd.agent.message"].with_user(owner).create({
            "thread_id": thread.id,
            "role": "user",
            "body": "Use the newly published CMR instructions.",
            "knowledge_mode": "manual",
            "knowledge_selection_ids": [(6, 0, [document.id])],
        })
        runtime = self.env["wd.agent.runtime"].with_user(owner)
        selected, warnings = runtime._resolve_knowledge_documents(message)
        selected_codes = {item["document"].code for item in selected}
        self.assertIn(document.code, selected_codes)
        self.assertIn(mapping.code, selected_codes)
        self.assertFalse(warnings)

    def test_create_skill_context_restores_manifest_version_for_current_user(self):
        owner = self.users[0]
        private_skill = self.env["wd.agent.knowledge.document"].with_user(owner).create({
            "name": "Manifest Skill",
            "kind": "skill",
            "visibility": "private",
            "owner_id": owner.id,
        })
        draft_action = private_skill.action_create_draft()
        version_v1 = self.env["wd.agent.knowledge.version"].with_user(owner).browse(
            draft_action["res_id"],
        )
        version_v1.write({"markdown_body": "Manifest v1"})
        version_v1.action_publish()
        thread = self.env["wd.agent.thread"].with_user(owner).create({"name": "Source Thread"})
        message = self.env["wd.agent.message"].with_user(owner).create({
            "thread_id": thread.id,
            "role": "user",
            "body": "Use the manifest knowledge.",
            "knowledge_mode": "manual",
            "knowledge_selection_ids": [(6, 0, [private_skill.id])],
        })
        runtime = self.env["wd.agent.runtime"].with_user(owner)
        runtime._prepare_user_input_with_manifest(message, [], run_id="create-skill-context-test")
        manifest = json.loads(message.knowledge_manifest_json)
        self.assertEqual(manifest["documents"][0]["version_id"], version_v1.id)

        draft_action = private_skill.action_create_draft()
        version_v2 = self.env["wd.agent.knowledge.version"].with_user(owner).browse(
            draft_action["res_id"],
        )
        version_v2.write({"markdown_body": "Manifest v2"})
        version_v2.action_publish()

        resolved, warnings = runtime._thread_manifest_knowledge(thread)

        self.assertFalse(warnings)
        self.assertEqual(len(resolved), 1)
        self.assertEqual(resolved[0]["document"], private_skill)
        self.assertEqual(resolved[0]["version"], version_v1)

    def test_create_skill_runtime_starts_fresh_conversation_and_hides_json_stream(self):
        mapping = self._published_public_document("mapping", "Runtime Mapping", "Mapping context")
        public_skill = self._published_public_document("skill", "Runtime Public Skill", "Skill context")
        thread = self.env["wd.agent.thread"].with_user(self.admin).create({
            "name": "Existing source conversation",
        })
        thread.openai_conversation_id = "conv-existing-create-skill"
        message = self.env["wd.agent.message"].with_user(self.admin).create({
            "thread_id": thread.id,
            "role": "user",
            "body": "Create a reusable Private Skill from this Thread.",
        })
        generated_json = json.dumps({
            "name": "Generated Skill",
            "description": "Generated scope",
            "markdown_content": "# Generated reusable knowledge",
            "public_skill_codes": [public_skill.code],
            "mapping_codes": [mapping.code],
        })
        completed_response = SimpleNamespace(
            id="resp-create-skill-test",
            output=[SimpleNamespace(
                type="message",
                content=[SimpleNamespace(type="output_text", text=generated_json)],
            )],
            usage=SimpleNamespace(
                input_tokens=12,
                output_tokens=24,
                input_tokens_details=SimpleNamespace(cached_tokens=0),
            ),
        )
        requests = []

        class FakeResponses:
            @staticmethod
            def create(**payload):
                requests.append(payload)
                return [
                    SimpleNamespace(type="response.output_text.delta", delta=generated_json),
                    SimpleNamespace(type="response.completed", response=completed_response),
                ]

        client = SimpleNamespace(
            conversations=SimpleNamespace(
                create=lambda: SimpleNamespace(id="conv-new-create-skill"),
            ),
            responses=FakeResponses(),
            files=SimpleNamespace(delete=lambda _file_id: None),
        )
        parameters = self.env["ir.config_parameter"].sudo()
        parameters.set_param("wd_agent.openai_api_key", "test-api-key")
        parameters.set_param("wd_agent.model_id", "gpt-6-luna")
        runtime_module = __import__(
            "odoo.addons.wd_agent.models.agent_runtime", fromlist=["log_runtime_event"],
        )

        with patch("openai.OpenAI", return_value=client), \
             patch.object(runtime_module, "log_runtime_event", return_value=True), \
             patch.object(runtime_module.WdAgentRuntime, "_download_output_files", return_value=[]):
            events = list(self.env["wd.agent.runtime"].with_user(self.admin).run_turn(
                thread, message, operation="create_skill",
            ))

        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["conversation"], "conv-new-create-skill")
        self.assertEqual(thread.openai_conversation_id, "conv-new-create-skill")
        self.assertIn("Create Skill", requests[0]["instructions"])
        self.assertIn(public_skill.code, requests[0]["instructions"])
        self.assertIn(mapping.code, requests[0]["instructions"])
        self.assertTrue(all(tool["type"] == "code_interpreter" for tool in requests[0]["tools"]))
        self.assertFalse(any(kind == "text" for kind, _data in events))
        self.assertEqual(events[-1][0], "complete")
        self.assertEqual(events[-1][1]["text"], generated_json)

    def test_generated_draft_decoder_requires_the_complete_exact_contract(self):
        payload = {
            "name": "Skill",
            "description": "Scope",
            "markdown_content": "# Skill",
            "public_skill_codes": [],
            "mapping_codes": [],
        }
        self.assertEqual(_decode_generated_skill_draft(json.dumps(payload)), payload)
        with self.assertRaises(ValueError):
            _decode_generated_skill_draft(json.dumps({**payload, "mapping_codes": None}))
        with self.assertRaises(ValueError):
            _decode_generated_skill_draft(json.dumps({**payload, "extra": "not part of the contract"}))
        with self.assertRaises(ValueError):
            _decode_generated_skill_draft("not-json")
        public_payload = {
            "name": "Public Skill", "description": "Scope", "markdown_content": "# Public",
            "aliases": ["alias"], "mapping_codes": ["mapping.orders"],
        }
        self.assertEqual(
            _decode_generated_skill_draft(json.dumps(public_payload), skill_mode="public_draft"),
            public_payload,
        )
        with self.assertRaises(ValueError):
            _decode_generated_skill_draft(
                json.dumps({**public_payload, "published": True}), skill_mode="public_draft",
            )

    def test_public_generated_skill_is_an_admin_reviewable_draft(self):
        mapping = self._published_public_document("mapping", "Public Draft Mapping", "# Mapping body")
        generated = {
            "name": "Generated Public Operations Skill",
            "description": "Reusable operation guidance",
            "markdown_content": "# Operating guide\n\nUse the enabled API.",
            "aliases": ["operations", "order status"],
            "mapping_codes": [mapping.code],
        }
        document, version, unresolved = self.env[
            "wd.agent.knowledge.document"
        ].with_user(self.admin)._create_generated_public_skill_draft(generated)

        self.assertEqual(document.visibility, "public")
        self.assertEqual(document.kind, "skill")
        self.assertTrue(document.code.startswith("skill.public."))
        self.assertFalse(document.current_published_version_id)
        self.assertEqual(version.state, "draft")
        self.assertEqual(version.markdown_body, generated["markdown_content"])
        self.assertEqual(version.draft_aliases.splitlines(), generated["aliases"])
        self.assertEqual(version.mapping_ids, mapping)
        self.assertEqual(json.loads(version.catalog_snapshot_json)["mapping_codes"], [mapping.code])
        self.assertFalse(unresolved["mapping_codes"])
        self.assertFalse(self.env["wd.agent.knowledge.document"].with_user(self.users[0]).search_count([
            ("id", "=", document.id),
        ]))

    def test_public_skill_regeneration_stages_metadata_until_admin_publish(self):
        mapping_a = self._published_public_document("mapping", "Published Mapping A", "A")
        mapping_b = self._published_public_document("mapping", "Published Mapping B", "B")
        skill = self.env["wd.agent.knowledge.document"].with_user(self.admin).create({
            "code": f"skill.public.existing.{uuid.uuid4().hex}",
            "name": "Published Skill",
            "scope": "Published description",
            "kind": "skill",
            "visibility": "public",
            "aliases": "old alias",
            "mapping_ids": [(6, 0, [mapping_a.id])],
        })
        first_version = self.env["wd.agent.knowledge.version"].with_user(self.admin).create({
            "document_id": skill.id, "markdown_body": "# Version one",
        })
        first_version.action_publish()
        generated = {
            "name": "Proposed Skill Name",
            "description": "Proposed description",
            "markdown_content": "# Version two",
            "aliases": ["new alias", "operations"],
            "mapping_codes": [mapping_b.code],
        }

        document, draft, unresolved = self.env[
            "wd.agent.knowledge.document"
        ].with_user(self.admin)._create_generated_public_skill_draft(generated, document_id=skill.id)

        self.assertEqual(document, skill)
        self.assertEqual(document.name, "Published Skill")
        self.assertEqual(document.scope, "Published description")
        self.assertEqual(document.aliases, "old alias")
        self.assertEqual(document.mapping_ids, mapping_a)
        self.assertEqual(document.current_published_version_id, first_version)
        self.assertEqual(draft.based_on_version_id, first_version)
        self.assertEqual(draft.draft_name, generated["name"])
        self.assertEqual(draft.mapping_ids, mapping_b)
        self.assertFalse(unresolved["mapping_codes"])

        draft.write({"draft_aliases": "reviewed alias", "draft_scope": "Reviewed description"})
        draft.action_publish()
        self.assertEqual(document.current_published_version_id, draft)
        self.assertEqual(document.name, generated["name"])
        self.assertEqual(document.scope, "Reviewed description")
        self.assertEqual(document.aliases, "reviewed alias")
        self.assertEqual(document.mapping_ids, mapping_b)
        self.assertEqual(first_version.state, "history")

    def test_public_generation_sources_include_mappings_and_user_requests_only(self):
        mapping = self._published_public_document(
            "mapping", "Generation Context Mapping", "# Approved mapping facts",
        )
        runtime = self.env["wd.agent.runtime"].with_user(self.admin)
        registry = self.env["wd.agent.api.registry"].with_user(self.admin)
        enabled_descriptor = {
            "id": 24680,
            "api_code": "test.public_skill.lookup_address",
            "name": "Lookup Address",
            "model": "res.partner",
            "method": "_agent_api_lookup_address",
            "parameters": {
                "type": "object", "properties": {"name": {"type": "string"}},
                "required": ["name"], "additionalProperties": False,
            },
            "output_schema": {"type": "object", "properties": {"city": {"type": "string"}}},
        }

        class EnabledAPIRecord:
            enabled = True
            description = "Find an address by partner name."
            usage_instructions = "Use only for an explicit address lookup."

            def exists(self):
                return self

        with patch.object(type(registry), "_enabled_descriptors_fresh", return_value=[enabled_descriptor]), \
             patch.object(type(registry), "browse", return_value=EnabledAPIRecord()):
            context = runtime._public_skill_generation_context()
        candidate = next(item for item in context["published_business_mappings"]
                         if item["mapping_code"] == mapping.code)
        self.assertEqual(candidate["markdown_content"], "# Approved mapping facts")
        api_candidate = context["enabled_business_apis"][0]
        self.assertEqual(api_candidate["api_code"], enabled_descriptor["api_code"])
        self.assertEqual(api_candidate["usage_instructions"], "Use only for an explicit address lookup.")
        self.assertEqual(api_candidate["input_schema"]["required"], ["name"])

        thread = self.env["wd.agent.thread"].with_user(self.admin).create({"name": "Public Skill source"})
        self.env["wd.agent.message"].with_user(self.admin).create({
            "thread_id": thread.id, "role": "user", "body": "Explain the approved order process.",
        })
        self.env["wd.agent.message"].with_user(self.admin).create({
            "thread_id": thread.id, "role": "assistant", "body": "Sensitive record data must not be copied.",
        })
        operation_message = self.env["wd.agent.message"].with_user(self.admin).create({
            "thread_id": thread.id, "role": "user",
            "body": "Create a Public Skill draft from the business requirements in this Thread.\n\nBusiness need:\nAlso cover exception handling.",
        })
        requirements = runtime._public_skill_thread_requirements(thread, operation_message)
        self.assertIn("Explain the approved order process.", requirements)
        self.assertIn("Also cover exception handling.", requirements)
        self.assertNotIn("Sensitive record data", requirements)

    def test_ordinary_user_cannot_generate_or_list_public_skill_options(self):
        owner = self.users[0]
        with self.assertRaises(AccessError):
            self.env["wd.agent.knowledge.document"].with_user(owner)._create_generated_public_skill_draft({
                "name": "Blocked", "description": "Blocked", "markdown_content": "# Blocked",
                "aliases": [], "mapping_codes": [],
            })
        options = self.env["wd.agent.knowledge.document"].with_user(owner).public_skill_generation_options()
        self.assertFalse(options["can_manage_public"])
        self.assertEqual(options["public_skills"], [])
