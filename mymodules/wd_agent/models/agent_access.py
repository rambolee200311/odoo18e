import logging

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError
from odoo.modules.registry import Registry
from odoo.tools import config


_OPERATION_FIELDS = {
    "read": "perm_read",
    "create": "perm_create",
    "write": "perm_write",
    "unlink": "perm_unlink",
}

# 这些模型承载权限和系统配置，不是业务数据；普通 Object Access 授权
# 永远不能让 Agent 读取或修改这些管理对象。
_PROTECTED_MODELS = frozenset({
    "res.users",
    "res.groups",
    "ir.model",
    "ir.model.fields",
    "ir.model.access",
    "ir.rule",
    "ir.config_parameter",
    "ir.cron",
    "ir.actions.server",
    "base.automation",
    "wd.agent.access",
    "wd.agent.api.registry",
    "wd.agent.api.method.wizard",
    "wd.agent.api.analysis.wizard",
})

_CAPABILITY_GROUPS = {
    "base.group_user": frozenset({"agent.use", "analytics.view_self", "budget.submit"}),
    "base.group_system": frozenset({
        "analytics.view_all", "knowledge.manage", "pricing.manage", "budget.manage",
    }),
}
_logger = logging.getLogger(__name__)


class AgentCapabilityAccessError(AccessError):
    """Expected denial when a user lacks one Agent feature capability."""

    error_type = "capability_denied"

    def __init__(self, capability, user_id):
        super().__init__(_("The current user is not authorized for this Agent capability."))
        self.capability = capability
        self.user_id = user_id
        self.permission_context = {
            "check_layer": "agent_capability",
            "model": None,
            "field": capability,
            "operation": "use",
            "denial_reason": "capability_not_granted",
            "condition": f"the effective capability set does not contain {capability}",
        }


class AgentCapabilityConfigurationError(AccessError):
    """Fail-closed error for an invalid capability mapping or user context."""

    error_type = "capability_configuration_error"

    def __init__(self, reason):
        super().__init__(_("Agent capability configuration is unavailable."))
        self.permission_context = {
            "check_layer": "agent_capability_configuration",
            "model": "res.groups",
            "field": "external_id",
            "operation": "read",
            "denial_reason": reason,
            "condition": "each configured capability grant must reference an existing Odoo group",
        }


class AgentObjectAccessError(AccessError):
    """Access denial with a stable internal category for API diagnostics."""

    def __init__(self, error_type, message, *, model_name=None, operation=None,
                 field_name=None, check_layer=None, denial_reason=None,
                 permission_condition=None):
        super().__init__(message)
        self.error_type = error_type
        self.model_name = model_name
        self.operation = operation
        self.field_name = field_name
        self.check_layer = check_layer
        self.denial_reason = denial_reason or error_type
        self.permission_condition = permission_condition


class WdAgentAccess(models.Model):
    _name = "wd.agent.access"
    _description = "BeeSmart Agent Object Access Rights"
    _rec_name = "name"
# `ir.model.name` 会随界面语言翻译。关联显示名称必须动态计算，
# 避免把某种语言的名称写入数据库文本字段。
    _order = "model_id, id"

    name = fields.Char(related="model_id.name", string="Name", required=True, readonly=True)
    technical_name = fields.Char(
        related="model_id.model",
        string="Technical Name",
        readonly=True,
        store=True,
        index=True,
    )
    model_id = fields.Many2one(
        "ir.model",
        string="Model",
        required=True,
        index=True,
        ondelete="cascade",
    )
    perm_read = fields.Boolean(string="Read", default=False)
    perm_create = fields.Boolean(string="Create", default=False)
    perm_write = fields.Boolean(string="Write", default=False)
    perm_unlink = fields.Boolean(string="Unlink", default=False)
    active = fields.Boolean(default=True, index=True)

    _sql_constraints = [
        (
            "model_id_unique",
            "unique(model_id)",
            "An Agent Object Access record already exists for this model.",
        ),
    ]

    @api.model
    def _get_agent_capabilities(self, user=None):
        """Return the immutable union of capabilities from effective Odoo groups.

        Odoo's ``has_group`` resolves implied groups. The method deliberately
        does not cache the result or reimplement model ACLs/Record Rules.
        """
        if user is None:
            user = self.env.user
        if getattr(user, "_name", None) != "res.users" or len(user) != 1 or not user.exists():
            _logger.error("WD_AGENT_CAPABILITY_CONFIGURATION_ERROR %s", {
                "reason": "invalid_user_record", "uid": self.env.uid,
            })
            raise AgentCapabilityConfigurationError("invalid_user_record")

        target_user = user.with_user(user)
        capabilities = set()
        try:
            for group_xmlid, grants in _CAPABILITY_GROUPS.items():
                group = self.env.ref(group_xmlid, raise_if_not_found=False)
                if not group or group._name != "res.groups" or not grants:
                    reason = "missing_or_invalid_group_capability_mapping"
                    _logger.error("WD_AGENT_CAPABILITY_CONFIGURATION_ERROR %s", {
                        "reason": reason, "group_xmlid": group_xmlid,
                    })
                    raise AgentCapabilityConfigurationError(reason)
                if not all(isinstance(item, str) and item for item in grants):
                    reason = "invalid_capability_mapping"
                    _logger.error("WD_AGENT_CAPABILITY_CONFIGURATION_ERROR %s", {
                        "reason": reason, "group_xmlid": group_xmlid,
                    })
                    raise AgentCapabilityConfigurationError(reason)
                if target_user.has_group(group_xmlid):
                    capabilities.update(grants)
        except AgentCapabilityConfigurationError:
            raise
        except Exception as exc:
            _logger.exception("WD_AGENT_CAPABILITY_CONFIGURATION_ERROR group lookup failed (%s)", type(exc).__name__)
            raise AgentCapabilityConfigurationError("group_lookup_failed") from None
        return frozenset(capabilities)

    @api.model
    def _has_agent_capability(self, capability, user=None):
        return capability in self._get_agent_capabilities(user)

    @api.model
    def _check_agent_capability(self, capability, user=None):
        if not self._has_agent_capability(capability, user):
            selected_user = user or self.env.user
            _logger.info("WD_AGENT_CAPABILITY_DENIED %s", {
                "capability": capability,
                "user_id": selected_user.id if len(selected_user) == 1 else None,
                "denial_reason": "capability_not_granted",
            })
            raise AgentCapabilityAccessError(capability, selected_user.id if len(selected_user) == 1 else None)
        return True

    @api.model
    def _hosted_ci_enabled(self):
        value = self.env["ir.config_parameter"].sudo().get_param(
            "wd_agent.hosted_ci_runtime_enabled", "False",
        )
        return str(value).strip().lower() in {"1", "true", "yes", "on"}

    @api.model
    def _require_hosted_ci_enabled(self):
        if not self._hosted_ci_enabled():
            raise AccessError(_("Hosted Code Interpreter is disabled by the system administrator."))
        return True

    @api.model
    def _local_data_workspace_enabled(self):
        value = self.env["ir.config_parameter"].sudo().get_param(
            "wd_agent.local_data_workspace_enabled", "False",
        )
        return str(value).strip().lower() in {"1", "true", "yes", "on"}

    @api.model
    def _require_local_data_workspace_enabled(self):
        if not self._local_data_workspace_enabled():
            raise AccessError(_("Local Data Workspace is disabled by the system administrator."))
        return True

    @api.model
    def _run_fresh_authorization_check(self, model_name, method_name, *args, _force_fresh=False, **kwargs):
        """Run a read-only authorization check in a new Odoo transaction.

        Odoo uses REPEATABLE READ. Invalidating ORM caches in a long-running
        Responses/Worker transaction cannot reveal an authorization revocation
        committed by another cursor after that transaction's first query.
        Callers pass only immutable IDs/JSON values, never recordsets.
        """
        if not isinstance(model_name, str) or model_name not in self.env.registry.models:
            raise ValidationError("The authorization check target is unavailable.")
# Odoo 标准 TransactionCase 测试数据不会提交，因此其他游标不可见。
# 一般组件测试保持事务隔离；并发专用用例显式设置 `_force_fresh=True`，
# 覆盖生产环境使用的新游标路径。
        if (self.env.registry.in_test_mode() or config.get("test_enable")) and not _force_fresh:
            return getattr(self.env[model_name], method_name)(*args, **kwargs)
        dbname = self.env.cr.dbname
        uid = self.env.uid
        context = dict(self.env.context)
        su = self.env.su
        with Registry(dbname).cursor() as cr:
            fresh_env = api.Environment(cr, uid, context, su=su)
            checker = getattr(fresh_env[model_name], method_name)
            return checker(*args, **kwargs)

    @api.model
    def _check_agent_capability_fresh(self, capability, user_id=None, _force_fresh=False):
        user_id = user_id or self.env.uid
        return self._run_fresh_authorization_check(
            self._name, "_check_agent_capability_by_user_id", capability, user_id,
            _force_fresh=_force_fresh,
        )

    @api.model
    def _check_agent_capability_by_user_id(self, capability, user_id):
        user = self.env["res.users"].browse(user_id).exists()
        return self._check_agent_capability(capability, user=user)

    @api.model
    def _check_model_operation_fresh(self, model_name, operation, records=None, field_name=None,
                                     _force_fresh=False):
        record_ids = records.ids if records is not None else None
        return self._run_fresh_authorization_check(
            self._name, "_check_model_operation_by_ids", model_name, operation,
            record_ids, field_name, _force_fresh=_force_fresh,
        )

    @api.model
    def _check_model_operation_by_ids(self, model_name, operation, record_ids=None, field_name=None):
        records = self.env[model_name].browse(record_ids) if record_ids is not None else None
        return self._check_model_operation(model_name, operation, records=records, field_name=field_name)

    @api.model
    def _check_model_paths_fresh(self, model_name, field_paths, _force_fresh=False):
        return self._run_fresh_authorization_check(
            self._name, "_check_model_paths", model_name, list(field_paths or []),
            _force_fresh=_force_fresh,
        )

    @api.model
    def _check_domain_paths_fresh(self, model_name, domain, _force_fresh=False):
        return self._run_fresh_authorization_check(
            self._name, "_check_domain_paths", model_name, domain,
            _force_fresh=_force_fresh,
        )

    @api.model
    def _check_relation_values_fresh(self, model_name, fields_to_check, rows, _force_fresh=False):
        return self._run_fresh_authorization_check(
            self._name, "_check_relation_values", model_name,
            list(fields_to_check or []), rows,
            _force_fresh=_force_fresh,
        )

    @api.model
    def _check_returned_records_fresh(self, model_name, record_ids, _force_fresh=False):
        """Reauthorize exact returned IDs before sample data leaves Odoo."""
        ids = list(dict.fromkeys(record_ids or []))
        return self._run_fresh_authorization_check(
            self._name, "_check_returned_records_in_env", model_name, ids,
            _force_fresh=_force_fresh,
        )

    @api.model
    def _check_returned_records_in_env(self, model_name, ids):
        model = self.env[model_name]
        self._check_model_operation(
            model_name, "read", records=model.browse(ids) if ids else None,
        )
        if not ids:
            return True
        visible_ids = set(model.with_context(active_test=False).search([("id", "in", ids)]).ids)
        if visible_ids != set(ids):
            raise AgentObjectAccessError(
                "odoo_model_access_denied",
                f"Current Odoo user access denies read on {model_name}.",
                model_name=model_name, operation="read",
                check_layer="odoo_record_rule_or_company_scope",
                denial_reason="returned_records_not_visible_in_fresh_transaction",
                permission_condition="each returned ID must remain visible through the current user's ORM after concurrent authorization changes",
            )
        return True

    @api.model
    def _check_model_operation(self, model_name, operation, records=None, field_name=None):
        """Check the Agent-wide grant and the current Odoo user's access.

        The method is intentionally private and is not wired into Runtime
        routes in CC-01. Later CCs can reuse it at their trusted service
        boundaries.
        """
        if not isinstance(operation, str) or operation not in _OPERATION_FIELDS:
            raise ValidationError("The requested Object Access operation is invalid.")
        if not isinstance(model_name, str) or model_name not in self.env.registry.models:
            raise AgentObjectAccessError(
                "object_agent_denied",
                "The requested Odoo model is unavailable.",
                model_name=model_name if isinstance(model_name, str) else None,
                operation=operation,
                field_name=field_name,
                check_layer="model_registry",
                denial_reason="requested_model_is_not_registered",
                permission_condition="model_name must identify a model in the active Odoo registry",
            )
        if model_name in _PROTECTED_MODELS:
            raise AgentObjectAccessError(
                "protected_object",
                "Agent access to protected configuration is denied.",
                model_name=model_name,
                operation=operation,
                field_name=field_name,
                check_layer="agent_protected_model_policy",
                denial_reason="model_is_in_protected_configuration_set",
                permission_condition="model_name is listed in _PROTECTED_MODELS",
            )

        grant = self.sudo().with_context(active_test=False).search([
            ("model_id.model", "=", model_name),
        ], limit=1)
        if not grant or not grant.active or not getattr(grant, _OPERATION_FIELDS[operation]):
            reason = "no_agent_grant" if not grant else (
                "agent_grant_inactive" if not grant.active else "operation_not_granted"
            )
            raise AgentObjectAccessError(
                "object_agent_denied",
                f"Agent Object Access denies {operation} on {model_name}.",
                model_name=model_name,
                operation=operation,
                field_name=field_name,
                check_layer="agent_object_access_grant",
                denial_reason=reason,
                permission_condition=(
                    f"an active wd.agent.access grant for {model_name} with "
                    f"{_OPERATION_FIELDS[operation]}=true is required"
                ),
            )

        model = self.env[model_name]
        if records is None:
            target = model.browse()
        else:
            if getattr(records, "_name", None) != model_name:
                raise ValidationError("Object Access records must match the requested model.")
# 必须回到调用者的 Environment 重新取记录，避免带有提权环境的
# Recordset 绕过当前用户的 Record Rules。
            target = model.browse(records.ids)
        try:
            target.check_access(operation)
        except AccessError as exc:
            raise AgentObjectAccessError(
                "odoo_model_access_denied",
                f"Current Odoo user access denies {operation} on {model_name}.",
                model_name=model_name,
                operation=operation,
                field_name=field_name,
                check_layer="odoo_check_access",
                denial_reason=type(exc).__name__,
                permission_condition=(
                    "the current user's Odoo check_access(operation) call denied the "
                    f"{'recordset' if records is not None else 'model'}"
                ),
            ) from exc
        return True

    @api.model
    def _check_relation_values(self, model_name, fields_to_check, rows):
        """Check Agent and current-user access for relational values about to be returned.

        Odoo's native web_read may obtain Many2one display_name through sudo and
        web_read_group may return a related group's label without applying the
        target model's Record Rules. This helper validates the values produced
        by the native operation before a caller sends them to the client.
        """
        if model_name not in self.env.registry.models or not isinstance(fields_to_check, (list, tuple, set)):
            return True
        model = self.env[model_name]
        if isinstance(rows, dict):
            rows = rows.get("records", rows.get("groups", []))
        if not isinstance(rows, (list, tuple)):
            return True

        def related_ids(value):
            if isinstance(value, dict):
                record_id = value.get("id")
                return [record_id] if type(record_id) is int and record_id > 0 else []
            if isinstance(value, (list, tuple)):
                if value and type(value[0]) is int and value[0] > 0:
                    return [value[0]]
                result = []
                for item in value:
                    result.extend(related_ids(item))
                return result
            return [value] if type(value) is int and value > 0 else []

        for item in fields_to_check:
            field_name = item.split(":", 1)[0] if isinstance(item, str) else None
            field = model._fields.get(field_name) if field_name else None
            if not field or not field.relational or not field.comodel_name:
                continue
            target = self.env[field.comodel_name]
            self._check_model_operation(field.comodel_name, "read", field_name=field_name)
            ids = []
            for row in rows:
                if not isinstance(row, dict) or field_name not in row:
                    continue
                value = row[field_name]
                if field.type == "many2one":
                    ids.extend(related_ids(value))
                elif isinstance(value, (list, tuple)):
                    for related_value in value:
                        ids.extend(related_ids(related_value))
                else:
                    ids.extend(related_ids(value))
            ids = list(dict.fromkeys(ids))
            if ids:
                self._check_model_operation(
                    field.comodel_name,
                    "read",
                    records=target.browse(ids),
                    field_name=field_name,
                )
        return True

    @api.model
    def _check_model_paths(self, model_name, field_paths):
        """Check Agent/Odoo model Read for explicitly traversed relation paths."""
        if model_name not in self.env.registry.models or not isinstance(field_paths, (list, tuple, set)):
            return True
        for field_path in field_paths:
            if not isinstance(field_path, str):
                continue
            model = self.env[model_name]
            for part in field_path.replace("/", ".").split("."):
                part = part.split(":", 1)[0]
                field = model._fields.get(part)
                if not field:
                    break
                if not field.relational or not field.comodel_name:
                    break
                self._check_model_operation(field.comodel_name, "read", field_name=part)
                model = self.env[field.comodel_name]
        return True

    @api.model
    def _check_domain_paths(self, model_name, domain):
        """Authorize relational models explicitly named by an Odoo domain."""
        if not isinstance(domain, (list, tuple)):
            return True
        paths = []
        stack = [domain]
        while stack:
            node = stack.pop()
            if not isinstance(node, (list, tuple)):
                continue
            if len(node) == 3 and isinstance(node[0], str) and node[0] not in {"&", "|", "!"}:
                paths.append(node[0])
                continue
            stack.extend(node)
        return self._check_model_paths(model_name, paths)

    @api.model
    def _check_web_read_spec_models(self, model_name, specification):
        """Authorize related model types requested by a native web_read spec."""
        if model_name not in self.env.registry.models or not isinstance(specification, dict):
            return True
        model = self.env[model_name]
        for field_name, field_spec in specification.items():
            field = model._fields.get(field_name)
            if not field or not field.relational or not field.comodel_name:
                continue
            self._check_model_operation(field.comodel_name, "read", field_name=field_name)
            nested = field_spec.get("fields") if isinstance(field_spec, dict) else None
            if isinstance(nested, dict) and nested:
                self._check_web_read_spec_models(field.comodel_name, nested)
        return True

    @api.model
    def _check_web_read_relations(self, model_name, specification, rows):
        """Recursively validate relation IDs returned by Odoo web_read methods."""
        if model_name not in self.env.registry.models or not isinstance(specification, dict):
            return True
        if isinstance(rows, dict):
            rows = rows.get("records", [])
        if not isinstance(rows, (list, tuple)):
            return True
        model = self.env[model_name]

        def ids_from(value):
            if isinstance(value, dict):
                record_id = value.get("id")
                return [record_id] if type(record_id) is int and record_id > 0 else []
            if isinstance(value, (list, tuple)):
                if value and type(value[0]) is int and value[0] > 0:
                    return [value[0]]
                result = []
                for item in value:
                    result.extend(ids_from(item))
                return result
            return [value] if type(value) is int and value > 0 else []

        for field_name, field_spec in specification.items():
            field = model._fields.get(field_name)
            if not field or not field.relational or not field.comodel_name:
                continue
            target_model = self.env[field.comodel_name]
            self._check_model_operation(field.comodel_name, "read", field_name=field_name)
            values = [row[field_name] for row in rows if isinstance(row, dict) and field_name in row]
            ids = list(dict.fromkeys(
                record_id
                for value in values
                for record_id in (
                    ids_from(value)
                    if field.type == "many2one" or not isinstance(value, (list, tuple))
                    else [record_id for related_value in value for record_id in ids_from(related_value)]
                )
            ))
            if ids:
                self._check_model_operation(
                    field.comodel_name,
                    "read",
                    records=target_model.browse(ids),
                    field_name=field_name,
                )
            nested = field_spec.get("fields") if isinstance(field_spec, dict) else None
            if isinstance(nested, dict) and nested:
                nested_rows = []
                for value in values:
                    if isinstance(value, dict):
                        nested_rows.append(value)
                    elif isinstance(value, (list, tuple)):
                        nested_rows.extend(item for item in value if isinstance(item, dict))
                if nested_rows:
                    self._check_web_read_relations(field.comodel_name, nested, nested_rows)
        return True

    @api.model
    def _check_export_relation_fields(self, model_name, fields_to_export):
        """Check Agent/model access for each explicitly exported relation path."""
        if model_name not in self.env.registry.models or not isinstance(fields_to_export, (list, tuple)):
            return True
        for item in fields_to_export:
            field_path = item.get("name") if isinstance(item, dict) else item
            if not isinstance(field_path, str):
                continue
            parts = [part for part in field_path.replace("/", ".").split(".") if part]
            model = self.env[model_name]
            for part in parts:
                field = model._fields.get(part)
                if not field:
                    break
                if not field.relational or not field.comodel_name:
                    break
                self._check_model_operation(field.comodel_name, "read", field_name=part)
                model = self.env[field.comodel_name]
        return True
