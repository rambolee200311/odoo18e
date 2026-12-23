import ast
import json
import logging
import time
import tracemalloc
from datetime import timedelta
import uuid
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase
from odoo.tests import tagged

from odoo.addons.wd_agent.models.agent_runtime import SafeToolExecutionError
from odoo.addons.wd_agent.models.view_generator_utils import AgentInternalAccessError
from ..models import result_set as result_set_module

_logger = logging.getLogger(__name__)


@tagged("cc01", "cc02", "ccsec01")
class TestWdAgentResultProjection(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.cr.execute("""
            SELECT is_nullable FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'res_partner'
              AND column_name = 'autopost_bills'
        """)
        legacy_partner_column = cls.env.cr.fetchone()
        if legacy_partner_column and legacy_partner_column[0] == "NO":
            # 仅兼容较旧共享测试库结构；下面的 DDL 在测试事务结束时回滚。
            cls.env.cr.execute("ALTER TABLE res_partner ALTER COLUMN autopost_bills SET DEFAULT 'ask'")
        cls.runtime = cls.env["wd.agent.runtime"]
        cls.headers = cls.env["wd.agent.result.set"]
        cls.rows = cls.env["wd.agent.result.row"]

    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_param(
            "wd_agent.local_data_workspace_enabled", "True",
        )

    def _schema_column(self, key, label, column_type, slot, **values):
        return {
            "key": key,
            "label": label,
            "type": column_type,
            "slot": slot,
            "visible": True,
            "sortable": True,
            "searchable": True,
            **values,
        }

    def _make_float_result(self, values, run_key=None):
        run_key = run_key or uuid.uuid4().hex
        header = self.headers._create_internal(
            run_key=run_key,
            schema_json={
                "columns": [self._schema_column("amount", "Amount", "float", "float_01")],
                "order_by": [],
            },
        )
        self.headers._create_rows_internal(
            header.result_ref,
            [{"float_01": value} for value in values],
            run_key=run_key,
        )
        return header, run_key

    def _grant_agent_read(self, model_name):
        model_id = self.env["ir.model"]._get(model_name).id
        access = self.env["wd.agent.access"].sudo().search([("model_id", "=", model_id)], limit=1)
        if not access:
            access = self.env["wd.agent.access"].sudo().create({"model_id": model_id})
        access.write({"active": True, "perm_read": True})

    def test_local_projection_resolves_many2one_path_and_computes_values(self):
        country = self.env["res.country"].search([("currency_id", "!=", False)], limit=1)
        if not country:
            self.skipTest("A country with a currency is required for the relation projection test.")
        partner = self.env["res.partner"].create({
            "name": "CC-local-projection-partner",
            "country_id": country.id,
        })
        self._grant_agent_read("res.partner")
        self._grant_agent_read("res.country")
        self._grant_agent_read("res.currency")
        run_key = uuid.uuid4().hex
        result = self.runtime._search_records({
            "model": "res.partner",
            "domain": [("id", "=", partner.id)],
            "result_mode": "local",
            "order": "name asc",
            "columns": [
                {"key": "partner_name", "label": "Partner", "type": "char", "source": "name"},
                {"key": "country", "label": "Country", "type": "char", "source": "country_id.name"},
                {"key": "currency", "label": "Currency", "type": "char", "source": "country_id.currency_id.name"},
                {"key": "country_display", "label": "Country Display", "type": "char", "source": "country_id"},
                {"key": "record_id", "label": "Record ID", "type": "integer", "source": "id"},
                {"key": "double_id", "label": "Double ID", "type": "integer", "expression": {
                    "op": "multiply", "left": {"column": "record_id"}, "right": {"constant": 2},
                }},
            ],
        }, {}, run_key=run_key)

        header = self.headers._get_header_internal(result["result_ref"], run_key=run_key)
        row = self.rows.search([("result_set_id", "=", header.id)], limit=1)
        self.assertEqual(result["result_count"], 1)
        self.assertNotIn("records", result)
        self.assertNotIn("ids", result)
        self.assertEqual(row.char_01, partner.name)
        self.assertEqual(row.char_02, partner.country_id.name)
        self.assertEqual(row.char_03, partner.country_id.currency_id.name)
        self.assertEqual(row.char_04, partner.country_id.display_name)
        self.assertEqual(row.integer_05, partner.id)
        self.assertEqual(row.integer_06, partner.id * 2)

    def test_related_archived_record_remains_readable_under_current_orm_rules(self):
        self._grant_agent_read("res.partner")
        parent = self.env["res.partner"].create({"name": "CCSEC-Archived-Relation"})
        parent.write({"active": False})
        child = self.env["res.partner"].create({
            "name": "CCSEC-Visible-Child",
            "parent_id": parent.id,
        })
        run_key = uuid.uuid4().hex
        result = self.runtime._search_records({
            "model": "res.partner",
            "domain": [("id", "=", child.id)],
            "result_mode": "local",
            "columns": [{
                "key": "parent_name", "label": "Parent", "type": "char",
                "source": "parent_id.name",
            }],
        }, {}, run_key=run_key)
        header = self.headers._get_header_internal(result["result_ref"], run_key=run_key)
        self.assertIn(parent.id, header.authorization_manifest_json["models"]["res.partner"]["record_ids"])

    def test_source_manifest_captures_relation_domain_ids_and_revocation_blocks_old_rows(self):
        partner_model = self.env["res.partner"]
        parent = partner_model.create({"name": "CCSEC-MANIFEST-PARENT"})
        child = partner_model.create({"name": "CCSEC-MANIFEST-CHILD", "parent_id": parent.id})
        owner = self.env.ref("base.user_admin")
        model_id = self.env["ir.model"]._get("res.partner").id
        grant = self.env["wd.agent.access"].sudo().search([("model_id", "=", model_id)], limit=1)
        if not grant:
            grant = self.env["wd.agent.access"].sudo().create({"model_id": model_id})
        grant.write({"active": True, "perm_read": True})
        run_key = uuid.uuid4().hex
        result = self.runtime.with_user(owner)._search_records({
            "model": "res.partner",
            "domain": [("parent_id.name", "=", parent.name)],
            "result_mode": "local",
            "order": "parent_id asc, id asc",
            "columns": [
                {"key": "name", "label": "Name", "type": "char", "source": "name"},
                {"key": "parent", "label": "Parent", "type": "char", "source": "parent_id"},
            ],
        }, {}, run_key=run_key)
        header = self.headers.with_user(owner)._get_header_internal(result["result_ref"], run_key=run_key)
        manifest = header.authorization_manifest_json
        partner_entry = manifest["models"]["res.partner"]
        self.assertEqual(partner_entry["record_ids"], sorted([child.id, parent.id]))
        self.assertIn("parent_id", partner_entry["field_paths"])
        self.assertIn("name", partner_entry["field_paths"])
        self.assertEqual(self.headers._fields["authorization_manifest_json"].groups, "base.group_system")
        self.assertEqual(partner_entry["relations"], [{
            "field": "parent_id", "model": "res.partner", "record_ids": [parent.id],
        }])
        result_row = self.rows.sudo().search([("result_set_id", "=", header.id)], limit=1)
        before = result_row.with_user(owner).read(["char_01", "char_02"])
        self.assertEqual(before[0]["char_01"], child.name)
        self.assertEqual(before[0]["char_02"], parent.display_name)

        grant.sudo().write({"active": False})
        with self.assertRaises(AgentInternalAccessError):
            self.headers.with_user(owner)._get_header_internal(result["result_ref"], run_key=run_key)
        # 直接 browse/read 路径不得返回旧的物化值。
        with self.assertRaises(AgentInternalAccessError):
            self.rows.with_user(owner).browse(result_row.id).read(["char_01"])
        self.assertFalse(self.rows.with_user(owner).search([("result_set_id", "=", header.id)]))

    def test_transform_inherits_parent_source_manifest_and_missing_manifest_fails_closed(self):
        model_id = self.env["ir.model"]._get("res.partner").id
        grant = self.env["wd.agent.access"].sudo().search([("model_id", "=", model_id)], limit=1)
        if not grant:
            grant = self.env["wd.agent.access"].sudo().create({"model_id": model_id})
        grant.write({"active": True, "perm_read": True})
        partner = self.env["res.partner"].create({"name": "CCSEC-TRANSFORM-SOURCE"})
        owner = self.env.ref("base.user_admin")
        run_key = uuid.uuid4().hex
        source = self.runtime.with_user(owner)._search_records({
            "model": "res.partner", "domain": [("id", "=", partner.id)],
            "result_mode": "local", "order": "id asc",
            "columns": [{"key": "name", "label": "Name", "type": "char", "source": "name"}],
        }, {}, run_key=run_key)
        parent = self.headers.with_user(owner)._get_header_internal(source["result_ref"], run_key=run_key)
        derived = self.runtime.with_user(owner)._transform_result({"result_ref": parent.result_ref}, run_key=run_key)
        child = self.headers.with_user(owner)._get_header_internal(derived["result_ref"], run_key=run_key)
        self.assertEqual(child.authorization_manifest_json["models"], parent.authorization_manifest_json["models"])
        grant.sudo().write({"active": False})
        with self.assertRaises(AgentInternalAccessError):
            self.headers.with_user(owner)._get_header_internal(child.result_ref, run_key=run_key)

        legacy = self.headers.with_user(owner)._create_internal(run_key=run_key, schema_json={"columns": []})
        legacy.sudo().write({"authorization_manifest_json": False})
        with self.assertRaises(AgentInternalAccessError):
            self.headers.with_user(owner)._get_header_internal(legacy.result_ref, run_key=run_key)

    def test_many2one_record_rule_denial_preserves_projection_context(self):
        country = self.env["res.country"].search([("currency_id", "!=", False)], limit=1)
        if not country:
            self.skipTest("A country with a currency is required for the relation access test.")

        suffix = uuid.uuid4().hex
        partner = self.env["res.partner"].create({
            "name": "CC02-Projection-Restricted-Partner-" + suffix,
            "country_id": country.id,
            "company_id": False,
        })
        restricted_group = self.env["res.groups"].create({
            "name": "CC02 Projection Record Rule " + suffix,
        })
        user = self.env["res.users"].create({
            "name": "CC02 Projection Record Rule User " + suffix,
            "login": "cc02-projection-" + suffix,
            "company_id": self.env.company.id,
            "company_ids": [Command.set([self.env.company.id])],
            "groups_id": [Command.set([
                self.env.ref("base.group_user").id,
                restricted_group.id,
            ])],
        })
        self.env["ir.rule"].create({
            "name": "CC02 deny one relation target " + suffix,
            "model_id": self.env["ir.model"]._get("res.country").id,
            "domain_force": "[('id', '!=', %d)]" % country.id,
            "groups": [Command.link(restricted_group.id)],
            "perm_read": True,
            "perm_create": False,
            "perm_write": False,
            "perm_unlink": False,
        })

        access_model = self.env["wd.agent.access"].sudo().with_context(active_test=False)
        for model_name in ("res.partner", "res.country"):
            model_record = self.env["ir.model"]._get(model_name)
            grant = access_model.search([("model_id", "=", model_record.id)], limit=1)
            values = {
                "model_id": model_record.id,
                "active": True,
                "perm_read": True,
                "perm_create": False,
                "perm_write": False,
                "perm_unlink": False,
            }
            if grant:
                grant.write(values)
            else:
                access_model.create(values)

        source_user_model = self.env["res.partner"].with_user(user)
        source_user_model.browse(partner.id).check_access("read")
        with self.assertRaises(AccessError):
            self.env["res.country"].with_user(user).browse(country.id).check_access("read")

        run_key = uuid.uuid4().hex
        with self.assertRaises(SafeToolExecutionError) as denied:
            self.runtime.with_user(user)._search_records({
                "model": "res.partner",
                "domain": [("id", "=", partner.id)],
                "result_mode": "local",
                "order": "id asc",
                "columns": [
                    {"key": "partner", "label": "Partner", "type": "char", "source": "name"},
                    {"key": "country", "label": "Country", "type": "char", "source": "country_id.name"},
                ],
            }, {}, run_key=run_key)

        self.assertEqual(denied.exception.error_type, "business_data_access_denied")
        self.assertEqual(denied.exception.permission_context, {
            "check_layer": "odoo_check_access",
            "model": "res.country",
            "field": "country_id",
            "operation": "read",
            "denial_reason": "AccessError",
            "condition": "the current user's Odoo check_access(operation) call denied the recordset",
            "source_model": "res.partner",
            "source_field": "country_id.name",
            "target_model": "res.country",
        })
        self.assertEqual(
            self.headers.sudo().search_count([("run_key", "=", run_key)]),
            0,
            "A denied relation projection must not retain a partial Dataset.",
        )

    def test_model_read_and_many2one_projection_allow_when_target_has_no_read_rules(self):
        country = self.env["res.country"].search([("currency_id", "!=", False)], limit=1)
        if not country:
            self.skipTest("A country with a currency is required for the no-rule access test.")
        country_model = self.env["ir.model"]._get("res.country")
        active_read_rules = self.env["ir.rule"].sudo().search([
            ("model_id", "=", country_model.id),
            ("active", "=", True),
            ("perm_read", "=", True),
        ])
        self.assertFalse(active_read_rules, "res.country must have no applicable Read Record Rules in this test environment.")

        suffix = uuid.uuid4().hex
        partner = self.env["res.partner"].create({
            "name": "CC02-Projection-No-Rule-Partner-" + suffix,
            "country_id": country.id,
            "company_id": False,
        })
        user = self.env["res.users"].create({
            "name": "CC02 Projection No Rule User " + suffix,
            "login": "cc02-projection-no-rule-" + suffix,
            "company_id": self.env.company.id,
            "company_ids": [Command.set([self.env.company.id])],
            "groups_id": [Command.set([self.env.ref("base.group_user").id])],
        })

        access_model = self.env["wd.agent.access"].sudo().with_context(active_test=False)
        for model_name in ("res.partner", "res.country"):
            model_record = self.env["ir.model"]._get(model_name)
            grant = access_model.search([("model_id", "=", model_record.id)], limit=1)
            values = {
                "model_id": model_record.id,
                "active": True,
                "perm_read": True,
                "perm_create": False,
                "perm_write": False,
                "perm_unlink": False,
            }
            if grant:
                grant.write(values)
            else:
                access_model.create(values)

        user_country_model = self.env["res.country"].with_user(user)
        user_country_model.check_access("read")
        sample = self.runtime.with_user(user)._search_records({
            "model": "res.country",
            "domain": [("id", "=", country.id)],
            "fields": ["name"],
            "result_mode": "sample",
            "limit": 10,
            "offset": 0,
        }, {}, run_key=uuid.uuid4().hex)
        self.assertEqual(sample["count"], 1)
        self.assertEqual(sample["records"][0]["name"], country.name)

        run_key = uuid.uuid4().hex
        projected = self.runtime.with_user(user)._search_records({
            "model": "res.partner",
            "domain": [("id", "=", partner.id)],
            "result_mode": "local",
            "order": "id asc",
            "columns": [
                {"key": "partner", "label": "Partner", "type": "char", "source": "name"},
                {"key": "country", "label": "Country", "type": "char", "source": "country_id.name"},
            ],
        }, {}, run_key=run_key)
        self.assertEqual(projected["result_count"], 1)
        header = self.headers.with_user(user)._get_header_internal(projected["result_ref"], run_key=run_key)
        result_row = self.rows.sudo().search([("result_set_id", "=", header.id)], limit=1)
        self.assertEqual(result_row.char_02, country.name)

    def test_complete_projection_uses_stable_pages_larger_than_one_batch(self):
        total = 1_105
        names = ["CC02-PAGE-%04d" % (index // 2) for index in range(total)]
        thread_model = self.env["ir.model"]._get("wd.agent.thread")
        thread_grant = self.env["wd.agent.access"].sudo().search(
            [("model_id", "=", thread_model.id)], limit=1,
        )
        if not thread_grant:
            thread_grant = self.env["wd.agent.access"].sudo().create({"model_id": thread_model.id})
        thread_grant.write({"active": True, "perm_read": True})
        source_records = self.env["wd.agent.thread"].create([{"name": name} for name in names])
        expected = source_records.sorted(lambda record: (record.name, record.id))
        run_key = uuid.uuid4().hex
        result = self.runtime._search_records({
            "model": "wd.agent.thread",
            "domain": [("name", "like", "CC02-PAGE-%")],
            "result_mode": "local",
            "order": "name asc",
            "columns": [
                {"key": "name", "label": "Name", "type": "char", "source": "name"},
                {"key": "source_id", "label": "Source ID", "type": "integer", "source": "id", "visible": False},
            ],
        }, {}, run_key=run_key)

        header = self.headers._get_header_internal(result["result_ref"], run_key=run_key)
        rows = self.rows.search([("result_set_id", "=", header.id)], order="sequence asc")
        self.assertEqual(result["source_count"], total)
        self.assertEqual(result["result_count"], total)
        self.assertEqual(result["batch_count"], 3)
        self.assertEqual(len(rows), total)
        self.assertEqual(rows.mapped("char_01"), expected.mapped("name"))
        self.assertEqual(rows.mapped("integer_02"), expected.ids)
        self.assertNotIn("records", result)
        self.assertNotIn("ids", result)

    def test_transform_filters_calculates_sorts_and_preserves_null_and_input(self):
        header, run_key = self._make_float_result([None, 0.0, 3.5, 6.0])
        original_rows = self.rows.search([("result_set_id", "=", header.id)], order="sequence asc")
        before = original_rows.read(["float_01", "sequence"])

        result = self.runtime._transform_result({
            "result_ref": header.result_ref,
            "filter_domain": [("amount", ">", 0)],
            "calculations": [
                {"key": "double", "label": "Double", "type": "float", "expression": {
                    "op": "multiply", "left": {"column": "amount"}, "right": {"constant": 2},
                }},
                {"key": "half", "label": "Half", "type": "float", "expression": {
                    "op": "divide", "left": {"column": "amount"}, "right": {"constant": 2},
                }},
                {"key": "offset", "label": "Offset", "type": "float", "expression": {
                    "op": "add", "left": {"column": "amount"}, "right": {"constant": 1},
                }},
                {"key": "difference", "label": "Difference", "type": "float", "expression": {
                    "op": "subtract", "left": {"column": "amount"}, "right": {"constant": 1},
                }},
            ],
            "order_by": [{"column": "amount", "direction": "desc"}],
        }, run_key=run_key)

        output_header = self.headers._get_header_internal(result["result_ref"], run_key=run_key)
        output_rows = self.rows.search([("result_set_id", "=", output_header.id)], order="sequence asc")
        self.assertNotEqual(output_header.id, header.id)
        self.assertEqual(result["row_count"], 2)
        self.assertEqual(output_header.row_count, 2)
        self.assertEqual(output_rows.mapped("float_01"), [6.0, 3.5])
        self.assertEqual(output_rows.mapped("float_02"), [12.0, 7.0])
        self.assertEqual(output_rows.mapped("float_03"), [3.0, 1.75])
        self.assertEqual(output_rows.mapped("float_04"), [7.0, 4.5])
        self.assertEqual(output_rows.mapped("float_05"), [5.0, 2.5])
        self.assertEqual(original_rows.read(["float_01", "sequence"]), before)
        self.assertEqual(header.row_count, 4)
        self.assertEqual(result["batch_count"], 1)
        self.assertNotIn("records", result)
        self.assertNotIn("ids", result)

    def test_transform_null_propagates_and_zero_division_leaves_no_header(self):
        header, run_key = self._make_float_result([None, 0.0])
        output = self.runtime._transform_result({
            "result_ref": header.result_ref,
            "calculations": [{
                "key": "twice", "label": "Twice", "type": "float", "expression": {
                    "op": "multiply", "left": {"column": "amount"}, "right": {"constant": 2},
                },
            }],
        }, run_key=run_key)
        output_header = self.headers._get_header_internal(output["result_ref"], run_key=run_key)
        output_rows = self.rows.search([("result_set_id", "=", output_header.id)], order="sequence asc")
        output_rows.flush_recordset(["float_01", "float_02"])
        output_rows.invalidate_recordset(["float_01", "float_02"])
        reread = output_rows.read(["float_01", "float_02"])
        self.assertIs(reread[0]["float_01"], False)
        self.assertIs(reread[0]["float_02"], False)
        self.assertEqual(reread[1]["float_01"], 0.0)
        self.assertEqual(reread[1]["float_02"], 0.0)

        before_count = self.headers.search_count([])
        with self.assertRaises(SafeToolExecutionError) as caught:
            self.runtime._transform_result({
                "result_ref": header.result_ref,
                "calculations": [{
                    "key": "invalid", "label": "Invalid", "type": "float", "expression": {
                        "op": "divide", "left": {"column": "amount"}, "right": {"constant": 0},
                    },
                }],
            }, run_key=run_key)
        self.assertEqual(caught.exception.error_type, "division_by_zero")
        self.assertEqual(self.headers.search_count([]), before_count)

    def test_calculation_type_and_non_finite_errors_are_structured(self):
        header, run_key = self._make_float_result([5.0])
        before_count = self.headers.search_count([])
        with self.assertRaises(SafeToolExecutionError) as type_error:
            self.runtime._transform_result({
                "result_ref": header.result_ref,
                "calculations": [{
                    "key": "fraction", "label": "Fraction", "type": "integer", "expression": {
                        "op": "divide", "left": {"column": "amount"}, "right": {"constant": 2},
                    },
                }],
            }, run_key=run_key)
        self.assertEqual(type_error.exception.error_type, "calculation_type_mismatch")
        self.assertEqual(self.headers.search_count([]), before_count)

        with self.assertRaises(SafeToolExecutionError) as non_finite:
            self.runtime._transform_result({
                "result_ref": header.result_ref,
                "calculations": [{
                    "key": "overflow", "label": "Overflow", "type": "float", "expression": {
                        "op": "multiply", "left": {"constant": 1e308}, "right": {"constant": 1e308},
                    },
                }],
            }, run_key=run_key)
        self.assertEqual(non_finite.exception.error_type, "non_finite_result")
        self.assertEqual(self.headers.search_count([]), before_count)

        error_payload = self.runtime._tool_error(non_finite.exception, tool_name="transform_result")
        self.assertEqual(error_payload["type"], "non_finite_result")
        self.assertEqual(error_payload["details"], {"column": "overflow", "operator": "multiply"})
        self.assertNotIn("records", error_payload)

    def test_result_view_has_fixed_header_domain_custom_labels_and_resources(self):
        owner = self.env.ref("base.user_admin")
        run_key = uuid.uuid4().hex
        headers = self.headers.with_user(owner)
        header = headers._create_internal(run_key=run_key, schema_json={
            "columns": [
                self._schema_column("name", "显示名称", "char", "char_01"),
                self._schema_column("qty", "数量", "float", "float_02"),
            ],
            "order_by": [{"column": "qty", "direction": "desc"}],
        })
        headers._create_rows_internal(header.result_ref, [
            {"char_01": "CC02 view row", "float_02": 0.0},
        ], run_key=run_key)
        result = self.env["wd.agent.runtime"].with_user(owner)._execute_tool("create_dataset_view", {
            "name": "CC02 result view",
            "view_type": "list",
            "result_ref": header.result_ref,
            "fields": ["name", "qty"],
        }, [], [], None, {}, run_key=run_key)

        action = self.env["ir.actions.act_window"].sudo().browse(result["action_id"])
        list_view = self.env["ir.ui.view"].sudo().browse(result["view_id"])
        search_view = self.env["ir.ui.view"].sudo().browse(result["search_view_id"])
        self.assertTrue(result["url"].startswith("/odoo/action-"))
        self.assertEqual(action.res_model, "wd.agent.result.row")
        self.assertEqual(action.view_id.id, list_view.id)
        self.assertEqual(ast.literal_eval(action.domain), [("result_set_id", "=", header.id)])
        self.assertEqual(action.search_view_id.id, search_view.id)
        self.assertIn('string="显示名称"', list_view.arch_db)
        self.assertIn('string="数量"', list_view.arch_db)
        self.assertIn("default_order=\"float_02 desc, sequence asc, id asc\"", list_view.arch_db)
        self.assertIn('name="char_01"', search_view.arch_db)
        self.assertIn('name="float_02"', search_view.arch_db)
        self.assertEqual(list_view.priority, 9999)
        self.assertEqual(search_view.priority, 9999)
        self.assertIn('create="false"', list_view.arch_db)
        self.assertIn('edit="false"', list_view.arch_db)
        self.assertIn('delete="false"', list_view.arch_db)
        resource_models = {item["model"] for item in header.resource_refs_json["resources"]}
        self.assertEqual(resource_models, {"ir.actions.act_window", "ir.ui.view"})
        self.assertEqual(len(header.resource_refs_json["resources"]), 3)

        second = self.env["wd.agent.runtime"].with_user(owner)._execute_tool("create_dataset_view", {
            "name": "CC02 result view second",
            "view_type": "list",
            "result_ref": header.result_ref,
            "fields": ["name"],
            "order_by": [{"column": "qty", "direction": "asc"}],
        }, [], [], None, {}, run_key=run_key)
        second_action = self.env["ir.actions.act_window"].sudo().browse(second["action_id"])
        self.assertNotEqual(action.id, second_action.id)
        self.assertEqual(ast.literal_eval(second_action.domain), [("result_set_id", "=", header.id)])
        self.assertEqual(len(header.resource_refs_json["resources"]), 6)

    def test_sample_query_and_tool_schemas_remain_compatible(self):
        partner = self.env["res.partner"].search([], limit=1)
        self.assertTrue(partner)
        sample = self.runtime._search_records({
            "model": "res.partner",
            "domain": [("id", "=", partner.id)],
            "fields": ["name"],
            "limit": 1,
            "offset": 0,
            "result_mode": "sample",
        })
        self.assertEqual(sample["returned"], 1)
        self.assertEqual(sample["records"][0]["name"], partner.name)

        definitions = {tool.get("name"): tool for tool in self.runtime._tool_definitions(include_ci=False)}
        self.assertIn("transform_result", definitions)
        self.assertNotIn("export_records", definitions)
        self.assertEqual(
            {name for name in definitions if name.startswith("create_")},
            {"create_dataset_view"},
        )
        self.assertNotIn("create_view", definitions)
        self.assertNotIn("create_model_view", definitions)
        self.assertNotIn("create_recordset_view", definitions)
        dataset_view = definitions["create_dataset_view"]["parameters"]
        self.assertEqual(set(dataset_view["required"]), {"name", "view_type", "result_ref"})
        self.assertEqual(dataset_view["properties"]["result_ref"]["type"], "string")
        self.assertNotIn("result_refs", dataset_view["properties"])
        self.assertIn("fields", dataset_view["properties"])
        self.assertIn("order_by", dataset_view["properties"])
        search_records = definitions["search_records"]["parameters"]["properties"]
        self.assertIn("columns", search_records)
        self.assertIn("order_by", search_records)
        self.assertNotIn("result_field", search_records)
        self.assertNotIn("join", definitions["transform_result"]["parameters"]["properties"])

    def test_materialization_failure_logs_redacted_exception_phase_and_batch_position(self):
        partner = self.env["res.partner"].create({"name": "CC-materialization-log-partner"})
        run_key = uuid.uuid4().hex
        headers_before = self.headers.sudo().search_count([("run_key", "=", run_key)])

        with patch("odoo.addons.wd_agent.models.agent_runtime.log_runtime_event") as log_event:
            with patch.object(
                type(self.headers),
                "_create_rows_internal",
                side_effect=RuntimeError("password=secret-value\nSTATEMENT: SELECT * FROM res_partner WHERE name='Private Person'"),
            ):
                with self.assertRaises(SafeToolExecutionError) as caught:
                    self.runtime._search_records({
                        "model": "res.partner",
                        "domain": [("id", "=", partner.id)],
                        "result_mode": "local",
                        "order": "id asc",
                        "columns": [{"key": "name", "label": "Name", "type": "char", "source": "name"}],
                    }, {}, run_key=run_key)

        self.assertEqual(caught.exception.error_type, "result_materialization_failed")
        event = log_event.call_args.args[1]
        self.assertEqual(event["event"], "result_materialization_failed")
        self.assertEqual(event["phase"], "persist_result_batch")
        self.assertEqual(event["batch_index"], 1)
        self.assertEqual(event["offset"], 0)
        self.assertEqual(event["exception_type"], "RuntimeError")
        # 结构化事件刻意完全省略异常文本；
        # 日志只保留安全的异常类型和栈帧元数据。
        self.assertNotIn("exception_message", event)
        self.assertNotIn("secret-value", repr(event))
        self.assertNotIn("Private Person", repr(event))
        self.assertNotIn("SELECT *", repr(event))
        self.assertTrue(event["traceback"])
        self.assertTrue(all({"file", "line", "function"}.issubset(frame) for frame in event["traceback"]))
        self.assertEqual(self.headers.sudo().search_count([("run_key", "=", run_key)]), headers_before)

    def test_references_are_current_user_and_run_scoped(self):
        header, run_key = self._make_float_result([1.0])
        with self.assertRaises(SafeToolExecutionError) as caught:
            self.runtime._transform_result({"result_ref": header.result_ref}, run_key=uuid.uuid4().hex)
        self.assertEqual(caught.exception.error_type, "resource_access_denied")
        with self.assertRaises(SafeToolExecutionError) as view_error:
            self.runtime._create_view_from_tool({
                "name": "Unavailable result reference",
                "view_type": "list",
                "result_ref": header.result_ref,
            }, {}, run_key=uuid.uuid4().hex)
        self.assertEqual(view_error.exception.error_type, "resource_access_denied")

        header.sudo().write({"expires_at": fields.Datetime.now() - timedelta(seconds=1)})
        with patch.object(result_set_module._logger, "info") as expired_log:
            with self.assertRaises(SafeToolExecutionError) as expired_error:
                self.runtime._transform_result({"result_ref": header.result_ref}, run_key=run_key)
        self.assertEqual(expired_error.exception.error_type, "stale_resource")
        expired_log.assert_called_once()
        self.assertIn("WD_AGENT_RESOURCE_EXPIRED", expired_log.call_args.args[0])

        with self.assertRaises(SafeToolExecutionError) as view_error:
            self.runtime._create_view_from_tool({
                "name": "Expired result reference",
                "view_type": "list",
                "result_ref": header.result_ref,
            }, {}, run_key=run_key)
        self.assertEqual(view_error.exception.error_type, "stale_resource")

        with self.assertRaises(SafeToolExecutionError) as recordset_error:
            self.runtime._execute_tool("create_recordset_view", {
                "name": "Expired result reference",
                "view_type": "list",
                "model": "res.partner",
                "domain": [],
                "fields": ["name"],
                "order": "id asc",
                "result_refs": [header.result_ref],
            }, [], [], None, {}, run_key=run_key)
        self.assertEqual(recordset_error.exception.error_type, "unsupported_result_view_source")

        with self.assertRaises(SafeToolExecutionError) as script_error:
            self.env["wd.agent.local.script.executor"].execute(
                [header.result_ref], "pass", run_key=run_key,
            )
        self.assertEqual(script_error.exception.error_type, "stale_resource")

    def test_invalid_projection_schema_and_unsupported_fanout_fail_cleanly(self):
        with self.assertRaises(SafeToolExecutionError) as invalid_model:
            self.runtime._search_records({
                "model": "wd.agent.model.does.not.exist",
                "domain": [],
                "result_mode": "local",
            }, {}, run_key=uuid.uuid4().hex)
        self.assertEqual(invalid_model.exception.error_type, "invalid_model")

        with self.assertRaises(SafeToolExecutionError) as fanout:
            self.runtime._search_records({
                "model": "res.partner",
                "domain": [],
                "result_mode": "local",
                "order": "id asc",
                "columns": [{"key": "children", "label": "Children", "type": "char", "source": "child_ids.name"}],
            }, {}, run_key=uuid.uuid4().hex)
        self.assertEqual(fanout.exception.error_type, "unsupported_relation_fanout")

        with self.assertRaises(SafeToolExecutionError) as over_capacity:
            self.runtime._prepare_projection_columns(self.env["res.partner"], [
                {"key": "field_%02d" % index, "label": "Field %02d" % index, "type": "char", "source": "name"}
                for index in range(33)
            ])
        self.assertEqual(over_capacity.exception.error_type, "column_capacity_exceeded")

    def test_sample_results_cannot_be_promoted_to_complete_dataset_views(self):
        sample = self.runtime._search_records({
            "model": "res.partner", "domain": [], "fields": ["name"],
            "limit": 1, "offset": 0, "result_mode": "sample",
        })
        self.assertIn("records", sample)
        self.assertNotIn("result_ref", sample)
        views_before = self.env["ir.ui.view"].sudo().search_count([])
        with self.assertRaises(SafeToolExecutionError) as caught:
            self.runtime._execute_tool("create_dataset_view", {
                "name": "Sample must not become a complete result",
                "view_type": "list",
                "result_ref": sample.get("result_ref"),
            }, [], [], None, {}, run_key=uuid.uuid4().hex)
        self.assertEqual(caught.exception.error_type, "invalid_parameter_type")
        self.assertEqual(self.env["ir.ui.view"].sudo().search_count([]), views_before)

    def test_empty_local_dataset_keeps_source_and_field_authorization_requirements(self):
        self._grant_agent_read("res.partner")
        run_key = uuid.uuid4().hex
        result = self.runtime._search_records({
            "model": "res.partner",
            "domain": [("id", "=", -1)],
            "result_mode": "local",
            "columns": [{
                "key": "name", "label": "Name", "type": "char", "source": "name",
            }],
        }, {}, run_key=run_key)
        header = self.headers._get_header_internal(result["result_ref"], run_key=run_key)
        source = header.authorization_manifest_json["models"]["res.partner"]
        self.assertEqual(result["result_count"], 0)
        self.assertEqual(source["record_ids"], [])
        self.assertIn("name", source["field_paths"])
        self.assertTrue(self.headers._check_source_authorization(header))

    def test_acl_revocation_after_dataset_materialization_blocks_old_result(self):
        model_row = self.env["ir.model"]._get("ir.sequence")
        group = self.env["res.groups"].create({"name": "CCSEC ACL-only reader"})
        partner = self.env["res.partner"].sudo().create({"name": "CCSEC ACL user"})
        user = self.env["res.users"].sudo().create({
            "name": "CCSEC ACL user",
            "login": "ccsec-acl-" + uuid.uuid4().hex,
            "partner_id": partner.id,
            "groups_id": [Command.set([
                self.env.ref("base.group_user").id,
                group.id,
            ])],
        })
        base_acl = self.env.ref("base.access_ir_sequence_group_user").sudo()
        prior_base_read = base_acl.perm_read
        grant = self.env["wd.agent.access"].sudo().search([("model_id", "=", model_row.id)], limit=1)
        prior_grant = ({"active": grant.active, "perm_read": grant.perm_read} if grant else None)
        if not grant:
            grant = self.env["wd.agent.access"].sudo().create({"model_id": model_row.id})
        custom_acl = self.env["ir.model.access"].sudo().create({
            "name": "ccsec_sequence_reader_" + uuid.uuid4().hex,
            "model_id": model_row.id,
            "group_id": group.id,
            "perm_read": True,
            "perm_create": False,
            "perm_write": False,
            "perm_unlink": False,
        })
        try:
            base_acl.write({"perm_read": False})
            grant.write({"active": True, "perm_read": True})
            runtime = self.runtime.with_user(user)
            result = runtime._search_records({
                "model": "ir.sequence",
                "domain": [],
                "result_mode": "local",
                "columns": [{
                    "key": "code", "label": "Code", "type": "char", "source": "code",
                }],
            }, {}, run_key=uuid.uuid4().hex)
            header = self.headers.sudo().search([("result_ref", "=", result["result_ref"])], limit=1)
            row = self.rows.sudo().search([("result_set_id", "=", header.id)], limit=1)
            self.assertTrue(row)
            authorized_rows = self.rows.with_user(user).browse(row.id).read(["char_01"])
            self.assertEqual(len(authorized_rows), 1)
            custom_acl.write({"perm_read": False})
            with self.assertRaises(AgentInternalAccessError):
                self.rows.with_user(user).browse(row.id).read(["char_01"])
        finally:
            base_acl.write({"perm_read": prior_base_read})
            custom_acl.unlink()
            if prior_grant is None:
                grant.unlink()
            else:
                grant.write(prior_grant)

    def test_field_group_revocation_after_dataset_materialization_blocks_old_column(self):
        restricted_group = self.env.ref("base.group_erp_manager")
        self.assertIn("base.group_erp_manager", self.env["res.partner"]._fields["signup_type"].groups)
        partner = self.env["res.partner"].sudo().create({"name": "CCSEC Field Group Source"})
        user_partner = self.env["res.partner"].sudo().create({"name": "CCSEC Field Group User"})
        user = self.env["res.users"].sudo().create({
            "name": "CCSEC Field Group User",
            "login": "ccsec-field-" + uuid.uuid4().hex,
            "partner_id": user_partner.id,
            "groups_id": [Command.set([
                self.env.ref("base.group_user").id,
                restricted_group.id,
            ])],
        })
        self._grant_agent_read("res.partner")
        run_key = uuid.uuid4().hex
        result = self.runtime.with_user(user)._search_records({
            "model": "res.partner",
            "domain": [("id", "=", partner.id)],
            "result_mode": "local",
            "columns": [{
                "key": "signup_type", "label": "Signup Type", "type": "char", "source": "signup_type",
            }],
        }, {}, run_key=run_key)
        header = self.headers.sudo().search([("result_ref", "=", result["result_ref"])], limit=1)
        row = self.rows.sudo().search([("result_set_id", "=", header.id)], limit=1)
        self.assertTrue(row)
        user.write({"groups_id": [Command.unlink(restricted_group.id)]})
        with self.assertRaises(AgentInternalAccessError):
            self.rows.with_user(user).browse(row.id).read(["char_01"])

    def test_global_record_rule_tightening_after_dataset_materialization_blocks_old_result(self):
        self._grant_agent_read("ir.sequence")
        suffix = uuid.uuid4().hex
        source = self.env["ir.sequence"].sudo().create({
            "name": "CCSEC Rule Source " + suffix,
            "code": "ccsec.rule." + suffix,
            "prefix": "CCSEC",
            "padding": 4,
        })
        user_partner = self.env["res.partner"].sudo().create({"name": "CCSEC Rule User " + suffix})
        user = self.env["res.users"].sudo().create({
            "name": "CCSEC Rule User",
            "login": "ccsec-rule-" + suffix,
            "partner_id": user_partner.id,
            "groups_id": [Command.set([self.env.ref("base.group_user").id])],
        })
        rule = self.env["ir.rule"].sudo().create({
            "name": "CCSEC global source scope " + suffix,
            "model_id": self.env["ir.model"]._get("ir.sequence").id,
            "domain_force": "[('id', '=', %d)]" % source.id,
            "global": True,
            "perm_read": True,
            "perm_write": False,
            "perm_create": False,
            "perm_unlink": False,
        })
        run_key = uuid.uuid4().hex
        result = self.runtime.with_user(user)._search_records({
            "model": "ir.sequence",
            "domain": [("id", "=", source.id)],
            "result_mode": "local",
            "columns": [{"key": "code", "label": "Code", "type": "char", "source": "code"}],
        }, {}, run_key=run_key)
        header = self.headers.sudo().search([("result_ref", "=", result["result_ref"])], limit=1)
        row = self.rows.sudo().search([("result_set_id", "=", header.id)], limit=1)
        self.assertTrue(row)
        rule.write({"domain_force": "[('id', '=', %d)]" % (source.id + 1000000)})
        with self.assertRaises(AgentInternalAccessError):
            self.rows.with_user(user).browse(row.id).read(["char_01"])

    def test_removing_secondary_company_membership_blocks_old_dataset(self):
        self._grant_agent_read("res.partner")
        suffix = uuid.uuid4().hex
        company = self.env["res.company"].sudo().search([
            ("id", "!=", self.env.company.id),
        ], order="id", limit=1)
        if not company:
            company_model = self.env["res.company"].sudo()
            user_partner = self.env["res.partner"].sudo().create({"name": "CCSEC Secondary Company " + suffix})
            self.env.cr.execute("""
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = 'res_company'
                  AND is_nullable = 'NO' AND column_default IS NULL
                ORDER BY ordinal_position
            """)
            legacy_required_columns = [
                column_name for (column_name,) in self.env.cr.fetchall()
                if column_name != "id" and column_name not in company_model._fields
            ]
            if legacy_required_columns:
                query = 'SELECT %s FROM res_company WHERE id = %%s' % ", ".join(
                    '"%s"' % column_name.replace('"', '""') for column_name in legacy_required_columns
                )
                self.env.cr.execute(query, [self.env.company.id])
                legacy_values = self.env.cr.fetchone()
                for column_name, value in zip(legacy_required_columns, legacy_values):
                    self.env.cr.execute(
                        'ALTER TABLE res_company ALTER COLUMN "%s" SET DEFAULT %%s' % column_name.replace('"', '""'),
                        [value],
                    )
            company = company_model.create({
                "name": "CCSEC Secondary " + suffix,
                "partner_id": user_partner.id,
            })
        user_partner = self.env["res.partner"].sudo().create({"name": "CCSEC Multi User " + suffix})
        user = self.env["res.users"].sudo().with_context(
            allowed_company_ids=[self.env.company.id, company.id],
        ).create({
            "name": "CCSEC Multi User",
            "login": "ccsec-multi-company-" + suffix,
            "partner_id": user_partner.id,
            "company_id": self.env.company.id,
            "company_ids": [Command.set([self.env.company.id, company.id])],
            "groups_id": [Command.set([
                self.env.ref("base.group_user").id,
                self.env.ref("base.group_multi_company").id,
            ])],
        })
        self.assertEqual(set(user.sudo().company_ids.ids), {self.env.company.id, company.id})
        source = self.env["res.partner"].sudo().create({
            "name": "CCSEC Secondary Company Source " + suffix,
            "company_id": company.id,
        })
        run_key = uuid.uuid4().hex
        scoped_runtime = self.runtime.with_user(user).with_context(
            allowed_company_ids=[self.env.company.id, company.id],
        )
        result = scoped_runtime._search_records({
            "model": "res.partner",
            "domain": [("id", "=", source.id)],
            "result_mode": "local",
            "columns": [{"key": "name", "label": "Name", "type": "char", "source": "name"}],
        }, {}, run_key=run_key)
        header = self.headers.sudo().search([("result_ref", "=", result["result_ref"])], limit=1)
        row = self.rows.sudo().search([("result_set_id", "=", header.id)], limit=1)
        self.assertTrue(row)
        self.assertIn(company.id, header.company_ids_json)
        user.write({"company_ids": [Command.unlink(company.id)]})
        with self.assertRaises(AgentInternalAccessError):
            self.rows.with_user(user).browse(row.id).read(["char_01"])

    def test_dataset_source_manifest_authorization_scaling(self):
        """Measure manifest bytes, ORM query count, wall time, and CPU at three row scales."""
        self._grant_agent_read("res.partner")
        suffix = uuid.uuid4().hex
        sizes = (10, 250, 2000)
        partners = self.env["res.partner"].sudo().create([
            {"name": "CCSEC PERF " + suffix + " %05d" % index, "company_id": False}
            for index in range(max(sizes))
        ])
        user_partner = self.env["res.partner"].sudo().create({"name": "CCSEC Perf User " + suffix})
        user = self.env["res.users"].sudo().create({
            "name": "CCSEC Perf User",
            "login": "ccsec-perf-" + suffix,
            "partner_id": user_partner.id,
            "groups_id": [Command.set([self.env.ref("base.group_user").id])],
        })
        measurements = []
        for size in sizes:
            subset = partners[:size]
            run_key = uuid.uuid4().hex
            result = self.runtime.with_user(user)._search_records({
                "model": "res.partner",
                "domain": [("id", "in", subset.ids)],
                "order": "id asc",
                "result_mode": "local",
                "columns": [{"key": "name", "label": "Name", "type": "char", "source": "name"}],
            }, {}, run_key=run_key)
            header = self.headers.with_user(user)._get_header_internal(result["result_ref"], run_key=run_key)
            manifest = header.authorization_manifest_json
            manifest_bytes = len(json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            self.env.cr.execute(
                "SELECT pg_column_size(authorization_manifest_json) FROM wd_agent_result_set WHERE id = %s",
                [header.id],
            )
            stored_manifest_bytes = self.env.cr.fetchone()[0]
            query_start = self.env.cr.sql_log_count
            tracing_started_here = not tracemalloc.is_tracing()
            if tracing_started_here:
                tracemalloc.start()
            tracemalloc.reset_peak()
            memory_before, _peak_before = tracemalloc.get_traced_memory()
            wall_started = time.perf_counter()
            cpu_started = time.process_time()
            self.assertTrue(self.headers.with_user(user)._check_source_authorization(header, _fresh=True))
            wall_ms = (time.perf_counter() - wall_started) * 1000
            cpu_ms = (time.process_time() - cpu_started) * 1000
            memory_after, peak_after = tracemalloc.get_traced_memory()
            peak_memory_delta = max(0, peak_after - max(memory_before, memory_after))
            if tracing_started_here:
                tracemalloc.stop()
            queries = self.env.cr.sql_log_count - query_start
            self.assertEqual(header.row_count, size)
            measurements.append({
                "rows": size,
                "manifest_json_bytes": manifest_bytes,
                "manifest_storage_bytes": stored_manifest_bytes,
                "orm_sql_statements": queries,
                "wall_ms": round(wall_ms, 3),
                "cpu_ms": round(cpu_ms, 3),
                "peak_python_memory_delta_bytes": peak_memory_delta,
            })
        _logger.info("CCSEC01_DATASET_AUTHORIZATION_SCALING %s", measurements)
        self.assertEqual([item["rows"] for item in measurements], list(sizes))
        self.assertLess(measurements[0]["manifest_json_bytes"], measurements[1]["manifest_json_bytes"])
        self.assertLess(measurements[1]["manifest_json_bytes"], measurements[2]["manifest_json_bytes"])

    def test_forged_stale_company_context_blocks_materialized_dataset(self):
        self._grant_agent_read("res.partner")
        main_company = self.env.company
        user_partner = self.env["res.partner"].sudo().create({"name": "CCSEC Company User"})
        user = self.env["res.users"].sudo().create({
            "name": "CCSEC Company User",
            "login": "ccsec-company-" + uuid.uuid4().hex,
            "partner_id": user_partner.id,
            "company_id": main_company.id,
            "company_ids": [Command.set([main_company.id])],
            "groups_id": [Command.set([
                self.env.ref("base.group_user").id,
                self.env.ref("base.group_multi_company").id,
            ])],
        })
        source_partner = self.env["res.partner"].sudo().create({
            "name": "CCSEC Company Source",
            "company_id": main_company.id,
        })
        run_key = uuid.uuid4().hex
        scoped_runtime = self.runtime.with_user(user).with_context(
            allowed_company_ids=[main_company.id],
        )
        result = scoped_runtime._search_records({
            "model": "res.partner",
            "domain": [("id", "=", source_partner.id)],
            "result_mode": "local",
            "columns": [{
                "key": "name", "label": "Name", "type": "char", "source": "name",
            }],
        }, {}, run_key=run_key)
        header = self.headers.with_user(user).with_context(
            allowed_company_ids=[main_company.id],
        )._get_header_internal(result["result_ref"], run_key=run_key)
        self.assertIn(main_company.id, header.authorization_manifest_json["company_ids"])
        # 模拟旧版或伪造 Context 指定当前用户无权访问的公司；
        # 不得因此使已物化快照
        # 在过期公司范围下变得可读。
        with self.assertRaises(AccessError):
            self.headers.with_user(user).with_context(
                allowed_company_ids=[main_company.id + 999999],
            )._get_header_internal(result["result_ref"], run_key=run_key)

