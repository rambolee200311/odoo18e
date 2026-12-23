import json
import uuid

from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase
from odoo.tests import tagged

from ..controllers.main import _validate_knowledge_selection


@tagged("cc01")
class TestWdAgentPrivateKnowledge(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = cls.env.ref("base.user_admin")
        cls.internal_group = cls.env.ref("base.group_user")
        cls.test_users = cls.env["res.users"].search([("share", "=", False)], order="id").filtered(
            lambda user: user.has_group("base.group_user") and not user.has_group("base.group_system")
        )[:3]
        if len(cls.test_users) < 3:
            cls.skipTest("Three ordinary internal users are required for Private Skill isolation tests.")

    def _user(self, label):
        return self.test_users[{"A": 0, "B": 1, "C": 2}[label]]

    def _public_document(self, kind, name, body, *, mappings=None, aliases="", code=None):
        code = code or f"test.public.{kind}.{uuid.uuid4().hex}"
        document = self.env["wd.agent.knowledge.document"].with_user(self.admin).create({
            "code": code,
            "name": name,
            "kind": kind,
            "visibility": "public",
            "aliases": aliases,
            "mapping_ids": [(6, 0, (mappings or self.env["wd.agent.knowledge.document"]).ids)],
        })
        version = self.env["wd.agent.knowledge.version"].with_user(self.admin).create({
            "document_id": document.id,
            "markdown_body": body,
            "change_summary": "Private Skill component fixture",
        })
        version.action_publish()
        return document

    def _private_skill(self, owner, *, name="My CMR", references=None, mappings=None):
        return self.env["wd.agent.knowledge.document"].with_user(owner).create({
            "name": name,
            "kind": "skill",
            "visibility": "private",
            "owner_id": owner.id,
            "active": True,
            "aliases": "private CMR test task",
            "mapping_ids": [(6, 0, (mappings or self.env["wd.agent.knowledge.document"]).ids)],
            "public_skill_ids": [(6, 0, (references or self.env["wd.agent.knowledge.document"]).ids)],
        })

    def _publish_private(self, owner, document, body):
        draft_action = document.with_user(owner).action_create_draft()
        version = self.env["wd.agent.knowledge.version"].with_user(owner).browse(draft_action["res_id"])
        version.write({"markdown_body": body, "change_summary": "CMR task instructions"})
        version.action_publish()
        return version

    def _message(self, user, selected, *, mode="manual", body="unmatched task"):
        thread = self.env["wd.agent.thread"].with_user(user).create({"name": "Private Skill test"})
        return self.env["wd.agent.message"].with_user(user).create({
            "thread_id": thread.id,
            "role": "user",
            "body": body,
            "knowledge_mode": mode,
            "knowledge_selection_ids": [(6, 0, selected.ids)],
            "context_snapshot": json.dumps({}, ensure_ascii=False),
        })

    def test_private_skill_create_publish_share_and_record_rules(self):
        owner, shared, other = (self._user(name) for name in ("A", "B", "C"))
        mapping = self._public_document("mapping", "Public map", "mapping body")
        public_skill = self._public_document("skill", "Public skill", "public body", mappings=mapping)
        private = self._private_skill(owner, references=public_skill, mappings=mapping)
        version = self._publish_private(owner, private, "private body v1")

        owner_doc = self.env["wd.agent.knowledge.document"].with_user(owner).browse(private.id)
        self.assertEqual(owner_doc.owner_id, owner)
        self.assertEqual(owner_doc.current_published_version_id, version)
        self.assertEqual(version.mapping_ids, mapping)
        self.assertEqual(version.public_skill_ids, public_skill)
        self.assertTrue(version.associations_snapshotted)

        # Private Skill Owner 无权读取仅管理员可读的 source_refs_json 字段。
        # 复制该受保护元数据时，创建下一版 Draft 不应失败。
        owner_draft_action = self.env["wd.agent.knowledge.document"].with_user(owner).browse(
            private.id,
        ).action_create_draft()
        owner_draft = self.env["wd.agent.knowledge.version"].with_user(owner).browse(
            owner_draft_action["res_id"],
        )
        self.assertEqual(owner_draft.state, "draft")
        self.assertEqual(owner_draft.markdown_body, "private body v1")
        self.assertEqual(owner_draft.with_user(self.admin).source_refs_json, "{}")
        owner_draft.unlink()

        for outsider in (shared, other):
            self.assertFalse(self.env["wd.agent.knowledge.document"].with_user(outsider).search_count([("id", "=", private.id)]))
            self.assertFalse(self.env["wd.agent.knowledge.version"].with_user(outsider).search_count([("id", "=", version.id)]))
            ids, diagnostics = _validate_knowledge_selection(self.env(user=outsider), [private.id])
            self.assertFalse(ids)
            self.assertEqual(diagnostics[0]["type"], "manual_selection_unavailable")

        owner_doc.write({"shared_user_ids": [(4, shared.id)]})
        shared_doc = self.env["wd.agent.knowledge.document"].with_user(shared).browse(private.id)
        self.assertEqual(shared_doc.name, "My CMR")
        self.assertEqual(shared_doc.current_published_version_id.id, version.id)
        self.assertEqual(self.env["wd.agent.knowledge.version"].with_user(shared).browse(version.id).markdown_body, "private body v1")
        with self.assertRaises(AccessError):
            shared_doc.write({"name": "Shared user changed it"})
        with self.assertRaises(AccessError):
            shared_doc.action_create_draft()
        with self.assertRaises(AccessError):
            self.env["wd.agent.knowledge.version"].with_user(shared).create({
                "document_id": private.id,
                "markdown_body": "unauthorized draft",
            })

        owner_doc.write({"active": False})
        self.assertTrue(owner_doc.exists(), "Owner must retain access to re-enable an inactive Private Skill.")
        self.assertFalse(self.env["wd.agent.knowledge.document"].with_user(shared).search_count([("id", "=", private.id)]))
        owner_doc.write({"active": True})

        owner_doc.write({"shared_user_ids": [(3, shared.id)]})
        self.assertFalse(self.env["wd.agent.knowledge.document"].with_user(shared).search_count([("id", "=", private.id)]))
        self.assertTrue(self.env["wd.agent.knowledge.version"].with_user(owner).search_count([("document_id", "=", private.id)]))

    def test_all_selection_modes_respect_private_visibility_and_preserve_public_skill_discovery(self):
        owner, shared, other = (self._user(name) for name in ("A", "B", "C"))
        mapping = self._public_document("mapping", "CMR Public Mapping", "public mapping body")
        public_skill = self._public_document(
            "skill", "CMR Public Skill", "public skill body", mappings=mapping,
            aliases="CMR",
        )
        private = self._private_skill(owner, references=public_skill, mappings=mapping)
        private.write({"aliases": "CMR"})
        self._publish_private(owner, private, "private CMR body")

        # 伪造或手工填写的 ID 必须经过与界面相同的当前用户 Record Rule 查询。
        allowed_ids, diagnostics = _validate_knowledge_selection(self.env(user=other), [private.id])
        self.assertFalse(allowed_ids)
        self.assertEqual(diagnostics[0]["type"], "manual_selection_unavailable")

        def resolve(user, mode, selected=None):
            message = self._message(
                user, selected or self.env["wd.agent.knowledge.document"],
                mode=mode, body="Please prepare the CMR task.",
            )
            result, _warnings = self.env["wd.agent.runtime"].with_user(user)._resolve_knowledge_documents(message)
            return {item["document"].id for item in result}

        for outsider in (shared, other):
            for mode in ("auto", "manual", "auto_plus_manual", "all"):
                ids = resolve(outsider, mode)
                self.assertNotIn(private.id, ids, f"{mode} leaked an unshared Private Skill")
                if mode in ("auto", "auto_plus_manual", "all"):
                    self.assertIn(public_skill.id, ids, f"{mode} stopped discovering public Skills")

        for mode in ("auto", "manual", "auto_plus_manual", "all"):
            selected = private if mode in ("manual", "auto_plus_manual") else None
            ids = resolve(owner, mode, selected)
            self.assertIn(private.id, ids, f"owner lost their Private Skill in {mode}")
            self.assertIn(public_skill.id, ids)
            self.assertIn(mapping.id, ids)

        private.with_user(owner).write({"shared_user_ids": [(4, shared.id)]})
        for mode in ("auto", "manual", "auto_plus_manual", "all"):
            selected = private if mode in ("manual", "auto_plus_manual") else None
            ids = resolve(shared, mode, selected)
            self.assertIn(private.id, ids, f"authorized user could not use shared Skill in {mode}")
            self.assertIn(public_skill.id, ids)
            self.assertIn(mapping.id, ids)

        private.with_user(owner).write({"shared_user_ids": [(3, shared.id)]})
        for mode in ("auto", "manual", "auto_plus_manual", "all"):
            self.assertNotIn(private.id, resolve(shared, mode), f"revoked user retained Private Skill in {mode}")

    def test_manual_and_all_load_one_level_references_and_mapping_snapshots_once(self):
        owner = self._user("A")
        shared = self._user("B")
        direct_mapping = self._public_document("mapping", "Direct map", "direct mapping body")
        common_mapping = self._public_document("mapping", "Common map", "common mapping body")
        outbound = self._public_document("skill", "Outbound Order Skill", "outbound body", mappings=common_mapping)
        stock = self._public_document("skill", "Stock Skill", "stock body", mappings=common_mapping)
        private = self._private_skill(owner, references=outbound | stock, mappings=direct_mapping | common_mapping)
        self._publish_private(owner, private, "private task body")

        message = self._message(owner, private)
        runtime = self.env["wd.agent.runtime"].with_user(owner)
        selected, warnings = runtime._resolve_knowledge_documents(message)
        by_id = {item["document"].id: item for item in selected}
        self.assertEqual(set(by_id), {private.id, outbound.id, stock.id, direct_mapping.id, common_mapping.id})
        self.assertFalse(warnings)
        self.assertEqual(len([item for item in selected if item["document"].id == common_mapping.id]), 1)
        self.assertIn({"source": "skill_reference", "reason": f"referenced by {private.code}"}, by_id[outbound.id]["sources"])
        self.assertIn({"source": "skill_reference", "reason": f"referenced by {private.code}"}, by_id[stock.id]["sources"])

        _, manifest, _, knowledge_block = runtime._prepare_user_input_with_manifest(message, [])
        manifest_by_id = {item["document_id"]: item for item in manifest["documents"]}
        self.assertEqual(set(manifest_by_id), set(by_id))
        self.assertEqual(manifest_by_id[private.id]["visibility"], "private")
        self.assertEqual(manifest_by_id[private.id]["owner_id"], owner.id)
        self.assertTrue(manifest_by_id[private.id]["associations_snapshotted"])
        self.assertTrue(all(item["content_sha256"] for item in manifest["documents"]))
        self.assertIn("private task body", knowledge_block)

        all_message = self._message(owner, self.env["wd.agent.knowledge.document"], mode="all")
        all_selected, all_warnings = runtime._resolve_knowledge_documents(all_message)
        self.assertIn(private.id, {item["document"].id for item in all_selected})
        self.assertFalse(all_warnings)

        shared_doc = self.env["wd.agent.knowledge.document"].with_user(owner).browse(private.id)
        shared_doc.write({"shared_user_ids": [(4, shared.id)]})
        shared_message = self._message(shared, shared_doc)
        shared_selected, shared_warnings = self.env["wd.agent.runtime"].with_user(shared)._resolve_knowledge_documents(shared_message)
        self.assertEqual({item["document"].id for item in shared_selected}, set(by_id))
        self.assertFalse(shared_warnings)

    def test_public_skill_new_version_is_used_without_republishing_private_skill(self):
        owner = self._user("A")
        mapping_v1 = self._public_document("mapping", "Map v1", "mapping version 1")
        mapping_v2 = self._public_document("mapping", "Map v2", "mapping version 2")
        public_skill = self._public_document("skill", "Referenced Skill", "public v1", mappings=mapping_v1)
        private = self._private_skill(owner, references=public_skill)
        private_version = self._publish_private(owner, private, "private body")
        message = self._message(owner, private)
        runtime = self.env["wd.agent.runtime"].with_user(owner)
        _, old_manifest, _, _ = runtime._prepare_user_input_with_manifest(message, [])
        old_manifest_json = message.knowledge_manifest_json

        public_draft_action = public_skill.action_create_draft()
        public_v2 = self.env["wd.agent.knowledge.version"].with_user(self.admin).browse(public_draft_action["res_id"])
        public_v2.write({"markdown_body": "public v2"})
        public_skill.write({"mapping_ids": [(6, 0, mapping_v2.ids)]})
        public_v2.action_publish()

        _, new_manifest, _, knowledge_block = runtime._prepare_user_input_with_manifest(message, [])
        new_public = next(item for item in new_manifest["documents"] if item["document_id"] == public_skill.id)
        self.assertEqual(new_public["version_id"], public_v2.id)
        self.assertNotEqual(old_manifest["manifest_sha256"], new_manifest["manifest_sha256"])
        self.assertEqual(json.loads(old_manifest_json), old_manifest)
        self.assertEqual(private.current_published_version_id, private_version)
        self.assertIn("public v2", knowledge_block)
        self.assertNotIn("public v1", knowledge_block)
        self.assertIn(mapping_v2.id, [item["document_id"] for item in new_manifest["documents"]])

    def test_inactive_referenced_public_skill_is_not_loaded_and_warned(self):
        owner = self._user("A")
        mapping = self._public_document("mapping", "Inactive source mapping", "inactive map body")
        public_skill = self._public_document(
            "skill", "Inactive referenced skill", "inactive public body", mappings=mapping,
        )
        private = self._private_skill(owner, references=public_skill)
        self._publish_private(owner, private, "private body referencing a public skill")
        public_skill.with_user(self.admin).write({"active": False})

        message = self._message(owner, private)
        selected, warnings = self.env["wd.agent.runtime"].with_user(owner)._resolve_knowledge_documents(message)
        selected_ids = {item["document"].id for item in selected}

        self.assertIn(private.id, selected_ids)
        self.assertNotIn(public_skill.id, selected_ids)
        self.assertNotIn(mapping.id, selected_ids)
        self.assertIn({
            "type": "referenced_public_skill_unavailable",
            "skill_code": private.code,
            "referenced_skill_code": public_skill.code,
        }, warnings)

    def test_multiple_private_skills_share_one_public_reference_and_deduplicate_mapping(self):
        owner_a, owner_b = self._user("A"), self._user("B")
        mapping = self._public_document("mapping", "Shared public mapping", "shared mapping body")
        public_skill = self._public_document(
            "skill", "Shared public skill", "shared public skill body", mappings=mapping,
        )
        skill_a = self._private_skill(owner_a, references=public_skill, mappings=mapping)
        skill_b = self._private_skill(owner_b, references=public_skill, mappings=mapping)
        self._publish_private(owner_a, skill_a, "Private A body")
        self._publish_private(owner_b, skill_b, "Private B body")
        skill_a.with_user(owner_a).write({"shared_user_ids": [(4, owner_b.id)]})

        selected_skills = self.env["wd.agent.knowledge.document"].browse([skill_a.id, skill_b.id])
        message = self._message(owner_b, selected_skills)
        selected, warnings = self.env["wd.agent.runtime"].with_user(owner_b)._resolve_knowledge_documents(message)
        by_id = {item["document"].id: item for item in selected}

        self.assertFalse(warnings)
        self.assertEqual(len(selected), len(by_id), "Each resolved document must be injected once.")
        self.assertIn(skill_a.id, by_id)
        self.assertIn(skill_b.id, by_id)
        self.assertIn(public_skill.id, by_id)
        self.assertEqual(sum(item["document"].id == public_skill.id for item in selected), 1)
        self.assertEqual(sum(item["document"].id == mapping.id for item in selected), 1)
        self.assertEqual(
            {source["reason"] for source in by_id[public_skill.id]["sources"]},
            {f"referenced by {skill_a.code}", f"referenced by {skill_b.code}"},
        )
        self.assertTrue(any(source["reason"] == f"associated by {skill_a.code}" for source in by_id[mapping.id]["sources"]))
        self.assertTrue(any(source["reason"] == f"associated by {skill_b.code}" for source in by_id[mapping.id]["sources"]))

    def test_same_name_private_skills_are_isolated_and_display_labels_are_distinct(self):
        owner_a, owner_b, owner_c = (self._user(label) for label in ("A", "B", "C"))
        skill_a = self._private_skill(owner_a)
        version_a = self._publish_private(owner_a, skill_a, "A body")
        skill_a.with_user(owner_a).write({"shared_user_ids": [(4, owner_b.id)]})
        skill_b = self._private_skill(owner_b)
        version_b = self._publish_private(owner_b, skill_b, "B body")
        skill_b.with_user(owner_b).write({"shared_user_ids": [(4, owner_c.id)]})

        self.assertNotEqual(skill_a.id, skill_b.id)
        self.assertNotEqual(version_a.id, version_b.id)
        self.assertEqual(version_a.markdown_body, "A body")
        self.assertEqual(version_b.markdown_body, "B body")
        self.assertEqual(skill_a.with_user(owner_a).shared_user_ids, owner_b)
        self.assertEqual(skill_b.with_user(owner_b).shared_user_ids, owner_c)
        self.assertFalse(self.env["wd.agent.knowledge.document"].with_user(owner_c).search_count([
            ("id", "=", skill_a.id),
        ]))
        self.assertTrue(self.env["wd.agent.knowledge.document"].with_user(owner_c).search_count([
            ("id", "=", skill_b.id),
        ]))
        visible = self.env["wd.agent.knowledge.document"].with_user(owner_b).search([
            ("kind", "=", "skill"), ("name", "=", "My CMR"),
        ])
        self.assertEqual(set(visible.ids), {skill_a.id, skill_b.id})
        labels = {doc.id: doc.display_name for doc in visible}
        self.assertNotEqual(labels[skill_a.id], labels[skill_b.id])
        self.assertIn("Shared by", labels[skill_a.id])
        self.assertIn("Private", labels[skill_b.id])

    def test_private_knowledge_injection_is_revoked_on_next_run_without_deleting_history(self):
        owner, shared = self._user("A"), self._user("B")
        private = self._private_skill(owner)
        version = self._publish_private(owner, private, "secret CMR preference")
        private.with_user(owner).write({"shared_user_ids": [(4, shared.id)]})
        message = self._message(shared, private)
        runtime = self.env["wd.agent.runtime"].with_user(shared)
        first_selected, _ = runtime._resolve_knowledge_documents(message)
        self.assertIn(private.id, {item["document"].id for item in first_selected})

        private.with_user(owner).write({"shared_user_ids": [(3, shared.id)]})
        message.invalidate_recordset(["knowledge_selection_ids"])
        selected, _warnings = runtime._resolve_knowledge_documents(message)
        self.assertNotIn(private.id, {item["document"].id for item in selected})
        ids, _diagnostics = _validate_knowledge_selection(self.env(user=shared), [private.id])
        self.assertFalse(ids)
        self.assertTrue(version.exists(), "Revoking access must not delete the owner's published history.")

    def test_private_skill_constraints_reject_mapping_owner_and_reference_misuse(self):
        owner = self._user("A")
        with self.assertRaises(AccessError):
            self.env["wd.agent.knowledge.document"].with_user(owner).create({
                "name": "Private Mapping", "kind": "mapping", "visibility": "private", "owner_id": owner.id,
            })
        with self.assertRaises(AccessError):
            self.env["wd.agent.knowledge.document"].with_user(owner).create({
                "name": "Forged owner", "kind": "skill", "visibility": "private", "owner_id": self.admin.id,
            })

