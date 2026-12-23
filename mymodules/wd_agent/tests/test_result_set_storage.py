from datetime import timedelta
from uuid import uuid4
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase
from odoo.tests import tagged

from ..models.view_generator_utils import AgentInternalAccessError
from ..models import result_set as result_set_module


@tagged("cc01", "cc02", "ccsec01")
class TestWdAgentResultSetStorage(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.result_sets = cls.env["wd.agent.result.set"]
        cls.rows = cls.env["wd.agent.result.row"]

    def setUp(self):
        super().setUp()
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("wd_agent.local_data_workspace_enabled", "True")

    def _two_existing_internal_users(self):
        users = self.env["res.users"].sudo().search([
            ("active", "=", True),
            ("share", "=", False),
            ("groups_id", "in", [self.env.ref("base.group_user").id]),
        ])
        user_a = self.env.ref("base.user_admin")
        user_b = users.filtered(lambda user: user.id not in (1, user_a.id))[:1]
        if not user_b:
            self.skipTest("CC-01 owner isolation requires two existing internal users in odoo18e_llm.")
        return user_a, user_b

    def test_header_schema_and_same_run_result_sets_are_independent(self):
        run_key = uuid4().hex
        first = self.result_sets._create_internal(run_key=run_key, schema_json=[{"key": "name"}])
        second = self.result_sets._create_internal(run_key=run_key, schema_json=[{"key": "code"}])

        self.assertNotEqual(first.result_ref, second.result_ref)
        self.assertEqual(first.owner_id, self.env.uid)
        self.assertEqual(second.owner_id, self.env.uid)
        self.assertEqual(first.run_key, second.run_key)
        self.assertEqual(first.row_count, 0)
        self.assertEqual(first.company_ids_json, self.env.companies.ids)
        self.assertAlmostEqual(
            (first.expires_at - first.created_at).total_seconds(), 30 * 24 * 60 * 60, delta=2,
        )

        first_result = self.result_sets._create_rows_internal(first.result_ref, [{"char_01": "first"}])
        second_result = self.result_sets._create_rows_internal(second.result_ref, [{"char_01": "second"}])
        self.assertEqual(first_result["row_count"], 1)
        self.assertEqual(second_result["row_count"], 1)
        self.assertEqual(first.schema_json, {"columns": [{"key": "name"}]})
        self.assertEqual(second.schema_json, {"columns": [{"key": "code"}]})
        first_row = self.rows.sudo().search([("result_set_id", "=", first.id)])
        second_row = self.rows.sudo().search([("result_set_id", "=", second.id)])
        self.assertEqual(first_row.char_01, "first")
        self.assertEqual(second_row.char_01, "second")
        self.assertEqual(first_row.owner_id, first.owner_id)
        self.assertEqual(second_row.owner_id, second.owner_id)

        with self.assertRaises(ValidationError):
            self.result_sets._create_rows_internal(first.result_ref, [{"result_set_id": second.id}])

    def test_existing_dataset_is_denied_after_workspace_switch_is_disabled(self):
        owner, _other_user = self._two_existing_internal_users()
        owner_sets = self.result_sets.with_user(owner)
        run_key = uuid4().hex
        header = owner_sets._create_internal(
            run_key=run_key,
            schema_json={"columns": [{
                "key": "secret", "type": "char", "slot": "char_01",
                "visible": True, "sortable": False, "searchable": False,
            }]},
        )
        owner_sets._create_rows_internal(
            header.result_ref, [{"char_01": "temporary workspace value"}], run_key=run_key,
        )
        self.env["ir.config_parameter"].sudo().set_param(
            "wd_agent.local_data_workspace_enabled", "False",
        )

        with self.assertRaises(AgentInternalAccessError) as caught:
            owner_sets.browse(header.id).read(["result_ref"])
        self.assertEqual(
            caught.exception.permission_context["denial_reason"],
            "local_data_workspace_disabled",
        )

    def test_models_have_no_relation_fields_or_database_foreign_keys(self):
        relation_types = {"many2one", "one2many", "many2many"}
        for model in (self.result_sets, self.rows):
            self.assertFalse(model._log_access)
            self.assertFalse(relation_types.intersection(field.type for field in model._fields.values()))
            for access_field in ("create_uid", "write_uid", "create_date", "write_date"):
                self.assertNotIn(access_field, model._fields)
        self.assertIn("created_at", self.result_sets._fields)
        self.assertNotIn("created_at", self.rows._fields)
        self.assertNotIn("expires_at", self.rows._fields)

        self.assertEqual(len([
            name for name in self.rows._fields
            if name.startswith(("char_", "integer_", "float_", "date_", "datetime_", "boolean_"))
        ]), 32 * 6)

        table_names = (self.result_sets._table, self.rows._table)
        self.env.cr.execute("""
            SELECT count(*)
              FROM pg_constraint AS constraint_record
              JOIN pg_class AS constrained_table ON constrained_table.oid = constraint_record.conrelid
              JOIN pg_class AS referenced_table ON referenced_table.oid = constraint_record.confrelid
             WHERE constraint_record.contype = 'f'
               AND (constrained_table.relname IN %s OR referenced_table.relname IN %s)
        """, (table_names, table_names))
        foreign_key_count = self.env.cr.fetchone()[0]
        self.assertEqual(foreign_key_count, 0, "Temporary result tables must not have inbound or outbound foreign keys.")

    def test_integer_and_float_null_round_trip_is_distinct_from_zero(self):
        header = self.result_sets._create_internal(run_key=uuid4().hex)
        result = self.result_sets._create_rows_internal(header.result_ref, [
            {"integer_01": None, "float_01": None},
            {"integer_01": 0, "float_01": 0.0},
        ])
        self.assertEqual(result["row_count"], 2)
        records = self.rows.sudo().search([("result_set_id", "=", header.id)], order="sequence")
        records.flush_recordset(["integer_01", "float_01"])
        record_ids = records.ids
        records.invalidate_recordset(["integer_01", "float_01"])
        reread = self.rows.sudo().browse(record_ids).read(["integer_01", "float_01"])

        self.assertIs(reread[0]["integer_01"], False)
        self.assertIs(reread[0]["float_01"], False)
        self.assertIs(type(reread[1]["integer_01"]), int)
        self.assertEqual(reread[1]["integer_01"], 0)
        self.assertIs(type(reread[1]["float_01"]), float)
        self.assertEqual(reread[1]["float_01"], 0.0)

        self.env.cr.execute(
            f"SELECT integer_01, float_01 FROM {self.rows._table} WHERE id IN %s ORDER BY sequence",
            (tuple(record_ids),),
        )
        sql_values = self.env.cr.fetchall()
        self.assertIs(sql_values[0][0], None)
        self.assertIs(sql_values[0][1], None)
        self.assertEqual(sql_values[1], (0, 0.0))

    def test_owner_rules_and_read_only_access(self):
        user_a, user_b = self._two_existing_internal_users()
        owner_sets = self.result_sets.with_user(user_a)
        header = owner_sets._create_internal(run_key=uuid4().hex)
        owner_sets._create_rows_internal(header.result_ref, [{"char_01": "private"}])
        row = self.rows.sudo().search([("result_set_id", "=", header.id)], limit=1)

        self.assertEqual(self.result_sets.with_user(user_a).search([("id", "=", header.id)]).ids, [header.id])
        self.assertEqual(self.rows.with_user(user_a).search([("id", "=", row.id)]).ids, [row.id])
        self.assertFalse(self.result_sets.with_user(user_b).search([("id", "=", header.id)]))
        self.assertFalse(self.rows.with_user(user_b).search([("id", "=", row.id)]))
        with patch.object(result_set_module._logger, "warning") as header_denial_log:
            with self.assertRaises(AgentInternalAccessError):
                self.result_sets.with_user(user_b).browse(header.id).read(["result_ref"])
        header_denial_log.assert_called_once()
        self.assertIn("WD_AGENT_RESOURCE_ACCESS_DENIED", header_denial_log.call_args.args[0])
        with patch.object(result_set_module._logger, "warning") as row_denial_log:
            with self.assertRaises(AgentInternalAccessError):
                self.rows.with_user(user_b).browse(row.id).read(["char_01"])
        row_denial_log.assert_called_once()
        self.assertIn("WD_AGENT_RESOURCE_ACCESS_DENIED", row_denial_log.call_args.args[0])
        with self.assertRaises(AccessError):
            self.result_sets.with_user(user_a).create({
                "result_ref": uuid4().hex,
                "owner_id": user_a.id,
                "run_key": uuid4().hex,
                "company_ids_json": [],
                "schema_json": [],
                "row_count": 0,
                "resource_refs_json": [],
                "created_at": fields.Datetime.now(),
                "expires_at": fields.Datetime.now() + timedelta(days=30),
            })
        with self.assertRaises(AccessError):
            self.rows.with_user(user_a).browse(row.id).write({"char_01": "changed"})
        with self.assertRaises(AccessError):
            self.rows.with_user(user_a).browse(row.id).unlink()

    def test_direct_dataset_reads_reject_expired_headers_and_rows(self):
        _administrator, owner = self._two_existing_internal_users()
        owner_sets = self.result_sets.with_user(owner)
        header = owner_sets._create_internal(run_key=uuid4().hex)
        owner_sets._create_rows_internal(header.result_ref, [{"char_01": "expired"}])
        row = self.rows.sudo().search([("result_set_id", "=", header.id)], limit=1)
        header.sudo().write({"expires_at": fields.Datetime.now() - timedelta(seconds=1)})

        self.assertFalse(owner_sets.search([("id", "=", header.id)]))
        self.assertFalse(self.rows.with_user(owner).search([("id", "=", row.id)]))
        with patch.object(result_set_module._logger, "info") as header_logs:
            with self.assertRaises(AgentInternalAccessError) as header_error:
                owner_sets.browse(header.id).read(["result_ref", "owner_id"])
        self.assertEqual(header_error.exception.error_type, "stale_resource")
        header_logs.assert_called_once()
        self.assertIn("WD_AGENT_RESOURCE_EXPIRED", header_logs.call_args.args[0])
        with patch.object(result_set_module._logger, "info") as row_logs:
            with self.assertRaises(AgentInternalAccessError) as row_error:
                self.rows.with_user(owner).browse(row.id).read(["char_01"])
        self.assertEqual(row_error.exception.error_type, "stale_resource")
        row_logs.assert_called_once()
        self.assertIn("WD_AGENT_RESOURCE_EXPIRED", row_logs.call_args.args[0])

    def test_header_cleanup_removes_only_registered_expired_resources(self):
        owner = self.env.ref("base.user_admin")
        run_key = uuid4().hex
        header = self.result_sets.with_user(owner)._create_internal(
            run_key=run_key,
            schema_json={"columns": [{
                "key": "value", "label": "Value", "type": "char", "slot": "char_01",
                "visible": True, "sortable": True, "searchable": True,
            }]},
        )
        self.result_sets.with_user(owner)._create_rows_internal(header.result_ref, [{"char_01": "expires"}], run_key=run_key)
        view_result = self.env["wd.agent.view.generator"].with_user(owner).create_result_view(
            name="CC02 cleanup", view_type="list", result_ref=header.result_ref, run_key=run_key,
        )
        self.assertTrue(header)
        resource_models = {item["model"] for item in header.resource_refs_json["resources"]}
        self.assertEqual(resource_models, {"ir.actions.act_window", "ir.ui.view"})
        for resource_ref in header.resource_refs_json["resources"]:
            resource = self.env[resource_ref["model"]].sudo().browse(resource_ref["id"])
            self.assertTrue(
                self.result_sets._is_owned_generated_resource(
                    resource, resource_ref, header.owner_id, header=header,
                ),
                "The Header should only contain verifiable generated resources.",
            )
        unregistered = self.env["ir.actions.act_window"].sudo().create({
            "name": "CC01 unregistered control %s" % uuid4().hex,
            "res_model": "res.partner",
            "view_mode": "list",
        })
        header.sudo().write({"expires_at": fields.Datetime.now() - timedelta(seconds=1)})

        active_run_key = uuid4().hex
        active_header = self.result_sets.with_user(owner)._create_internal(
            run_key=active_run_key,
            schema_json={"columns": [{
                "key": "value", "label": "Value", "type": "char", "slot": "char_01",
                "visible": True, "sortable": True, "searchable": True,
            }]},
        )
        active_view = self.env["wd.agent.view.generator"].with_user(owner).create_result_view(
            name="CC02 keep active", view_type="list", result_ref=active_header.result_ref,
            run_key=active_run_key,
        )

        cron = self.env.ref("wd_agent.ir_cron_wd_agent_view_cleanup")
        self.assertEqual(cron.model_id.model, "wd.agent.result.set")
        self.assertEqual(cron.interval_number, 1)
        self.assertEqual(cron.interval_type, "days")
        cleanup = self.result_sets._cron_cleanup()

        self.assertEqual(cleanup["headers"], 1, cleanup)
        self.assertEqual(cleanup["rows"], 1)
        self.assertEqual(cleanup["resources"], 3)
        self.assertFalse(header.exists())
        self.assertFalse(self.rows.sudo().search([("result_set_id", "=", header.id)]))
        self.assertFalse(self.env["ir.actions.act_window"].sudo().browse(view_result["action_id"]).exists())
        self.assertFalse(self.env["ir.ui.view"].sudo().browse(view_result["view_id"]).exists())
        self.assertTrue(unregistered.exists())
        self.assertTrue(active_header.exists())
        self.assertTrue(self.env["ir.actions.act_window"].sudo().browse(active_view["action_id"]).exists())

    def test_cleanup_keeps_expired_legacy_action_as_a_stale_link_tombstone(self):
        owner = self.env.ref("base.user_admin")
        run_key = uuid4().hex
        header = self.result_sets.with_user(owner)._create_internal(run_key=run_key, schema_json={"columns": []})
        legacy_view = self.env["ir.ui.view"].with_user(owner).sudo().create({
            "name": f"[BeeSmart Agent View] {owner.id} historical source view",
            "model": "res.partner",
            "type": "list",
            "mode": "primary",
            "priority": 16,
            "active": False,
            "arch_db": '<list create="false" edit="false" delete="false"><field name="name"/></list>',
        })
        legacy_action = self.env["ir.actions.act_window"].with_user(owner).sudo().create({
            "name": f"[BeeSmart Agent Action] {owner.id} historical source action",
            "res_model": "res.partner",
            "view_mode": "list",
            "view_id": legacy_view.id,
            "domain": "[]",
        })
        self.result_sets.with_user(owner)._register_resources_internal(header.id, [
            {"model": "ir.actions.act_window", "id": legacy_action.id},
            {"model": "ir.ui.view", "id": legacy_view.id},
        ])
        header.sudo().write({"expires_at": fields.Datetime.now() - timedelta(seconds=1)})

        self.result_sets._cron_cleanup()

        self.assertTrue(header.exists())
        self.assertTrue(legacy_action.exists())
        self.assertTrue(legacy_view.exists())
        with self.assertRaises(AgentInternalAccessError) as expired:
            self.env["wd.agent.view.generator"].with_user(owner)._check_agent_action_access(legacy_action.id)
        self.assertEqual(expired.exception.error_type, "stale_resource")

