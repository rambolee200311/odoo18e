from uuid import uuid4

from odoo import Command
from odoo.tests.common import TransactionCase


_AGENT_VIEW_PREFIX = "[BeeSmart Agent View]"
_AGENT_VIEW_PRIORITY = 9999


class TestWdAgentViewPriority(TransactionCase):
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
            # 仅为既有共享测试库结构提供的测试兼容处理。
            cls.env.cr.execute("ALTER TABLE res_partner ALTER COLUMN autopost_bills SET DEFAULT 'ask'")
        partner = cls.env["res.partner"].sudo().create({
            "name": "CC-02 View Priority Owner " + uuid4().hex[:8],
        })
        cls.owner = cls.env["res.users"].sudo().create({
            "name": "CC-02 View Priority Owner",
            "login": "cc02-view-priority-" + uuid4().hex,
            "partner_id": partner.id,
            "groups_id": [Command.set([cls.env.ref("base.group_user").id])],
        })

    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_param(
            "wd_agent.local_data_workspace_enabled", "True",
        )

    def _dataset_view(self, suffix):
        run_key = f"cc02-view-priority-{uuid4().hex}"
        result_sets = self.env["wd.agent.result.set"].with_user(self.owner)
        header = result_sets._create_internal(
            run_key=run_key,
            schema_json={"columns": [{
                "key": "label",
                "label": "Label",
                "type": "char",
                "slot": "char_01",
                "visible": True,
                "sortable": True,
                "searchable": True,
            }]},
        )
        result_sets._create_rows_internal(
            header.result_ref,
            [{"char_01": suffix}],
            run_key=run_key,
        )
        return self.env["wd.agent.view.generator"].with_user(self.owner).create_result_view(
            name=f"CC-02 priority {suffix}",
            view_type="list",
            result_ref=header.result_ref,
            run_key=run_key,
        )

    def test_agent_dataset_views_do_not_change_business_default_and_bind_exact_views(self):
        view_model = self.env["ir.ui.view"]
        business_default_id = view_model.default_view("res.partner", "list")
        self.assertTrue(business_default_id)
        business_default = view_model.browse(business_default_id)
        self.assertFalse((business_default.name or "").startswith(_AGENT_VIEW_PREFIX))

        generated = [self._dataset_view("first"), self._dataset_view("second")]
        actions = self.env["ir.actions.act_window"].sudo().browse([
            item["action_id"] for item in generated
        ])

        for item, action in zip(generated, actions):
            list_view = view_model.sudo().browse(item["view_id"])
            search_view = view_model.sudo().browse(item["search_view_id"])
            self.assertEqual(action.res_model, "wd.agent.result.row")
            self.assertEqual(action.view_id.id, list_view.id)
            self.assertEqual(action.search_view_id.id, search_view.id)
            self.assertEqual(list_view.model, "wd.agent.result.row")
            self.assertEqual(search_view.model, "wd.agent.result.row")
            self.assertEqual(list_view.priority, _AGENT_VIEW_PRIORITY)
            self.assertEqual(search_view.priority, _AGENT_VIEW_PRIORITY)

        self.assertEqual(view_model.default_view("res.partner", "list"), business_default_id)
