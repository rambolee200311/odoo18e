from uuid import uuid4
from unittest import SkipTest

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.service.model import get_public_method
from odoo.tests.common import TransactionCase
from odoo.tests import tagged
from psycopg2 import IntegrityError


@tagged("cc01")
class TestWdAgentObjectAccess(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.access_model = cls.env["wd.agent.access"]
        cls.partner_model = cls.env["ir.model"]._get("res.partner")

        partners = cls.env["res.partner"].sudo().search([
            ("user_ids", "=", False),
            ("company_id", "=", False),
        ], limit=3, order="id")
        if len(partners) < 3:
            raise SkipTest("CC-01 permission matrix requires three unassigned test partners.")

        def make_user(label, partner, groups):
            return cls.env["res.users"].sudo().create({
                "partner_id": partner.id,
                "login": f"cc01-{label.lower().replace(' ', '-')}-{uuid4().hex}",
                "groups_id": [Command.set(groups)],
            })

        cls.allowed_user = make_user("Native Allowed", partners[0], [
            cls.env.ref("base.group_user").id,
            cls.env.ref("base.group_partner_manager").id,
        ])
        cls.denied_user = make_user("Native Denied", partners[1], [])
        cls.record_rule_user = make_user("Record Rule", partners[2], [cls.env.ref("base.group_portal").id])
        candidates = cls.env["res.partner"].sudo().search(
            [("company_id", "=", False)], limit=200, order="id",
        )
        portal_partners = cls.env["res.partner"].with_user(cls.record_rule_user)
        cls.record_rule_target = candidates.filtered(
            lambda partner: not portal_partners.browse(partner.id).has_access("read")
        )[:1]
        if not cls.record_rule_target:
            raise SkipTest("CC-01 Record Rule case requires an unrelated unassigned contact.")

    def _grant(self, **permissions):
        values = {
            "model_id": self.partner_model.id,
            "perm_read": False,
            "perm_create": False,
            "perm_write": False,
            "perm_unlink": False,
            **permissions,
        }
        grant = self.access_model.sudo().search([("model_id", "=", self.partner_model.id)], limit=1)
        if grant:
            grant.write(values)
            return grant
        return self.access_model.sudo().create(values)

    def test_required_fields_default_deny_and_model_name(self):
        grant = self._grant()
        self.assertEqual(grant.name, self.partner_model.name)
        self.assertFalse(grant.perm_read)
        self.assertFalse(grant.perm_create)
        self.assertFalse(grant.perm_write)
        self.assertFalse(grant.perm_unlink)
        with self.assertRaisesRegex(AccessError, "Agent Object Access denies read") as caught:
            self.access_model.with_user(self.allowed_user)._check_model_operation("res.partner", "read")
        self.assertEqual(caught.exception.check_layer, "agent_object_access_grant")
        self.assertEqual(caught.exception.denial_reason, "operation_not_granted")
        self.assertEqual(caught.exception.model_name, "res.partner")
        self.assertEqual(caught.exception.operation, "read")

    def test_translated_model_name_is_not_stored_and_list_order_is_valid(self):
        self.assertTrue(self.access_model._fields["name"].required)
        self.assertFalse(self.access_model._fields["name"].store)
        grant = self._grant(perm_read=True)
        rows = self.access_model.search_read(
            [("id", "=", grant.id)],
            ["name", "model_id", "perm_read"],
            order="model_id, id",
        )
        self.assertEqual(rows[0]["name"], grant.name)

    def test_technical_name_is_related_readonly_searchable_and_visible(self):
        field = self.access_model._fields["technical_name"]
        self.assertEqual(field.related, ("model_id", "model"))
        self.assertTrue(field.readonly)
        self.assertTrue(field.store)
        self.assertTrue(field.index)
        grant = self._grant(perm_read=True)
        self.assertEqual(grant.technical_name, "res.partner")

        list_arch = self.env.ref("wd_agent.view_wd_agent_object_access_list").arch_db
        form_arch = self.env.ref("wd_agent.view_wd_agent_object_access_form").arch_db
        search_arch = self.env.ref("wd_agent.view_wd_agent_object_access_search").arch_db
        self.assertLess(list_arch.index('name="model_id"'), list_arch.index('name="technical_name"'))
        self.assertLess(form_arch.index('name="model_id"'), form_arch.index('name="technical_name"'))
        self.assertIn('name="technical_name"', search_arch)

        searched = self.access_model.search_read(
            [("technical_name", "=", "res.partner")], ["model_id", "technical_name"],
            order="technical_name, id",
        )
        self.assertTrue(any(row["model_id"][0] == grant.model_id.id for row in searched))

    def test_agent_and_odoo_permission_four_way_matrix_for_each_crud_operation(self):
        for operation, field_name in (
            ("read", "perm_read"),
            ("create", "perm_create"),
            ("write", "perm_write"),
            ("unlink", "perm_unlink"),
        ):
            for agent_allowed, odoo_allowed in ((True, True), (True, False), (False, True), (False, False)):
                with self.subTest(operation=operation, agent=agent_allowed, odoo=odoo_allowed):
                    self._grant(**{field_name: agent_allowed})
                    user = self.allowed_user if odoo_allowed else self.denied_user
                    user_model = self.env["res.partner"].with_user(user)
                    records = (
                        user_model.browse(self.record_rule_target.id)
                        if operation in {"read", "write", "unlink"}
                        else None
                    )
                    if odoo_allowed:
                        (records or user_model.browse()).check_access(operation)
                    else:
                        denied_target = records or user_model.browse()
                        with self.assertRaises(AccessError):
                            denied_target.check_access(operation)

                    checker = self.access_model.with_user(user)
                    if agent_allowed and odoo_allowed:
                        self.assertTrue(checker._check_model_operation("res.partner", operation, records=records))
                    else:
                        with self.assertRaises(AccessError) as error:
                            checker._check_model_operation("res.partner", operation, records=records)
                        if not agent_allowed:
                            self.assertIn("Agent Object Access denies", str(error.exception))
                        else:
                            self.assertIn("Current Odoo user access denies", str(error.exception))

    def test_allowed_model_access_is_still_constrained_by_current_users_record_rule(self):
        portal_user = self.record_rule_user
        portal_user_partner = portal_user.partner_id
        self._grant(perm_read=True)

        portal_partners = self.env["res.partner"].with_user(portal_user)
        portal_partners.browse(portal_user_partner.id).check_access("read")
        with self.assertRaises(AccessError):
            portal_partners.browse(self.record_rule_target.id).check_access("read")
        with self.assertRaisesRegex(AccessError, "Current Odoo user access denies read") as caught:
            self.access_model.with_user(portal_user)._check_model_operation(
                "res.partner", "read", records=self.record_rule_target,
            )
        self.assertEqual(caught.exception.check_layer, "odoo_check_access")
        self.assertEqual(caught.exception.operation, "read")
        self.assertIn("recordset", caught.exception.permission_condition)

    def test_inactive_grant_denies_and_is_not_replaced_by_a_second_row(self):
        grant = self._grant(perm_read=True)
        grant.write({"active": False})
        with self.assertRaisesRegex(AccessError, "Agent Object Access denies read") as caught:
            self.access_model.with_user(self.allowed_user)._check_model_operation("res.partner", "read")
        self.assertEqual(caught.exception.denial_reason, "agent_grant_inactive")
        with self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                self.access_model.sudo().create({"model_id": self.partner_model.id, "perm_read": True})

    def test_configuration_acl_is_system_only_and_helper_is_not_rpc_public(self):
        admin = self.env.ref("base.user_admin")
        country_model = self.env["ir.model"]._get("res.country")
        grant = self.access_model.sudo().search([("model_id", "=", country_model.id)], limit=1)
        if not grant:
            grant = self.access_model.with_user(admin).create({"model_id": country_model.id})
        ordinary_access = self.access_model.with_user(self.denied_user)
        with self.assertRaises(AccessError):
            ordinary_access.search_count([])
        with self.assertRaises(AccessError):
            ordinary_access.create({"model_id": self.partner_model.id})
        with self.assertRaises(AccessError):
            ordinary_access.browse(grant.id).write({"perm_read": True})

        # Odoo 的 RPC 方法解析器会在调用前拒绝私有方法。
        with self.assertRaises(AccessError):
            get_public_method(self.access_model, "_check_model_operation")

    def test_agent_deny_also_blocks_an_odoo_administrator(self):
        self._grant(perm_read=False)
        admin = self.env.ref("base.user_admin")
        self.env["res.partner"].with_user(admin).browse().check_access("read")
        with self.assertRaisesRegex(AccessError, "Agent Object Access denies read"):
            self.access_model.with_user(admin)._check_model_operation("res.partner", "read")

    def test_protected_configuration_models_stay_closed_even_with_a_grant(self):
        protected_model = self.env["ir.model"]._get("ir.config_parameter")
        self.access_model.sudo().create({
            "model_id": protected_model.id,
            "perm_read": True,
            "perm_write": True,
        })
        with self.assertRaisesRegex(AccessError, "protected configuration"):
            self.access_model.with_user(self.allowed_user)._check_model_operation(
                "ir.config_parameter", "read",
            )

    def test_menu_hierarchy_is_admin_only_and_reserves_api_sibling_position(self):
        config_menu = self.env.ref("wd_agent.menu_wd_agent_configuration")
        security_menu = self.env.ref("wd_agent.menu_wd_agent_security")
        object_menu = self.env.ref("wd_agent.menu_wd_agent_object_access_rights")
        self.assertEqual(security_menu.parent_id, config_menu)
        self.assertEqual(object_menu.parent_id, security_menu)
        self.assertIn(self.env.ref("base.group_system"), config_menu.groups_id)
        self.assertIn(self.env.ref("base.group_system"), security_menu.groups_id)
        self.assertIn(self.env.ref("base.group_system"), object_menu.groups_id)
        self.assertEqual(object_menu.sequence, 10)
