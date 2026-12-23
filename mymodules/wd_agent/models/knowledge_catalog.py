import difflib
import hashlib
import json
import logging
import uuid
from pathlib import Path

from odoo import api, fields, models
from odoo.exceptions import AccessError, MissingError, UserError, ValidationError

from .agent_runtime import (
    _BUSINESS_MAPPING_RULES,
    _BUSINESS_SKILL_FILES,
    _MAPPING_DIR,
    _SKILL_DIR,
)

_logger = logging.getLogger(__name__)
_SKILL_FILES = (
    "inbound_order/SKILL.md",
    "outbound_order/SKILL.md",
    "package/SKILL.md",
    "project/SKILL.md",
    "stock/SKILL.md",
)
_LEGACY_SKILL_METADATA_PAIRS = (
    ("skill.inbound_order", "mapping.inbound_order"),
    ("skill.outbound_order", "mapping.outbound_order"),
    ("skill.project", "mapping.project"),
    ("skill.stock", "mapping.stock"),
)


def _content_hash(content):
    return hashlib.sha256((content or "").encode("utf-8")).hexdigest()


def _is_knowledge_admin(env):
    return env["wd.agent.access"]._has_agent_capability("knowledge.manage")


class WdAgentKnowledgeDocument(models.Model):
    _name = "wd.agent.knowledge.document"
    _description = "BeeSmart Agent Knowledge Document"
    _order = "kind, code"

    code = fields.Char(required=True, index=True, copy=False)
    name = fields.Char(required=True, translate=False)
    kind = fields.Selection(
        [("mapping", "Business Mapping"), ("skill", "Business Skill")],
        required=True,
        index=True,
        copy=False,
    )
    visibility = fields.Selection(
        [("public", "Public"), ("private", "Private")],
        required=True,
        default="public",
        index=True,
        copy=False,
    )
    owner_id = fields.Many2one("res.users", string="Owner", index=True, copy=False, ondelete="restrict")
    shared_user_ids = fields.Many2many(
        "res.users",
        "wd_agent_knowledge_document_shared_user_rel",
        "document_id",
        "user_id",
        string="Shared With",
        copy=False,
    )
    active = fields.Boolean(default=True, index=True)
    scope = fields.Text()
    aliases = fields.Text(help="One alias per line.")
    model_hints = fields.Text(help="One Odoo model name per line.")
    source_path = fields.Char(groups="base.group_system", copy=False)
    current_published_version_id = fields.Many2one(
        "wd.agent.knowledge.version",
        string="Current Published Version",
        readonly=True,
        copy=False,
        ondelete="restrict",
    )
    current_published_markdown = fields.Text(
        string="Current Published Markdown",
        related="current_published_version_id.markdown_body",
        readonly=True,
    )
    version_ids = fields.One2many("wd.agent.knowledge.version", "document_id", copy=False)
    mapping_ids = fields.Many2many(
        "wd.agent.knowledge.document",
        "wd_agent_knowledge_skill_mapping_rel",
        "skill_id",
        "mapping_id",
        string="Related Business Mappings",
        domain=[("kind", "=", "mapping")],
        copy=True,
    )
    public_skill_ids = fields.Many2many(
        "wd.agent.knowledge.document",
        "wd_agent_knowledge_private_public_skill_rel",
        "private_skill_id",
        "public_skill_id",
        string="Referenced Public Skills",
        domain=[("kind", "=", "skill"), ("visibility", "=", "public")],
        copy=True,
    )

    _sql_constraints = [
        ("knowledge_document_code_unique", "unique(code)", "Knowledge document codes must be unique."),
        ("knowledge_document_code_not_empty", "CHECK (length(trim(code)) > 0)", "A knowledge document code is required."),
    ]

    @api.model
    def public_skill_generation_options(self):
        """Expose only the UI choices; every generation request rechecks access server-side."""
        can_manage = _is_knowledge_admin(self.env)
        skills = []
        if can_manage:
            skills = self.with_context(active_test=False).search([
                ("kind", "=", "skill"), ("visibility", "=", "public"),
                ("current_published_version_id", "!=", False),
            ], order="name, code").read(["id", "code", "name", "active"])
        return {"can_manage_public": can_manage, "public_skills": skills}

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("current_published_version_id"):
                raise AccessError("A current knowledge version can only be selected by publishing or restoring a version.")
            if not _is_knowledge_admin(self.env):
                if vals.get("kind", "skill") != "skill":
                    raise AccessError("Only administrators can create public Business Mappings.")
                if vals.get("visibility", "private") != "private":
                    raise AccessError("Ordinary users can only create Private Skills.")
                if vals.get("owner_id") not in (None, False, self.env.uid):
                    raise AccessError("A Private Skill owner must be the current user.")
                if vals.get("code"):
                    raise AccessError("Private Skill codes are assigned by the system.")
                vals.update({
                    "code": f"private.skill.{self.env.uid}.{uuid.uuid4().hex}",
                    "kind": "skill",
                    "visibility": "private",
                    "owner_id": self.env.uid,
                    "source_path": False,
                })
        records = super().create(vals_list)
        records._check_private_knowledge_relations()
        return records

    def write(self, vals):
        if "current_published_version_id" in vals:
            raise AccessError("A current knowledge version can only be selected by publishing or restoring a version.")
        if "code" in vals or "kind" in vals:
            raise UserError("A knowledge document code and kind are stable after creation.")
        if not _is_knowledge_admin(self.env):
            forbidden = {"visibility", "owner_id", "source_path"}
            if forbidden.intersection(vals):
                raise AccessError("Private Skill visibility, ownership and source metadata cannot be changed.")
            for document in self:
                if not document._is_private_owner():
                    raise AccessError("Only the owner can maintain a Private Skill.")
                if document.kind != "skill" or document.visibility != "private":
                    raise AccessError("Only Private Skills can be maintained by ordinary users.")
        result = super().write(vals)
        self._check_private_knowledge_relations()
        return result

    def unlink(self):
        if not _is_knowledge_admin(self.env):
            if any(not record._is_private_owner() or record.visibility != "private" for record in self):
                raise AccessError("Only the owner can delete a Private Skill.")
        if any(record.version_ids for record in self):
            raise UserError("A knowledge document with version history cannot be deleted. Disable it instead.")
        return super().unlink()

    def _is_private_owner(self):
        self.ensure_one()
        return self.visibility == "private" and self.owner_id.id == self.env.uid

    def _check_can_manage(self):
        if _is_knowledge_admin(self.env):
            return
        if any(not record._is_private_owner() for record in self):
            raise AccessError("Only administrators or the Private Skill owner can manage this knowledge document.")

    def _check_admin(self):
    # 为兼容现有 Catalog 调用方，保留此内部兼容名称。
        return self._check_can_manage()

    @api.depends("name", "visibility", "owner_id", "owner_id.name")
    def _compute_display_name(self):
        for document in self:
            name = document.name or document.code
            if document.visibility == "private":
                if document.owner_id.id == self.env.uid:
                    document.display_name = f"{name} (Private)"
                else:
                    document.display_name = f"{name} (Shared by {document.owner_id.name or 'another user'})"
            else:
                document.display_name = name

    @api.constrains("kind", "visibility", "owner_id", "shared_user_ids", "mapping_ids", "public_skill_ids")
    def _check_private_knowledge_relations(self):
        for document in self:
            if document.visibility == "private":
                if document.kind != "skill" or not document.owner_id or document.owner_id.share:
                    raise ValidationError("A Private Skill requires an internal-user owner.")
            elif document.owner_id or document.shared_user_ids or document.public_skill_ids:
                raise ValidationError("Only Private Skills can have an owner, shared users or Public Skill references.")
            if document.kind != "skill" and (document.mapping_ids or document.public_skill_ids):
                raise ValidationError("Only a Business Skill can be linked to Business Mappings.")
            if document.mapping_ids.filtered(lambda item: item.kind != "mapping"):
                raise ValidationError("A Business Skill can only be linked to Business Mappings.")
            if document.mapping_ids.filtered(lambda item: item.visibility != "public"):
                raise ValidationError("Skills can only link to public Business Mappings.")
            if document.kind != "skill" and document.visibility != "public":
                raise ValidationError("Business Mappings must remain public.")
            if document.public_skill_ids.filtered(
                lambda item: item.kind != "skill" or item.visibility != "public"
            ):
                raise ValidationError("A Private Skill can only reference Public Skills.")
            if document.shared_user_ids.filtered(
                lambda user: user.share or not user.has_group("base.group_user") or user == document.owner_id
            ):
                raise ValidationError("Private Skills can only be shared with other internal users.")

    def _lock_for_version_change(self):
        self.ensure_one()
        self.flush_recordset(["current_published_version_id"])
        self.env.cr.execute(
            f"SELECT id FROM {self._table} WHERE id = %s FOR UPDATE",
            (self.id,),
        )
        if not self.env.cr.fetchone():
            raise MissingError("The knowledge document no longer exists.")
        self.invalidate_recordset(["current_published_version_id"])

    def _set_current_version_internal(self, version):
        self.ensure_one()
        if version and version.document_id != self:
            raise ValidationError("The selected version belongs to a different knowledge document.")
        return super(WdAgentKnowledgeDocument, self).write({
            "current_published_version_id": version.id if version else False,
        })

    def _next_version_number(self):
        self.ensure_one()
        numbers = set(self.env["wd.agent.knowledge.version"].search([
            ("document_id", "=", self.id),
        ]).mapped("version_no"))
        number = 1
        while number in numbers:
            number += 1
        return number

    def action_create_draft(self):
        self.ensure_one()
        self._check_admin()
        current = self.current_published_version_id
        source_refs_json = "{}"
        if current and _is_knowledge_admin(self.env):
            source_refs_json = current.source_refs_json or "{}"
        draft = self.env["wd.agent.knowledge.version"].create({
            "document_id": self.id,
            "version_no": self._next_version_number(),
            "state": "draft",
            "markdown_body": current.markdown_body if current else "",
            "source_refs_json": source_refs_json,
            "change_summary": "",
            "based_on_version_id": current.id if current else False,
        })
        # 公共 Skill 元数据与正文版本一起暂存。编辑 Draft 不得提前改变
        # Auto 发现所使用的当前元数据；只有管理员发布后才切换。
        if self.kind == "skill" and self.visibility == "public":
            snapshot = self.env["wd.agent.knowledge.version"]._catalog_snapshot_for_document(self)
            draft.write({
                "catalog_snapshot_json": snapshot,
                "mapping_ids": [(6, 0, self.mapping_ids.ids)],
                "associations_snapshotted": True,
            })
        return {
            "type": "ir.actions.act_window",
            "name": "Knowledge Draft",
            "res_model": "wd.agent.knowledge.version",
            "view_mode": "form",
            "res_id": draft.id,
            "target": "current",
        }

    @api.model
    def _create_generated_public_skill_draft(
        self, generated, *, document_id=None, expected_current_version_id=None,
    ):
        """Create a public Skill Draft; only an administrator can persist it."""
        self.env["wd.agent.access"]._check_agent_capability_fresh(
            "knowledge.manage", user_id=self.env.uid,
        )
        if not isinstance(generated, dict):
            raise ValidationError("Generated Public Skill data must be an object.")
        required_text = ("name", "description", "markdown_content")
        if any(not isinstance(generated.get(key), str) or not generated[key].strip() for key in required_text):
            raise ValidationError("Generated Public Skill data is missing a required text field.")
        aliases = generated.get("aliases")
        mapping_codes = generated.get("mapping_codes")
        if (not isinstance(aliases, list)
                or any(not isinstance(value, str) or not value.strip() for value in aliases)):
            raise ValidationError("Generated Public Skill aliases must be a list of non-empty strings.")
        if (not isinstance(mapping_codes, list)
                or any(not isinstance(value, str) or not value.strip() for value in mapping_codes)):
            raise ValidationError("Generated Public Skill Mapping references must be a list of codes.")

        requested_codes = list(dict.fromkeys(value.strip() for value in mapping_codes))
        mappings = self.search([
            ("code", "in", requested_codes),
            ("active", "=", True),
            ("visibility", "=", "public"),
            ("current_published_version_id", "!=", False),
            ("kind", "=", "mapping"),
        ]) if requested_codes else self.browse()
        mapping_by_code = {mapping.code: mapping for mapping in mappings}
        unresolved = [code for code in requested_codes if code not in mapping_by_code]

        document = self.browse()
        if document_id:
            document = self.browse(document_id).exists()
            if (not document or document.kind != "skill" or document.visibility != "public"
                    or not document.current_published_version_id):
                raise ValidationError("Regeneration requires an existing published Public Skill.")
            document._check_can_manage()
            if (expected_current_version_id
                    and document.current_published_version_id.id != expected_current_version_id):
                raise ValidationError("The Public Skill changed during analysis. Re-run regeneration from its current version.")
            draft_action = document.action_create_draft()
            version = self.env["wd.agent.knowledge.version"].browse(draft_action["res_id"])
            proposed_mappings = mappings
            snapshot = json.loads(version.catalog_snapshot_json or "{}")
            snapshot.update({
                "name": generated["name"].strip(),
                "scope": generated["description"].strip(),
                "aliases": "\n".join(dict.fromkeys(value.strip() for value in aliases)),
                "mapping_codes": sorted(proposed_mappings.mapped("code")),
            })
            version.write({
                "markdown_body": generated["markdown_content"],
                "change_summary": "AI-generated maintenance draft; review before publishing.",
                "mapping_ids": [(6, 0, proposed_mappings.ids)],
                "associations_snapshotted": True,
                "catalog_snapshot_json": json.dumps(snapshot, ensure_ascii=False, sort_keys=True),
            })
        else:
            code = f"skill.public.{uuid.uuid4().hex}"
            document = self.create({
                "code": code,
                "name": generated["name"].strip(),
                "scope": generated["description"].strip(),
                "kind": "skill",
                "visibility": "public",
                "aliases": "\n".join(dict.fromkeys(value.strip() for value in aliases)),
                "mapping_ids": [(6, 0, mappings.ids)],
            })
            draft_action = document.action_create_draft()
            version = self.env["wd.agent.knowledge.version"].browse(draft_action["res_id"])
            version.write({
                "markdown_body": generated["markdown_content"],
                "change_summary": "AI-generated Public Skill draft; review before publishing.",
            })
        return document, version, {"mapping_codes": unresolved}

    @api.model
    def _create_generated_private_skill_draft(self, generated):
        """Create a user-owned Private Skill Draft from the dedicated Thread operation."""
        if not isinstance(generated, dict):
            raise ValidationError("Generated Skill data must be an object.")
        required_text = ("name", "description", "markdown_content")
        if any(not isinstance(generated.get(key), str) or not generated[key].strip() for key in required_text):
            raise ValidationError("Generated Skill data is missing a required text field.")
        reference_fields = ("public_skill_codes", "mapping_codes")
        if any(
            not isinstance(generated.get(key), list)
            or any(not isinstance(code, str) or not code.strip() for code in generated[key])
            for key in reference_fields
        ):
            raise ValidationError("Generated Skill reference suggestions must be code lists.")

        requested_public_codes = list(dict.fromkeys(code.strip() for code in generated["public_skill_codes"]))
        requested_mapping_codes = list(dict.fromkeys(code.strip() for code in generated["mapping_codes"]))
        requested_codes = list(dict.fromkeys(requested_public_codes + requested_mapping_codes))
        candidates = self.search([
            ("code", "in", requested_codes),
            ("active", "=", True),
            ("visibility", "=", "public"),
            ("current_published_version_id", "!=", False),
            ("kind", "in", ["skill", "mapping"]),
        ]) if requested_codes else self.browse()
        by_code = {document.code: document for document in candidates}
        public_skills = candidates.filtered(
            lambda document: document.kind == "skill" and document.code in requested_public_codes
        )
        mappings = candidates.filtered(
            lambda document: document.kind == "mapping" and document.code in requested_mapping_codes
        )
        unresolved = {
            "public_skill_codes": [
                code for code in requested_public_codes
                if code not in by_code or by_code[code].kind != "skill"
            ],
            "mapping_codes": [
                code for code in requested_mapping_codes
                if code not in by_code or by_code[code].kind != "mapping"
            ],
        }

        values = {
            "name": generated["name"].strip(),
            "scope": generated["description"].strip(),
            "kind": "skill",
            "visibility": "private",
            "owner_id": self.env.uid,
            "mapping_ids": [(6, 0, mappings.ids)],
            "public_skill_ids": [(6, 0, public_skills.ids)],
        }
        if _is_knowledge_admin(self.env):
            values["code"] = f"private.skill.{self.env.uid}.{uuid.uuid4().hex}"
        document = self.create(values)
        draft_action = document.action_create_draft()
        version = self.env["wd.agent.knowledge.version"].browse(draft_action["res_id"]).exists()
        version.write({
            "markdown_body": generated["markdown_content"],
            "change_summary": "Generated from a Thread Create Skill operation",
        })
        return document, version, unresolved

    @api.model
    def _static_knowledge_specs(self):
        mapping_specs = []
        mapping_codes_by_file = {}
        for rule in _BUSINESS_MAPPING_RULES:
            filename = rule["file"]
            slug = Path(filename).stem
            code = f"mapping.{slug}"
            mapping_codes_by_file[filename] = code
            mapping_specs.append({
                "code": code,
                "kind": "mapping",
                "name": f"{slug.replace('_', ' ').title()} Mapping",
                "source_path": f"mappings/{filename}",
                "aliases": list(rule.get("aliases", ())),
                "model_hints": list(rule.get("models", ())),
                "mapping_codes": [],
            })

        skills_for_mapping = {}
        for mapping_filename, skill_path in _BUSINESS_SKILL_FILES.items():
            mapping_code = mapping_codes_by_file.get(mapping_filename)
            if mapping_code:
                skills_for_mapping.setdefault(skill_path, []).append(mapping_code)

        skill_specs = []
        for source_path in _SKILL_FILES:
            slug = Path(source_path).parent.name
            skill_specs.append({
                "code": f"skill.{slug}",
                "kind": "skill",
                "name": slug.replace("_", " ").title() + " Skill",
                "source_path": f"skills/{source_path}",
                "aliases": [],
                "model_hints": [],
                "mapping_codes": [
                    code for code in mapping_codes_by_file.values()
                    if code in skills_for_mapping.get(source_path, [])
                ],
            })

        return mapping_specs + skill_specs

    @api.model
    def _migrate_static_knowledge(self):
        """Idempotently import only the fixed Mapping and Skill files shipped by wd_agent."""
        if not _is_knowledge_admin(self.env):
            raise AccessError("The static knowledge migration requires an administrative environment.")

        specs = self._static_knowledge_specs()
        documents_by_code = {}
        report = {"imported": [], "skipped": [], "conflicts": [], "metadata_backfilled": []}
        paths = {"mapping": _MAPPING_DIR, "skill": _SKILL_DIR}

        for spec in specs:
            source_path = spec["source_path"]
            expected_root = paths[spec["kind"]]
            relative_path = source_path.split("/", 1)[1]
            file_path = expected_root / relative_path
            raw = file_path.read_bytes()
            body = raw.decode("utf-8")
            digest = hashlib.sha256(raw).hexdigest()
            existing = self.search([("code", "=", spec["code"])], limit=1)
            if existing:
                current = existing.current_published_version_id
                if current and current.markdown_body == body and current.content_sha256 == digest:
                    metadata = {}
                    if not existing.aliases and spec["aliases"]:
                        metadata["aliases"] = "\n".join(spec["aliases"])
                    if not existing.model_hints and spec["model_hints"]:
                        metadata["model_hints"] = "\n".join(spec["model_hints"])
                    if metadata:
                        existing.write(metadata)
                        report["metadata_backfilled"].append(spec["code"])
                    documents_by_code[spec["code"]] = existing
                    report["skipped"].append(spec["code"])
                else:
                    detail = {
                        "code": spec["code"],
                        "path": source_path,
                        "source_hash": digest,
                        "catalog_hash": current.content_sha256 if current else None,
                    }
                    report["conflicts"].append(detail)
                    _logger.warning("Knowledge migration conflict; left catalog item unchanged: %s", detail)
                continue

            related_documents = self.browse([
                documents_by_code[code].id
                for code in spec["mapping_codes"]
                if code in documents_by_code
            ])
            document = self.create({
                "code": spec["code"],
                "name": spec["name"],
                "kind": spec["kind"],
                "active": True,
                "scope": "",
                "aliases": "\n".join(spec["aliases"]),
                "model_hints": "\n".join(spec["model_hints"]),
                "source_path": source_path,
                "mapping_ids": [(6, 0, related_documents.ids)],
            })
            version = self.env["wd.agent.knowledge.version"].create({
                "document_id": document.id,
                "version_no": document._next_version_number(),
                "state": "draft",
                "markdown_body": body,
                "content_sha256": digest,
                "source_refs_json": json.dumps({
                    "path": source_path,
                    "sha256": digest,
                    "source": "module_markdown_import",
                }, ensure_ascii=False, sort_keys=True),
                "change_summary": "Initial import from the existing wd_agent Markdown asset.",
            })
            version.action_publish()
            documents_by_code[spec["code"]] = document
            report["imported"].append({
                "code": spec["code"],
                "path": source_path,
                "version_no": version.version_no,
                "sha256": digest,
            })

        _logger.info(
            "BeeSmart Agent static knowledge migration: imported=%s skipped=%s conflicts=%s metadata_backfilled=%s",
            len(report["imported"]), len(report["skipped"]), len(report["conflicts"]),
            len(report["metadata_backfilled"]),
        )
        return report

    @api.model
    def _backfill_legacy_skill_selection_metadata(self):
        """Preserve the four pre-Catalog Runtime Skill routes in Catalog Auto metadata."""
        if not _is_knowledge_admin(self.env):
            raise AccessError("The legacy Skill metadata migration requires an administrative environment.")

        report = []
        for skill_code, mapping_code in _LEGACY_SKILL_METADATA_PAIRS:
            skill = self.search([("code", "=", skill_code)], limit=1)
            mapping = self.search([("code", "=", mapping_code)], limit=1)
            if not skill or not mapping:
                report.append({
                    "skill_code": skill_code,
                    "mapping_code": mapping_code,
                    "status": "missing_document",
                })
                continue

            updates = {}
            added = {}
            for field_name in ("aliases", "model_hints"):
                existing_lines = [line.strip() for line in (skill[field_name] or "").splitlines() if line.strip()]
                source_lines = [line.strip() for line in (mapping[field_name] or "").splitlines() if line.strip()]
                seen = {line.casefold() for line in existing_lines}
                additions = [line for line in source_lines if line.casefold() not in seen]
                for line in additions:
                    seen.add(line.casefold())
                merged = existing_lines + additions
                if merged != existing_lines:
                    updates[field_name] = "\n".join(merged)
                added[field_name] = additions

            if updates:
                skill.write(updates)
            report.append({
                "skill_code": skill_code,
                "mapping_code": mapping_code,
                "status": "updated" if updates else "unchanged",
                "added": added,
                "final_aliases": skill.aliases or "",
                "final_model_hints": skill.model_hints or "",
            })
        return report


class WdAgentKnowledgeVersion(models.Model):
    _name = "wd.agent.knowledge.version"
    _description = "BeeSmart Agent Knowledge Version"
    _order = "document_id, version_no desc, id desc"

    @api.depends("document_id.name", "version_no")
    def _compute_display_name(self):
        for version in self:
            document_name = version.document_id.name or version.document_id.code
            version.display_name = f"{document_name} v{version.version_no}"

    document_id = fields.Many2one(
        "wd.agent.knowledge.document",
        required=True,
        index=True,
        ondelete="restrict",
    )
    document_visibility = fields.Selection(related="document_id.visibility", readonly=True)
    document_kind = fields.Selection(related="document_id.kind", readonly=True)
    document_owner_id = fields.Many2one(related="document_id.owner_id", readonly=True)
    draft_name = fields.Char(
        string="Draft Skill Name", compute="_compute_draft_catalog_metadata", inverse="_inverse_draft_name",
    )
    draft_scope = fields.Text(
        string="Draft Description", compute="_compute_draft_catalog_metadata", inverse="_inverse_draft_scope",
    )
    draft_aliases = fields.Text(
        string="Draft Auto Aliases", compute="_compute_draft_catalog_metadata", inverse="_inverse_draft_aliases",
    )
    draft_model_hints = fields.Text(
        string="Draft Model Hints", compute="_compute_draft_catalog_metadata", inverse="_inverse_draft_model_hints",
    )
    mapping_ids = fields.Many2many(
        "wd.agent.knowledge.document",
        "wd_agent_knowledge_version_mapping_rel",
        "version_id",
        "mapping_id",
        string="Published Mapping Snapshot",
        domain=[("kind", "=", "mapping"), ("visibility", "=", "public")],
        copy=False,
    )
    public_skill_ids = fields.Many2many(
        "wd.agent.knowledge.document",
        "wd_agent_knowledge_version_public_skill_rel",
        "version_id",
        "public_skill_id",
        string="Published Public Skill References",
        domain=[("kind", "=", "skill"), ("visibility", "=", "public")],
        copy=False,
    )
    associations_snapshotted = fields.Boolean(default=False, copy=False, index=True)
    version_no = fields.Integer(required=True, index=True, copy=False)
    state = fields.Selection(
        [("draft", "Draft"), ("published", "Published"), ("history", "History")],
        required=True,
        default="draft",
        index=True,
        copy=False,
    )
    markdown_body = fields.Text(default="", copy=False)
    content_sha256 = fields.Char(required=True, index=True, copy=False)
    catalog_snapshot_json = fields.Text(default="{}", copy=False)
    source_refs_json = fields.Text(default="{}", groups="base.group_system", copy=False)
    change_summary = fields.Text(copy=False)
    based_on_version_id = fields.Many2one(
        "wd.agent.knowledge.version",
        string="Based On Version",
        ondelete="restrict",
        copy=False,
    )
    published_at = fields.Datetime(readonly=True, copy=False)
    published_by_id = fields.Many2one("res.users", readonly=True, copy=False)
    last_activated_at = fields.Datetime(readonly=True, copy=False)
    last_activated_by_id = fields.Many2one("res.users", readonly=True, copy=False)

    _sql_constraints = [
        (
            "knowledge_version_number_unique",
            "unique(document_id, version_no)",
            "A knowledge version number must be unique within its document.",
        ),
        ("knowledge_version_number_positive", "CHECK (version_no > 0)", "A knowledge version number must be positive."),
        ("knowledge_version_hash_not_empty", "CHECK (length(content_sha256) = 64)", "A knowledge content hash is required."),
    ]

    @api.depends(
        "catalog_snapshot_json", "document_id.name", "document_id.scope",
        "document_id.aliases", "document_id.model_hints",
    )
    def _compute_draft_catalog_metadata(self):
        for version in self:
            try:
                snapshot = json.loads(version.catalog_snapshot_json or "{}")
            except (TypeError, ValueError):
                snapshot = {}
            document = version.document_id
            version.draft_name = snapshot.get("name") or document.name or document.code
            version.draft_scope = snapshot.get("scope", document.scope or "")
            version.draft_aliases = snapshot.get("aliases", document.aliases or "")
            version.draft_model_hints = snapshot.get("model_hints", document.model_hints or "")

    def _inverse_draft_catalog_metadata(self, key, value_field):
        for version in self:
            snapshot_text = self._normalize_catalog_snapshot(version.catalog_snapshot_json)
            if snapshot_text == "{}":
                snapshot_text = self._catalog_snapshot_for_document(version.document_id)
            snapshot = json.loads(snapshot_text)
            value = version[value_field] or ""
            if key == "name" and not value.strip():
                raise ValidationError("A draft Skill name is required.")
            snapshot[key] = value
            version.write({
                "catalog_snapshot_json": json.dumps(snapshot, ensure_ascii=False, sort_keys=True),
            })

    def _inverse_draft_name(self):
        self._inverse_draft_catalog_metadata("name", "draft_name")

    def _inverse_draft_scope(self):
        self._inverse_draft_catalog_metadata("scope", "draft_scope")

    def _inverse_draft_aliases(self):
        self._inverse_draft_catalog_metadata("aliases", "draft_aliases")

    def _inverse_draft_model_hints(self):
        self._inverse_draft_catalog_metadata("model_hints", "draft_model_hints")

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("state", "draft") != "draft":
                raise AccessError("Knowledge versions must be created as editable drafts.")
            if vals.get("associations_snapshotted") or vals.get("mapping_ids") or vals.get("public_skill_ids"):
                raise AccessError("Published knowledge associations are recorded by the version publish action.")
            document = self.env["wd.agent.knowledge.document"].browse(vals.get("document_id")).exists()
            if not document:
                raise ValidationError("A knowledge version requires an existing document.")
            document._check_can_manage()
            requested_number = vals.get("version_no")
            if requested_number is None:
                requested_number = document._next_version_number()
            if type(requested_number) is not int or requested_number <= 0:
                raise ValidationError("A knowledge version number must be a positive integer.")
            if self.search_count([("document_id", "=", document.id), ("version_no", "=", requested_number)]):
                raise ValidationError("That version number is already in use by this knowledge document.")
            vals["version_no"] = requested_number
            vals["state"] = "draft"
            vals["markdown_body"] = vals.get("markdown_body") or ""
            vals["content_sha256"] = _content_hash(vals["markdown_body"])
            vals["catalog_snapshot_json"] = self._normalize_catalog_snapshot(
                vals.get("catalog_snapshot_json", "{}")
            )
            vals["source_refs_json"] = self._normalize_source_refs(vals.get("source_refs_json", "{}"))
        return super().create(vals_list)

    def write(self, vals):
        protected = {
            "document_id", "version_no", "state", "markdown_body", "content_sha256",
            "source_refs_json", "change_summary", "based_on_version_id", "published_at",
            "published_by_id", "last_activated_at", "last_activated_by_id", "mapping_ids",
            "public_skill_ids", "associations_snapshotted", "catalog_snapshot_json",
        }
        if "state" in vals:
            raise AccessError("Version state can only change through publish or restore actions.")
        for version in self:
            version.document_id._check_can_manage()
            if version.state != "draft" and protected.intersection(vals):
                raise UserError("Published and historical knowledge versions are immutable.")
        values = dict(vals)
        if "markdown_body" in values:
            values["content_sha256"] = _content_hash(values["markdown_body"])
        if "source_refs_json" in values:
            values["source_refs_json"] = self._normalize_source_refs(values["source_refs_json"])
        if "catalog_snapshot_json" in values:
            values["catalog_snapshot_json"] = self._normalize_catalog_snapshot(
                values["catalog_snapshot_json"]
            )
        result = super().write(values)
        if "mapping_ids" in values:
            for version in self.filtered(lambda item: item.state == "draft"):
                snapshot_text = self._normalize_catalog_snapshot(version.catalog_snapshot_json)
                if snapshot_text == "{}":
                    snapshot_text = self._catalog_snapshot_for_document(version.document_id)
                snapshot = json.loads(snapshot_text)
                snapshot["mapping_codes"] = sorted(version.mapping_ids.mapped("code"))
                super(WdAgentKnowledgeVersion, version).write({
                    "catalog_snapshot_json": json.dumps(snapshot, ensure_ascii=False, sort_keys=True),
                })
        return result

    @api.model
    def _normalize_source_refs(self, value):
        if value in (None, False, ""):
            value = {}
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (TypeError, ValueError) as error:
                raise ValidationError("Source references must be a valid JSON object.") from error
        if not isinstance(value, dict):
            raise ValidationError("Source references must be a JSON object.")
        return json.dumps(value, ensure_ascii=False, sort_keys=True)

    @api.model
    def _normalize_catalog_snapshot(self, value):
        if value in (None, False, ""):
            value = {}
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (TypeError, ValueError) as error:
                raise ValidationError("Knowledge catalog snapshot must be valid JSON.") from error
        if not isinstance(value, dict):
            raise ValidationError("Knowledge catalog snapshot must be a JSON object.")
        allowed = {"name", "scope", "aliases", "model_hints", "active", "mapping_codes", "public_skill_codes"}
        if set(value) - allowed:
            raise ValidationError("Knowledge catalog snapshot contains unsupported fields.")
        if not value:
            return "{}"
        normalized = {}
        for key in ("name", "scope", "aliases", "model_hints"):
            item = value.get(key, "")
            if not isinstance(item, str):
                raise ValidationError(f"Knowledge catalog snapshot field {key} must be text.")
            normalized[key] = item
        if not normalized["name"].strip():
            raise ValidationError("Knowledge catalog snapshot requires a name.")
        active = value.get("active", True)
        if type(active) is not bool:
            raise ValidationError("Knowledge catalog snapshot field active must be boolean.")
        normalized["active"] = active
        for key in ("mapping_codes", "public_skill_codes"):
            codes = value.get(key, [])
            if not isinstance(codes, list) or any(not isinstance(code, str) or not code.strip() for code in codes):
                raise ValidationError(f"Knowledge catalog snapshot field {key} must be a list of codes.")
            normalized[key] = sorted(set(code.strip() for code in codes))
        return json.dumps(normalized, ensure_ascii=False, sort_keys=True)

    @api.model
    def _catalog_snapshot_for_document(self, document, mapping_ids=None, public_skill_ids=None):
        mapping_ids = document.mapping_ids if mapping_ids is None else mapping_ids
        public_skill_ids = document.public_skill_ids if public_skill_ids is None else public_skill_ids
        return self._normalize_catalog_snapshot({
            "name": document.name or document.code,
            "scope": document.scope or "",
            "aliases": document.aliases or "",
            "model_hints": document.model_hints or "",
            "active": bool(document.active),
            "mapping_codes": sorted(mapping_ids.mapped("code")),
            "public_skill_codes": sorted(public_skill_ids.mapped("code")),
        })

    @api.model
    def _snapshot_metadata_values(self, snapshot):
        snapshot = self._normalize_catalog_snapshot(snapshot)
        if snapshot == "{}":
            return {}
        values = json.loads(snapshot)
        return {
            "name": values["name"],
            "scope": values["scope"],
            "aliases": values["aliases"],
            "model_hints": values["model_hints"],
            "active": values["active"],
        }

    def unlink(self):
        for version in self:
            version.document_id._check_can_manage()
        if any(version.state != "draft" for version in self):
            raise UserError("Published and historical knowledge versions cannot be deleted.")
        return super().unlink()

    def _write_lifecycle_internal(self, vals):
        return super(WdAgentKnowledgeVersion, self).write(vals)

    def action_publish(self):
        self.ensure_one()
        self.document_id._check_can_manage()
        document = self.document_id
        document._lock_for_version_change()
        self.invalidate_recordset([
            "state", "markdown_body", "content_sha256", "published_at", "published_by_id",
        ])
        document.invalidate_recordset(["current_published_version_id"])
        if self.state != "draft":
            raise UserError("Only a Draft knowledge version can be published.")
        mapping_ids = self.mapping_ids if self.associations_snapshotted else document.mapping_ids
        public_skill_ids = self.public_skill_ids if self.associations_snapshotted else document.public_skill_ids
        snapshot = self._normalize_catalog_snapshot(self.catalog_snapshot_json)
        if snapshot == "{}":
            snapshot = self._catalog_snapshot_for_document(document, mapping_ids, public_skill_ids)
        snapshot_values = json.loads(snapshot)
        if sorted(mapping_ids.mapped("code")) != snapshot_values["mapping_codes"]:
            raise ValidationError("The version Mapping references do not match its catalog snapshot.")
        if sorted(public_skill_ids.mapped("code")) != snapshot_values["public_skill_codes"]:
            raise ValidationError("The version Public Skill references do not match its catalog snapshot.")
        document.write({
            **self._snapshot_metadata_values(snapshot),
            "mapping_ids": [(6, 0, mapping_ids.ids)],
            "public_skill_ids": [(6, 0, public_skill_ids.ids)],
        })
        previous = document.current_published_version_id
        if previous:
            previous._write_lifecycle_internal({"state": "history"})
        now = fields.Datetime.now()
        self._write_lifecycle_internal({
            "state": "published",
            "content_sha256": _content_hash(self.markdown_body),
            "mapping_ids": [(6, 0, mapping_ids.ids)],
            "public_skill_ids": [(6, 0, public_skill_ids.ids)],
            "associations_snapshotted": True,
            "catalog_snapshot_json": snapshot,
            "published_at": now,
            "published_by_id": self.env.uid,
            "last_activated_at": now,
            "last_activated_by_id": self.env.uid,
        })
        document._set_current_version_internal(self)
        return True

    def action_restore(self):
        self.ensure_one()
        self.document_id._check_can_manage()
        document = self.document_id
        document._lock_for_version_change()
        self.invalidate_recordset([
            "state", "markdown_body", "content_sha256", "last_activated_at", "last_activated_by_id",
        ])
        document.invalidate_recordset(["current_published_version_id"])
        if self.state != "history":
            raise UserError("Only a historical knowledge version can be restored.")
        previous = document.current_published_version_id
        if previous == self:
            raise UserError("This version is already the current published version.")
        now = fields.Datetime.now()
        if previous:
            previous._write_lifecycle_internal({"state": "history"})
        snapshot = self._normalize_catalog_snapshot(self.catalog_snapshot_json)
        values = self._snapshot_metadata_values(snapshot)
        if self.associations_snapshotted:
            values.update({
                "mapping_ids": [(6, 0, self.mapping_ids.ids)],
                "public_skill_ids": [(6, 0, self.public_skill_ids.ids)],
            })
        if values:
            document.write(values)
        self._write_lifecycle_internal({
            "state": "published",
            "last_activated_at": now,
            "last_activated_by_id": self.env.uid,
        })
        document._set_current_version_internal(self)
        return True

    def action_compare(self):
        self.ensure_one()
        self.document_id._check_can_manage()
        other = self.based_on_version_id
        if not other or other.document_id != self.document_id:
            other = self.document_id.version_ids.filtered(lambda item: item != self)[:1]
        return {
            "type": "ir.actions.act_window",
            "name": "Compare Knowledge Versions",
            "res_model": "wd.agent.knowledge.compare",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_left_version_id": self.id,
                "default_right_version_id": other.id if other else False,
            },
        }


class WdAgentKnowledgeCompare(models.TransientModel):
    _name = "wd.agent.knowledge.compare"
    _description = "Compare BeeSmart Agent Knowledge Versions"

    left_version_id = fields.Many2one(
        "wd.agent.knowledge.version",
        required=True,
        string="Version A",
        domain="[('document_id', '=', document_id)]",
    )
    right_version_id = fields.Many2one(
        "wd.agent.knowledge.version",
        required=True,
        string="Version B",
        domain="[('document_id', '=', document_id)]",
    )
    document_id = fields.Many2one("wd.agent.knowledge.document", compute="_compute_document", readonly=True)
    diff_text = fields.Text(compute="_compute_diff", readonly=True)

    @api.depends("left_version_id")
    def _compute_document(self):
        for wizard in self:
            wizard.document_id = wizard.left_version_id.document_id

    @api.depends(
        "left_version_id.markdown_body",
        "right_version_id.markdown_body",
        "left_version_id.version_no",
        "right_version_id.version_no",
    )
    def _compute_diff(self):
        for wizard in self:
            left = wizard.left_version_id
            right = wizard.right_version_id
            if not left or not right:
                wizard.diff_text = "Select two versions from the same knowledge document."
                continue
            if left.document_id != right.document_id:
                wizard.diff_text = "The selected versions belong to different knowledge documents."
                continue
            diff = list(difflib.unified_diff(
                (left.markdown_body or "").splitlines(),
                (right.markdown_body or "").splitlines(),
                fromfile=f"v{left.version_no}",
                tofile=f"v{right.version_no}",
                lineterm="",
            ))
            wizard.diff_text = "\n".join(diff) if diff else "No content differences."

    @api.constrains("left_version_id", "right_version_id")
    def _check_same_document(self):
        for wizard in self:
            if wizard.left_version_id and wizard.right_version_id and (
                wizard.left_version_id.document_id != wizard.right_version_id.document_id
            ):
                raise ValidationError("Only versions from the same knowledge document can be compared.")

    @api.model_create_multi
    def create(self, vals_list):
        if not _is_knowledge_admin(self.env):
            for vals in vals_list:
                versions = self.env["wd.agent.knowledge.version"].browse([
                    vals.get("left_version_id"), vals.get("right_version_id"),
                ]).exists()
                if not versions or any(v.document_id.owner_id.id != self.env.uid for v in versions):
                    raise AccessError("Only the Private Skill owner can compare its versions.")
        return super().create(vals_list)
