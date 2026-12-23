from odoo.tests.common import TransactionCase
from odoo.tests import tagged

from ..models.agent_runtime import SafeToolExecutionError


@tagged("cc02")
class TestWdAgentViewGeneratorErrors(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.runtime = cls.env["wd.agent.runtime"]
        cls.generator = cls.env["wd.agent.view.generator"]

    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_param(
            "wd_agent.local_data_workspace_enabled", "True",
        )

    def _execute(self, function_name, arguments, local_results=None, run_key=None):
        return self.runtime._execute_tool(
            function_name, arguments, [], [], None, local_results or {}, run_key=run_key,
        )

    def test_legacy_functions_fail_with_stable_result_source_error_without_side_effects(self):
        views_before = self.env["ir.ui.view"].sudo().search_count([])
        actions_before = self.env["ir.actions.act_window"].sudo().search_count([])
        for function_name in ("create_model_view", "create_recordset_view"):
            with self.assertRaises(SafeToolExecutionError) as caught:
                self._execute(function_name, {
                    "name": "Legacy view",
                    "view_type": "list",
                    "model": "res.partner",
                    "domain": [],
                    "fields": ["name"],
                    "order": "id asc",
                    "result_refs": ["recordset-ref"],
                })
            self.assertEqual(caught.exception.error_type, "unsupported_result_view_source")
            self.assertEqual(caught.exception.details["function"], function_name)
        self.assertEqual(self.env["ir.ui.view"].sudo().search_count([]), views_before)
        self.assertEqual(self.env["ir.actions.act_window"].sudo().search_count([]), actions_before)

    def test_view_generator_source_model_endpoint_is_retired(self):
        with self.assertRaises(SafeToolExecutionError) as caught:
            self.generator.create_view(
                name="Legacy direct model view",
                view_type="list",
                model="res.partner",
                domain=[],
                fields=["name"],
                order="id asc",
            )
        self.assertEqual(caught.exception.error_type, "unsupported_result_view_source")

    def test_dataset_view_rejects_recordset_and_model_parameters(self):
        recordset_ref = "in-memory-country-set"
        local_results = {recordset_ref: self.env["res.country"].browse([])}
        with self.assertRaises(SafeToolExecutionError) as recordset_error:
            self._execute("create_dataset_view", {
                "name": "Wrong dataset reference type",
                "view_type": "list",
                "result_ref": recordset_ref,
            }, local_results)
        self.assertEqual(recordset_error.exception.error_type, "unsupported_result_view_source")

        with self.assertRaises(SafeToolExecutionError) as model_error:
            self.runtime._create_view_from_tool({
                "name": "Attempted model override",
                "view_type": "list",
                "result_ref": "dataset-ref",
                "model": "res.partner",
                "domain": [],
                "action_id": 7,
            }, {})
        self.assertEqual(model_error.exception.error_type, "unsupported_result_view_source")

    def test_dataset_view_parameter_errors_remain_structured(self):
        with self.assertRaises(SafeToolExecutionError) as wrong_type:
            self._execute("create_dataset_view", {
                "name": "Wrong dataset reference type",
                "view_type": "list",
                "result_ref": 123,
            })
        self.assertEqual(wrong_type.exception.error_type, "invalid_parameter_type")
        self.assertEqual(wrong_type.exception.details["parameter"], "result_ref")

        base = {"name": "Dataset sort contract", "view_type": "list", "result_ref": "dataset-ref"}
        with self.assertRaises(SafeToolExecutionError) as missing:
            self._execute("create_dataset_view", {**base, "order_by": [{"column": "name"}]})
        self.assertEqual(missing.exception.error_type, "missing_parameters")
        self.assertEqual(missing.exception.details["missing_parameters"], ["order_by[0].direction"])

        with self.assertRaises(SafeToolExecutionError) as wrong_sort:
            self._execute("create_dataset_view", {**base, "order_by": "name asc"})
        self.assertEqual(wrong_sort.exception.error_type, "invalid_parameter_type")
        self.assertEqual(wrong_sort.exception.details["parameter"], "order_by")
