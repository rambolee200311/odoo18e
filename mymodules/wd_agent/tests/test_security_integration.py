from datetime import timedelta
import base64
import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from odoo import Command, api, fields
from odoo.exceptions import AccessError
from odoo.modules.registry import Registry
from odoo.tests.common import HttpCase, JsonRpcException, TransactionCase
from odoo.tests import tagged
from odoo.tools.safe_eval import safe_eval

from ..models.agent_runtime import SafeToolExecutionError
from ..models.budget import BudgetSubmissionBlocked
from ..models.usage_ledger import WdAgentUsageLedger
from ..models.view_generator_utils import AgentInternalAccessError


@tagged("cc01", "cc02", "ccsec01")
class TestWdAgentSecurityIntegration(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.token = uuid4().hex[:10]
        partner_model = cls.env["res.partner"].sudo()
        # 共享测试库保留了旧会计结构中的 NOT NULL 列，
        # 当前 Registry 已无此列。ORM 测试夹具使用
        # 现存记录中唯一可用的值；DDL 限定在
        # TransactionCase 内，并随测试一同回滚。
        cls.env.cr.execute("""
            SELECT is_nullable FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'res_partner'
              AND column_name = 'autopost_bills'
        """)
        legacy_partner_column = cls.env.cr.fetchone()
        if legacy_partner_column and legacy_partner_column[0] == "NO":
            cls.env.cr.execute("ALTER TABLE res_partner ALTER COLUMN autopost_bills SET DEFAULT 'ask'")
        cls.hidden_partner = partner_model.create({"name": "CC03-HIDDEN-" + cls.token})
        cls.visible_partner = partner_model.create({
            "name": "CC03-VISIBLE-" + cls.token,
            "parent_id": cls.hidden_partner.id,
        })
        user_partner = partner_model.create({"name": "CC03-USER-" + cls.token})
        cls.user = cls.env["res.users"].sudo().create({
            "name": "CC03 Security Probe " + cls.token,
            "login": "cc03-security-" + cls.token,
            "partner_id": user_partner.id,
            "groups_id": [Command.set([
                cls.env.ref("base.group_user").id,
                cls.env.ref("base.group_partner_manager").id,
                cls.env.ref("base.group_allow_export").id,
            ])],
        })
        cls.user_without_partner_read = cls.env["res.users"].sudo().create({
            "name": "CC03 No Partner Read " + cls.token,
            "login": "cc03-no-partner-read-" + cls.token,
            "partner_id": user_partner.id,
            "groups_id": [Command.clear()],
        })
        cls.rule = cls.env["ir.rule"].sudo().create({
            "name": "CC03 isolated partner rule " + cls.token,
            "model_id": cls.env["ir.model"]._get("res.partner").id,
            "domain_force": "[('id', '=', %d)]" % cls.visible_partner.id,
            "global": True,
            "perm_read": True,
            "perm_write": False,
            "perm_create": False,
            "perm_unlink": False,
        })
        cls.runtime = cls.env["wd.agent.runtime"]
        cls.generator = cls.env["wd.agent.view.generator"]
        cls.access = cls.env["wd.agent.access"]
        cls.partner_model_id = cls.env["ir.model"]._get("res.partner").id
        cls.grant = cls.access.sudo().search([("model_id", "=", cls.partner_model_id)], limit=1)
        if not cls.grant:
            cls.grant = cls.access.sudo().create({"model_id": cls.partner_model_id})
        cls.grant.write({"active": True, "perm_read": True})

    def setUp(self):
        super().setUp()
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("wd_agent.hosted_ci_runtime_enabled", "True")
        params.set_param("wd_agent.local_data_workspace_enabled", "True")

    def test_runtime_model_read_requires_both_agent_and_odoo_permissions(self):
        self.grant.write({"perm_read": False})
        with self.assertRaisesRegex(AccessError, "Agent Object Access denies read"):
            self.runtime.with_user(self.user)._model_for_read("res.partner")
        with self.assertRaisesRegex(AccessError, "Agent Object Access denies read"):
            self.runtime._model_for_read("res.partner")

        self.grant.write({"perm_read": True})
        self.assertEqual(
            self.runtime.with_user(self.user)._model_for_read("res.partner")._name,
            "res.partner",
        )
        with self.assertRaisesRegex(AccessError, "Current Odoo user access denies read"):
            self.runtime.with_user(self.user_without_partner_read)._model_for_read("res.partner")

    def test_history_message_retains_previously_delivered_value_after_source_grant_revoke(self):
        """Characterize owner history separately from live Dataset authorization."""
        user_env = self.env(user=self.user)
        run_key = uuid4().hex
        projected = self.runtime.with_user(self.user)._search_records({
            "model": "res.partner",
            "domain": [("id", "=", self.visible_partner.id)],
            "order": "id asc",
            "result_mode": "local",
            "columns": [{"key": "name", "label": "Name", "type": "char", "source": "name"}],
        }, {}, run_key=run_key)
        secret = self.visible_partner.name
        thread = user_env["wd.agent.thread"].create({"name": "CCSEC01 historical source revoke"})
        message = user_env["wd.agent.message"].create({
            "thread_id": thread.id,
            "role": "assistant",
            "body": "Previously delivered value: " + secret,
            "context_snapshot": json.dumps({"previously_projected_value": secret}),
        })
        self.grant.write({"perm_read": False})

        with self.assertRaises(AccessError):
            self.runtime.with_user(self.user)._model_for_read("res.partner")
        with self.assertRaises(AgentInternalAccessError):
            self.env["wd.agent.result.set"].with_user(self.user)._get_header_internal(
                projected["result_ref"], run_key=run_key,
            )
        history = message.with_user(self.user).read(["body", "context_snapshot"])[0]
        self.assertIn(secret, history["body"])
        self.assertIn(secret, history["context_snapshot"])

    def test_hosted_ci_export_upload_contains_only_authorized_orm_rows(self):
        uploaded = []

        class FakeFiles:
            def create(_self, *, file, purpose):
                filename, stream, content_type = file
                uploaded.append({
                    "filename": filename,
                    "content_type": content_type,
                    "purpose": purpose,
                    "bytes": stream.read(),
                })
                return SimpleNamespace(id="file-authorized-dataset")

        client = SimpleNamespace(files=FakeFiles())
        arguments = {
            "model": "res.partner",
            "domain": [("id", "=", self.visible_partner.id)],
            "fields": ["name"],
        }
        allowed = self.runtime._export_records(arguments, client)
        self.assertEqual(allowed["record_count"], 1)
        self.assertEqual(allowed["provider_file_id"], "file-authorized-dataset")
        self.assertEqual(len(uploaded), 1)
        self.assertIn(self.visible_partner.name.encode("utf-8"), uploaded[0]["bytes"])
        self.assertNotIn(self.hidden_partner.name.encode("utf-8"), uploaded[0]["bytes"])

        original_read = self.grant.perm_read
        try:
            self.grant.write({"perm_read": False})
            with self.assertRaises(AccessError):
                self.runtime._export_records(arguments, client)
            self.assertEqual(len(uploaded), 1, "A revoked source must be rejected before another Provider upload.")
        finally:
            self.grant.write({"perm_read": original_read})

    def test_hosted_ci_output_text_does_not_open_arbitrary_paths_or_urls(self):
        calls = []

        def retrieve(file_id, *, container_id, timeout):
            calls.append((file_id, container_id, timeout))
            raise AssertionError("Untrusted text or URL citations must not trigger Provider file retrieval.")

        client = SimpleNamespace(containers=SimpleNamespace(
            files=SimpleNamespace(content=SimpleNamespace(
                with_streaming_response=SimpleNamespace(retrieve=retrieve),
            )),
        ))
        response = SimpleNamespace(output=[SimpleNamespace(
            type="message",
            content=[SimpleNamespace(
                text="sandbox:/mnt/data/secret.xlsx file:///etc/passwd https://example.invalid/private",
                annotations=[SimpleNamespace(
                    type="url_citation", file_id="forged-file-id",
                    container_id="forged-container-id", filename="/etc/passwd",
                )],
            )],
        )])
        self.assertEqual(self.runtime._download_output_files(client, response), [])
        self.assertEqual(calls, [])

    def test_hosted_ci_rejects_historical_container_file_citations(self):
        calls = []

        class Download:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            @staticmethod
            def iter_bytes(chunk_size):
                assert chunk_size == 64 * 1024
                return iter([b"authorized current-run output"])

        def retrieve(file_id, *, container_id, timeout):
            calls.append((file_id, container_id, timeout))
            return Download()

        client = SimpleNamespace(containers=SimpleNamespace(
            files=SimpleNamespace(content=SimpleNamespace(
                with_streaming_response=SimpleNamespace(retrieve=retrieve),
            )),
        ))
        response = SimpleNamespace(output=[
            SimpleNamespace(
                type="message",
                content=[SimpleNamespace(annotations=[SimpleNamespace(
                    type="container_file_citation", file_id="old-file", container_id="old-container",
                    filename="old-secret.txt",
                )])],
            ),
            SimpleNamespace(type="code_interpreter_call", container_id="current-container"),
            SimpleNamespace(
                type="message",
                content=[SimpleNamespace(annotations=[SimpleNamespace(
                    type="container_file_citation", file_id="current-file", container_id="current-container",
                    filename="report.txt",
                )])],
            ),
        ])

        output = self.runtime._download_output_files(
            client, response, allowed_container_ids={"current-container"},
        )
        self.assertEqual(calls, [("current-file", "current-container", 120)])
        self.assertEqual(output, [{
            "name": "report.txt", "mimetype": "application/octet-stream",
            "content": b"authorized current-run output",
        }])

    def test_hist08_plain_action_and_url_text_is_not_executed(self):
        """A route/URL in assistant text is data until a separate access path runs."""
        visible_text = "Text only: https://example.invalid/private /odoo/action-999999"
        response = SimpleNamespace(
            id="resp-ccsec01-hist08",
            output=[SimpleNamespace(
                type="message",
                content=[SimpleNamespace(type="output_text", text=visible_text)],
            )],
            usage=None,
        )
        provider_requests = []

        class FakeClient:
            def __init__(self, *_args, **_kwargs):
                self.conversations = SimpleNamespace(
                    create=lambda: SimpleNamespace(id="conv-ccsec01-hist08"),
                )
                self.files = SimpleNamespace(delete=lambda _file_id: None)
                self.responses = SimpleNamespace(create=self.create_response)

            def create_response(_self, **payload):
                provider_requests.append(payload)
                return iter([
                    SimpleNamespace(type="response.output_text.delta", delta=visible_text),
                    SimpleNamespace(type="response.completed", response=response),
                ])

        thread = self.env["wd.agent.thread"].create({"name": "HIST-08 plain route text"})
        message = self.env["wd.agent.message"].create({
            "thread_id": thread.id,
            "role": "user",
            "body": "Return the route as ordinary text.",
        })
        actions_before = self.env["ir.actions.act_window"].sudo().search_count([])
        headers_before = self.env["wd.agent.result.set"].sudo().search_count([])
        params = self.env["ir.config_parameter"].sudo()
        original_api_key = params.get_param("wd_agent.openai_api_key")
        original_model = params.get_param("wd_agent.model_id")
        params.set_param("wd_agent.openai_api_key", "ccsec01-fake-key")
        params.set_param("wd_agent.model_id", "ccsec01-fake-model")
        try:
            with patch("openai.OpenAI", FakeClient), patch.object(
                WdAgentUsageLedger, "_refresh_run_aggregates", return_value=None,
            ):
                events = list(self.runtime.run_turn(thread, message))
        finally:
            params.set_param("wd_agent.openai_api_key", original_api_key or False)
            params.set_param("wd_agent.model_id", original_model or False)

        complete = next(payload for kind, payload in events if kind == "complete")
        self.assertEqual(complete["text"], visible_text)
        self.assertIsNone(complete["action_url"])
        self.assertEqual(len(provider_requests), 1)
        self.assertEqual(self.env["ir.actions.act_window"].sudo().search_count([]), actions_before)
        self.assertEqual(self.env["wd.agent.result.set"].sudo().search_count([]), headers_before)

    def test_odoo_native_relation_domain_filters_but_read_and_group_can_disclose(self):
        partner = self.env["res.partner"].with_user(self.user)
        visible_ids = partner.search([]).ids
        self.assertIn(self.visible_partner.id, visible_ids)
        self.assertNotIn(self.hidden_partner.id, visible_ids)
        self.assertEqual(
            partner.search_count([("parent_id.name", "=", self.hidden_partner.name)]),
            0,
        )

        specification = {
            "name": {},
            "parent_id": {"fields": {"display_name": {}}},
        }
        native_rows = partner.browse(self.visible_partner.id).web_read(specification)
        self.assertIn(self.token, repr(native_rows))
        with self.assertRaises(AccessError):
            self.access.with_user(self.user)._check_web_read_relations(
                "res.partner", specification, native_rows,
            )
        self.assertTrue(self.generator.with_user(self.user)._check_agent_rpc_request(
            "res.partner",
            "web_read",
            [[self.visible_partner.id], specification],
            {},
        ))
        with self.assertRaises(AccessError):
            self.generator.with_user(self.user)._check_agent_rpc_result(
                "res.partner", "web_read", [[self.visible_partner.id], specification], {}, native_rows,
            )

        native_search = partner.web_search_read(
            [("id", "=", self.visible_partner.id)], specification, limit=10,
        )
        self.assertIn(self.token, repr(native_search["records"]))
        with self.assertRaises(AccessError):
            self.access.with_user(self.user)._check_web_read_relations(
                "res.partner", specification, native_search["records"],
            )

        groups = partner.web_read_group(
            [("id", "=", self.visible_partner.id)], ["__count"], ["parent_id"], lazy=False,
        )
        self.assertIn(self.token, repr(groups))
        with self.assertRaises(AccessError):
            self.access.with_user(self.user)._check_relation_values(
                "res.partner", ["parent_id"], groups["groups"],
            )
        self.assertTrue(self.generator.with_user(self.user)._check_agent_rpc_request(
            "res.partner", "web_read_group", [[], ["__count"], ["parent_id"]], {},
        ))
        with self.assertRaises(AccessError):
            self.generator.with_user(self.user)._check_agent_rpc_result(
                "res.partner", "web_read_group", [[], ["__count"], ["parent_id"]], {}, groups,
            )

        with self.assertRaises(AccessError):
            partner.browse(self.visible_partner.id).export_data(["name", "parent_id"])

    def test_local_projection_checks_related_record_rules_before_display_name(self):
        runtime = self.runtime.with_user(self.user)
        with self.assertRaises(SafeToolExecutionError) as caught:
            runtime._materialize_projection(
                runtime.env["res.partner"],
                [("id", "=", self.visible_partner.id)],
                {
                    "columns": [{
                        "key": "parent_name",
                        "label": "Parent name",
                        "type": "char",
                        "source": "parent_id",
                    }],
                    "order_by": [],
                },
                run_key="cc03-" + self.token,
            )
        self.assertEqual(caught.exception.error_type, "business_data_access_denied")

    def test_dataset_projection_checks_related_model_grant(self):
        self.grant.write({"perm_read": True})
        country_model = self.env["ir.model"]._get("res.country")
        country_grant = self.access.sudo().search([("model_id", "=", country_model.id)], limit=1)
        if not country_grant:
            country_grant = self.access.sudo().create({"model_id": country_model.id})
        original = country_grant.perm_read
        try:
            country_grant.write({"perm_read": False})
            with self.assertRaises(SafeToolExecutionError) as caught:
                self.runtime.with_user(self.user)._search_records({
                    "model": "res.partner",
                    "domain": [],
                    "order": "id asc",
                    "result_mode": "local",
                    "columns": [{
                        "key": "country", "label": "Country", "type": "char",
                        "source": "country_id.name",
                    }],
                }, {}, run_key="cc02-related-grant-" + self.token)
            self.assertEqual(caught.exception.error_type, "relation_access_denied")
            self.assertEqual(
                caught.exception.permission_context["check_layer"],
                "agent_object_access_relation_model",
            )
        finally:
            country_grant.write({"perm_read": original})

    def test_agent_action_context_deletion_uses_persisted_action_and_referer(self):
        self.grant.write({"perm_read": True})
        run_key = "cc02-context-removal-" + self.token
        header = self.env["wd.agent.result.set"]._create_internal(run_key=run_key, schema_json={"columns": [{
            "key": "name", "label": "Name", "type": "char", "slot": "char_01",
            "visible": True, "sortable": True, "searchable": True,
        }]})
        self.env["wd.agent.result.set"]._create_rows_internal(header.result_ref, [{"char_01": "context row"}], run_key=run_key)
        result = self.generator.create_result_view(
            name="CC02 Context Removal", view_type="list", result_ref=header.result_ref, run_key=run_key,
        )
        action = self.env["ir.actions.act_window"].sudo().browse(result["action_id"])
        action_context = safe_eval(action.context or "{}")
        stored_context = self.env["wd.agent.view.generator"]._resolve_agent_action(
            "wd.agent.result.row", client_context={
                "wd_agent_header_id": action_context["wd_agent_header_id"],
                "wd_agent_action_id": action.id,
            }, referer_path=f"/odoo/action-{action.id}",
        )
        self.assertTrue(stored_context)
        # 即使请求中移除所有 Agent Context 标记，Action URL 和已持久化的 resource_refs
        # 仍可识别 Agent 来源。
        resolved_without_context = self.env["wd.agent.view.generator"]._resolve_agent_action(
            "wd.agent.result.row", client_context={}, referer_path=f"/odoo/action-{action.id}",
        )
        self.assertEqual(resolved_without_context["action_id"], action.id)
        # Odoo 会在无关后台 RPC 中也附带当前页面 Referer。
        # 仅凭 Referer 不得把这些请求识别为对该
        # Action 业务模型的读取；显式 Agent 标记与模型不匹配时必须拒绝。
        self.assertIsNone(self.env["wd.agent.view.generator"]._resolve_agent_action(
            "res.users", client_context={}, referer_path=f"/odoo/action-{action.id}",
        ))
        with self.assertRaisesRegex(AccessError, "Agent view resource is unavailable"):
            self.env["wd.agent.view.generator"]._resolve_agent_action(
            "res.users", client_context=action_context, referer_path=f"/odoo/action-{action.id}",
            )
        regular_action = self.env["ir.actions.act_window"].sudo().create({
            "name": "CC03 ordinary native action",
            "res_model": "res.partner",
            "view_mode": "list",
        })
        self.assertIsNone(self.env["wd.agent.view.generator"]._resolve_agent_action(
            "res.partner", client_context={}, referer_path=f"/odoo/action-{regular_action.id}",
        ))
        self.grant.write({"perm_read": False})
        with self.assertRaisesRegex(AccessError, "Agent Object Access denies read"):
            self.generator._check_agent_rpc_result(
                "res.partner", "web_search_read", [], {}, {"records": []},
            )

    def test_dataset_actions_remain_on_workspace_plan_a(self):
        self.grant.write({"perm_read": False})
        header = self.env["wd.agent.result.set"]._create_internal(
            run_key="cc03-dataset-" + self.token,
            schema_json={"columns": [{
                "key": "value", "label": "Value", "type": "char", "slot": "char_01",
                "visible": True, "sortable": True, "searchable": True,
            }]},
        )
        self.env["wd.agent.result.set"]._create_rows_internal(
            header.result_ref,
            [{"char_01": "snapshot value"}],
            run_key=header.run_key,
        )
        self.assertEqual(header.owner_id, self.env.uid)
        self.assertEqual(header.run_key, "cc03-dataset-" + self.token)
        result = self.generator.create_result_view(
            name="CC03 Dataset Plan A",
            view_type="list",
            result_ref=header.result_ref,
            run_key=header.run_key,
        )
        action = self.env["ir.actions.act_window"].sudo().browse(result["action_id"])
        action_context = safe_eval(action.context or "{}")
        resolved = self.generator._resolve_agent_action(
            "wd.agent.result.row",
            client_context=action_context,
            referer_path=f"/odoo/action-{action.id}",
        )
        self.assertTrue(resolved["is_dataset"])
        self.assertTrue(self.generator._check_agent_rpc_result(
            "wd.agent.result.row", "web_search_read", [], {}, {"records": []},
        ))


@tagged("cc01", "cc02", "ccsec01")
class TestWdAgentActionRpcHttp(HttpCase):
    def setUp(self):
        super().setUp()
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("wd_agent.hosted_ci_runtime_enabled", "True")
        params.set_param("wd_agent.local_data_workspace_enabled", "True")

    def test_send_http_uses_authenticated_user_and_rejects_spoofed_thread_owner(self):
        self.env.cr.execute("""
            SELECT is_nullable FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'res_partner'
              AND column_name = 'autopost_bills'
        """)
        legacy_partner_column = self.env.cr.fetchone()
        if legacy_partner_column and legacy_partner_column[0] == "NO":
            self.env.cr.execute("ALTER TABLE res_partner ALTER COLUMN autopost_bills SET DEFAULT 'ask'")

        partner_model = self.env["res.partner"].sudo()
        caller_partner = partner_model.create({"name": "CCSEC01 Send Caller " + uuid4().hex})
        owner_partner = partner_model.create({"name": "CCSEC01 Send Owner " + uuid4().hex})
        user_model = self.env["res.users"].sudo()
        group_user = self.env.ref("base.group_user")
        caller_password = "ccsec01-send-caller-test"
        owner_password = "ccsec01-send-owner-test"
        caller = user_model.create({
            "name": "CCSEC01 Send Caller",
            "login": "ccsec01-send-caller-" + uuid4().hex,
            "password": caller_password,
            "partner_id": caller_partner.id,
            "groups_id": [Command.set([group_user.id])],
        })
        owner = user_model.create({
            "name": "CCSEC01 Send Owner",
            "login": "ccsec01-send-owner-" + uuid4().hex,
            "password": owner_password,
            "partner_id": owner_partner.id,
            "groups_id": [Command.set([group_user.id])],
        })
        foreign_thread = self.env["wd.agent.thread"].with_user(owner).create({
            "name": "CCSEC01 private thread",
            "company_id": owner.company_id.id,
        })
        message_count_before = self.env["wd.agent.message"].sudo().search_count([
            ("thread_id", "=", foreign_thread.id),
        ])

        self.authenticate(caller.login, caller_password)
        csrf_secret = self.env["ir.config_parameter"].sudo().get_param("database.secret")
        csrf_expiry = int(time.time() + 3600)
        csrf_message = f"{self.session.sid}{csrf_expiry}".encode("utf-8")
        csrf_hmac = hmac.new(csrf_secret.encode("ascii"), csrf_message, hashlib.sha1).hexdigest()
        request_data = {
            "csrf_token": f"{csrf_hmac}o{csrf_expiry}",
            "thread_id": str(foreign_thread.id),
            "message": "Attempt cross-owner request",
            "knowledge_mode": "auto",
            "uid": str(owner.id),
            "user_id": str(owner.id),
            "company_id": str(owner.company_id.id),
            "business_context": json.dumps({
                "uid": owner.id,
                "user_id": owner.id,
                "company_id": owner.company_id.id,
                "allowed_company_ids": owner.company_ids.ids,
            }),
        }
        runtime_calls = []

        def forbidden_runtime_call(_runtime, *args, **kwargs):
            runtime_calls.append((args, kwargs))
            raise AssertionError("A cross-owner request must not enter Agent Runtime.")

        with patch(
            "odoo.addons.wd_agent.models.agent_runtime.WdAgentRuntime.run_turn",
            new=forbidden_runtime_call,
        ):
            response = self.url_open("/wd_agent/send", data=request_data)

        self.assertEqual(response.status_code, 200)
        self.assertIn("AccessError", response.text)
        self.assertNotIn("CCSEC01 private thread", response.text)
        self.assertEqual(runtime_calls, [])
        self.assertEqual(
            self.env["wd.agent.message"].sudo().search_count([
                ("thread_id", "=", foreign_thread.id),
            ]),
            message_count_before,
        )

    def test_send_http_uses_session_identity_on_owned_thread_with_spoofed_business_context(self):
        self.env.cr.execute("""
            SELECT is_nullable FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'res_partner'
              AND column_name = 'autopost_bills'
        """)
        legacy_partner_column = self.env.cr.fetchone()
        if legacy_partner_column and legacy_partner_column[0] == "NO":
            self.env.cr.execute("ALTER TABLE res_partner ALTER COLUMN autopost_bills SET DEFAULT 'ask'")

        partner = self.env["res.partner"].sudo().create({"name": "CCSEC01 Own Thread " + uuid4().hex})
        password = "ccsec01-own-thread-test"
        user = self.env["res.users"].sudo().create({
            "name": "CCSEC01 Own Thread User",
            "login": "ccsec01-own-thread-" + uuid4().hex,
            "password": password,
            "partner_id": partner.id,
            "groups_id": [Command.set([self.env.ref("base.group_user").id])],
        })
        thread = self.env["wd.agent.thread"].with_user(user).create({"name": "CCSEC01 owned thread"})
        self.authenticate(user.login, password)
        csrf_secret = self.env["ir.config_parameter"].sudo().get_param("database.secret")
        csrf_expiry = int(time.time() + 3600)
        csrf_message = f"{self.session.sid}{csrf_expiry}".encode("utf-8")
        csrf_hmac = hmac.new(csrf_secret.encode("ascii"), csrf_message, hashlib.sha1).hexdigest()
        request_data = {
            "csrf_token": f"{csrf_hmac}o{csrf_expiry}",
            "thread_id": str(thread.id),
            "message": "Keep session identity",
            "knowledge_mode": "auto",
            "uid": "1",
            "user_id": "1",
            "company_id": "1",
            "business_context": json.dumps({
                "uid": 1, "user_id": 1, "company_id": 1,
                "allowed_company_ids": [1], "arbitrary": "display-only value",
            }),
        }
        runtime_calls = []
        accepted_message_ids = []

        def fake_runtime(runtime, selected_thread, message, **kwargs):
            with Registry(runtime.env.cr.dbname).cursor() as independent_cr:
                independent_env = api.Environment(independent_cr, user.id, {})
                saved_message = independent_env["wd.agent.message"].browse(message.id).exists()
                self.assertTrue(saved_message, "User message must commit before Runtime starts.")
                saved_attachments = saved_message.attachment_ids
                self.assertEqual(len(saved_attachments), 1)
                self.assertEqual(saved_attachments.name, "proof.txt")
                self.assertEqual(base64.b64decode(saved_attachments.datas), b"persist before runtime")
                accepted_message_ids.append((saved_message.id, saved_message.create_date))
            runtime_calls.append({
                "uid": runtime.env.uid,
                "thread_owner": selected_thread.user_id.id,
                "message_owner": message.thread_id.user_id.id,
                "context_snapshot": message.context_snapshot,
            })
            yield ("text", {"delta": "streamed"})
            yield ("complete", {
                "status": "completed", "text": "done", "attachments": [],
                "usage": {}, "elapsed_seconds": 0.01, "response_id": "resp-test",
                "model": "local-fake", "action_url": None,
            })

        with patch(
            "odoo.addons.wd_agent.models.agent_runtime.WdAgentRuntime.run_turn",
            new=fake_runtime,
        ):
            response = self.url_open(
                "/wd_agent/send", data=request_data,
                files={"files": ("proof.txt", b"persist before runtime", "text/plain")},
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn('"status": "completed"', response.text)
        self.assertEqual(len(runtime_calls), 1)
        self.assertEqual(runtime_calls[0]["uid"], user.id)
        self.assertEqual(runtime_calls[0]["thread_owner"], user.id)
        self.assertEqual(runtime_calls[0]["message_owner"], user.id)
        accepted_index = response.text.index('event: accepted')
        streamed_index = response.text.index('event: text')
        self.assertLess(accepted_index, streamed_index)
        accepted_payload = json.loads(response.text[accepted_index:].split("data: ", 1)[1].splitlines()[0])
        self.assertEqual(accepted_payload["message_id"], accepted_message_ids[0][0])
        self.assertEqual(accepted_payload["create_date"], fields.Datetime.to_string(accepted_message_ids[0][1]))
        assistant = self.env["wd.agent.message"].sudo().search([
            ("thread_id", "=", thread.id), ("role", "=", "assistant"),
        ], order="id desc", limit=1)
        self.assertGreater(assistant.create_date, accepted_message_ids[0][1])
        saved_context = json.loads(runtime_calls[0]["context_snapshot"])
        self.assertNotIn("uid", saved_context)
        self.assertNotIn("user_id", saved_context)
        self.assertNotIn("company_id", saved_context)
        self.assertNotIn("allowed_company_ids", saved_context)

        generated_skill = {
            "name": "Timestamp HTTP Skill " + uuid4().hex[:8],
            "description": "Controller transaction timestamp test",
            "markdown_content": "# Timestamp test\n",
            "public_skill_codes": [],
            "mapping_codes": [],
        }
        skill_user_messages = []

        def fake_create_skill_runtime(runtime, selected_thread, message, **kwargs):
            self.assertEqual(kwargs.get("operation"), "create_skill")
            with Registry(runtime.env.cr.dbname).cursor() as independent_cr:
                independent_env = api.Environment(independent_cr, user.id, {})
                persisted = independent_env["wd.agent.message"].browse(message.id).exists()
                self.assertTrue(persisted, "Create Skill user message must commit before Runtime.")
                skill_user_messages.append((persisted.id, persisted.create_date))
            yield ("complete", {
                "status": "completed", "text": json.dumps(generated_skill), "attachments": [],
                "usage": {}, "elapsed_seconds": 0.01, "response_id": "resp-skill-test",
                "model": "local-fake", "action_url": None,
            })

        request_data["operation"] = "create_skill"
        with patch(
            "odoo.addons.wd_agent.models.agent_runtime.WdAgentRuntime.run_turn",
            new=fake_create_skill_runtime,
        ):
            skill_response = self.url_open("/wd_agent/send", data=request_data)
        self.assertIn('"status": "completed"', skill_response.text)
        skill_assistant = self.env["wd.agent.message"].sudo().search([
            ("thread_id", "=", thread.id), ("role", "=", "assistant"),
        ], order="id desc", limit=1)
        self.assertGreater(skill_assistant.create_date, skill_user_messages[0][1])
        self.assertIn('event: skill_draft', skill_response.text)
        request_data.pop("operation")

        def raise_timeout(_runtime, _thread, _message, **_kwargs):
            raise TimeoutError("mock provider timeout")

        request_data["message"] = "keep me after provider timeout"
        with patch(
            "odoo.addons.wd_agent.models.agent_runtime.WdAgentRuntime.run_turn",
            new=raise_timeout,
        ):
            timeout_response = self.url_open("/wd_agent/send", data=request_data)
        self.assertIn('"status": "failed"', timeout_response.text)
        timeout_user_message = self.env["wd.agent.message"].sudo().search([
            ("thread_id", "=", thread.id), ("role", "=", "user"),
            ("body", "=", request_data["message"]),
        ], order="id desc", limit=1)
        self.assertTrue(timeout_user_message)
        timeout_assistant = self.env["wd.agent.message"].sudo().search([
            ("thread_id", "=", thread.id), ("role", "=", "assistant"),
        ], order="id desc", limit=1)
        self.assertGreater(timeout_assistant.create_date, timeout_user_message.create_date)

        def raise_budget_block(_runtime, _thread, _message, **_kwargs):
            raise BudgetSubmissionBlocked("mock runtime budget block")

        request_data["message"] = "keep me after runtime budget block"
        with patch(
            "odoo.addons.wd_agent.models.agent_runtime.WdAgentRuntime.run_turn",
            new=raise_budget_block,
        ):
            blocked_response = self.url_open("/wd_agent/send", data=request_data)
        self.assertIn('"status": "blocked"', blocked_response.text)
        blocked_user_message = self.env["wd.agent.message"].sudo().search([
            ("thread_id", "=", thread.id), ("role", "=", "user"),
            ("body", "=", request_data["message"]),
        ], order="id desc", limit=1)
        self.assertTrue(blocked_user_message)

        def disconnect_runtime(_runtime, _thread, _message, **_kwargs):
            raise GeneratorExit("mock SSE client disconnect")

        request_data["message"] = "keep me after SSE disconnect"
        with patch(
            "odoo.addons.wd_agent.models.agent_runtime.WdAgentRuntime.run_turn",
            new=disconnect_runtime,
        ):
            try:
                self.url_open("/wd_agent/send", data=request_data)
            except Exception:
                # 流式响应已关闭时，客户端可能只观察到传输错误。
                pass
        disconnected_user_message = self.env["wd.agent.message"].sudo().search([
            ("thread_id", "=", thread.id), ("role", "=", "user"),
            ("body", "=", request_data["message"]),
        ], order="id desc", limit=1)
        self.assertTrue(disconnected_user_message)

    def test_private_thread_attachment_blocks_cross_user_http_and_rpc(self):
        self.env.cr.execute("""
            SELECT is_nullable FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'res_partner'
              AND column_name = 'autopost_bills'
        """)
        legacy_partner_column = self.env.cr.fetchone()
        if legacy_partner_column and legacy_partner_column[0] == "NO":
            self.env.cr.execute("ALTER TABLE res_partner ALTER COLUMN autopost_bills SET DEFAULT 'ask'")

        partner_model = self.env["res.partner"].sudo()
        reader_partner = partner_model.create({"name": "CCSEC01 Attachment Reader " + uuid4().hex})
        owner_partner = partner_model.create({"name": "CCSEC01 Attachment Owner " + uuid4().hex})
        user_model = self.env["res.users"].sudo()
        group_user = self.env.ref("base.group_user")
        reader_password = "ccsec01-attachment-reader-test"
        owner_password = "ccsec01-attachment-owner-test"
        reader = user_model.create({
            "name": "CCSEC01 Attachment Reader",
            "login": "ccsec01-attachment-reader-" + uuid4().hex,
            "password": reader_password,
            "partner_id": reader_partner.id,
            "groups_id": [Command.set([group_user.id])],
        })
        owner = user_model.create({
            "name": "CCSEC01 Attachment Owner",
            "login": "ccsec01-attachment-owner-" + uuid4().hex,
            "password": owner_password,
            "partner_id": owner_partner.id,
            "groups_id": [Command.set([group_user.id])],
        })
        owner_env = self.env(user=owner)
        thread = owner_env["wd.agent.thread"].create({"name": "CCSEC01 private attachment thread"})
        message = owner_env["wd.agent.message"].create({
            "thread_id": thread.id,
            "role": "assistant",
            "body": "Private attachment fixture",
        })
        secret = "CCSEC01_ATTACHMENT_SECRET_" + uuid4().hex
        attachment = owner_env["ir.attachment"].create({
            "name": "ccsec01-private.txt",
            "type": "binary",
            "datas": base64.b64encode(secret.encode("utf-8")),
            "mimetype": "text/plain",
            "res_model": "wd.agent.message",
            "res_id": message.id,
            "public": False,
        })
        message.write({"attachment_ids": [(4, attachment.id)]})

        self.authenticate(reader.login, reader_password)
        for model_name, record_id, field_names in (
            ("wd.agent.thread", thread.id, ["name", "user_id"]),
            ("wd.agent.message", message.id, ["body", "context_snapshot"]),
        ):
            result = self.make_jsonrpc_request(
                "/web/dataset/call_kw",
                params={
                    "model": model_name, "method": "search_read",
                    "args": [[("id", "=", record_id)]],
                    "kwargs": {"fields": field_names},
                },
            )
            self.assertEqual(result, [], model_name)
        for path in (
            f"/web/content/{attachment.id}?download=true",
            f"/web/image/{attachment.id}",
        ):
            response = self.url_open(path)
            if path.startswith("/web/content/"):
                self.assertGreaterEqual(response.status_code, 400, path)
            self.assertNotIn(secret, response.text, path)
            self.assertNotEqual(response.content, secret.encode("utf-8"), path)
        with self.assertRaises(JsonRpcException):
            self.make_jsonrpc_request(
                "/web/dataset/call_kw",
                params={
                    "model": "ir.attachment", "method": "read",
                    "args": [[attachment.id], ["name", "datas"]], "kwargs": {},
                },
            )

        # 只要 Owner 关系未变，原用户仍可正常查看历史消息。
        self.authenticate(owner.login, owner_password)
        owner_download = self.url_open(f"/web/content/{attachment.id}?download=true")
        self.assertEqual(owner_download.status_code, 200)
        self.assertEqual(owner_download.content, secret.encode("utf-8"))

        # Thread 转交后，原 Owner 不再拥有附件访问权。
        thread.sudo().write({"user_id": reader.id})
        former_owner_download = self.url_open(f"/web/content/{attachment.id}?download=true")
        self.assertGreaterEqual(former_owner_download.status_code, 400)
        self.assertNotIn(secret, former_owner_download.text)

    def test_dataset_csv_and_xlsx_export_recheck_revoked_source_access(self):
        admin = self.env.ref("base.user_admin").sudo()
        admin.password = "ccsec01-export-boundary-test"
        self.authenticate(admin.login, "ccsec01-export-boundary-test")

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
            "name": "CCSEC01_EXPORT_SECRET_" + uuid4().hex,
        })
        model_row = self.env["ir.model"]._get("res.partner")
        access = self.env["wd.agent.access"].sudo()
        grant = access.search([("model_id", "=", model_row.id)], limit=1)
        prior_grant = ({
            "active": grant.active,
            "perm_read": grant.perm_read,
            "perm_create": grant.perm_create,
            "perm_write": grant.perm_write,
            "perm_unlink": grant.perm_unlink,
        } if grant else None)
        if grant:
            grant.write({"active": True, "perm_read": True})
        else:
            grant = access.create({"model_id": model_row.id, "active": True, "perm_read": True})

        run_key = "ccsec01-export-" + uuid4().hex
        owner = self.env["res.users"].sudo().browse(admin.id)
        result_sets = self.env["wd.agent.result.set"].with_user(owner)
        company_ids = owner.company_ids.ids
        header = result_sets._create_internal(
            run_key=run_key,
            schema_json={"columns": [{
                "key": "name", "label": "Name", "type": "char", "slot": "char_01",
                "visible": True, "sortable": True, "searchable": True,
            }]},
            authorization_manifest={
                "version": 1,
                "kind": "source",
                "company_ids": company_ids,
                "models": {"res.partner": {
                    "record_ids": [partner.id], "field_paths": ["name"], "relations": [],
                }},
            },
        )
        result_sets._create_rows_internal(
            header.result_ref, [{"char_01": partner.name}], run_key=run_key,
        )
        row = self.env["wd.agent.result.row"].sudo().search(
            [("result_set_id", "=", header.id)], limit=1,
        )
        result = self.env["wd.agent.view.generator"].with_user(owner).create_result_view(
            name="CCSEC01 Export Authorization", view_type="list",
            result_ref=header.result_ref, run_key=run_key,
        )
        action_id = result["action_id"]
        export_payload = {
            "model": "wd.agent.result.row",
            "fields": [{"name": "char_01", "label": "Name"}],
            "ids": [row.id], "domain": [], "import_compat": False,
            "context": {"wd_agent_header_id": header.id, "wd_agent_action_id": action_id},
        }
        csrf_secret = self.env["ir.config_parameter"].sudo().get_param("database.secret")
        self.assertTrue(csrf_secret)
        csrf_expiry = int(time.time() + 3600)
        csrf_message = f"{self.session.sid}{csrf_expiry}".encode("utf-8")
        csrf_hmac = hmac.new(csrf_secret.encode("ascii"), csrf_message, hashlib.sha1).hexdigest()
        request_data = {
            "csrf_token": f"{csrf_hmac}o{csrf_expiry}",
            "data": json.dumps(export_payload),
        }
        export_headers = {"Referer": f"{self.base_url()}/odoo/action-{action_id}"}

        allowed = self.url_open(
            "/web/export/csv", data=request_data, headers=export_headers,
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertIn(partner.name, allowed.text)

        grant.write({"perm_read": False})
        for path in ("/web/export/csv", "/web/export/xlsx"):
            denied = self.url_open(path, data=request_data, headers=export_headers)
            self.assertGreaterEqual(denied.status_code, 400, path)
            self.assertNotIn(partner.name, denied.text, path)
        with self.assertRaises(JsonRpcException):
            self.make_jsonrpc_request(
                "/web/dataset/call_kw",
                params={
                    "model": "wd.agent.result.row",
                    "method": "export_data",
                    "args": [[row.id], ["char_01"]],
                    "kwargs": {"context": export_payload["context"]},
                },
                headers=export_headers,
            )

        persisted_rows = self.env["wd.agent.result.row"].sudo().search_count(
            [("result_set_id", "=", header.id)],
        )
        self.assertEqual(persisted_rows, 1)
        if prior_grant is not None:
            grant.write(prior_grant)

    def test_migrated_legacy_source_action_stops_before_source_model_fallback(self):
        owner = self.env.ref("base.user_admin").sudo()
        owner.password = "cc02-legacy-action-test"
        self.authenticate(owner.login, "cc02-legacy-action-test")
        run_key = "cc02-legacy-action-" + uuid4().hex
        header = self.env["wd.agent.result.set"].with_user(owner)._create_internal(
            run_key=run_key, schema_json={"columns": []},
        )
        old_view = self.env["ir.ui.view"].with_user(owner).sudo().create({
            "name": f"[BeeSmart Agent View] {owner.id} historical direct list",
            "model": "res.partner", "type": "list", "mode": "primary",
            "arch_db": '<list create="false" edit="false" delete="false"><field name="name"/></list>',
        })
        old_action = self.env["ir.actions.act_window"].with_user(owner).sudo().create({
            "name": f"[BeeSmart Agent Action] {owner.id} historical direct action",
            "res_model": "res.partner", "view_mode": "list", "view_id": old_view.id,
            "domain": "[]",
        })
        self.env["wd.agent.result.set"].with_user(owner)._register_resources_internal(header.id, [
            {"model": "ir.actions.act_window", "id": old_action.id},
            {"model": "ir.ui.view", "id": old_view.id},
        ])
        self.env["wd.agent.view.generator"]._migrate_legacy_direct_actions()
        referer = {"Referer": f"{self.base_url()}/odoo/action-{old_action.id}"}

        with self.assertRaises(JsonRpcException) as action_load:
            self.make_jsonrpc_request(
                "/web/action/load", params={"action_id": old_action.id, "context": {}}, headers=referer,
            )
        self.assertEqual(action_load.exception.code, 200)
        with self.assertRaises(JsonRpcException):
            self.make_jsonrpc_request(
                "/web/dataset/call_kw",
                params={
                    "model": "res.partner", "method": "web_search_read",
                    "args": [[], {"name": {}}], "kwargs": {"context": {}},
                },
                headers=referer,
            )
        self.assertEqual(old_action.res_model, "res.partner")
        self.assertFalse(old_view.active)

    def test_dataset_action_referer_and_read_only_rpc_boundary(self):
        admin = self.env.ref("base.user_admin").sudo()
        admin.password = "cc02-dataset-http-test"
        self.authenticate(admin.login, "cc02-dataset-http-test")

        run_key = "cc02-dataset-http-" + uuid4().hex
        result_sets = self.env["wd.agent.result.set"].with_user(admin)
        header = result_sets._create_internal(run_key=run_key, schema_json={"columns": [{
            "key": "value", "label": "Value", "type": "char", "slot": "char_01",
            "visible": True, "sortable": True, "searchable": True,
        }]})
        result_sets._create_rows_internal(header.result_ref, [{"char_01": "http read-only row"}], run_key=run_key)
        row = self.env["wd.agent.result.row"].sudo().search([("result_set_id", "=", header.id)], limit=1)
        view = self.env["wd.agent.view.generator"].with_user(admin).create_result_view(
            name="CC02 HTTP read-only",
            view_type="list",
            result_ref=header.result_ref,
            run_key=run_key,
        )
        action = self.env["ir.actions.act_window"].sudo().browse(view["action_id"])
        self.assertEqual(action.res_model, "wd.agent.result.row")
        self.assertEqual(action.view_id.id, view["view_id"])
        action.write({"context": repr({"allowed_company_ids": admin.company_ids.ids})})
        referer = {"Referer": f"{self.base_url()}/odoo/action-{action.id}"}

        loaded = self.make_jsonrpc_request(
            "/web/action/load", params={"action_id": action.id, "context": {}}, headers=referer,
        )
        self.assertEqual(loaded["id"], action.id)
        params = {
            "model": "wd.agent.result.row",
            "method": "web_search_read",
            "args": [[("result_set_id", "=", header.id)], {"char_01": {}}],
            "kwargs": {"context": {}},
        }
        result = self.make_jsonrpc_request("/web/dataset/call_kw", params=params, headers=referer)
        self.assertEqual(result["records"], [{"id": row.id, "char_01": "http read-only row"}])

        for method, args in (
            ("create", [{"result_set_id": header.id, "owner_id": admin.id, "sequence": 99, "char_01": "forged"}]),
            ("write", [[row.id], {"char_01": "tampered"}]),
            ("unlink", [[row.id]]),
        ):
            with self.assertRaises(JsonRpcException):
                self.make_jsonrpc_request(
                    "/web/dataset/call_kw",
                    params={"model": "wd.agent.result.row", "method": method, "args": args, "kwargs": {}},
                    headers=referer,
                )

        row.invalidate_recordset(["char_01"])
        self.assertEqual(row.char_01, "http read-only row")
        self.assertEqual(self.env["wd.agent.result.row"].sudo().search_count([("result_set_id", "=", header.id)]), 1)
        ordinary_action = self.env["ir.actions.act_window"].sudo().create({
            "name": "CC02 ordinary native action",
            "res_model": "res.partner",
            "view_mode": "list",
        })
        loaded_ordinary = self.make_jsonrpc_request(
            "/web/action/load", params={"action_id": ordinary_action.id, "context": {}},
        )
        self.assertEqual(loaded_ordinary["id"], ordinary_action.id)

    def test_native_action_load_direct_url_rpc_and_dataset_owner_paths(self):
        owner = self.env.ref("base.user_admin").sudo()
        owner_password = "cc01-native-owner-test"
        owner.password = owner_password

        self.env.cr.execute("""
            SELECT is_nullable FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'res_partner'
              AND column_name = 'autopost_bills'
        """)
        legacy_partner_column = self.env.cr.fetchone()
        if legacy_partner_column and legacy_partner_column[0] == "NO":
            self.env.cr.execute("ALTER TABLE res_partner ALTER COLUMN autopost_bills SET DEFAULT 'ask'")

        owner_partner = self.env["res.partner"].sudo().create({"name": "CC01 Action Owner"})
        other_partner = self.env["res.partner"].sudo().create({"name": "CC01 Action Other"})
        other_password = "cc01-native-other-test"
        other = self.env["res.users"].sudo().create({
            "name": "CC01 Action Other",
            "login": f"cc01-action-other-{uuid4().hex}",
            "password": other_password,
            "partner_id": other_partner.id,
            "groups_id": [Command.set([self.env.ref("base.group_user").id])],
        })
        owner.write({"partner_id": owner_partner.id})

        run_key = "cc01-native-owner-" + uuid4().hex
        result_sets = self.env["wd.agent.result.set"].with_user(owner)
        header = result_sets._create_internal(run_key=run_key, schema_json={"columns": [{
            "key": "value", "label": "Value", "type": "char", "slot": "char_01",
            "visible": True, "sortable": True, "searchable": True,
        }]})
        result_sets._create_rows_internal(
            header.result_ref, [{"char_01": "private row"}], run_key=run_key,
        )
        row = self.env["wd.agent.result.row"].sudo().search([("result_set_id", "=", header.id)], limit=1)
        result = self.env["wd.agent.view.generator"].with_user(owner).create_result_view(
            name="CC01 Native owner path",
            view_type="list",
            result_ref=header.result_ref,
            run_key=run_key,
        )
        action = self.env["ir.actions.act_window"].sudo().browse(result["action_id"])
        owner_group = action.groups_id
        self.assertEqual(len(owner_group), 1)
        owner_group.sudo().write({"users": [Command.link(other.id)]})
        self.assertIn(other, owner_group.users)

        # Odoo 直接 URL 先打开 SPA 外壳；返回 Action 前，原生 Action Load 请求
        # 必须核验已持久化的 Owner。
        self.authenticate(owner.login, owner_password)
        owner_action = self.make_jsonrpc_request(
            "/web/action/load",
            params={"action_id": action.id, "context": {}},
            headers={"Referer": f"{self.base_url()}/odoo/action-{action.id}"},
        )
        self.assertEqual(owner_action["id"], action.id)
        owner_rows = self.make_jsonrpc_request(
            "/web/dataset/call_kw",
            params={
                "model": "wd.agent.result.row", "method": "web_read",
                "args": [[row.id], {"char_01": {}}], "kwargs": {},
            },
        )
        self.assertEqual(owner_rows[0]["char_01"], "private row")
        owner_row_search = self.make_jsonrpc_request(
            "/web/dataset/call_kw",
            params={
                "model": "wd.agent.result.row", "method": "search_read",
                "args": [[("id", "=", row.id)]],
                "kwargs": {"fields": ["char_01"]},
            },
        )
        self.assertEqual(owner_row_search, [{"id": row.id, "char_01": "private row"}])

        self.authenticate(other.login, other_password)
        forged_context = {
            "wd_agent_header_id": header.id + 98765,
            "wd_agent_action_id": action.id,
            "allowed_company_ids": owner.company_ids.ids,
        }
        with self.assertRaises(JsonRpcException):
            self.make_jsonrpc_request(
                "/web/action/load",
                params={"action_id": action.id, "context": forged_context},
                headers={"Referer": f"{self.base_url()}/odoo/action-{action.id}"},
            )
        with self.assertRaises(JsonRpcException):
            self.make_jsonrpc_request(
                "/web/action/load",
                params={"action_id": action.id + 98765, "context": forged_context},
                headers={"Referer": f"{self.base_url()}/odoo/action-{action.id + 98765}"},
            )
        with self.assertRaises(JsonRpcException):
            self.make_jsonrpc_request(
                "/web/dataset/call_kw",
                params={
                    "model": "ir.actions.act_window", "method": "read",
                    "args": [[action.id], ["name", "res_model", "view_id", "groups_id"]],
                    "kwargs": {},
                },
            )
        with self.assertRaises(JsonRpcException):
            self.make_jsonrpc_request(
                "/web/dataset/call_kw",
                params={
                    "model": "ir.actions.act_window", "method": "search_read",
                    "args": [[("id", "=", action.id)]],
                    "kwargs": {"fields": ["name", "res_model", "view_id"]},
                },
            )
        with self.assertRaises(JsonRpcException):
            self.make_jsonrpc_request(
                "/web/dataset/call_kw",
                params={
                    "model": "wd.agent.result.row", "method": "web_read",
                    "args": [[row.id], {"char_01": {}}], "kwargs": {},
                },
            )
        self.assertEqual(self.make_jsonrpc_request(
            "/web/dataset/call_kw",
            params={
                "model": "wd.agent.result.row", "method": "search_read",
                "args": [[("id", "=", row.id)]],
                "kwargs": {"fields": ["char_01"]},
            },
        ), [])
        self.assertEqual(self.make_jsonrpc_request(
            "/web/dataset/call_kw",
            params={
                "model": "wd.agent.result.set", "method": "search_read",
                "args": [[("id", "=", header.id)]],
                "kwargs": {"fields": ["result_ref", "owner_id"]},
            },
        ), [])
        with self.assertRaises(JsonRpcException):
            self.make_jsonrpc_request(
                "/web/dataset/call_kw",
                params={
                    "model": "wd.agent.result.set", "method": "read",
                    "args": [[header.id], ["result_ref", "owner_id", "run_key"]],
                    "kwargs": {},
                },
            )

        # Owner 仍须证明 Action、View、Header 精确关联且资源仍在有效期内；
        # 仅有有效 Action ID 不足以授权。
        self.authenticate(owner.login, owner_password)
        original_refs = header.sudo().resource_refs_json
        action_refs = [
            item for item in original_refs["resources"]
            if item["model"] == "ir.actions.act_window"
        ]
        view_refs = [
            item for item in original_refs["resources"]
            if item["model"] == "ir.ui.view"
        ]
        with self.assertRaises(JsonRpcException):
            header.sudo().write({
                "resource_refs_json": {"resources": view_refs},
            })
            self.make_jsonrpc_request(
                "/web/action/load",
                params={"action_id": action.id, "context": {}},
                headers={"Referer": f"{self.base_url()}/odoo/action-{action.id}"},
            )
        header.sudo().write({"resource_refs_json": original_refs})

        with self.assertRaises(JsonRpcException):
            header.sudo().write({"run_key": ""})
            self.make_jsonrpc_request(
                "/web/action/load",
                params={"action_id": action.id, "context": {}},
                headers={"Referer": f"{self.base_url()}/odoo/action-{action.id}"},
            )
        header.sudo().write({"run_key": run_key})

        with self.assertRaises(JsonRpcException):
            header.sudo().write({"resource_refs_json": {"resources": action_refs}})
            self.make_jsonrpc_request(
                "/web/action/load",
                params={"action_id": action.id, "context": {}},
                headers={"Referer": f"{self.base_url()}/odoo/action-{action.id}"},
            )
        header.sudo().write({"resource_refs_json": original_refs})
        self.assertTrue(view_refs)

        with self.assertRaises(JsonRpcException):
            header.sudo().write({"expires_at": fields.Datetime.now() - timedelta(seconds=1)})
            self.make_jsonrpc_request(
                "/web/action/load",
                params={"action_id": action.id, "context": {}},
                headers={"Referer": f"{self.base_url()}/odoo/action-{action.id}"},
            )
