import ast
import uuid

from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase

from ..models.agent_runtime import SafeToolExecutionError


class TestWdAgentLocalViewResults(TransactionCase):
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
            #
            cls.env.cr.execute("ALTER TABLE res_partner ALTER COLUMN autopost_bills SET DEFAULT 'ask'")
        cls.runtime = cls.env["wd.agent.runtime"]

    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_param(
            "wd_agent.local_data_workspace_enabled", "True",
        )

    def test_complete_local_search_has_no_total_row_cap(self):
        candidates = self.env["res.partner"].create([
            {"name": "CC-local-result-cap-%03d" % index}
            for index in range(101)
        ])
        self.assertEqual(len(candidates), 101)
        run_key = uuid.uuid4().hex
        result = self.runtime._search_records({
            "model": "res.partner",
            "domain": [("id", "in", candidates.ids)],
            "order": "id asc",
            "result_mode": "local",
            "columns": [{"key": "name", "label": "Name", "type": "char", "source": "name"}],
        }, {}, run_key=run_key)

        self.assertEqual(result["model"], "res.partner")
        self.assertEqual(result["source_count"], 101)
        self.assertEqual(result["result_count"], 101)
        self.assertEqual(result["batch_count"], 1)
        self.assertNotIn("records", result)
        self.assertNotIn("ids", result)
        header = self.env["wd.agent.result.set"]._get_header_internal(result["result_ref"], run_key=run_key)
        rows = self.env["wd.agent.result.row"].search([("result_set_id", "=", header.id)])
        self.assertEqual(len(rows), 101)

    def test_relation_projection_is_materialized_before_list_view_creation(self):
        country = self.env["res.country"].search([], limit=1)
        self.assertTrue(country, "Base country records are required for the relation test.")
        partner = self.env["res.partner"].create({
            "name": "CC-dataset-projection-partner",
            "country_id": country.id,
        })
        run_key = uuid.uuid4().hex
        result = self.runtime._search_records({
            "model": "res.partner",
            "domain": [("id", "=", partner.id)],
            "order": "id asc",
            "result_mode": "local",
            "columns": [{"key": "country", "label": "Country", "type": "char", "source": "country_id.name"}],
        }, {}, run_key=run_key)

        header = self.env["wd.agent.result.set"]._get_header_internal(result["result_ref"], run_key=run_key)
        row = self.env["wd.agent.result.row"].search([("result_set_id", "=", header.id)], limit=1)
        view = self.runtime._execute_tool("create_dataset_view", {
            "name": "Dataset relation projection test",
            "view_type": "list",
            "result_ref": result["result_ref"],
        }, [], [], None, {}, run_key=run_key)

        self.assertEqual(result["source_count"], 1)
        self.assertEqual(result["result_count"], 1)
        self.assertEqual(row.char_01, country.name)
        self.assertEqual(view["model"], "wd.agent.result.row")
        action = self.env["ir.actions.act_window"].sudo().browse(view["action_id"])
        self.assertEqual(action.res_model, "wd.agent.result.row")
        self.assertEqual(ast.literal_eval(action.domain), [("result_set_id", "=", header.id)])

    def test_local_materialization_requires_dataset_columns(self):
        before = self.env["wd.agent.result.set"].sudo().search_count([])
        with self.assertRaises(SafeToolExecutionError) as caught:
            self.runtime._search_records({
                "model": "res.partner",
                "domain": [],
                "order": "id asc",
                "result_mode": "local",
            }, {}, run_key=uuid.uuid4().hex)
        self.assertEqual(caught.exception.error_type, "dataset_columns_required")
        self.assertEqual(self.env["wd.agent.result.set"].sudo().search_count([]), before)

    def test_legacy_view_functions_are_not_exposed_and_dispatch_is_side_effect_free(self):
        definitions = {item.get("name"): item for item in self.runtime._tool_definitions(include_ci=False)}
        self.assertIn("create_dataset_view", definitions)
        self.assertNotIn("create_model_view", definitions)
        self.assertNotIn("create_recordset_view", definitions)
        before_views = self.env["ir.ui.view"].sudo().search_count([])
        before_actions = self.env["ir.actions.act_window"].sudo().search_count([])
        for name in ("create_model_view", "create_recordset_view"):
            with self.assertRaises(SafeToolExecutionError) as caught:
                self.runtime._execute_tool(name, {"model": "res.partner", "domain": [], "fields": ["name"]}, [], [], None, {})
            self.assertEqual(caught.exception.error_type, "unsupported_result_view_source")
        self.assertEqual(self.env["ir.ui.view"].sudo().search_count([]), before_views)
        self.assertEqual(self.env["ir.actions.act_window"].sudo().search_count([]), before_actions)

    def test_recordset_view_generator_endpoint_is_rejected(self):
        with self.assertRaises(SafeToolExecutionError) as caught:
            self.env["wd.agent.view.generator"].create_view(
                name="Legacy direct source view",
                view_type="list",
                model="res.partner",
                domain=[],
                fields=["name"],
                order="name asc",
            )
        self.assertEqual(caught.exception.error_type, "unsupported_result_view_source")

    def test_result_refs_cannot_fall_back_to_recordsets_or_source_models(self):
        for arguments in (
            {"name": "Legacy direct", "view_type": "list", "model": "res.partner", "domain": [], "fields": ["name"], "order": "id asc"},
            {"name": "Legacy recordset", "view_type": "list", "model": "res.partner", "domain": [], "fields": ["name"], "order": "id asc", "result_refs": [uuid.uuid4().hex]},
        ):
            with self.assertRaises(SafeToolExecutionError) as caught:
                self.runtime._create_view_from_tool(arguments, {})
            self.assertEqual(caught.exception.error_type, "unsupported_result_view_source")

