import contextvars
from contextlib import contextmanager
from datetime import timedelta
import json
import logging
import uuid
from itertools import islice
from types import SimpleNamespace

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.osv import expression
from .business_api_registry import business_api_handler_is_executing
from .view_generator_utils import AgentInternalAccessError


_RESULT_TTL_DAYS = 30
_logger = logging.getLogger(__name__)
_ROW_BATCH_SIZE = 500
_RESULT_ROW_AUTHORIZATION_SCOPE = contextvars.ContextVar(
    "wd_agent_result_row_authorization_scope", default=None,
)
_RESOURCE_PREFIXES = {
    "ir.actions.act_window": "[BeeSmart Agent Action]",
    "ir.ui.view": "[BeeSmart Agent View]",
}


class NullableInteger(fields.Integer):
    """Integer storage which keeps SQL NULL distinct from numeric zero."""

    def convert_to_column(self, value, record, values=None, validate=True):
        if value is None or value is False:
            return None
        return int(value)

    def convert_to_cache(self, value, record, validate=True):
        if value is None or value is False:
            return None
        return int(value)

    def convert_to_record(self, value, record):
        return False if value is None else value


class NullableFloat(fields.Float):
    """Double-precision storage which keeps SQL NULL distinct from zero."""

    def convert_to_column(self, value, record, values=None, validate=True):
        if value is None or value is False:
            return None
        return float(value)

    def convert_to_cache(self, value, record, validate=True):
        if value is None or value is False:
            return None
        return float(value)

    def convert_to_record(self, value, record):
        return False if value is None else value


class WdAgentResultSet(models.Model):
    _name = "wd.agent.result.set"
    _description = "BeeSmart Agent Temporary Result Set"
    _log_access = False
    _order = "id"

    result_ref = fields.Char(required=True, index=True, copy=False)
    owner_id = fields.Integer(required=True, index=True, copy=False)
    run_key = fields.Char(required=True, index=True, copy=False)
    company_ids_json = fields.Json(required=True, default=list, copy=False)
    schema_json = fields.Json(required=True, default=list, copy=False)
    row_count = fields.Integer(required=True, default=0, copy=False)
    resource_refs_json = fields.Json(required=True, default=list, copy=False)
    authorization_manifest_json = fields.Json(
        default=False,
        copy=False,
        groups="base.group_system",
        readonly=True,
    )
    created_at = fields.Datetime(required=True, index=True, copy=False)
    expires_at = fields.Datetime(required=True, index=True, copy=False)

    _sql_constraints = [
        ("result_ref_unique", "unique(result_ref)", "Result references must be unique."),
    ]

    def _search(self, domain, offset=0, limit=None, order=None):
        if not self.env.su:
            candidates = self.sudo().search([
                ("owner_id", "=", self.env.uid),
                ("expires_at", ">", fields.Datetime.now()),
            ])
            usable_ids = []
            for header in candidates:
                try:
                    self._check_source_authorization(header)
                except AgentInternalAccessError:
                    continue
                usable_ids.append(header.id)
            domain = expression.AND([domain or [], [
                ("owner_id", "=", self.env.uid),
                ("expires_at", ">", fields.Datetime.now()),
                ("id", "in", usable_ids or [0]),
            ]])
        return super()._search(domain, offset=offset, limit=limit, order=order)

    def _check_direct_header_access(self, records):
        if self.env.su or not records:
            return True
        now = fields.Datetime.now()
        persisted = self.sudo().browse(records.ids).exists()
        for header in persisted:
            if header.owner_id != self.env.uid:
                _logger.warning("WD_AGENT_RESOURCE_ACCESS_DENIED %s", {
                    "check_layer": "local_data_workspace_owner",
                    "model": self._name,
                    "resource_id": header.id,
                    "owner_id": header.owner_id,
                    "user_id": self.env.uid,
                    "denial_reason": "result_owner_mismatch",
                })
                raise AgentInternalAccessError(
                    "The result reference is unavailable.",
                    model=self._name, field="owner_id", operation="read",
                    check_layer="local_data_workspace_owner",
                    denial_reason="result_owner_mismatch",
                    condition="the current Odoo user must match the Dataset Header owner_id",
                )
            if not header.expires_at or header.expires_at <= now:
                _logger.info("WD_AGENT_RESOURCE_EXPIRED %s", {
                    "check_layer": "local_data_workspace_ttl",
                    "model": self._name,
                    "resource_id": header.id,
                    "user_id": self.env.uid,
                    "denial_reason": "resource_expired",
                })
                raise AgentInternalAccessError(
                    "The result reference has expired.",
                    model=self._name, field="expires_at", operation="read",
                    check_layer="local_data_workspace_ttl",
                    denial_reason="resource_expired",
                    condition="the Dataset Header expiry must be later than the current time",
                )
            self._check_source_authorization(header)
        return True

    def read(self, fields=None, load="_classic_read"):
        self._check_direct_header_access(self)
        return super().read(fields=fields, load=load)

    def web_read(self, specification):
        self._check_direct_header_access(self)
        return super().web_read(specification)

    def export_data(self, fields_to_export):
        self._check_direct_header_access(self)
        return super().export_data(fields_to_export)

    @api.model
    def _create_internal(self, run_key=None, schema_json=None, result_ref=None,
                         authorization_manifest=None):
        """Create a result header for the current user through the internal path."""
        if not run_key:
            run_key = uuid.uuid4().hex
        if not isinstance(run_key, str):
            raise ValidationError("A result run key must be text.")
        if result_ref is not None and not isinstance(result_ref, str):
            raise ValidationError("A result reference must be text.")

        created_at = fields.Datetime.now()
        if isinstance(schema_json, dict) and isinstance(schema_json.get("columns"), list):
            stored_schema = schema_json
        else:
            schema_columns = schema_json if schema_json is not None else []
            stored_schema = {"columns": schema_columns}
        stored_manifest = authorization_manifest or {
            "version": 1,
            "kind": "internal",
            "company_ids": list(self.env.companies.ids),
            "models": {},
        }
        values = {
            "result_ref": result_ref or uuid.uuid4().hex,
            "owner_id": self.env.uid,
            "run_key": run_key,
            "company_ids_json": stored_manifest.get("company_ids", list(self.env.companies.ids)),
            # Odoo 的 Json 转换器会把所有假值（包括空数组）映射为 SQL NULL。
            "schema_json": stored_schema,
            "row_count": 0,
            "resource_refs_json": {"resources": []},
            "authorization_manifest_json": stored_manifest,
            "created_at": created_at,
            "expires_at": created_at + timedelta(days=_RESULT_TTL_DAYS),
        }
        return self.sudo().create(values)

    @api.model
    def _create_business_api_dataset_internal(self, *, scope, columns, rows, run_key, summary):
        """Persist trusted API rows as a current-user Dataset inside Dispatcher scope."""
        if not business_api_handler_is_executing():
            raise AccessError("Business API Datasets may only be created by the trusted Dispatcher.")
        self.env["wd.agent.access"]._run_fresh_authorization_check(
            "wd.agent.access", "_require_local_data_workspace_enabled",
        )
        self.env["wd.agent.access"]._check_agent_capability("agent.use")
        self.env["wd.agent.api.registry"]._validate_dataset_scope_structure(scope)
        if not isinstance(run_key, str) or not run_key:
            raise ValidationError("A current Run is required for Business API Dataset delivery.")
        if not isinstance(columns, list) or not columns or len(columns) > 32:
            raise ValidationError("A Business API Dataset must have between 1 and 32 columns.")
        if not isinstance(summary, dict):
            raise ValidationError("A Business API Dataset summary must be an object.")

        manifest = {
            "version": 2,
            "kind": "business_api",
            "company_ids": list(scope["company_ids"]),
            "models": {},
            "business_api_scopes": [scope],
        }
        schema_json = {
            "columns": columns,
            "source": {
                "kind": "business_api",
                "api_code": scope["api_code"],
                "query": scope["arguments"],
                "summary": summary,
            },
        }
        public_columns = [
            {key: column[key] for key in ("key", "label", "type", "visible", "sortable", "searchable") if key in column}
            for column in columns
        ]
        result_ref = uuid.uuid4().hex
        with self.env.cr.savepoint():
            header = self._create_internal(
                run_key=run_key,
                schema_json=schema_json,
                result_ref=result_ref,
                authorization_manifest=manifest,
            )
            iterator = iter(rows)
            while True:
                batch = list(islice(iterator, _ROW_BATCH_SIZE))
                if not batch:
                    break
                self._create_rows_internal(result_ref, batch, run_key=run_key)
            header.invalidate_recordset(["row_count"])
            if header.row_count != self.env["wd.agent.result.row"].sudo().search_count([
                ("result_set_id", "=", header.id), ("owner_id", "=", self.env.uid),
            ]):
                raise ValidationError("The complete Business API Dataset could not be persisted.")
        return {
            "result_ref": result_ref,
            "row_count": header.row_count,
            "schema": public_columns,
            "source": {"api_code": scope["api_code"], "query": scope["arguments"]},
            "summary": summary,
            "delivery": "local_data_workspace",
        }

    @api.model
    def _get_header_internal(self, result_ref, run_key=None, validate_source=True):
        """Resolve only the current user's unexpired result for this run."""
        if not isinstance(result_ref, str) or not result_ref:
            raise AgentInternalAccessError(
                "The result reference is unavailable.",
                model=self._name, field="result_ref", operation="read",
                check_layer="local_data_workspace_reference_validation",
                denial_reason="result_reference_is_empty_or_not_text",
                condition="result_ref must be a nonempty string",
            )
        domain = [
            ("result_ref", "=", result_ref),
            ("owner_id", "=", self.env.uid),
            ("expires_at", ">", fields.Datetime.now()),
        ]
        if run_key is not None:
            domain.append(("run_key", "=", run_key))
        header = self.sudo().search(domain, limit=1)
        if not header:
            historical_domain = [
                ("result_ref", "=", result_ref),
                ("owner_id", "=", self.env.uid),
            ]
            if run_key is not None:
                historical_domain.append(("run_key", "=", run_key))
            historical_header = self.sudo().search(historical_domain, limit=1)
            if historical_header and historical_header.expires_at and historical_header.expires_at <= fields.Datetime.now():
                _logger.info("WD_AGENT_RESOURCE_EXPIRED %s", {
                    "check_layer": "local_data_workspace_ttl",
                    "model": self._name,
                    "user_id": self.env.uid,
                    "denial_reason": "resource_expired",
                })
                denial_reason = "resource_expired"
                field_name = "expires_at"
                condition = "the matching owner and Run Header has expired"
            else:
                _logger.warning("WD_AGENT_RESOURCE_ACCESS_DENIED %s", {
                    "check_layer": "local_data_workspace_owner_scope",
                    "model": self._name,
                    "user_id": self.env.uid,
                    "denial_reason": "no_header_matched_owner_run_and_expiry",
                })
                denial_reason = "no_header_matched_the_owner_run_and_expiry_domain"
                field_name = "result_ref,owner_id,expires_at,run_key"
                condition = (
                    "result_ref matches, owner_id equals the current Odoo user, "
                    "expires_at is in the future"
                    + (", and run_key equals the current task" if run_key is not None else "")
                )
            raise AgentInternalAccessError(
                "The result reference is unavailable.",
                model=self._name, field=field_name,
                operation="read", check_layer="local_data_workspace_owner_scope",
                denial_reason=denial_reason,
                condition=condition,
            )
        if validate_source:
            self._check_source_authorization(header)
        return header

    @api.model
    def _merge_authorization_manifests(self, manifests):
        """Return the server-side union of validated source manifests."""
        models = {}
        companies = set()
        business_api_scopes = {}
        for manifest in manifests:
            if not isinstance(manifest, dict) or manifest.get("version") not in {1, 2}:
                raise AgentInternalAccessError(
                    "The result reference is unavailable.", model=self._name,
                    field="authorization_manifest_json", operation="read",
                    check_layer="local_data_workspace_manifest_integrity",
                    denial_reason="manifest_missing_or_unknown_version",
                    condition="each input Header must contain a supported server-side authorization manifest",
                )
            manifest_version = manifest.get("version")
            expected_keys = {"version", "kind", "company_ids", "models"}
            if manifest_version == 2:
                expected_keys.add("business_api_scopes")
            if set(manifest) != expected_keys:
                raise AgentInternalAccessError(
                    "The result reference is unavailable.", model=self._name,
                    field="authorization_manifest_json", operation="read",
                    check_layer="local_data_workspace_manifest_integrity",
                    denial_reason="manifest_has_unknown_or_missing_keys",
                    condition="the authorization manifest must contain exactly the keys for its declared version",
                )
            allowed_kinds = {"source", "derived", "internal"} if manifest_version == 1 else {
                "business_api", "derived", "internal",
            }
            if manifest.get("kind") not in allowed_kinds:
                raise AgentInternalAccessError(
                    "The result reference is unavailable.", model=self._name,
                    field="authorization_manifest_json", operation="read",
                    check_layer="local_data_workspace_manifest_integrity",
                    denial_reason="manifest_kind_invalid",
                    condition="manifest kind must be valid for its authorization manifest version",
                )
            company_ids = manifest.get("company_ids")
            if not isinstance(company_ids, list) or any(type(item) is not int or item <= 0 for item in company_ids):
                raise AgentInternalAccessError(
                    "The result reference is unavailable.", model=self._name,
                    field="authorization_manifest_json", operation="read",
                    check_layer="local_data_workspace_manifest_integrity",
                    denial_reason="manifest_company_ids_invalid",
                    condition="manifest company_ids must be an array of positive Odoo IDs",
                )
            companies.update(company_ids)
            if manifest_version == 2:
                scopes = manifest.get("business_api_scopes")
                if not isinstance(scopes, list):
                    raise AgentInternalAccessError(
                        "The result reference is unavailable.", model=self._name,
                        field="authorization_manifest_json", operation="read",
                        check_layer="local_data_workspace_manifest_integrity",
                        denial_reason="business_api_scopes_invalid",
                        condition="version 2 business_api_scopes must be an array",
                    )
                for scope in scopes:
                    self.env["wd.agent.api.registry"]._validate_dataset_scope_structure(scope)
                    key = json.dumps(scope, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                    business_api_scopes[key] = scope
            source_models = manifest.get("models") or {}
            if not isinstance(source_models, dict):
                raise AgentInternalAccessError(
                    "The result reference is unavailable.", model=self._name,
                    field="authorization_manifest_json", operation="read",
                    check_layer="local_data_workspace_manifest_integrity",
                    denial_reason="manifest_models_invalid",
                    condition="manifest models must be a mapping of model names to exact record IDs and field paths",
                )
            for model_name, source in source_models.items():
                if not isinstance(source, dict) or set(source) != {"record_ids", "field_paths", "relations"}:
                    raise AgentInternalAccessError(
                        "The result reference is unavailable.", model=self._name,
                        field="authorization_manifest_json", operation="read",
                        check_layer="local_data_workspace_manifest_integrity",
                        denial_reason="manifest_source_invalid",
                        condition="each source model entry must contain record_ids and field_paths arrays",
                    )
                current = models.setdefault(model_name, {
                    "record_ids": set(), "field_paths": set(), "relations": {},
                })
                ids = source.get("record_ids")
                paths = source.get("field_paths")
                relations = source.get("relations")
                if (not isinstance(ids, list) or any(type(item) is not int or item <= 0 for item in ids)
                        or not isinstance(paths, list) or any(not isinstance(item, str) or not item for item in paths)
                        or not isinstance(relations, list)):
                    raise AgentInternalAccessError(
                        "The result reference is unavailable.", model=self._name,
                        field="authorization_manifest_json", operation="read",
                        check_layer="local_data_workspace_manifest_integrity",
                        denial_reason="manifest_source_shape_invalid",
                        condition="source IDs, field paths, and relation edges must follow the version 1 manifest schema",
                    )
                current["record_ids"].update(ids)
                current["field_paths"].update(paths)
                for relation in relations:
                    if (not isinstance(relation, dict) or set(relation) != {"field", "model", "record_ids"}
                            or not isinstance(relation.get("field"), str)
                            or not relation["field"] or not isinstance(relation.get("model"), str)
                            or not isinstance(relation.get("record_ids"), list)
                            or any(type(item) is not int or item <= 0 for item in relation["record_ids"])):
                        raise AgentInternalAccessError(
                            "The result reference is unavailable.", model=self._name,
                            field="authorization_manifest_json", operation="read",
                            check_layer="local_data_workspace_manifest_integrity",
                            denial_reason="manifest_relation_shape_invalid",
                            condition="relation edges must contain a field, target model and exact positive target record IDs",
                        )
                    key = (relation["field"], relation["model"])
                    current["relations"].setdefault(key, set()).update(relation["record_ids"])
        result = {
            "version": 2 if business_api_scopes else 1,
            "kind": "derived" if models or business_api_scopes else "internal",
            "company_ids": sorted(companies),
            "models": {
                name: {"record_ids": sorted(value["record_ids"]),
                       "field_paths": sorted(value["field_paths"]),
                       "relations": [
                           {"field": field_name, "model": target_model, "record_ids": sorted(ids)}
                           for (field_name, target_model), ids in sorted(value["relations"].items())
                       ]}
                for name, value in sorted(models.items())
            },
        }
        if business_api_scopes:
            result["business_api_scopes"] = [business_api_scopes[key] for key in sorted(business_api_scopes)]
        return result

    @api.model
    def _check_source_authorization(self, header, _fresh=False, _force_fresh=False):
        """Recheck all current authorization for a Dataset before its values leave Odoo."""
        if not _fresh:
            # 外层请求可能处于较长的 REPEATABLE READ 事务中。新建只读游标时，
            # 仅传入受保护的来源快照，使其他 Worker 已提交的撤权能够被观察到。
            snapshot = SimpleNamespace(
                id=header.id,
                authorization_manifest_json=header.authorization_manifest_json,
                company_ids_json=header.company_ids_json,
            )
            return self.env["wd.agent.access"]._run_fresh_authorization_check(
                self._name, "_check_source_authorization", snapshot, _fresh=True,
                _force_fresh=_force_fresh,
            )
        if not self.env["wd.agent.access"]._local_data_workspace_enabled():
            raise AgentInternalAccessError(
                "The result reference is unavailable.", model=self._name,
                field="wd_agent.local_data_workspace_enabled", operation="read",
                check_layer="local_data_workspace_configuration",
                denial_reason="local_data_workspace_disabled",
                condition="the system administrator must enable Local Data Workspace",
            )
        manifest = header.authorization_manifest_json
        manifest_version = manifest.get("version") if isinstance(manifest, dict) else None
        expected_keys = {"version", "kind", "company_ids", "models"}
        if manifest_version == 2:
            expected_keys.add("business_api_scopes")
        valid_kinds = {"source", "derived", "internal"} if manifest_version == 1 else {
            "business_api", "derived", "internal",
        }
        if (not isinstance(manifest, dict) or manifest_version not in {1, 2}
                or manifest.get("kind") not in valid_kinds
                or not isinstance(manifest.get("models"), dict)
                or not isinstance(manifest.get("company_ids"), list)
                or any(type(item) is not int or item <= 0 for item in manifest.get("company_ids", []))
                or set(manifest) != expected_keys
                or (manifest_version == 2 and not isinstance(manifest.get("business_api_scopes"), list))):
            raise AgentInternalAccessError(
                "The result reference is unavailable.", model=self._name,
                field="authorization_manifest_json", operation="read",
                check_layer="local_data_workspace_manifest_integrity",
                denial_reason="manifest_missing_malformed_or_unsupported",
                condition="a supported version 1 or 2 authorization manifest is required for every Dataset",
            )
        if set(manifest["company_ids"]) != set(header.company_ids_json or []):
            raise AgentInternalAccessError(
                "The result reference is unavailable.", model=self._name,
                field="company_ids_json", operation="read",
                check_layer="local_data_workspace_manifest_integrity",
                denial_reason="company_scope_manifest_mismatch",
                condition="Header company scope must equal the protected authorization manifest company scope",
            )
        if not self.env["wd.agent.access"]._has_agent_capability("agent.use"):
            raise AgentInternalAccessError(
                "The result reference is unavailable.", model=self._name,
                field="authorization_manifest_json", operation="read",
                check_layer="agent_capability", denial_reason="agent_use_capability_missing",
                condition="the current user must retain agent.use to read an Agent Dataset",
            )
        user_company_ids = set(self.env.user.company_ids.ids)
        active_company_ids = set(self.env.companies.ids)
        company_ids = manifest["company_ids"]
        if (any(type(item) is not int or item <= 0 for item in company_ids)
                or not set(company_ids).issubset(user_company_ids)
                or not set(company_ids).issubset(active_company_ids)):
            raise AgentInternalAccessError(
                "The result reference is unavailable.", model=self._name,
                field="company_ids_json", operation="read",
                check_layer="local_data_workspace_company_scope",
                denial_reason="source_company_not_currently_authorized",
                condition="all source companies must remain in both the user's current companies and active Odoo company context",
            )
        business_api_scopes = manifest.get("business_api_scopes", [])
        if manifest["kind"] == "internal":
            if manifest["models"] or business_api_scopes:
                raise AgentInternalAccessError(
                    "The result reference is unavailable.", model=self._name,
                    field="authorization_manifest_json", operation="read",
                    check_layer="local_data_workspace_manifest_integrity",
                    denial_reason="internal_manifest_contains_business_sources",
                    condition="internal datasets are only valid when they contain no business API or model sources",
                )
            return True
        if not manifest["models"] and not business_api_scopes:
            raise AgentInternalAccessError(
                "The result reference is unavailable.", model=self._name,
                field="authorization_manifest_json", operation="read",
                check_layer="local_data_workspace_manifest_integrity",
                denial_reason="source_manifest_has_no_models",
                condition="source and derived manifests must retain at least one API scope or model source, including empty query results",
            )

        access = self.env["wd.agent.access"]
        for model_name, source in manifest["models"].items():
            ids = source.get("record_ids") if isinstance(source, dict) else None
            paths = source.get("field_paths") if isinstance(source, dict) else None
            relations = source.get("relations") if isinstance(source, dict) else None
            if (not isinstance(source, dict) or set(source) != {"record_ids", "field_paths", "relations"}
                    or not isinstance(model_name, str) or model_name not in self.env.registry.models
                    or not isinstance(ids, list) or any(type(item) is not int or item <= 0 for item in ids)
                    or not isinstance(paths, list) or any(not isinstance(item, str) or not item for item in paths)
                    or not isinstance(relations, list)):
                raise AgentInternalAccessError(
                    "The result reference is unavailable.", model=self._name,
                    field="authorization_manifest_json", operation="read",
                    check_layer="local_data_workspace_manifest_integrity",
                    denial_reason="source_model_entry_malformed",
                    condition="every source entry must identify a registered model, exact IDs, field paths, and relation edges",
                )
            source_model = self.env[model_name]
            for relation in relations:
                if (not isinstance(relation, dict) or set(relation) != {"field", "model", "record_ids"}
                        or not isinstance(relation.get("field"), str)
                        or not isinstance(relation.get("model"), str) or relation["model"] not in manifest["models"]
                        or not isinstance(relation.get("record_ids"), list)
                        or any(type(item) is not int or item <= 0 for item in relation["record_ids"])):
                    raise AgentInternalAccessError(
                        "The result reference is unavailable.", model=self._name,
                        field="authorization_manifest_json", operation="read",
                        check_layer="local_data_workspace_manifest_integrity",
                        denial_reason="source_relation_entry_malformed",
                        condition="each relation target must be present as an independently authorized source model entry",
                    )
                field = source_model._fields.get(relation["field"])
                if not field or not field.relational or field.comodel_name != relation["model"]:
                    raise AgentInternalAccessError(
                        "The result reference is unavailable.", model=self._name,
                        field="authorization_manifest_json", operation="read",
                        check_layer="local_data_workspace_manifest_integrity",
                        denial_reason="source_relation_no_longer_matches_model_schema",
                        condition="each recorded relation edge must match the active source model field definition",
                    )
                if not set(relation["record_ids"]).issubset(set(manifest["models"][relation["model"]].get("record_ids", []))):
                    raise AgentInternalAccessError(
                        "The result reference is unavailable.", model=self._name,
                        field="authorization_manifest_json", operation="read",
                        check_layer="local_data_workspace_manifest_integrity",
                        denial_reason="relation_target_ids_missing_from_source_set",
                        condition="relation edge IDs must be included in the target model's authorized record ID set",
                    )
            try:
                access._check_model_operation(model_name, "read")
                current_model = source_model
                for path in paths:
                    current_model = source_model
                    for part in path.replace("/", ".").split("."):
                        field = current_model._fields.get(part)
                        if not field:
                            raise AccessError("Source field is no longer available.")
                        current_model.check_field_access_rights("read", [part])
                        if field.relational and field.comodel_name:
                            access._check_model_operation(field.comodel_name, "read")
                            current_model = self.env[field.comodel_name]
                if ids:
                    for offset in range(0, len(ids), _ROW_BATCH_SIZE):
                        batch_ids = ids[offset:offset + _ROW_BATCH_SIZE]
                        access._check_model_operation(
                            model_name, "read", records=source_model.browse(batch_ids),
                        )
                # 通过已授权关联字段读取的记录可能已归档。`active_test` 只是搜索便利条件，
                # 不是访问规则；不能因此把有效关联误判为撤权，同时仍保留当前用户 ACL 和 Record Rules。
                        visible_ids = set(source_model.with_context(active_test=False).search(
                            [("id", "in", batch_ids)],
                        ).ids)
                        if visible_ids != set(batch_ids):
                            raise AccessError("One or more source records are no longer visible.")
            except Exception as exc:
                _logger.info("WD_AGENT_DATASET_SOURCE_AUTHORIZATION_DENIED %s", {
                    "header_id": header.id, "user_id": self.env.uid,
                    "source_model": model_name, "denial_reason": type(exc).__name__,
                })
                raise AgentInternalAccessError(
                    "The result reference is unavailable.", model=model_name,
                    field=None, operation="read",
                    check_layer="local_data_workspace_source_authorization",
                    denial_reason="source_access_no_longer_authorized",
                    condition="current Agent Object Access, ACL, field access, Record Rules and company scope must permit every recorded source ID and field path",
                ) from exc
        if manifest["kind"] == "business_api" and (manifest_version != 2 or len(business_api_scopes) != 1 or manifest["models"]):
            raise AgentInternalAccessError(
                "The result reference is unavailable.", model=self._name,
                field="authorization_manifest_json", operation="read",
                check_layer="local_data_workspace_manifest_integrity",
                denial_reason="business_api_manifest_shape_invalid",
                condition="a base Business API Dataset must contain exactly one trusted API scope and no inferred ORM source models",
            )
        for scope in business_api_scopes:
            self.env["wd.agent.api.registry"]._check_dataset_scope_manifest(scope)
        return True

    def _set_authorization_manifest_internal(self, header_id, manifest):
        header = self.sudo().browse(header_id).exists()
        if not header or header.owner_id != self.env.uid:
            raise AgentInternalAccessError(
                "The result reference is unavailable.", model=self._name,
                field="owner_id", operation="write",
                check_layer="local_data_workspace_owner_scope",
                denial_reason="manifest_header_missing_or_not_owned",
                condition="only the current Run owner may finalize the server-generated manifest",
            )
        if not isinstance(manifest, dict) or manifest.get("version") != 1:
            raise ValidationError("A versioned authorization manifest is required.")
        header.sudo().write({"authorization_manifest_json": manifest})
        return True

    @api.model
    def _create_rows_internal(self, result_ref, rows, run_key=None):
        """Persist rows for one current-user result set without exposing row IDs."""
        if not isinstance(result_ref, str) or not isinstance(rows, list):
            raise ValidationError("A result reference and a row list are required.")
        header = self._get_header_internal(result_ref, run_key=run_key, validate_source=False)

        row_model = self.env["wd.agent.result.row"].sudo()
        slot_fields = {
            f"{kind}_{position:02d}"
            for kind in ("char", "integer", "float", "date", "datetime", "boolean")
            for position in range(1, 33)
        }
        sequence = row_model.search_count([
            ("result_set_id", "=", header.id),
            ("owner_id", "=", header.owner_id),
        ])
        for offset in range(0, len(rows), _ROW_BATCH_SIZE):
            batch = rows[offset:offset + _ROW_BATCH_SIZE]
            values_list = []
            for index, row_values in enumerate(batch):
                if not isinstance(row_values, dict) or set(row_values) - slot_fields:
                    raise ValidationError("Result rows may only contain typed column slots.")
                values_list.append({
                    **row_values,
                    "result_set_id": header.id,
                    "owner_id": header.owner_id,
                    "sequence": sequence + offset + index,
                })
            if values_list:
                row_model.create(values_list)

        new_count = sequence + len(rows)
        header.write({"row_count": new_count})
        return {"result_ref": result_ref, "row_count": new_count}

    @api.model
    def _register_resources_internal(self, header_id, resources):
        """Register only generated Action/View IDs on a current-user header."""
        if not isinstance(resources, list):
            raise ValidationError("Generated resources must be a list.")
        header = self.sudo().browse(header_id).exists()
        if not header or (self.env.uid != 1 and header.owner_id != self.env.uid):
            raise AgentInternalAccessError(
                "The result reference is unavailable.",
                model=self._name, field="owner_id", operation="write",
                check_layer="local_data_workspace_resource_registration",
                denial_reason=("header_missing" if not header else "header_owner_differs_from_current_user"),
                condition="header must exist and be owned by the current user (UID 1 is the internal exception)",
            )

        stored_resources = header.resource_refs_json or {}
        current = list(stored_resources.get("resources", [])) if isinstance(stored_resources, dict) else list(stored_resources)
        seen = {(item.get("model"), item.get("id")) for item in current if isinstance(item, dict)}
        for item in resources:
            if not isinstance(item, dict):
                raise ValidationError("A generated resource reference is invalid.")
            model_name, record_id = item.get("model"), item.get("id")
            if model_name not in _RESOURCE_PREFIXES or type(record_id) is not int or record_id <= 0:
                raise ValidationError("Only generated Action and View IDs may be registered.")
            key = (model_name, record_id)
            if key not in seen:
                current.append({"model": model_name, "id": record_id})
                seen.add(key)
        header.write({"resource_refs_json": {"resources": current}})

    @api.model
    def _cron_cleanup(self):
        """Clean expired, registered resources, rows and headers in that order."""
        now = fields.Datetime.now()
        headers = self.sudo().search([("expires_at", "<=", now)], order="id")
        actions_model = self.env["ir.actions.act_window"].sudo()
        views_model = self.env["ir.ui.view"].sudo()
        row_model = self.env["wd.agent.result.row"].sudo()
        menus_model = self.env["ir.ui.menu"].sudo()
        cleaned_headers = 0
        cleaned_rows = 0
        cleaned_resources = 0

        for header in headers:
            stored_resources = header.resource_refs_json or {}
            refs = stored_resources.get("resources", []) if isinstance(stored_resources, dict) else stored_resources
            action_refs = [item for item in refs if isinstance(item, dict) and item.get("model") == "ir.actions.act_window"]
            view_refs = [item for item in refs if isinstance(item, dict) and item.get("model") == "ir.ui.view"]
            blocked = False

            legacy_source_actions = []
            for item in action_refs:
                action = actions_model.browse(item.get("id", 0)).exists()
                if (
                    action
                    and action.res_model != "wd.agent.result.row"
                    and action.name
                    and action.name.startswith(_RESOURCE_PREFIXES["ir.actions.act_window"])
                    and self._is_owned_generated_resource(action, item, header.owner_id, header=header)
                ):
                    legacy_source_actions.append(action)
            if legacy_source_actions:
        # 过期的 Header/Action 注册仍作为轻量失效链接标记保留。
        # 若删除，旧 URL 会失去服务端 Agent 标记，可能回退到原业务模型的默认视图。
                continue

            for item in action_refs:
                record = actions_model.browse(item.get("id", 0)).exists()
                if not record:
                    continue
                if not self._is_owned_generated_resource(record, item, header.owner_id, header=header):
                    blocked = True
                    continue
                menu_ref = f"ir.actions.act_window,{record.id}"
                if menus_model.search_count([("action", "=", menu_ref)]):
                    blocked = True
                    continue
                record.unlink()
                cleaned_resources += 1

            for item in view_refs:
                record = views_model.browse(item.get("id", 0)).exists()
                if not record:
                    continue
                if not self._is_owned_generated_resource(record, item, header.owner_id, header=header):
                    blocked = True
                    continue
                if record.inherit_children_ids:
                    blocked = True
                    continue
                action_refs_count = actions_model.search_count([("view_id", "=", record.id)])
                action_view_refs_count = self.env["ir.actions.act_window.view"].sudo().search_count([
                    ("view_id", "=", record.id),
                ])
                if action_refs_count or action_view_refs_count:
                    blocked = True
                    continue
                record.unlink()
                cleaned_resources += 1

            if blocked:
                continue

            expired_rows = row_model.search([
                ("result_set_id", "=", header.id),
                ("owner_id", "=", header.owner_id),
            ])
            cleaned_rows += len(expired_rows)
            expired_rows.unlink()
            owner_id = header.owner_id
            header.unlink()
            cleaned_headers += 1
            self._cleanup_owner_group(owner_id)

        return {
            "headers": cleaned_headers,
            "rows": cleaned_rows,
            "resources": cleaned_resources,
        }

    @api.model
    def _is_owned_generated_resource(self, record, item, owner_id, *, header=None):
        prefix = _RESOURCE_PREFIXES.get(item.get("model"))
        expected_name = f"{prefix} {owner_id} "
        if (
            not prefix
            or not header
            or header.owner_id != owner_id
            or not isinstance(record.name, str)
            or not record.name.startswith(expected_name)
        ):
            return False
        refs_value = header.resource_refs_json or {}
        refs = refs_value.get("resources", []) if isinstance(refs_value, dict) else []
        return any(
            isinstance(ref, dict)
            and ref.get("model") == item.get("model")
            and ref.get("id") == record.id
            and item.get("model") == ref.get("model")
            and item.get("id") == ref.get("id")
            for ref in refs
        )

    @api.model
    def _cleanup_owner_group(self, owner_id):
        # Owner 专属组可能通过 Odoo 模板或隐含授权包含合法用户；
        # 清理资源时不得修改这些用户组。
        return True


class WdAgentResultRow(models.Model):
    _name = "wd.agent.result.row"
    _description = "BeeSmart Agent Temporary Result Row"
    _log_access = False
    _order = "sequence, id"

    @contextmanager
    def _within_authorized_header_operation(self, header_ids):
        """Share one fresh Header check only across a synchronous ORM operation."""
        if self.env.su:
            yield
            return
        if (not isinstance(header_ids, (set, frozenset, list, tuple))
                or any(type(header_id) is not int or header_id <= 0 for header_id in header_ids)):
            raise ValidationError("An internal Dataset operation needs exact positive Header IDs.")
        token = _RESULT_ROW_AUTHORIZATION_SCOPE.set((self.env.uid, frozenset(header_ids)))
        try:
            yield
        finally:
            _RESULT_ROW_AUTHORIZATION_SCOPE.reset(token)

    def _operation_authorized_header_ids(self):
        scope = _RESULT_ROW_AUTHORIZATION_SCOPE.get()
        if scope and scope[0] == self.env.uid and not self.env.su:
            return scope[1]
        return None

    @api.model
    def _candidate_header_ids_from_domain(self, domain):
        """Return a safe upper bound for Header IDs constrained by a row domain.

        The returned set is used only to narrow authorization work and is
        always added as an extra AND condition to the original row domain.
        Unknown, negated, or unbounded expressions fall back to checking every
        current Header owned by the user.
        """
        if not isinstance(domain, (list, tuple)):
            return None

        def intersect(left, right):
            if left is None:
                return right
            if right is None:
                return left
            return left & right

        def parse_expression(index):
            if index >= len(domain):
                return None, index
            token = domain[index]
            if token == "&" or token == "|":
                left, next_index = parse_expression(index + 1)
                right, next_index = parse_expression(next_index)
                if token == "&":
                    return intersect(left, right), next_index
                if left is None or right is None:
                    return None, next_index
                return left | right, next_index
            if token == "!":
                _inner, next_index = parse_expression(index + 1)
                return None, next_index
            if (isinstance(token, (list, tuple)) and len(token) == 3
                    and token[0] == "result_set_id"):
                operator, value = token[1], token[2]
                if operator == "=" and type(value) is int and value > 0:
                    return {value}, index + 1
                if operator == "in" and isinstance(value, (list, tuple, set)):
                    if all(type(item) is int and item > 0 for item in value):
                        return set(value), index + 1
            return None, index + 1

        candidates = None
        index = 0
        while index < len(domain):
            expression_ids, index = parse_expression(index)
            candidates = intersect(candidates, expression_ids)
        return candidates

    def _active_header_ids_for_user(self, candidate_header_ids=None):
        result_sets = self.env["wd.agent.result.set"]
        operation_header_ids = self._operation_authorized_header_ids()
        if operation_header_ids is not None:
            candidates_in_scope = set(operation_header_ids)
            if candidate_header_ids is not None:
                candidates_in_scope.intersection_update(candidate_header_ids)
            if not candidates_in_scope:
                return []
            return result_sets.sudo().search([
                ("owner_id", "=", self.env.uid),
                ("expires_at", ">", fields.Datetime.now()),
                ("id", "in", sorted(candidates_in_scope)),
            ]).ids
        domain = [
            ("owner_id", "=", self.env.uid),
            ("expires_at", ">", fields.Datetime.now()),
        ]
        if candidate_header_ids is not None:
            domain.append(("id", "in", sorted(candidate_header_ids)))
        candidates = result_sets.sudo().search(domain)
        active_ids = []
        for header in candidates:
            try:
                result_sets._check_source_authorization(header)
            except AgentInternalAccessError:
                continue
            active_ids.append(header.id)
        return active_ids

    def _search(self, domain, offset=0, limit=None, order=None):
        if not self.env.su:
            candidate_header_ids = self._candidate_header_ids_from_domain(domain or [])
            authorized_header_ids = self._active_header_ids_for_user(candidate_header_ids)
            domain = expression.AND([domain or [], [
                ("owner_id", "=", self.env.uid),
                ("result_set_id", "in", authorized_header_ids or [0]),
            ]])
        return super()._search(domain, offset=offset, limit=limit, order=order)

    @api.model
    @api.readonly
    def search_read(self, domain, fields=None, offset=0, limit=None, order=None):
        if self.env.su or self._operation_authorized_header_ids() is not None:
            return super().search_read(domain, fields=fields, offset=offset, limit=limit, order=order)
        candidate_header_ids = self._candidate_header_ids_from_domain(domain or [])
        authorized_header_ids = self._active_header_ids_for_user(candidate_header_ids)
        with self._within_authorized_header_operation(authorized_header_ids):
            return super().search_read(domain, fields=fields, offset=offset, limit=limit, order=order)

    @api.model
    @api.readonly
    def web_search_read(self, domain, specification, offset=0, limit=None, order=None, count_limit=None):
        if self.env.su or self._operation_authorized_header_ids() is not None:
            return super().web_search_read(
                domain, specification, offset=offset, limit=limit, order=order, count_limit=count_limit,
            )
        candidate_header_ids = self._candidate_header_ids_from_domain(domain or [])
        authorized_header_ids = self._active_header_ids_for_user(candidate_header_ids)
        with self._within_authorized_header_operation(authorized_header_ids):
            return super().web_search_read(
                domain, specification, offset=offset, limit=limit, order=order, count_limit=count_limit,
            )

    def _check_direct_row_access(self, records):
        if self.env.su or not records:
            return True
        rows = self.sudo().browse(records.ids).exists()
        if not rows:
            return True
        if any(row.owner_id != self.env.uid for row in rows):
            denied = next(row for row in rows if row.owner_id != self.env.uid)
            _logger.warning("WD_AGENT_RESOURCE_ACCESS_DENIED %s", {
                "check_layer": "local_data_workspace_owner",
                "model": self._name,
                "resource_id": denied.id,
                "owner_id": denied.owner_id,
                "user_id": self.env.uid,
                "denial_reason": "result_owner_mismatch",
            })
            raise AgentInternalAccessError(
                "The result reference is unavailable.",
                model=self._name, field="owner_id", operation="read",
                check_layer="local_data_workspace_owner",
                denial_reason="result_owner_mismatch",
                condition="the current Odoo user must match the Dataset Row owner_id",
            )
        candidate_header_ids = {row.result_set_id for row in rows}
        active_header_ids = set(self._active_header_ids_for_user(candidate_header_ids))
        if any(row.result_set_id not in active_header_ids for row in rows):
            denied = next(row for row in rows if row.result_set_id not in active_header_ids)
            expired_header = self.env["wd.agent.result.set"].sudo().search([
                ("id", "=", denied.result_set_id),
                ("expires_at", "<=", fields.Datetime.now()),
            ], limit=1)
            if expired_header:
                _logger.info("WD_AGENT_RESOURCE_EXPIRED %s", {
                    "check_layer": "local_data_workspace_ttl",
                    "model": self._name,
                    "resource_id": denied.id,
                    "header_id": expired_header.id,
                    "user_id": self.env.uid,
                    "denial_reason": "resource_expired",
                })
                denial_reason = "resource_expired"
                condition = "the Dataset Row Header is past its expiry timestamp"
            else:
                _logger.warning("WD_AGENT_RESOURCE_ACCESS_DENIED %s", {
                    "check_layer": "local_data_workspace_owner",
                    "model": self._name,
                    "resource_id": denied.id,
                    "header_id": denied.result_set_id,
                    "user_id": self.env.uid,
                    "denial_reason": "header_missing_expired_or_not_owned",
                })
                denial_reason = "header_missing_expired_or_not_owned"
                condition = "each Dataset Row must reference a current, unexpired Header owned by the current Odoo user"
            raise AgentInternalAccessError(
                "The result reference is expired or unavailable.",
                model=self._name, field="result_set_id", operation="read",
                check_layer="local_data_workspace_ttl",
                denial_reason=denial_reason,
                condition=condition,
            )
            # `_active_header_ids_for_user()` 已筛出该 Owner 当前存在且未过期的 Header，
            # 并重新核验各来源清单。上方成员关系检查将该结果应用于整批行；
            # 若逐行重复核验，同一页 N 行就会重复扫描 N 次完整来源范围。
        return True

    def read(self, fields=None, load="_classic_read"):
        self._check_direct_row_access(self)
        return super().read(fields=fields, load=load)

    def web_read(self, specification):
        self._check_direct_row_access(self)
        return super().web_read(specification)

    def export_data(self, fields_to_export):
        self._check_direct_row_access(self)
        return super().export_data(fields_to_export)

    result_set_id = fields.Integer(required=True, index=True, copy=False)
    owner_id = fields.Integer(required=True, index=True, copy=False)
    sequence = fields.Integer(required=True, index=True, copy=False)

    for _position in range(1, 33):
        locals()[f"char_{_position:02d}"] = fields.Char(copy=False)
        locals()[f"integer_{_position:02d}"] = NullableInteger(copy=False)
        locals()[f"float_{_position:02d}"] = NullableFloat(copy=False)
        locals()[f"date_{_position:02d}"] = fields.Date(copy=False)
        locals()[f"datetime_{_position:02d}"] = fields.Datetime(copy=False)
        locals()[f"boolean_{_position:02d}"] = fields.Boolean(copy=False)
    del _position
