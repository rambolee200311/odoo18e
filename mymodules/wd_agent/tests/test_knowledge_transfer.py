import base64
import hashlib
import io
import json
import uuid
import zipfile

from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase
from odoo.tests import tagged

from ..models.knowledge_catalog import _content_hash
from ..models.knowledge_transfer import _object_path


@tagged("cc01")
class TestWdAgentKnowledgeTransfer(TransactionCase):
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
            # 兼容共享测试库中其他已安装模块遗留的废弃列；此 DDL 仅在测试事务内生效。
            cls.env.cr.execute("ALTER TABLE res_partner ALTER COLUMN autopost_bills SET DEFAULT 'ask'")
        cls.admin = cls.env.ref("base.user_admin")
        cls.group_user = cls.env.ref("base.group_user")
        cls.regular_user = cls.env["res.users"].with_user(cls.admin).create({
            "name": "Knowledge Transfer User",
            "login": f"knowledge-transfer-{uuid.uuid4().hex}",
            "groups_id": [(6, 0, [cls.group_user.id])],
        })

    def setUp(self):
        super().setUp()
        self.documents = self.env["wd.agent.knowledge.document"].with_user(self.admin)
        self.versions = self.env["wd.agent.knowledge.version"].with_user(self.admin)
        self.wizards = self.env["wd.agent.knowledge.transfer.wizard"].with_user(self.admin)

    def _publish(self, document, body):
        version = self.versions.create({
            "document_id": document.id,
            "markdown_body": body,
            "change_summary": "Knowledge transfer test",
        })
        version.action_publish()
        return version

    def _package(self, objects, exported_at="2026-12-14 00:00:00"):
        manifest_objects = []
        bodies = {}
        for item in objects:
            body = item["body"]
            manifest_objects.append({
                "kind": item["kind"],
                "code": item["code"],
                "name": item["name"],
                "description": item.get("description", ""),
                "source_version_no": item.get("source_version_no", 1),
                "content_sha256": _content_hash(body),
                "markdown_path": _object_path(item["code"]),
                "active": item.get("active", True),
                "aliases": item.get("aliases", []),
                "model_hints": item.get("model_hints", []),
                "mapping_codes": item.get("mapping_codes", []),
            })
            bodies[_object_path(item["code"])] = body.encode("utf-8")
        manifest = {
            "format": "beesmart-agent-knowledge",
            "schema_version": 1,
            "exported_at": exported_at,
            "objects": manifest_objects,
        }
        return self._archive(manifest, bodies)

    def _archive(self, manifest, bodies):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
            for path, body in bodies.items():
                archive.writestr(path, body)
        return base64.b64encode(buffer.getvalue())

    def _unpack_manifest(self, package):
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(package))) as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            bodies = {name: archive.read(name) for name in archive.namelist() if name != "manifest.json"}
        return manifest, bodies

    def _import_wizard(self, package):
        return self.wizards.create({
            "operation": "import",
            "upload_file": package,
            "upload_filename": "knowledge.zip",
        })

    def _result(self, wizard, code):
        return wizard.result_line_ids.filtered(lambda line: line.code == code)

    def test_export_skill_contains_current_mapping_without_database_ids(self):
        mapping = self.documents.create({
            "code": f"mapping.transfer.{uuid.uuid4().hex}",
            "name": "Transfer Mapping",
            "kind": "mapping",
            "scope": "Mapping description",
            "aliases": "one\ntwo",
            "model_hints": "res.partner",
        })
        mapping_version = self._publish(mapping, "## Mapping\n")
        skill = self.documents.create({
            "code": f"skill.transfer.{uuid.uuid4().hex}",
            "name": "Transfer Skill",
            "kind": "skill",
            "scope": "Skill description",
            "mapping_ids": [(6, 0, mapping.ids)],
        })
        skill_version = self._publish(skill, "## Skill\n")

        action = self.wizards.action_open_export(skill.ids)
        wizard = self.wizards.browse(action["res_id"])
        zip_data = base64.b64decode(wizard.download_file)
        with zipfile.ZipFile(io.BytesIO(zip_data)) as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            self.assertEqual(set(archive.namelist()), {
                "manifest.json", _object_path(skill.code), _object_path(mapping.code),
            })
        by_code = {item["code"]: item for item in manifest["objects"]}
        self.assertEqual(set(by_code), {skill.code, mapping.code})
        self.assertEqual(by_code[skill.code]["mapping_codes"], [mapping.code])
        self.assertEqual(by_code[skill.code]["source_version_no"], skill_version.version_no)
        self.assertEqual(by_code[mapping.code]["source_version_no"], mapping_version.version_no)
        self.assertNotIn("id", json.dumps(manifest))
        self.assertEqual(by_code[mapping.code]["content_sha256"], hashlib.sha256(b"## Mapping\n").hexdigest())

        mapping_only_action = self.wizards.action_open_export(mapping.ids)
        mapping_only = self.wizards.browse(mapping_only_action["res_id"])
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(mapping_only.download_file))) as archive:
            mapping_only_manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        self.assertEqual([item["code"] for item in mapping_only_manifest["objects"]], [mapping.code])

        mixed_action = self.wizards.action_open_export([skill.id, mapping.id])
        mixed = self.wizards.browse(mixed_action["res_id"])
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(mixed.download_file))) as archive:
            mixed_manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        self.assertEqual({item["code"] for item in mixed_manifest["objects"]}, {skill.code, mapping.code})
        self.assertEqual(len(mixed_manifest["objects"]), 2, "A selected Mapping and the same Skill dependency are exported once.")

    def test_import_new_publish_update_idempotency_and_skill_restore(self):
        map_a_code = f"mapping.kei.a.{uuid.uuid4().hex}"
        map_b_code = f"mapping.kei.b.{uuid.uuid4().hex}"
        skill_code = f"skill.kei.{uuid.uuid4().hex}"
        first = self._package([
            {"kind": "mapping", "code": map_a_code, "name": "Mapping A", "description": "A v1", "body": "A1"},
            {"kind": "mapping", "code": map_b_code, "name": "Mapping B", "description": "B v1", "body": "B1"},
            {"kind": "skill", "code": skill_code, "name": "Skill v1", "description": "Desc v1", "body": "Skill1", "mapping_codes": [map_a_code]},
        ])
        wizard = self._import_wizard(first)
        wizard.action_preview()
        self.assertFalse(self.documents.search([("code", "=", skill_code)]), "Preview must not mutate the Catalog")
        wizard.action_import_drafts()
        self.assertEqual(self._result(wizard, skill_code).status, "new")
        skill_doc = self.documents.search([("code", "=", skill_code)])
        self.assertFalse(skill_doc.current_published_version_id)

        staged_identical = self._import_wizard(self._package([
            {"kind": "mapping", "code": map_a_code, "name": "Mapping A", "description": "A v1", "body": "A1", "source_version_no": 73},
            {"kind": "mapping", "code": map_b_code, "name": "Mapping B", "description": "B v1", "body": "B1", "source_version_no": 74},
            {"kind": "skill", "code": skill_code, "name": "Skill v1", "description": "Desc v1", "body": "Skill1", "mapping_codes": [map_a_code], "source_version_no": 75},
        ], exported_at="2031-01-01 00:00:00"))
        staged_identical.action_preview()
        self.assertEqual(self._result(staged_identical, skill_code).status, "draft")
        staged_identical.action_import_drafts()
        self.assertEqual(self._result(staged_identical, skill_code).status, "draft")
        self.assertEqual(skill_doc.version_ids.search_count([("document_id", "=", skill_doc.id)]), 1)

        wizard.action_publish_ready()
        skill_v1 = skill_doc.current_published_version_id
        map_a = self.documents.search([("code", "=", map_a_code)])
        map_b = self.documents.search([("code", "=", map_b_code)])
        self.assertEqual(skill_v1.mapping_ids, map_a)
        self.assertEqual(
            set(json.loads(skill_v1.catalog_snapshot_json)),
            {"name", "scope", "aliases", "model_hints", "active", "mapping_codes", "public_skill_codes"},
        )
        map_b_v1 = map_b.current_published_version_id

        identical = self._import_wizard(self._package([
            {"kind": "mapping", "code": map_a_code, "name": "Mapping A", "description": "A v1", "body": "A1", "source_version_no": 77},
            {"kind": "mapping", "code": map_b_code, "name": "Mapping B", "description": "B v1", "body": "B1", "source_version_no": 91},
            {"kind": "skill", "code": skill_code, "name": "Skill v1", "description": "Desc v1", "body": "Skill1", "mapping_codes": [map_a_code], "source_version_no": 25},
        ], exported_at="2030-01-01 12:00:00"))
        identical.action_preview()
        self.assertEqual(self._result(identical, map_a_code).status, "skip")
        self.assertEqual(self._result(identical, map_b_code).status, "skip")
        self.assertEqual(self._result(identical, skill_code).status, "skip")
        identical.action_import_drafts()
        self.assertEqual(skill_doc.version_ids.search_count([("document_id", "=", skill_doc.id)]), 1)

        second = self._import_wizard(self._package([
            {"kind": "mapping", "code": map_b_code, "name": "Mapping B", "description": "B v2", "body": "B2", "source_version_no": 2},
            {"kind": "skill", "code": skill_code, "name": "Skill v2", "description": "Desc v2", "body": "Skill2", "mapping_codes": [map_b_code], "source_version_no": 2},
        ]))
        second.action_preview()
        self.assertEqual(self._result(second, skill_code).status, "update")
        second.action_import_drafts()
        self.assertEqual(skill_doc.current_published_version_id, skill_v1)
        second.action_publish_ready()
        skill_v2 = skill_doc.current_published_version_id
        self.assertEqual(skill_v2.mapping_ids, map_b)
        self.assertEqual(skill_doc.name, "Skill v2")
        self.assertEqual(map_b.current_published_version_id.markdown_body, "B2")

        skill_v1.action_restore()
        self.assertEqual(skill_doc.current_published_version_id, skill_v1)
        self.assertEqual(skill_doc.name, "Skill v1")
        self.assertEqual(skill_doc.scope, "Desc v1")
        self.assertEqual(skill_doc.mapping_ids, map_a)
        self.assertEqual(map_b.current_published_version_id.markdown_body, "B2")
        self.assertNotEqual(map_b.current_published_version_id, map_b_v1)
        self.assertEqual(map_b_v1.state, "history")

    def test_semantic_equality_includes_metadata_and_references_and_uses_local_version(self):
        map_a_code = f"mapping.kei.meta.a.{uuid.uuid4().hex}"
        map_b_code = f"mapping.kei.meta.b.{uuid.uuid4().hex}"
        skill_code = f"skill.kei.meta.{uuid.uuid4().hex}"
        package = self._package([
            {"kind": "mapping", "code": map_a_code, "name": "Map A", "body": "mapping"},
            {"kind": "mapping", "code": map_b_code, "name": "Map B", "body": "mapping"},
            {
                "kind": "skill", "code": skill_code, "name": "Skill v1", "description": "Description v1",
                "body": "unchanged markdown", "mapping_codes": [map_a_code], "source_version_no": 18,
            },
        ])
        first = self._import_wizard(package)
        first.action_preview()
        first.action_import_drafts()
        first.action_publish_ready()
        skill = self.documents.search([("code", "=", skill_code)])
        version_one = skill.current_published_version_id
        self.assertEqual(version_one.version_no, 1)

        changed_metadata = self._import_wizard(self._package([
            {"kind": "mapping", "code": map_b_code, "name": "Map B", "body": "mapping", "source_version_no": 300},
            {
                "kind": "skill", "code": skill_code, "name": "Skill v2", "description": "Description v2",
                "body": "unchanged markdown", "mapping_codes": [map_b_code], "source_version_no": 999,
            },
        ], exported_at="2035-01-01 00:00:00"))
        changed_metadata.action_preview()
        self.assertEqual(self._result(changed_metadata, skill_code).status, "update")
        changed_metadata.action_import_drafts()
        draft = skill.version_ids.filtered(lambda version: version.state == "draft")
        self.assertEqual(len(draft), 1)
        self.assertEqual(draft.version_no, 2, "The target's local sequence determines version_no.")
        self.assertEqual(draft.based_on_version_id, version_one)
        self.assertEqual(skill.current_published_version_id, version_one)
        self.assertEqual(draft.markdown_body, version_one.markdown_body)
        self.assertEqual(json.loads(draft.catalog_snapshot_json)["name"], "Skill v2")
        self.assertEqual(draft.source_refs_json and json.loads(draft.source_refs_json)["knowledge_package"]["source_version_no"], 999)

    def test_import_does_not_change_private_shares_acl_or_agent_grants(self):
        private_code = f"private.skill.kei.{uuid.uuid4().hex}"
        private_skill = self.documents.create({
            "code": private_code,
            "name": "Existing Private Skill",
            "kind": "skill",
            "visibility": "private",
            "owner_id": self.admin.id,
            "shared_user_ids": [(6, 0, [self.regular_user.id])],
        })
        access_model = self.env["wd.agent.access"].sudo()
        api_registry_model = self.env["wd.agent.api.registry"].sudo()
        agent_access_before = access_model.search([]).read(["model_id", "perm_read", "perm_create", "perm_write", "perm_unlink", "active"])
        api_registry_before = api_registry_model.search([]).read(["api_code", "enabled"])
        access_xmlids = self.env["ir.model.data"].sudo().search([
            ("module", "=", "wd_agent"), ("model", "=", "ir.model.access"),
        ]).mapped("res_id")
        acl_before = self.env["ir.model.access"].sudo().browse(access_xmlids).exists().read([
            "model_id", "group_id", "perm_read", "perm_write", "perm_create", "perm_unlink",
        ])

        package = self._package([
            {"kind": "mapping", "code": f"mapping.kei.protect.{uuid.uuid4().hex}", "name": "Protected Test Mapping", "body": "body"},
        ])
        wizard = self._import_wizard(package)
        wizard.action_preview()
        wizard.action_import_drafts()
        wizard.action_publish_ready()

        private_skill.invalidate_recordset(["owner_id", "shared_user_ids", "visibility"])
        self.assertEqual(private_skill.visibility, "private")
        self.assertEqual(private_skill.owner_id, self.admin)
        self.assertEqual(private_skill.shared_user_ids, self.regular_user)
        self.assertEqual(access_model.search([]).read(["model_id", "perm_read", "perm_create", "perm_write", "perm_unlink", "active"]), agent_access_before)
        self.assertEqual(api_registry_model.search([]).read(["api_code", "enabled"]), api_registry_before)
        self.assertEqual(
            self.env["ir.model.access"].sudo().browse(access_xmlids).exists().read([
                "model_id", "group_id", "perm_read", "perm_write", "perm_create", "perm_unlink",
            ]),
            acl_before,
        )

    def test_corrupt_zip_entry_is_reported_as_validation_error(self):
        package = self._package([
            {"kind": "mapping", "code": f"mapping.kei.crc.{uuid.uuid4().hex}", "name": "CRC Test", "body": "Content to corrupt"},
        ])
        archive_bytes = bytearray(base64.b64decode(package))
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            info = archive.getinfo("manifest.json")
            data_offset = info.header_offset + 30 + len(info.filename.encode("utf-8")) + len(info.extra)
        archive_bytes[data_offset + 2] ^= 0x01
        with self.assertRaises(ValidationError):
            self.wizards._read_package(base64.b64encode(archive_bytes))

    def test_duplicate_zip_member_is_reported_and_unsafe_path_rejected(self):
        package = self._package([
            {"kind": "mapping", "code": f"mapping.kei.duplicate-member.{uuid.uuid4().hex}", "name": "Duplicate Member", "body": "Body"},
        ])
        raw = base64.b64decode(package)
        duplicate = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(raw)) as source, zipfile.ZipFile(duplicate, "w") as target:
            for name in source.namelist():
                target.writestr(name, source.read(name))
            target.writestr("manifest.json", source.read("manifest.json"))
        wizard = self._import_wizard(base64.b64encode(duplicate.getvalue()))
        wizard.action_preview()
        self.assertEqual(wizard.result_line_ids.status, "failed")
        self.assertIn("duplicate", wizard.result_line_ids.message.lower())
        with self.assertRaises(ValidationError):
            self.wizards._safe_archive_path("../outside.md")

    def test_invalid_hash_and_admin_only_actions(self):
        code = f"mapping.kei.invalid.{uuid.uuid4().hex}"
        package = self._package([{"kind": "mapping", "code": code, "name": "Invalid", "body": "Expected"}])
        raw = base64.b64decode(package)
        source = zipfile.ZipFile(io.BytesIO(raw))
        manifest = json.loads(source.read("manifest.json"))
        source.close()
        manifest["objects"][0]["content_sha256"] = "0" * 64
        tampered = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(raw)) as original, zipfile.ZipFile(tampered, "w") as target:
            target.writestr("manifest.json", json.dumps(manifest).encode("utf-8"))
            for name in original.namelist():
                if name != "manifest.json":
                    target.writestr(name, original.read(name))
        wizard = self._import_wizard(base64.b64encode(tampered.getvalue()))
        wizard.action_preview()
        self.assertEqual(self._result(wizard, code).status, "failed")
        self.assertFalse(self.documents.search([("code", "=", code)]))
        with self.assertRaises(AccessError):
            self.env["wd.agent.knowledge.transfer.wizard"].with_user(self.regular_user).create({"operation": "import"})
        with self.assertRaises(AccessError):
            self.env["wd.agent.knowledge.transfer.wizard"].with_user(self.regular_user).action_open_import()
        with self.assertRaises(AccessError):
            self.env["wd.agent.knowledge.transfer.wizard"].with_user(self.regular_user).action_open_export([])

    def test_preview_rejects_unsupported_schema_missing_markdown_duplicate_codes_and_wrong_kind_refs(self):
        mapping_code = f"mapping.kei.invalid-matrix.{uuid.uuid4().hex}"
        valid = self._package([
            {"kind": "mapping", "code": mapping_code, "name": "Valid Mapping", "body": "Mapping body"},
        ])
        manifest, bodies = self._unpack_manifest(valid)

        unsupported = dict(manifest, schema_version=99)
        unsupported_wizard = self._import_wizard(self._archive(unsupported, bodies))
        unsupported_wizard.action_preview()
        self.assertEqual(unsupported_wizard.result_line_ids.status, "failed")
        self.assertIn("schema", unsupported_wizard.result_line_ids.message.lower())

        missing_markdown = self._import_wizard(self._archive(manifest, {}))
        missing_markdown.action_preview()
        self.assertEqual(self._result(missing_markdown, mapping_code).status, "failed")
        self.assertFalse(self.documents.search([("code", "=", mapping_code)]))

        duplicate_manifest = dict(manifest, objects=[manifest["objects"][0], dict(manifest["objects"][0])])
        duplicate_codes = self._import_wizard(self._archive(duplicate_manifest, bodies))
        duplicate_codes.action_preview()
        self.assertEqual(len(self._result(duplicate_codes, mapping_code)), 2)
        self.assertTrue(all(line.status == "failed" for line in self._result(duplicate_codes, mapping_code)))

        dependent_code = f"skill.kei.wrong-ref.{uuid.uuid4().hex}"
        wrong_kind_code = f"skill.kei.not-a-mapping.{uuid.uuid4().hex}"
        wrong_kind_package = self._package([
            {"kind": "skill", "code": wrong_kind_code, "name": "Not a Mapping", "body": "Skill body"},
            {
                "kind": "skill", "code": dependent_code, "name": "Dependent Skill", "body": "Dependent body",
                "mapping_codes": [wrong_kind_code],
            },
        ])
        wrong_kind_wizard = self._import_wizard(wrong_kind_package)
        wrong_kind_wizard.action_preview()
        self.assertEqual(self._result(wrong_kind_wizard, wrong_kind_code).status, "new")
        self.assertEqual(self._result(wrong_kind_wizard, dependent_code).status, "failed")
        self.assertIn("wrong-kind", self._result(wrong_kind_wizard, dependent_code).message.lower())

        unresolved_code = f"skill.kei.missing-ref.{uuid.uuid4().hex}"
        unresolved_wizard = self._import_wizard(self._package([
            {
                "kind": "skill", "code": unresolved_code, "name": "Missing Mapping", "body": "Skill body",
                "mapping_codes": [f"mapping.kei.absent.{uuid.uuid4().hex}"],
            },
        ]))
        unresolved_wizard.action_preview()
        self.assertEqual(self._result(unresolved_wizard, unresolved_code).status, "failed")

    def test_legacy_version_without_snapshot_restores_without_inventing_metadata(self):
        document = self.documents.create({
            "code": f"skill.kei.legacy.{uuid.uuid4().hex}",
            "name": "Original",
            "kind": "skill",
            "scope": "Original description",
        })
        first = self._publish(document, "first")
        second = self._publish(document, "second")
        first._write_lifecycle_internal({"catalog_snapshot_json": "{}"})
        document.write({"name": "Current Name", "scope": "Current description"})
        first.action_restore()
        self.assertEqual(document.name, "Current Name")
        self.assertEqual(document.scope, "Current description")
        self.assertEqual(document.current_published_version_id, first)
        self.assertEqual(second.state, "history")
