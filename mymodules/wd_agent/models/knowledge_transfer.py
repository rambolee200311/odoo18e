import base64
import hashlib
import io
import json
import logging
import zipfile
import zlib
from pathlib import PurePosixPath

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .knowledge_catalog import _content_hash, _is_knowledge_admin


_logger = logging.getLogger(__name__)
_PACKAGE_FORMAT = "beesmart-agent-knowledge"
_PACKAGE_SCHEMA_VERSION = 1
_MANIFEST_KEYS = {"format", "schema_version", "exported_at", "objects"}
_OBJECT_KEYS = {
    "kind", "code", "name", "description", "source_version_no", "content_sha256",
    "markdown_path", "active", "aliases", "model_hints", "mapping_codes",
}


def _object_path(code):
    digest = hashlib.sha256(code.encode("utf-8")).hexdigest()
    return f"objects/{digest}.md"


def _json_no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError(f"Duplicate JSON field: {key}")
        result[key] = value
    return result


class WdAgentKnowledgeTransferWizard(models.TransientModel):
    _name = "wd.agent.knowledge.transfer.wizard"
    _description = "BeeSmart Agent Knowledge Export and Import"

    operation = fields.Selection(
        [("export", "Export"), ("import", "Import")], required=True, readonly=True,
    )
    state = fields.Selection(
        [("upload", "Upload"), ("preview", "Preview"), ("drafts", "Drafts"), ("done", "Complete")],
        default="upload",
        required=True,
        readonly=True,
    )
    document_ids = fields.Many2many(
        "wd.agent.knowledge.document",
        "wd_agent_knowledge_transfer_document_rel",
        "wizard_id",
        "document_id",
        string="Knowledge to Export",
        readonly=True,
    )
    upload_file = fields.Binary(string="Knowledge Package", attachment=True)
    upload_filename = fields.Char(string="Filename")
    download_file = fields.Binary(string="Download Package", attachment=True, readonly=True)
    download_filename = fields.Char(string="Download Filename", readonly=True)
    result_line_ids = fields.One2many(
        "wd.agent.knowledge.transfer.result", "wizard_id", string="Results", readonly=True,
    )
    summary = fields.Text(readonly=True)

    @api.model
    def _check_knowledge_admin(self):
        if not _is_knowledge_admin(self.env):
            raise AccessError("Only an Odoo system administrator can export or import public knowledge.")

    @api.model
    def _open_action(self, wizard):
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Knowledge Export and Import"),
            "res_model": self._name,
            "view_mode": "form",
            "res_id": wizard.id,
            "target": "new",
        }

    @api.model
    def action_open_export(self, document_ids):
        self._check_knowledge_admin()
        documents = self.env["wd.agent.knowledge.document"].browse(document_ids).exists()
        if not documents or len(documents) != len(set(document_ids)):
            raise UserError("Select one or more Knowledge Catalog records to export.")
        if any(document.visibility != "public" or document.kind not in ("skill", "mapping") for document in documents):
            raise UserError("Only Public Skills and Business Mappings can be exported.")
        wizard = self.create({"operation": "export", "document_ids": [(6, 0, documents.ids)]})
        wizard._generate_export()
        return self._open_action(wizard)

    @api.model
    def action_open_import(self):
        self._check_knowledge_admin()
        return self._open_action(self.create({"operation": "import"}))

    def _check_operation(self, operation):
        self.ensure_one()
        self._check_knowledge_admin()
        if self.operation != operation:
            raise UserError("This action does not match the current knowledge transfer operation.")

    def _version_payload(self, document, version):
        if not version or version.state != "published":
            raise ValidationError(f"{document.code} has no current published version.")
        body = version.markdown_body or ""
        content_hash = _content_hash(body)
        if version.content_sha256 != content_hash:
            raise ValidationError(f"{document.code} has an inconsistent published content hash.")
        snapshot_text = version.catalog_snapshot_json or "{}"
        try:
            snapshot = json.loads(snapshot_text)
        except (TypeError, ValueError) as error:
            raise ValidationError(f"{document.code} has an invalid version metadata snapshot.") from error
        if snapshot:
            snapshot = self.env["wd.agent.knowledge.version"]._normalize_catalog_snapshot(snapshot)
            payload = json.loads(snapshot)
        else:
            mapping_records = version.mapping_ids if version.associations_snapshotted else document.mapping_ids
            public_skill_records = version.public_skill_ids if version.associations_snapshotted else document.public_skill_ids
            payload = {
                "name": document.name or document.code,
                "scope": document.scope or "",
                "aliases": document.aliases or "",
                "model_hints": document.model_hints or "",
                "active": bool(document.active),
                "mapping_codes": sorted(mapping_records.mapped("code")),
                "public_skill_codes": sorted(public_skill_records.mapped("code")),
            }
        mapping_records = version.mapping_ids if version.associations_snapshotted else document.mapping_ids
        if sorted(mapping_records.mapped("code")) != payload.get("mapping_codes", []):
            raise ValidationError(f"{document.code} metadata snapshot does not match its Mapping references.")
        public_skill_records = version.public_skill_ids if version.associations_snapshotted else document.public_skill_ids
        if sorted(public_skill_records.mapped("code")) != payload.get("public_skill_codes", []):
            raise ValidationError(f"{document.code} metadata snapshot does not match its Public Skill references.")
        if document.kind == "mapping" and payload.get("mapping_codes"):
            raise ValidationError(f"Business Mapping {document.code} cannot reference another Mapping.")
        if document.visibility == "private":
            raise ValidationError("Private Skills cannot be exported.")
        return {
            "kind": document.kind,
            "code": document.code,
            "name": payload["name"],
            "description": payload["scope"],
            "source_version_no": version.version_no,
            "content_sha256": content_hash,
            "markdown_path": _object_path(document.code),
            "active": payload["active"],
            "aliases": payload["aliases"].splitlines(),
            "model_hints": payload["model_hints"].splitlines(),
            "mapping_codes": payload["mapping_codes"],
            "_body": body,
        }

    def _generate_export(self):
        self._check_operation("export")
        documents_by_code = {}
        pending = list(self.document_ids)
        while pending:
            document = pending.pop()
            if document.code in documents_by_code:
                continue
            if document.visibility != "public" or document.kind not in ("skill", "mapping"):
                raise UserError("Only public Mapping and Skill records can be included in a package.")
            version = document.current_published_version_id
            payload = self._version_payload(document, version)
            documents_by_code[document.code] = (document, version, payload)
            if document.kind == "skill":
                mappings = version.mapping_ids if version.associations_snapshotted else document.mapping_ids
                for mapping in mappings:
                    if mapping.kind != "mapping" or mapping.visibility != "public":
                        raise ValidationError(f"Skill {document.code} contains a non-public Mapping reference.")
                    if not mapping.current_published_version_id:
                        raise ValidationError(
                            f"Skill {document.code} references Mapping {mapping.code} without a published version."
                        )
                    pending.append(mapping)

        objects = []
        body_by_path = {}
        for code in sorted(documents_by_code):
            _, _, payload = documents_by_code[code]
            item = {key: value for key, value in payload.items() if key != "_body"}
            objects.append(item)
            body_by_path[item["markdown_path"]] = payload["_body"].encode("utf-8")
        manifest = {
            "format": _PACKAGE_FORMAT,
            "schema_version": _PACKAGE_SCHEMA_VERSION,
            "exported_at": fields.Datetime.to_string(fields.Datetime.now()),
            "objects": objects,
        }
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8"),
            )
            for path, body in sorted(body_by_path.items()):
                archive.writestr(path, body)
        filename = f"beesmart-knowledge-{fields.Date.today().strftime('%Y%m%d')}.zip"
        self.write({"download_file": base64.b64encode(buffer.getvalue()), "download_filename": filename})

    @api.model
    def _safe_archive_path(self, value):
        if not isinstance(value, str) or "\\" in value:
            raise ValidationError("Package file paths must be relative POSIX paths.")
        path = PurePosixPath(value)
        if path.is_absolute() or not path.parts or any(part in ("", ".", "..") for part in path.parts):
            raise ValidationError("Package file path is unsafe.")
        if path.as_posix() != value:
            raise ValidationError("Package file path is not canonical.")
        return value

    @api.model
    def _validate_item(self, raw_item, archive):
        code = raw_item.get("code") if isinstance(raw_item, dict) else ""
        if not isinstance(raw_item, dict):
            raise ValidationError("Knowledge manifest entries must be objects.")
        if set(raw_item) != _OBJECT_KEYS:
            raise ValidationError(f"{code or 'Knowledge object'} has missing or unsupported manifest fields.")
        if raw_item["kind"] not in ("skill", "mapping"):
            raise ValidationError(f"{code or 'Knowledge object'} has an unsupported knowledge kind.")
        if not isinstance(raw_item["code"], str) or not raw_item["code"].strip():
            raise ValidationError("Knowledge code is required.")
        if not isinstance(raw_item["name"], str) or not raw_item["name"].strip():
            raise ValidationError(f"{raw_item['code']} requires a name.")
        if not isinstance(raw_item["description"], str):
            raise ValidationError(f"{raw_item['code']} description must be text.")
        if type(raw_item["source_version_no"]) is not int or raw_item["source_version_no"] <= 0:
            raise ValidationError(f"{raw_item['code']} source version number is invalid.")
        digest = raw_item["content_sha256"]
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValidationError(f"{raw_item['code']} content hash must be a lowercase SHA-256 digest.")
        if type(raw_item["active"]) is not bool:
            raise ValidationError(f"{raw_item['code']} active must be boolean.")
        for key in ("aliases", "model_hints", "mapping_codes"):
            value = raw_item[key]
            if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
                raise ValidationError(f"{raw_item['code']} {key} must be a list of non-empty strings.")
            if len(value) != len(set(value)):
                raise ValidationError(f"{raw_item['code']} contains duplicate values in {key}.")
        if raw_item["kind"] == "mapping" and raw_item["mapping_codes"]:
            raise ValidationError(f"Business Mapping {raw_item['code']} cannot reference another Mapping.")
        if raw_item["kind"] == "skill" and not raw_item["mapping_codes"]:
        # Skill 可以合法地不关联任何 Mapping，因此空关联在此处有效。
            pass
        path = self._safe_archive_path(raw_item["markdown_path"])
        if path != _object_path(raw_item["code"]):
            raise ValidationError(f"{raw_item['code']} has a Markdown path that does not match its stable code.")
        try:
            body_bytes = archive.read(path)
            body = body_bytes.decode("utf-8")
        except KeyError as error:
            raise ValidationError(f"{raw_item['code']} is missing {path}.") from error
        except UnicodeDecodeError as error:
            raise ValidationError(f"{raw_item['code']} Markdown must be UTF-8.") from error
        if _content_hash(body) != digest:
            raise ValidationError(f"{raw_item['code']} Markdown SHA-256 does not match the manifest.")
        item = dict(raw_item)
        item["code"] = raw_item["code"].strip()
        item["name"] = raw_item["name"].strip()
        item["aliases"] = [value.strip() for value in raw_item["aliases"]]
        item["model_hints"] = [value.strip() for value in raw_item["model_hints"]]
        item["mapping_codes"] = sorted(value.strip() for value in raw_item["mapping_codes"])
        item["_body"] = body
        return item

    @api.model
    def _read_package(self, data):
        try:
            raw = base64.b64decode(data or b"", validate=True)
            archive = zipfile.ZipFile(io.BytesIO(raw), "r")
        except (ValueError, zipfile.BadZipFile, OSError) as error:
            raise ValidationError("The uploaded file is not a valid Knowledge ZIP package.") from error
        with archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(names) != len(set(names)):
                raise ValidationError("The ZIP package contains duplicate file paths.")
            if "manifest.json" not in names:
                raise ValidationError("The ZIP package is missing manifest.json.")
            for info in infos:
                self._safe_archive_path(info.filename)
                if info.is_dir() or info.flag_bits & 0x1 or (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValidationError("The ZIP package contains an unsupported archive entry.")
            try:
                corrupt_member = archive.testzip()
            except (zipfile.BadZipFile, RuntimeError, OSError, zlib.error) as error:
                raise ValidationError("The ZIP package contains a corrupted archive entry.") from error
            if corrupt_member:
                raise ValidationError(f"ZIP entry failed integrity validation: {corrupt_member}")
            try:
                manifest = json.loads(
                    archive.read("manifest.json").decode("utf-8"),
                    object_pairs_hook=_json_no_duplicate_keys,
                )
            except (UnicodeDecodeError, ValueError, TypeError) as error:
                raise ValidationError("manifest.json is not valid UTF-8 JSON.") from error
            if not isinstance(manifest, dict) or set(manifest) != _MANIFEST_KEYS:
                raise ValidationError("manifest.json has missing or unsupported top-level fields.")
            if (
                manifest["format"] != _PACKAGE_FORMAT
                or type(manifest["schema_version"]) is not int
                or manifest["schema_version"] != _PACKAGE_SCHEMA_VERSION
            ):
                raise ValidationError("The package format or schema version is not supported.")
            if not isinstance(manifest["exported_at"], str) or not isinstance(manifest["objects"], list):
                raise ValidationError("manifest.json exported_at or objects field has an invalid type.")
            if not manifest["objects"]:
                raise ValidationError("The Knowledge package contains no knowledge objects.")
            parsed = []
            for raw_item in manifest["objects"]:
                code = raw_item.get("code", "") if isinstance(raw_item, dict) else ""
                try:
                    parsed.append(self._validate_item(raw_item, archive))
                except (ValidationError, KeyError, TypeError, ValueError) as error:
                    parsed.append({"code": str(code or ""), "kind": str(raw_item.get("kind", "")) if isinstance(raw_item, dict) else "", "_error": str(error)})
            expected_names = {"manifest.json"}
            expected_names.update(item["markdown_path"] for item in parsed if "markdown_path" in item and not item.get("_error"))
            extra_names = set(names) - expected_names
            missing_or_bad = [item for item in parsed if item.get("_error")]
            if extra_names and not missing_or_bad:
                raise ValidationError("The ZIP package contains files not referenced by manifest.json.")
            if len([item for item in parsed if not item.get("_error")]) != len({item["code"] for item in parsed if not item.get("_error")}):
                duplicated = set()
                seen = set()
                for item in parsed:
                    code = item.get("code")
                    if code in seen:
                        duplicated.add(code)
                    seen.add(code)
                for item in parsed:
                    if item.get("code") in duplicated:
                        item["_error"] = f"Duplicate knowledge code in package: {item['code']}"
            package_items_by_code = {
                item["code"]: item for item in parsed if not item.get("_error")
            }
            for item in parsed:
                if item.get("_error"):
                    continue
        # 预览前按稳定 code 解析包内引用，并核对声明类型。
        # 包外引用仅允许解析到目标环境已存在的公共 Mapping。
                for code in item["mapping_codes"]:
                    packaged_item = package_items_by_code.get(code)
                    if packaged_item:
                        if packaged_item["kind"] != "mapping":
                            item["_error"] = f"Wrong-kind Business Mapping reference: {code}"
                            break
                        continue
                    target = self.env["wd.agent.knowledge.document"].search([("code", "=", code)], limit=1)
                    if not target or target.kind != "mapping" or target.visibility != "public":
                        item["_error"] = f"Unresolved public Mapping reference: {code}"
                        break
            return manifest, parsed

    def _metadata_payload(self, item):
        return {
            "name": item["name"],
            "scope": item["description"],
            "aliases": "\n".join(item["aliases"]),
            "model_hints": "\n".join(item["model_hints"]),
            "active": item["active"],
            "mapping_codes": item["mapping_codes"],
            "public_skill_codes": [],
        }

    def _document_payload(self, document, version):
        data = self._version_payload(document, version)
        return {
            "kind": data["kind"],
            "code": data["code"],
            "content_sha256": data["content_sha256"],
            "name": data["name"],
            "description": data["description"],
            "aliases": data["aliases"],
            "model_hints": data["model_hints"],
            "active": data["active"],
            "mapping_codes": data["mapping_codes"],
        }

    def _item_semantic_payload(self, item):
        return {
            "kind": item["kind"],
            "code": item["code"],
            "content_sha256": item["content_sha256"],
            "name": item["name"],
            "description": item["description"],
            "aliases": item["aliases"],
            "model_hints": item["model_hints"],
            "active": item["active"],
            "mapping_codes": item["mapping_codes"],
        }

    def _classify_item(self, item):
        if item.get("_error"):
            return "failed", False, item["_error"]
        Document = self.env["wd.agent.knowledge.document"]
        document = Document.search([("code", "=", item["code"])], limit=1)
        if document and (document.kind != item["kind"] or document.visibility != "public"):
            return "failed", False, f"Code {item['code']} already belongs to a different or private knowledge object."
        if document:
            current = document.current_published_version_id
            if current and self._document_payload(document, current) == self._item_semantic_payload(item):
                return "skip", current, "Published content, business metadata, and references already match."
            drafts = document.version_ids.filtered(lambda version: version.state == "draft")
            if drafts:
                if len(drafts) == 1 and self._draft_matches(drafts, item):
                    return "draft", drafts, "An identical package draft is already staged."
                return "failed", False, "Resolve the existing Draft before importing another package version."
            return ("update" if current else "new"), document, "A new draft version can be created."
        return "new", False, "A new public knowledge object can be created."

    def _draft_matches(self, drafts, item):
        version = drafts[0]
        if version.content_sha256 != item["content_sha256"] or version.markdown_body != item["_body"]:
            return False
        try:
            refs = json.loads(version.source_refs_json or "{}")
            snapshot = json.loads(version.catalog_snapshot_json or "{}")
        except (TypeError, ValueError):
            return False
        if refs.get("knowledge_package") is None or not snapshot:
            return False
        document = version.document_id
        mapping_codes = sorted((version.mapping_ids if version.associations_snapshotted else document.mapping_ids).mapped("code"))
        return (
            snapshot == json.loads(self.env["wd.agent.knowledge.version"]._normalize_catalog_snapshot(self._metadata_payload(item)))
            and mapping_codes == item["mapping_codes"]
        )

    def _render_preview_line(self, item):
        if item.get("_error"):
            return {"code": item.get("code") or "(package)", "kind": item.get("kind") or "", "status": "failed", "message": item["_error"]}
        status, record, message = self._classify_item(item)
        version = record if status == "skip" else (record[0] if status == "draft" and record else False)
        return {
            "code": item["code"],
            "kind": item["kind"],
            "status": status,
            "message": message,
            "source_version_no": item["source_version_no"],
            "version_id": version.id if version else False,
        }

    def _replace_result_lines(self, values):
        self.result_line_ids.unlink()
        self.env["wd.agent.knowledge.transfer.result"].create([
            {"wizard_id": self.id, **value} for value in values
        ])

    def action_preview(self):
        self._check_operation("import")
        if not self.upload_file:
            raise UserError("Upload a Knowledge ZIP package first.")
        try:
            manifest, items = self._read_package(self.upload_file)
            values = [self._render_preview_line(item) for item in items]
            self._replace_result_lines(values)
            self.write({"state": "preview", "summary": f"Schema {manifest['schema_version']}; {len(items)} package objects. Preview made no Catalog changes."})
        except ValidationError as error:
            self._replace_result_lines([{"code": "(package)", "status": "failed", "message": str(error)}])
            self.write({"state": "preview", "summary": "Package validation failed; no Catalog changes were made."})
        return self._open_action(self)

    def _import_one_as_draft(self, manifest, item):
        status, record, message = self._classify_item(item)
        if status in ("skip", "draft"):
            version = record if status == "skip" else record[0]
            return status, version, message
        if status == "failed":
            raise ValidationError(message)

        Document = self.env["wd.agent.knowledge.document"]
        Version = self.env["wd.agent.knowledge.version"]
        document = record if record else Document.create({
            "code": item["code"],
            "name": item["name"],
            "kind": item["kind"],
            "visibility": "public",
            "active": item["active"],
        })
        mapping_codes = item["mapping_codes"]
        mappings = Document.search([
            ("code", "in", mapping_codes), ("kind", "=", "mapping"), ("visibility", "=", "public"),
        ]) if mapping_codes else Document.browse()
        if set(mappings.mapped("code")) != set(mapping_codes):
            raise ValidationError("One or more Mapping references could not be resolved by code.")
        transfer_refs = {
            "format": _PACKAGE_FORMAT,
            "schema_version": manifest["schema_version"],
            "source_version_no": item["source_version_no"],
            "exported_at": manifest["exported_at"],
        }
        version = Version.create({
            "document_id": document.id,
            "version_no": document._next_version_number(),
            "state": "draft",
            "markdown_body": item["_body"],
            "catalog_snapshot_json": Version._normalize_catalog_snapshot(self._metadata_payload(item)),
            "source_refs_json": json.dumps({"knowledge_package": transfer_refs}, ensure_ascii=False, sort_keys=True),
            "change_summary": f"Imported from Knowledge package source version {item['source_version_no']}.",
            "based_on_version_id": document.current_published_version_id.id or False,
        })
        version.write({
            "mapping_ids": [(6, 0, mappings.ids)],
            "public_skill_ids": [(5, 0, 0)],
            "associations_snapshotted": True,
        })
        return ("new" if not document.current_published_version_id else "update"), version, "Draft created; publish requires administrator confirmation."

    def action_import_drafts(self):
        self._check_operation("import")
        if self.state != "preview" or not self.upload_file:
            raise UserError("Validate a package before importing it as Drafts.")
        manifest, items = self._read_package(self.upload_file)
        results_by_code = {}
        ordered_items = sorted(items, key=lambda item: (item.get("kind") != "mapping", item.get("code", "")))
        for item in ordered_items:
            key = item.get("code") or f"(item-{len(results_by_code) + 1})"
            if item.get("_error"):
                results_by_code[key] = {"code": key, "kind": item.get("kind", ""), "status": "failed", "message": item["_error"]}
                continue
            try:
                with self.env.cr.savepoint():
                    status, version, message = self._import_one_as_draft(manifest, item)
                    results_by_code[key] = {
                        "code": key,
                        "kind": item["kind"],
                        "status": status,
                        "message": message,
                        "source_version_no": item["source_version_no"],
                        "version_id": version.id if version else False,
                    }
            except Exception as error:
                _logger.info("Knowledge package import failed for %s: %s", key, error)
                results_by_code[key] = {
                    "code": key,
                    "kind": item["kind"],
                    "status": "failed",
                    "message": str(error) or error.__class__.__name__,
                    "source_version_no": item.get("source_version_no", 0),
                }
        ordered_results = sorted(results_by_code.values(), key=lambda value: (value.get("kind") != "mapping", value.get("code", "")))
        self._replace_result_lines(ordered_results)
        failed = sum(value["status"] == "failed" for value in ordered_results)
        staged = sum(value["status"] in ("new", "update", "draft") for value in ordered_results)
        skipped = sum(value["status"] == "skip" for value in ordered_results)
        self.write({"state": "drafts", "summary": f"Import complete: {staged} Draft(s), {skipped} skipped, {failed} failed. Published versions are unchanged until confirmed."})
        return self._open_action(self)

    def action_publish_ready(self):
        self._check_operation("import")
        if self.state != "drafts":
            raise UserError("Import package objects as Drafts before publishing.")
        lines = self.result_line_ids.filtered(lambda line: line.status in ("new", "update", "draft") and line.version_id)
        lines = lines.sorted(key=lambda line: (line.kind != "mapping", line.code))
        published_mapping_codes = set()
        for line in lines:
            try:
                with self.env.cr.savepoint():
                    version = line.version_id.exists()
                    if not version or version.state != "draft":
                        raise UserError("The staged Draft no longer exists or is no longer editable.")
                    if line.kind == "skill":
                        for mapping in version.mapping_ids:
                            if not mapping.current_published_version_id and mapping.code not in published_mapping_codes:
                                raise ValidationError(f"Mapping {mapping.code} must be published before this Skill.")
                    version.action_publish()
                    if line.kind == "mapping":
                        published_mapping_codes.add(line.code)
                    line.write({"status": "published", "message": f"Published target version {version.version_no}."})
            except Exception as error:
                _logger.info("Knowledge package publish failed for %s: %s", line.code, error)
                line.write({"status": "failed", "message": str(error) or error.__class__.__name__})
        failed = len(self.result_line_ids.filtered(lambda line: line.status == "failed"))
        published = len(self.result_line_ids.filtered(lambda line: line.status == "published"))
        self.write({"state": "done", "summary": f"Publication complete: {published} published, {failed} failed. Historical versions are retained."})
        return self._open_action(self)

    def action_download_export(self):
        self._check_operation("export")
        self.ensure_one()
        if not self.download_file:
            raise UserError("The export package is not ready.")
        attachment = self.env["ir.attachment"].create({
            "name": self.download_filename,
            "type": "binary",
            "datas": self.download_file,
            "mimetype": "application/zip",
            "res_model": self._name,
            "res_id": self.id,
            "public": False,
        })
        return {"type": "ir.actions.act_url", "url": f"/web/content/{attachment.id}?download=true", "target": "self"}


class WdAgentKnowledgeTransferResult(models.TransientModel):
    _name = "wd.agent.knowledge.transfer.result"
    _description = "BeeSmart Agent Knowledge Transfer Result"
    _order = "kind, code"

    wizard_id = fields.Many2one("wd.agent.knowledge.transfer.wizard", required=True, ondelete="cascade")
    code = fields.Char(readonly=True)
    kind = fields.Selection([( "mapping", "Business Mapping"), ("skill", "Public Skill")], readonly=True)
    status = fields.Selection(
        [("new", "New"), ("update", "Update"), ("skip", "Skipped"), ("draft", "Draft"), ("published", "Published"), ("failed", "Failed")],
        required=True,
        readonly=True,
    )
    source_version_no = fields.Integer(readonly=True)
    version_id = fields.Many2one("wd.agent.knowledge.version", readonly=True)
    message = fields.Text(readonly=True)
