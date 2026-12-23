import uuid
import logging
import statistics
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

from odoo import api, Command
from odoo.exceptions import AccessError
from odoo.modules.registry import Registry
from odoo.tests.common import TransactionCase
from odoo.tests import tagged

from ..models.agent_access import (
    AgentCapabilityAccessError,
    AgentCapabilityConfigurationError,
    AgentObjectAccessError,
    WdAgentAccess,
)
from ..models.business_api_registry import BusinessAPIError
from ..models.agent_runtime import WdAgentRuntime
from ..models import agent_access as agent_access_module
from ..models.knowledge_catalog import _is_knowledge_admin
from ..models.view_generator_utils import AgentInternalAccessError

_logger = logging.getLogger(__name__)


@tagged("cc01", "ccsec01")
class TestWdAgentCapabilities(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # 复用已有的非管理员账号；不要为旧版 res_partner 结构另建 Partner，
        # 也不要在测试中直接使用 SQL 兼容数据库结构。
        cls.user = cls.env.ref("base.user_demo", raise_if_not_found=False)
        if not cls.user:
            cls.user = cls.env["res.users"].search([
                ("id", "not in", [cls.env.ref("base.user_admin").id, 1]),
                ("active", "=", True),
            ], order="id", limit=1)
        if not cls.user:
            raise AssertionError("An existing non-admin user is required for capability tests.")
        cls.user.write({"groups_id": [Command.set([cls.env.ref("base.group_portal").id])]})
        cls.access = cls.env["wd.agent.access"]

    def test_capability_union_includes_direct_and_implied_group_grants(self):
        admin = self.env.ref("base.user_admin")
        self.assertTrue(admin.has_group("base.group_user"))  # 由 base.group_system 隐含授予
        capabilities = self.access._get_agent_capabilities(user=admin)
        self.assertIsInstance(capabilities, frozenset)
        self.assertEqual(capabilities, frozenset({
            "agent.use", "analytics.view_self", "budget.submit",
            "analytics.view_all", "knowledge.manage", "pricing.manage", "budget.manage",
        }))

    def test_capability_resolution_is_live_after_group_membership_changes(self):
        self.assertEqual(self.access._get_agent_capabilities(user=self.user), frozenset())
        self.user.write({"groups_id": [Command.set([self.env.ref("base.group_user").id])]})
        self.assertIn("agent.use", self.access._get_agent_capabilities(user=self.user))
        self.user.write({"groups_id": [Command.set([self.env.ref("base.group_portal").id])]})
        self.assertEqual(self.access._get_agent_capabilities(user=self.user), frozenset())

    def test_knowledge_administrator_gate_uses_the_shared_capability_resolver(self):
        administrator_env = self.access.with_user(self.env.ref("base.user_admin")).env
        ordinary_env = self.access.with_user(self.user).env
        self.assertTrue(_is_knowledge_admin(administrator_env))
        self.assertFalse(_is_knowledge_admin(ordinary_env))

    def test_has_and_check_methods_only_delegate_to_the_previous_layer(self):
        with patch.object(WdAgentAccess, "_get_agent_capabilities", return_value=frozenset({"probe.read"})) as resolver:
            self.assertTrue(self.access._has_agent_capability("probe.read", self.user))
            resolver.assert_called_once_with(self.user)

        with patch.object(WdAgentAccess, "_has_agent_capability", return_value=True) as checker:
            self.assertTrue(self.access._check_agent_capability("probe.read", self.user))
            checker.assert_called_once_with("probe.read", self.user)

        with patch.object(WdAgentAccess, "_has_agent_capability", return_value=False) as checker, \
             patch.object(agent_access_module._logger, "info") as logged:
            with self.assertRaises(AgentCapabilityAccessError) as caught:
                self.access._check_agent_capability("probe.write", self.user)
            checker.assert_called_once_with("probe.write", self.user)
            self.assertEqual(caught.exception.permission_context["denial_reason"], "capability_not_granted")
        logged.assert_called_once()
        self.assertIn("WD_AGENT_CAPABILITY_DENIED", logged.call_args.args[0])

    def test_invalid_static_group_mapping_logs_and_fails_closed(self):
        runtime_logger = agent_access_module.__name__
        with patch.object(agent_access_module, "_CAPABILITY_GROUPS", {"missing.group.xmlid": frozenset({"agent.use"})}), \
             self.assertLogs(runtime_logger, level="ERROR") as captured:
            with self.assertRaises(AgentCapabilityConfigurationError):
                self.access._get_agent_capabilities(user=self.user)
        self.assertIn("WD_AGENT_CAPABILITY_CONFIGURATION_ERROR", "\n".join(captured.output))

    def test_function_exposure_and_dispatch_apply_the_live_capability(self):
        runtime = self.env["wd.agent.runtime"].with_user(self.user)
        self.assertEqual(runtime._tool_definitions(include_ci=True), [])
        with self.assertRaises(AgentCapabilityAccessError):
            runtime._execute_tool("search_records", {}, [], [], None, {}, "cc01-run")

        self.user.write({"groups_id": [Command.set([self.env.ref("base.group_user").id])]})
        definitions = runtime._tool_definitions(include_ci=False)
        self.assertIn("search_records", {item.get("name") for item in definitions})

    def test_hosted_ci_and_local_workspace_are_independent_server_switches(self):
        params = self.env["ir.config_parameter"].sudo()
        runtime = self.env["wd.agent.runtime"].with_user(self.env.ref("base.user_admin"))
        access = self.env["wd.agent.access"].with_user(self.env.ref("base.user_admin"))
        params.search([("key", "in", [
            "wd_agent.hosted_ci_runtime_enabled", "wd_agent.local_data_workspace_enabled",
        ])]).unlink()
        self.assertFalse(access._hosted_ci_enabled())
        self.assertFalse(access._local_data_workspace_enabled())
        params.set_param("wd_agent.hosted_ci_runtime_enabled", "False")
        params.set_param("wd_agent.local_data_workspace_enabled", "False")

        defaults = runtime._tool_definitions(include_ci=True)
        names = {item.get("name") for item in defaults}
        self.assertNotIn("code_interpreter", {item.get("type") for item in defaults})
        self.assertNotIn("export_records", names)
        self.assertTrue({"transform_result", "execute_local_script", "create_dataset_view", "export_dataset_xlsx"}.isdisjoint(names))
        search = next(item for item in defaults if item.get("name") == "search_records")
        self.assertEqual(
            search["parameters"]["properties"]["result_mode"]["enum"], ["sample"],
        )
        self.assertNotIn("columns", search["parameters"]["properties"])

        params.set_param("wd_agent.hosted_ci_runtime_enabled", "True")
        hosted_only = runtime._tool_definitions(include_ci=True)
        hosted_names = {item.get("name") for item in hosted_only}
        self.assertIn("code_interpreter", {item.get("type") for item in hosted_only})
        self.assertIn("export_records", hosted_names)
        self.assertNotIn("transform_result", hosted_names)
        self.assertNotIn("execute_local_script", hosted_names)
        self.assertNotIn("export_dataset_xlsx", hosted_names)

        params.set_param("wd_agent.hosted_ci_runtime_enabled", "False")
        params.set_param("wd_agent.local_data_workspace_enabled", "True")
        workspace_only = runtime._tool_definitions(include_ci=True)
        workspace_names = {item.get("name") for item in workspace_only}
        self.assertNotIn("code_interpreter", {item.get("type") for item in workspace_only})
        self.assertNotIn("export_records", workspace_names)
        self.assertTrue({"transform_result", "execute_local_script", "create_dataset_view", "export_dataset_xlsx"}.issubset(workspace_names))
        search = next(item for item in workspace_only if item.get("name") == "search_records")
        self.assertEqual(
            search["parameters"]["properties"]["result_mode"]["enum"], ["sample", "local"],
        )
        self.assertIn("columns", search["parameters"]["properties"])

    def test_disabled_runtime_capabilities_are_rejected_at_dispatch_and_provider_edges(self):
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("wd_agent.hosted_ci_runtime_enabled", "False")
        params.set_param("wd_agent.local_data_workspace_enabled", "False")
        runtime = self.env["wd.agent.runtime"].with_user(self.env.ref("base.user_admin"))

        blocked_calls = [
            ("export_records", {}),
            ("search_records", {"result_mode": "local"}),
            ("transform_result", {"result_ref": "forged"}),
            ("execute_local_script", {"result_refs": ["forged"], "script": "pass"}),
            ("create_dataset_view", {"name": "forged", "view_type": "list", "result_ref": "forged"}),
        ]
        for name, arguments in blocked_calls:
            with self.subTest(function=name), self.assertRaises(AccessError):
                runtime._execute_tool(name, arguments, [], [], None, {}, "ccsec01-switch-test")

        with self.assertRaises(AccessError):
            runtime._search_records_local("res.partner", [], {}, {}, run_key="ccsec01-switch-test")
        with self.assertRaises(AccessError):
            runtime._upload_attachment(None, None)
        with self.assertRaises(AccessError):
            runtime._download_output_files(
                SimpleNamespace(),
                SimpleNamespace(output=[SimpleNamespace(type="code_interpreter_call")]),
            )

        provider = SimpleNamespace(responses=SimpleNamespace(create=Mock()))
        with self.assertRaises(AccessError):
            list(runtime._stream_response(
                provider,
                model="synthetic", conversation_id="synthetic", instructions="", instructions_sha256="",
                input_items=[], tools=[{"type": "code_interpreter"}], file_ids=[], on_text=lambda _text: None,
                run_id="ccsec01-switch-test", thread_id=0, message_id=0, request_seq=1,
                knowledge_manifest_sha256="", knowledge_block_sha256="", manifest_evidence={},
            ))
        provider.responses.create.assert_not_called()

    def test_feature_switch_settings_are_system_admin_only(self):
        fields = self.env["res.config.settings"].fields_get(
            ["wd_agent_hosted_ci_runtime_enabled", "wd_agent_local_data_workspace_enabled"],
            attributes=["groups"],
        )
        self.assertEqual(fields["wd_agent_hosted_ci_runtime_enabled"]["groups"], "base.group_system")
        self.assertEqual(fields["wd_agent_local_data_workspace_enabled"]["groups"], "base.group_system")
        visible_as_regular_user = self.env["res.config.settings"].with_user(self.user).fields_get(
            ["wd_agent_hosted_ci_runtime_enabled", "wd_agent_local_data_workspace_enabled"],
        )
        self.assertTrue(set(visible_as_regular_user).isdisjoint(
            {"wd_agent_hosted_ci_runtime_enabled", "wd_agent_local_data_workspace_enabled"},
        ))

    def test_capability_resolver_rejects_invalid_user_record(self):
        with self.assertRaises(AgentCapabilityConfigurationError):
            self.access._get_agent_capabilities(user=self.env["res.users"].browse([]))

    def test_new_cursor_observes_agent_capability_revocation(self):
        dbname = self.env.cr.dbname
        admin_id = self.env.ref("base.user_admin").id
        thread_id = message_id = None
        with Registry(dbname).cursor() as setup_cr:
            setup_env = api.Environment(setup_cr, admin_id, {})
            admin = setup_env["res.users"].browse(admin_id).exists()
            original_group_ids = admin.groups_id.ids
            self.assertTrue(setup_env["wd.agent.access"]._check_agent_capability("agent.use", user=admin))
            thread = setup_env["wd.agent.thread"].create({
                "name": "CCSEC01 committed-message revoke " + uuid.uuid4().hex[:8],
                "company_id": admin.company_id.id,
            })
            message = setup_env["wd.agent.message"].create({
                "thread_id": thread.id,
                "role": "user",
                "body": "Committed input is not a grant to execute Runtime after revoke.",
            })
            thread_id, message_id = thread.id, message.id
            setup_cr.commit()

        try:
            with Registry(dbname).cursor() as reader_cr:
                reader_env = api.Environment(reader_cr, admin_id, {})
                access = reader_env["wd.agent.access"]
                self.assertTrue(access._check_agent_capability("agent.use"))
                with Registry(dbname).cursor() as revoke_cr:
                    revoke_env = api.Environment(revoke_cr, 1, {})
                    persisted = revoke_env["wd.agent.message"].browse(message_id).exists()
                    self.assertTrue(persisted, "The user Message must be committed before revocation.")
                    self.assertEqual(persisted.create_uid.id, admin_id)
                    self.assertEqual(persisted.thread_id.user_id.id, admin_id)
                    revoke_env["res.users"].sudo().browse(admin_id).write({"groups_id": [(5, 0, 0)]})
                    revoke_cr.commit()
                reader_env.invalidate_all()
                with self.assertRaises(AgentCapabilityAccessError):
                    access._check_agent_capability_fresh("agent.use", user_id=admin_id, _force_fresh=True)

                runtime = reader_env["wd.agent.runtime"]
                with patch.object(Registry, "in_test_mode", return_value=False), \
                     patch.object(agent_access_module.config, "get", return_value=False), \
                     patch("openai.OpenAI") as provider:
                    with self.assertRaises(AgentCapabilityAccessError):
                        list(runtime.run_turn(
                            reader_env["wd.agent.thread"].browse(thread_id),
                            reader_env["wd.agent.message"].browse(message_id),
                        ))
                provider.assert_not_called()

            with Registry(dbname).cursor() as verify_cr:
                verify_env = api.Environment(verify_cr, 1, {})
                self.assertTrue(verify_env["wd.agent.message"].browse(message_id).exists())
                self.assertEqual(verify_env["wd.agent.usage.run"].search_count([
                    ("message_id", "=", message_id),
                ]), 0, "A revoked request must not create a Run or reach Function dispatch.")
        finally:
            if thread_id:
                with Registry(dbname).cursor() as cleanup_cr:
                    cleanup_env = api.Environment(cleanup_cr, 1, {})
                    cleanup_env["res.users"].sudo().browse(admin_id).write({
                        "groups_id": [(6, 0, original_group_ids)],
                    })
                    cleanup_env["wd.agent.thread"].sudo().browse(thread_id).unlink()
                    cleanup_cr.commit()



@tagged("ccsec01")
class TestConcurrentFreshAuthorization(TransactionCase):
    def setUp(self):
        super().setUp()
        self._workspace_parameter_key = "wd_agent.local_data_workspace_enabled"
        self._previous_workspace_parameter = self.env["ir.config_parameter"].sudo().get_param(
            self._workspace_parameter_key,
        )
        with Registry(self.env.cr.dbname).cursor() as setup_cr:
            setup_env = api.Environment(setup_cr, self.env.ref("base.user_admin").id, {})
            setup_env["ir.config_parameter"].sudo().set_param(
                self._workspace_parameter_key, "True",
            )
            setup_cr.commit()

    def tearDown(self):
        with Registry(self.env.cr.dbname).cursor() as restore_cr:
            restore_env = api.Environment(restore_cr, self.env.ref("base.user_admin").id, {})
            parameters = restore_env["ir.config_parameter"].sudo()
            if self._previous_workspace_parameter is None:
                parameters.search([("key", "=", self._workspace_parameter_key)]).unlink()
            else:
                parameters.set_param(self._workspace_parameter_key, self._previous_workspace_parameter)
            restore_cr.commit()
        super().tearDown()

    def test_revoked_capability_blocks_reuse_of_existing_provider_conversation(self):
        self.env.cr.execute("""
            SELECT is_nullable FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'res_partner'
              AND column_name = 'autopost_bills'
        """)
        legacy_partner_column = self.env.cr.fetchone()
        if legacy_partner_column and legacy_partner_column[0] == "NO":
            self.env.cr.execute("ALTER TABLE res_partner ALTER COLUMN autopost_bills SET DEFAULT 'ask'")
        partner = self.env["res.partner"].sudo().create({
            "name": "No Agent capability " + uuid.uuid4().hex,
        })
        user = self.env["res.users"].sudo().create({
            "name": "No Agent capability",
            "login": "ccsec01-no-agent-use-" + uuid.uuid4().hex,
            "partner_id": partner.id,
            "groups_id": [Command.set([self.env.ref("base.group_portal").id])],
        })
        self.assertFalse(self.env["wd.agent.access"]._has_agent_capability("agent.use", user=user))
        thread = self.env["wd.agent.thread"].sudo().create({"name": "Expired authorization conversation"})
        thread.sudo().write({"openai_conversation_id": "conv-stale-security-test"})
        message = self.env["wd.agent.message"].sudo().create({
            "thread_id": thread.id,
            "role": "user",
            "body": "Continue the previous task",
        })
        runtime = self.env["wd.agent.runtime"].with_user(user)
        with patch("openai.OpenAI") as openai_client:
            with self.assertRaises(AgentCapabilityAccessError):
                list(runtime.run_turn(thread.with_user(user), message.with_user(user)))
        openai_client.assert_not_called()

    def test_agent_capability_revoked_while_responses_waits_blocks_returned_function(self):
        """A Response may finish after revocation, but its Function must recheck in a new cursor."""
        dbname = self.env.cr.dbname
        user = self.env["res.users"].search([
            ("id", ">", 1), ("share", "=", False),
        ], order="id", limit=1)
        if not user:
            self.skipTest("A committed non-superuser internal account is required for the cross-cursor barrier test.")
        group_user = self.env.ref("base.group_user")
        if not user.has_group("base.group_user"):
            self.skipTest("The selected internal account must have agent.use before the simulated Response wait.")
        user_id = user.id
        with Registry(dbname).cursor() as setup_cr:
            setup_env = api.Environment(setup_cr, 1, {})
            committed_user = setup_env["res.users"].sudo().browse(user_id).exists()
            original_group_ids = committed_user.groups_id.ids

        thread = self.env["wd.agent.thread"].with_user(user).create({
            "name": "CCSEC01 revoke during Responses wait",
        })
        message = self.env["wd.agent.message"].with_user(user).create({
            "thread_id": thread.id,
            "role": "user",
            "body": "The provider returns a function call only after the grant is revoked.",
        })
        self.env["ir.config_parameter"].sudo().set_param("wd_agent.openai_api_key", "ccsec01-fake-wait-key")
        self.env["ir.config_parameter"].sudo().set_param("wd_agent.model_id", "ccsec01-fake-wait-model")
        runtime_module = __import__("odoo.addons.wd_agent.models.agent_runtime", fromlist=["WdAgentRuntime"])
        response_calls = []
        failures = []
        run_ids = []
        search_call = SimpleNamespace(
            type="function_call",
            name="search_records",
            arguments='{"model":"res.partner","domain":[],"order":"id asc","fields":["name"]}',
            call_id="ccsec01-revoked-during-wait",
        )
        tool_response = SimpleNamespace(
            id="resp-ccsec01-after-revoke",
            output=[search_call],
            usage=None,
        )
        final_response = SimpleNamespace(id="resp-ccsec01-final", output=[], usage=None)

        class FakeClient:
            def __init__(self, *args, **kwargs):
                self.conversations = SimpleNamespace(create=lambda: SimpleNamespace(id="conv-ccsec01-wait"))
                self.files = SimpleNamespace(delete=lambda _file_id: None)

        def fake_stream(_runtime, _client, **kwargs):
            if False:
                yield None
            response_calls.append(kwargs)
            run_ids.append(kwargs["run_id"])
            if len(response_calls) == 1:
                # 此独立提交事务模拟 Provider Response 执行期间，另一个 Worker 撤销 Capability。
                with Registry(dbname).cursor() as revoke_cr:
                    revoke_env = api.Environment(revoke_cr, 1, {})
                    revoke_env["res.users"].sudo().browse(user_id).write({"groups_id": [(5, 0, 0)]})
                    revoke_cr.commit()
                return tool_response
            return final_response

        try:
            with patch.object(Registry, "in_test_mode", return_value=False), \
                 patch.object(agent_access_module.config, "get", return_value=False), \
                 patch("openai.OpenAI", FakeClient), \
                 patch.object(runtime_module, "log_function_failure", side_effect=lambda _logger, _exc, event, **_kw: failures.append(event)), \
                 patch.object(runtime_module.WdAgentRuntime, "_stream_response", new=fake_stream):
                events = list(self.env["wd.agent.runtime"].with_user(user).run_turn(
                    thread.with_user(user), message.with_user(user),
                ))
        finally:
            with Registry(dbname).cursor() as restore_cr:
                restore_env = api.Environment(restore_cr, 1, {})
                restore_env["res.users"].sudo().browse(user_id).write({
                    "groups_id": [(6, 0, original_group_ids)],
                })
                restore_cr.commit()

        self.assertEqual(len(response_calls), 2)
        self.assertEqual(events[-1][0], "complete")
        self.assertEqual(events[-1][1]["status"], "completed")
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["function_name"], "search_records")
        self.assertEqual(failures[0]["error_type"], "capability_denied")
        self.assertEqual(
            self.env["wd.agent.result.set"].sudo().search_count([("run_key", "=", run_ids[0])]),
            0,
            "The post-revocation Function must not materialize a Dataset.",
        )

    def test_fresh_cursor_capability_check_latency_is_recorded(self):
        access = self.env["wd.agent.access"]
        admin = self.env.ref("base.user_admin")
        for _index in range(3):
            access._check_agent_capability("agent.use", user=admin)
            access._check_agent_capability_fresh("agent.use", user_id=admin.id, _force_fresh=True)

        same_cursor_ms = []
        fresh_cursor_ms = []
        for _index in range(20):
            started = time.perf_counter()
            access._check_agent_capability("agent.use", user=admin)
            same_cursor_ms.append((time.perf_counter() - started) * 1000)
            started = time.perf_counter()
            access._check_agent_capability_fresh("agent.use", user_id=admin.id, _force_fresh=True)
            fresh_cursor_ms.append((time.perf_counter() - started) * 1000)
        _logger.info("CCSEC01_AUTH_CHECK_PERF %s", {
            "sample_count": 20,
            "same_cursor_median_ms": round(statistics.median(same_cursor_ms), 3),
            "fresh_cursor_median_ms": round(statistics.median(fresh_cursor_ms), 3),
            "same_cursor_p95_ms": round(sorted(same_cursor_ms)[18], 3),
            "fresh_cursor_p95_ms": round(sorted(fresh_cursor_ms)[18], 3),
        })

    def test_new_cursor_observes_object_access_revocation_during_repeatable_read(self):
        """A long Odoo transaction must not authorize from its stale RR snapshot."""
        dbname = self.env.cr.dbname
        admin_id = self.env.ref("base.user_admin").id
        model_name = "res.currency"
        with Registry(dbname).cursor() as setup_cr:
            setup_env = api.Environment(setup_cr, admin_id, {})
            model_row = setup_env["ir.model"].search([("model", "=", model_name)], limit=1)
            self.assertTrue(model_row)
            grant = setup_env["wd.agent.access"].sudo().search(
                [("model_id", "=", model_row.id)], limit=1,
            )
            prior = ({
                "active": grant.active,
                "perm_read": grant.perm_read,
                "perm_create": grant.perm_create,
                "perm_write": grant.perm_write,
                "perm_unlink": grant.perm_unlink,
            } if grant else None)
            if grant:
                grant.write({"active": True, "perm_read": True})
            else:
                grant = setup_env["wd.agent.access"].sudo().create({
                    "model_id": model_row.id, "active": True, "perm_read": True,
                })
            grant_id = grant.id

        try:
            with Registry(dbname).cursor() as reader_cr:
                reader_env = api.Environment(reader_cr, admin_id, {})
                access = reader_env["wd.agent.access"]
                currencies = reader_env[model_name].with_context(active_test=False).search([], limit=1)
                self.assertTrue(currencies, "the base database must contain a currency for this security probe")
                access._check_model_operation(model_name, "read", records=currencies)
                snapshot = SimpleNamespace(
                    id=0,
                    company_ids_json=[],
                    authorization_manifest_json={
                        "version": 1,
                        "kind": "source",
                        "company_ids": [],
                        "models": {model_name: {
                            "record_ids": currencies.ids,
                            "field_paths": ["name"],
                            "relations": [],
                        }},
                    },
                )
                reader_env["wd.agent.result.set"]._check_source_authorization(snapshot)

                with Registry(dbname).cursor() as revoke_cr:
                    revoke_env = api.Environment(revoke_cr, admin_id, {})
                    revoke_env["wd.agent.access"].sudo().browse(grant_id).write({"perm_read": False})

                reader_env.invalidate_all()
                # 验证真实的 REPEATABLE READ 场景：旧游标仍会从既有快照看到已提交的授权。
                self.assertTrue(access._check_model_operation(model_name, "read", records=currencies))
                with self.assertRaises(AgentObjectAccessError):
                    access._check_model_operation_fresh(
                        model_name, "read", records=currencies, _force_fresh=True,
                    )
                with self.assertRaises(AgentInternalAccessError):
                    reader_env["wd.agent.result.set"]._check_source_authorization(
                        snapshot, _force_fresh=True,
                    )
        finally:
            with Registry(dbname).cursor() as restore_cr:
                restore_env = api.Environment(restore_cr, admin_id, {})
                grant = restore_env["wd.agent.access"].sudo().browse(grant_id).exists()
                if prior is None:
                    grant.unlink()
                elif grant:
                    grant.write(prior)
