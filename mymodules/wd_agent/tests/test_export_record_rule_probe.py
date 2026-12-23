from odoo.tests.common import TransactionCase
from odoo.tests import tagged

from ..models.agent_runtime import SafeToolExecutionError


@tagged("cc02")
class TestWdAgentExportRecordRuleProbe(TransactionCase):
    def test_retired_source_model_view_cannot_create_an_exportable_business_action(self):
        views_before = self.env["ir.ui.view"].sudo().search_count([])
        actions_before = self.env["ir.actions.act_window"].sudo().search_count([])
        with self.assertRaises(SafeToolExecutionError) as caught:
            self.env["wd.agent.view.generator"].create_view(
                name="Retired source business export view",
                view_type="list",
                model="res.partner",
                domain=[],
                fields=["name"],
                order="id asc",
            )
        self.assertEqual(caught.exception.error_type, "unsupported_result_view_source")
        self.assertEqual(self.env["ir.ui.view"].sudo().search_count([]), views_before)
        self.assertEqual(self.env["ir.actions.act_window"].sudo().search_count([]), actions_before)
