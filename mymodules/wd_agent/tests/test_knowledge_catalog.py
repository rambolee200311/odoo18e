import hashlib
import uuid
from pathlib import Path
from unittest.mock import patch

from psycopg2 import IntegrityError, errors
from odoo import api, fields, sql_db
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase
from odoo.tests import tagged

from ..models.agent_runtime import _MAPPING_DIR, _SKILL_DIR
from ..models.knowledge_catalog import WdAgentKnowledgeDocument
from ..hooks import post_init_hook


@tagged("cc01")
class TestWdAgentKnowledgeCatalog(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = cls.env.ref("base.user_admin")
        cls.regular_group = cls.env.ref("base.group_user")
        cls.regular_user = cls.env["res.users"].search(
            [("share", "=", False)], order="id"
        ).filtered(
            lambda user: user.has_group("base.group_user")
            and not user.has_group("base.group_system")
        )[:1]
        if not cls.regular_user:
            cls.skipTest("The database has no existing internal non-administrator user.")

    def setUp(self):
        super().setUp()
        self.documents = self.env["wd.agent.knowledge.document"].with_user(self.admin)
        self.versions = self.env["wd.agent.knowledge.version"].with_user(self.admin)

    def _document(self, kind="mapping", **values):
        vals = {
            "code": f"test.{uuid.uuid4().hex}",
            "name": "Test Knowledge",
            "kind": kind,
            "active": True,
            "aliases": "",
            "model_hints": "",
        }
        vals.update(values)
        return self.documents.create(vals)

    def _draft(self, document, body, **values):
        vals = {
            "document_id": document.id,
            "markdown_body": body,
            "change_summary": "Test draft",
        }
        vals.update(values)
        return self.versions.create(vals)

    def _assert_current(self, document, version):
        document.invalidate_recordset(["current_published_version_id"])
        version.invalidate_recordset(["state"])
        self.assertEqual(document.current_published_version_id, version)
        self.assertEqual(version.state, "published")
        self.assertEqual(
            document.version_ids.filtered(lambda item: item.state == "published"),
            version,
        )

    def test_document_metadata_kind_and_relations(self):
        mapping_a = self._document(
            name="Mapping A", scope="Contact data", aliases="contact\npartner", model_hints="res.partner",
        )
        mapping_b = self._document(name="Mapping B")
        skill_a = self._document(
            kind="skill", name="Skill A", mapping_ids=[(6, 0, [mapping_a.id, mapping_b.id])],
        )
        skill_b = self._document(kind="skill", name="Skill B", mapping_ids=[(6, 0, [mapping_a.id])])

        self.assertEqual(set(skill_a.mapping_ids.ids), {mapping_a.id, mapping_b.id})
        self.assertEqual(skill_b.mapping_ids.ids, [mapping_a.id])
        self.assertEqual(mapping_a.scope, "Contact data")
        self.assertEqual(mapping_a.aliases.splitlines(), ["contact", "partner"])
        self.assertEqual(mapping_a.model_hints, "res.partner")
        skill_a.write({"mapping_ids": [(4, mapping_a.id)]})
        self.assertEqual(len(skill_a.mapping_ids), 2)

        with self.assertRaises(ValidationError):
            mapping_a.write({"mapping_ids": [(4, mapping_b.id)]})
        with self.assertRaises(UserError):
            mapping_a.write({"kind": "skill"})
        with self.assertRaises(IntegrityError), self.env.cr.savepoint():
            self._document(code=mapping_a.code)

    def test_version_display_name_uses_document_name_and_version_number(self):
        document = self._document(name="Contact Mapping")
        version = self._draft(document, "Contact knowledge")

        self.assertEqual(version.display_name, "Contact Mapping v1")
        self.assertTrue(version.action_publish())
        document.invalidate_recordset(["current_published_version_id"])
        self.assertEqual(
            document.current_published_version_id.display_name,
            "Contact Mapping v1",
        )

        document.write({"name": "Contact Business Mapping"})
        version.invalidate_recordset(["display_name"])
        self.assertEqual(version.display_name, "Contact Business Mapping v1")

    def test_document_exposes_only_current_published_markdown_on_catalog_form(self):
        document = self._document(name="Published Mapping")
        first = self._draft(document, "# Published v1\nOriginal body")
        first.action_publish()
        document.invalidate_recordset(["current_published_markdown"])
        self.assertEqual(document.current_published_markdown, first.markdown_body)

        second = self._draft(document, "# Draft v2\nNot yet published")
        document.invalidate_recordset(["current_published_markdown"])
        self.assertEqual(document.current_published_markdown, first.markdown_body)
        second.action_publish()
        document.invalidate_recordset(["current_published_markdown"])
        self.assertEqual(document.current_published_markdown, second.markdown_body)

        view = self.env.ref("wd_agent.view_wd_agent_knowledge_document_form")
        self.assertIn('page string="Published Markdown"', view.arch_db)
        self.assertIn('name="current_published_markdown"', view.arch_db)
        self.assertIn('readonly="1"', view.arch_db)

    def test_draft_hash_and_deleted_draft_number_reuse(self):
        document = self._document()
        body = "## 中文标题\r\n保留 CRLF\n最后一行\n"
        draft = self._draft(document, body, source_refs_json='{"path":"docs/source.md","revision":"abc123"}')
        self.assertEqual(draft.version_no, 1)
        self.assertEqual(draft.markdown_body, body)
        self.assertEqual(draft.source_refs_json, '{"path": "docs/source.md", "revision": "abc123"}')
        self.assertEqual(draft.content_sha256, hashlib.sha256(body.encode("utf-8")).hexdigest())

        changed = "## 修改\n0\n"
        draft.write({"markdown_body": changed})
        self.assertEqual(draft.content_sha256, hashlib.sha256(changed.encode("utf-8")).hexdigest())
        with self.assertRaises(ValidationError):
            draft.write({"source_refs_json": "not-json"})
        draft.unlink()
        replacement = self._draft(document, "replacement")
        self.assertEqual(replacement.version_no, 1)

        with self.assertRaises(ValidationError):
            self._draft(document, "invalid", version_no=0)

    def test_publish_is_atomic_immutable_and_keeps_published_numbers(self):
        document = self._document()
        first = self._draft(document, "version one")
        self.assertTrue(first.action_publish())
        self._assert_current(document, first)
        first_hash = first.content_sha256
        first_published_at = first.published_at
        first_published_by = first.published_by_id

        second = self._draft(document, "version two")
        self.assertEqual(second.version_no, 2)
        lock_calls = []
        original_lock = WdAgentKnowledgeDocument._lock_for_version_change

        def track_lock(records):
            lock_calls.extend(records.ids)
            return original_lock(records)

        with patch.object(WdAgentKnowledgeDocument, "_lock_for_version_change", new=track_lock):
            second.action_publish()

        self.assertEqual(lock_calls, [document.id])
        self._assert_current(document, second)
        first.invalidate_recordset(["state", "content_sha256", "published_at", "published_by_id"])
        self.assertEqual(first.state, "history")
        self.assertEqual(first.content_sha256, first_hash)
        self.assertEqual(first.published_at, first_published_at)
        self.assertEqual(first.published_by_id, first_published_by)

        for vals in (
            {"markdown_body": "tampered"},
            {"content_sha256": "0" * 64},
            {"source_refs_json": {"path": "tampered"}},
            {"change_summary": "tampered"},
        ):
            with self.assertRaises(UserError):
                second.write(vals)
        with self.assertRaises(AccessError):
            second.write({"state": "draft"})
        with self.assertRaises(UserError):
            first.unlink()

        new_draft = self._draft(document, "version three")
        self.assertEqual(new_draft.version_no, 3)

    def test_publish_rolls_back_state_when_pointer_update_fails(self):
        document = self._document()
        draft = self._draft(document, "must remain draft")

        def fail_pointer(_records, _version):
            raise RuntimeError("injected pointer update failure")

        with self.assertRaisesRegex(RuntimeError, "injected pointer update failure"):
            with self.env.cr.savepoint():
                with patch.object(
                    WdAgentKnowledgeDocument,
                    "_set_current_version_internal",
                    new=fail_pointer,
                ):
                    draft.action_publish()

        self.env.invalidate_all()
        self.assertEqual(draft.state, "draft")
        self.assertFalse(document.current_published_version_id)

    def test_restore_is_atomic_and_preserves_original_content(self):
        document = self._document()
        first = self._draft(document, "first body")
        first.action_publish()
        second = self._draft(document, "second body")
        second.action_publish()
        original_hash = first.content_sha256
        original_body = first.markdown_body

        lock_calls = []
        original_lock = WdAgentKnowledgeDocument._lock_for_version_change

        def track_lock(records):
            lock_calls.extend(records.ids)
            return original_lock(records)

        with patch.object(WdAgentKnowledgeDocument, "_lock_for_version_change", new=track_lock):
            first.action_restore()
        self.assertEqual(lock_calls, [document.id])
        self._assert_current(document, first)
        self.assertEqual(first.markdown_body, original_body)
        self.assertEqual(first.content_sha256, original_hash)
        self.assertEqual(first.last_activated_by_id, self.admin)
        self.assertTrue(first.last_activated_at)
        self.assertEqual(second.state, "history")
        self.assertEqual(len(document.version_ids), 2)

        def fail_pointer(_records, _version):
            raise RuntimeError("injected restore pointer update failure")

        with self.assertRaisesRegex(RuntimeError, "injected restore pointer update failure"):
            with self.env.cr.savepoint():
                with patch.object(
                    WdAgentKnowledgeDocument,
                    "_set_current_version_internal",
                    new=fail_pointer,
                ):
                    second.action_restore()

        self.env.invalidate_all()
        self._assert_current(document, first)
        self.assertEqual(second.state, "history")

    def test_compare_shows_diff_and_rejects_different_documents(self):
        document = self._document()
        left = self._draft(document, "line one\nline old")
        left.action_publish()
        right = self._draft(document, "line one\nline new")
        right.action_publish()
        wizard = self.env["wd.agent.knowledge.compare"].with_user(self.admin).create({
            "left_version_id": left.id,
            "right_version_id": right.id,
        })
        self.assertIn("-line old", wizard.diff_text)
        self.assertIn("+line new", wizard.diff_text)
        self.assertEqual(left.markdown_body, "line one\nline old")
        self.assertEqual(right.markdown_body, "line one\nline new")

        other = self._document()
        other_version = self._draft(other, "separate document")
        with self.assertRaises(ValidationError):
            self.env["wd.agent.knowledge.compare"].with_user(self.admin).create({
                "left_version_id": left.id,
                "right_version_id": other_version.id,
            })

    def test_internal_user_reads_only_active_current_public_versions(self):
        unpublished = self._document(name="Unpublished public draft")
        unpublished_draft = self._draft(unpublished, "not visible until publish")
        active = self._document()
        old = self._draft(active, "old")
        old.action_publish()
        current = self._draft(active, "current")
        current.action_publish()
        inactive = self._document()
        inactive_version = self._draft(inactive, "inactive")
        inactive_version.action_publish()
        inactive.write({"active": False})

        user_documents = self.documents.with_user(self.regular_user)
        user_versions = self.versions.with_user(self.regular_user)
        self.assertEqual(user_documents.search([("id", "=", active.id)]).ids, [active.id])
        self.assertFalse(user_documents.search([("id", "=", unpublished.id)]))
        self.assertFalse(user_versions.search([("id", "=", unpublished_draft.id)]))
        self.assertFalse(user_documents.search([("id", "=", inactive.id)]))
        self.assertEqual(user_versions.search([("document_id", "=", active.id)]).ids, [current.id])
        self.assertFalse(user_versions.search([("id", "in", [old.id, inactive_version.id])]))

        with self.assertRaises(AccessError):
            user_documents.browse(active.id).write({"name": "unauthorized"})
        with self.assertRaises(AccessError):
            old.with_user(self.regular_user).action_restore()
        with self.assertRaises(AccessError):
            user_versions.browse(current.id).write({"markdown_body": "unauthorized"})
        with self.assertRaises(AccessError):
            user_versions.browse(current.id).read(["source_refs_json"])
        with self.assertRaises(AccessError):
            user_documents.browse(active.id).read(["source_path"])

    def test_admin_native_catalog_actions_and_views_are_registered(self):
        action = self.env.ref("wd_agent.action_wd_agent_knowledge_documents")
        self.assertIn(self.env.ref("base.group_system"), action.groups_id)
        document_view = self.env.ref("wd_agent.view_wd_agent_knowledge_document_form")
        version_view = self.env.ref("wd_agent.view_wd_agent_knowledge_version_form")
        compare_view = self.env.ref("wd_agent.view_wd_agent_knowledge_compare_form")
        self.assertEqual(document_view.model, "wd.agent.knowledge.document")
        self.assertEqual(version_view.model, "wd.agent.knowledge.version")
        self.assertEqual(compare_view.model, "wd.agent.knowledge.compare")
        menu = self.env.ref("wd_agent.menu_wd_agent_knowledge_catalog")
        self.assertIn(self.env.ref("base.group_system"), menu.groups_id)
        with self.assertRaises(AccessError):
            self.env["wd.agent.knowledge.document"].with_user(self.regular_user).create({
                "code": f"blocked.{uuid.uuid4().hex}", "name": "blocked", "kind": "mapping",
            })

    def test_runtime_uses_the_current_published_catalog_version(self):
        document = self.documents.search([("code", "=", "mapping.contact")], limit=1)
        self.assertTrue(document)
        runtime = self.env["wd.agent.runtime"]
        thread = self.env["wd.agent.thread"].with_user(self.admin).create({"name": "Catalog runtime test"})
        message = self.env["wd.agent.message"].with_user(self.admin).create({
            "thread_id": thread.id,
            "role": "user",
            "body": "查询联系人",
        })
        before_input, before_manifest, _, before_block = runtime._prepare_user_input_with_manifest(message, [])
        self.assertNotIn(document.current_published_version_id.markdown_body, before_input[0]["content"])
        self.assertIn(document.current_published_version_id.markdown_body, before_block)

        draft = self._draft(document, "Catalog-only change")
        draft.action_publish()
        after_input, after_manifest, _, after_block = runtime._prepare_user_input_with_manifest(message, [])
        self.assertEqual(after_input, before_input)
        self.assertNotIn("Catalog-only change", after_input[0]["content"])
        self.assertNotEqual(before_manifest["knowledge_block_sha256"], after_manifest["knowledge_block_sha256"])
        self.assertIn("Catalog-only change", after_block)

    def test_static_migration_is_exact_idempotent_and_reports_conflicts(self):
        report = self.documents._migrate_static_knowledge()
        self.documents._backfill_legacy_skill_selection_metadata()

        specs = self.documents._static_knowledge_specs()
        self.assertEqual(len(specs), 12)
        expected_codes = {spec["code"] for spec in specs}
        conflict_codes = {item["code"] for item in report["conflicts"]}
        self.assertEqual(
            {item["code"] for item in report["imported"]} | set(report["skipped"]) | conflict_codes,
            expected_codes,
        )
        for spec in specs:
            document = self.documents.search([("code", "=", spec["code"])], limit=1)
            self.assertTrue(document, spec["code"])
            raw_path = Path(spec["source_path"])
            root = _MAPPING_DIR if spec["kind"] == "mapping" else _SKILL_DIR
            body_bytes = (root / raw_path.relative_to(raw_path.parts[0])).read_bytes()
            body = body_bytes.decode("utf-8")
            version = document.current_published_version_id
            self.assertEqual(document.source_path, spec["source_path"])
            if version.markdown_body == body:
                self.assertEqual(version.content_sha256, hashlib.sha256(body_bytes).hexdigest(), spec["code"])
                if spec["kind"] == "mapping":
                    self.assertEqual(document.aliases, "\n".join(spec["aliases"]), spec["code"])
                    self.assertEqual(document.model_hints, "\n".join(spec["model_hints"]), spec["code"])
            else:
                # 模块升级遇到 Catalog 中已维护的不同正文时保留原发布版本，要求 Knowledge Transfer 审核发布。
                self.assertIn(spec["code"], conflict_codes)

        repeated = self.documents._migrate_static_knowledge()
        self.assertFalse(repeated["imported"])
        self.assertEqual({item["code"] for item in repeated["conflicts"]}, conflict_codes)
        self.assertFalse(repeated["metadata_backfilled"])

        contact_mapping = self.documents.search([("code", "=", "mapping.contact")], limit=1)
        contact_mapping.write({"aliases": "", "model_hints": ""})
        repaired = self.documents._migrate_static_knowledge()
        self.assertIn("mapping.contact", repaired["metadata_backfilled"])
        self.assertTrue(contact_mapping.aliases)
        self.assertEqual(contact_mapping.model_hints, "res.partner")

        expected_links = {
            "skill.inbound_order": "mapping.inbound_order",
            "skill.outbound_order": "mapping.outbound_order",
            "skill.project": "mapping.project",
            "skill.stock": "mapping.stock",
        }
        for skill_code, mapping_code in expected_links.items():
            skill = self.documents.search([("code", "=", skill_code)], limit=1)
            mapping = self.documents.search([("code", "=", mapping_code)], limit=1)
            self.assertEqual(skill.mapping_ids, mapping)
            self.assertEqual(skill.aliases, mapping.aliases)
            self.assertEqual(skill.model_hints, mapping.model_hints)

        package_skill = self.documents.search([("code", "=", "skill.package")], limit=1)
        self.assertFalse(package_skill.aliases)
        self.assertFalse(package_skill.model_hints)

        navigation_mapping = self.documents.search([("code", "=", "mapping.navigation_actions")], limit=1)
        self.assertTrue(navigation_mapping)
        self.assertFalse(navigation_mapping.model_hints)
        self.assertFalse(navigation_mapping.mapping_ids)

        conflict_doc = self.documents.search([("code", "=", "mapping.contact")], limit=1)
        draft_action = conflict_doc.action_create_draft()
        conflict_version = self.versions.browse(draft_action["res_id"])
        conflict_version.write({"markdown_body": "local catalog edit"})
        conflict_version.action_publish()
        conflicted = self.documents._migrate_static_knowledge()
        self.assertIn("mapping.contact", [item["code"] for item in conflicted["conflicts"]])
        self.assertEqual(conflict_version.markdown_body, "local catalog edit")

    def test_navigation_actions_mapping_is_standalone_and_content_driven(self):
        self.documents._migrate_static_knowledge()
        mapping = self.documents.search([("code", "=", "mapping.navigation_actions")], limit=1)
        self.assertTrue(mapping)
        self.assertEqual(mapping.kind, "mapping")
        self.assertEqual(mapping.visibility, "public")
        self.assertTrue(mapping.active)
        self.assertFalse(mapping.model_hints)
        self.assertFalse(mapping.mapping_ids)
        self.assertIn("wd_agent_actions", mapping.current_published_version_id.markdown_body)

    def test_post_init_hook_seeds_static_catalog_idempotently(self):
        expected_codes = {spec["code"] for spec in self.documents._static_knowledge_specs()}

        post_init_hook(self.env)
        documents = self.documents.search([("code", "in", list(expected_codes))])
        self.assertEqual(set(documents.mapped("code")), expected_codes)
        self.assertEqual(len(documents), 12)
        self.assertTrue(all(document.current_published_version_id for document in documents))

        versions_before = self.versions.search_count([("document_id", "in", documents.ids)])
        post_init_hook(self.env)
        documents.invalidate_recordset(["current_published_version_id"])
        versions_after = self.versions.search_count([("document_id", "in", documents.ids)])
        self.assertEqual(versions_after, versions_before)
        self.assertEqual(set(documents.mapped("code")), expected_codes)

    def test_legacy_skill_auto_metadata_backfill_is_stable_and_idempotent(self):
        skill = self.documents.search([("code", "=", "skill.inbound_order")], limit=1)
        mapping = self.documents.search([("code", "=", "mapping.inbound_order")], limit=1)
        self.assertTrue(skill and mapping)
        skill.write({"aliases": "administrator alias\n入库", "model_hints": "custom.model"})

        report = self.documents._backfill_legacy_skill_selection_metadata()
        entry = next(item for item in report if item["skill_code"] == skill.code)
        self.assertEqual(entry["mapping_code"], mapping.code)
        self.assertEqual(skill.aliases.splitlines()[:2], ["administrator alias", "入库"])
        self.assertIn("inbound", skill.aliases.splitlines())
        self.assertEqual(skill.model_hints.splitlines()[:2], ["custom.model", "world.depot.inbound.order"])
        self.assertEqual(len({item.casefold() for item in skill.aliases.splitlines()}), len(skill.aliases.splitlines()))

        repeated = self.documents._backfill_legacy_skill_selection_metadata()
        repeated_entry = next(item for item in repeated if item["skill_code"] == skill.code)
        self.assertEqual(repeated_entry["status"], "unchanged")
        self.assertFalse(repeated_entry["added"]["aliases"])
        self.assertFalse(repeated_entry["added"]["model_hints"])

        package_skill = self.documents.search([("code", "=", "skill.package")], limit=1)
        self.assertFalse(package_skill.aliases)
        self.assertFalse(package_skill.model_hints)

    def test_document_row_lock_blocks_another_transaction(self):
        document = self.documents.search([], limit=1)
        if not document:
            self.skipTest("The static knowledge migration must run before this row-lock test.")

        registry = self.env.registry
        user_id = self.admin.id
        document_id = document.id
        database_name, connection_info = sql_db.connection_info_for(registry.db_name)
        test_pool = sql_db.ConnectionPool(maxconn=1)
        second_connection = sql_db.Connection(test_pool, database_name, connection_info)
        try:
            with self.env.cr.savepoint():
                document._lock_for_version_change()
                with second_connection.cursor() as cr:
                    cr.execute("SET LOCAL lock_timeout = '250ms'")
                    env = api.Environment(cr, user_id, {})
                    with self.assertRaises(errors.LockNotAvailable):
                        env["wd.agent.knowledge.document"].browse(document_id)._lock_for_version_change()
                    cr.rollback()
        finally:
            test_pool.close_all()
