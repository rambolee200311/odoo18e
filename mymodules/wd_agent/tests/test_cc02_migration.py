from datetime import timedelta
from uuid import uuid4

from odoo import fields
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..models.view_generator_utils import AgentInternalAccessError


@tagged("cc02")
class TestWdAgentLegacyViewMigration(TransactionCase):
    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_param(
            "wd_agent.local_data_workspace_enabled", "True",
        )

    def _legacy_action(self, owner, marker):
        header = self.env["wd.agent.result.set"].with_user(owner)._create_internal(
            run_key=f"cc02-legacy-{marker}-{uuid4().hex}", schema_json={"columns": []},
        )
        view = self.env["ir.ui.view"].with_user(owner).sudo().create({
            "name": f"[BeeSmart Agent View] {owner.id} {marker}",
            "model": "res.partner",
            "type": "list",
            "mode": "primary",
            "priority": 16,
            "arch_db": '<list create="false" edit="false" delete="false"><field name="name"/></list>',
        })
        action = self.env["ir.actions.act_window"].with_user(owner).sudo().create({
            "name": f"[BeeSmart Agent Action] {owner.id} {marker}",
            "res_model": "res.partner",
            "view_mode": "list",
            "view_id": view.id,
            "domain": "[]",
        })
        self.env["wd.agent.result.set"].with_user(owner)._register_resources_internal(header.id, [
            {"model": "ir.actions.act_window", "id": action.id},
            {"model": "ir.ui.view", "id": view.id},
        ])
        return header, action, view

    def test_migration_expires_only_registered_agent_action_and_disables_its_unshared_view_idempotently(self):
        owner = self.env.ref("base.user_admin")
        header, action, view = self._legacy_action(owner, "owned")
        ordinary_view = self.env["ir.ui.view"].sudo().create({
            "name": f"Ordinary business view {uuid4().hex}",
            "model": "res.partner",
            "type": "list",
            "arch_db": '<list><field name="name"/></list>',
            "priority": 16,
        })
        ordinary_action = self.env["ir.actions.act_window"].sudo().create({
            "name": f"Ordinary business action {uuid4().hex}",
            "res_model": "res.partner",
            "view_mode": "list",
            "view_id": ordinary_view.id,
        })

        generator = self.env["wd.agent.view.generator"]
        first = generator._migrate_legacy_direct_actions()
        header.invalidate_recordset(["expires_at"])
        view.invalidate_recordset(["active"])
        second = generator._migrate_legacy_direct_actions()

        self.assertIn(action.id, first["actions_expired"])
        self.assertIn(view.id, first["views_disabled"])
        self.assertIn(action.id, second["already_expired"])
        self.assertIn(view.id, second["already_inactive"])
        self.assertLessEqual(header.expires_at, fields.Datetime.now())
        self.assertFalse(view.active)
        self.assertEqual(action.res_model, "res.partner")
        self.assertEqual(action.view_id.id, view.id)
        self.assertTrue(ordinary_view.active)
        self.assertEqual(ordinary_action.res_model, "res.partner")
        self.assertEqual(ordinary_action.view_id.id, ordinary_view.id)
        with self.assertRaises(AgentInternalAccessError) as stale:
            generator.with_user(owner)._check_agent_action_access(action.id)
        self.assertEqual(stale.exception.error_type, "stale_resource")

    def test_migration_does_not_disable_agent_view_referenced_by_another_action(self):
        owner = self.env.ref("base.user_admin")
        header, action, view = self._legacy_action(owner, "shared")
        unrelated_action = self.env["ir.actions.act_window"].sudo().create({
            "name": f"Ordinary external reference {uuid4().hex}",
            "res_model": "res.partner",
            "view_mode": "list",
            "view_id": view.id,
        })

        report = self.env["wd.agent.view.generator"]._migrate_legacy_direct_actions()

        self.assertIn(action.id, report["actions_expired"])
        self.assertTrue(view.active)
        self.assertEqual(action.res_model, "res.partner")
        self.assertEqual(unrelated_action.view_id.id, view.id)
        self.assertTrue(any(item.get("view_id") == view.id for item in report["skipped"]))
        self.assertLessEqual(header.expires_at, fields.Datetime.now())
