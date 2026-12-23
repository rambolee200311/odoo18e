import re
import xml.etree.ElementTree as ET

from odoo.exceptions import AccessError, ValidationError


class AgentInternalAccessError(AccessError):
    # 结构化拒绝上下文供服务端日志与调用链诊断使用，不代替 ORM ACL/Record Rules。
    """Access denial from an owner-scoped internal Agent operation."""

    def __init__(self, message, *, model, field, operation, check_layer,
                 denial_reason, condition):
        super().__init__(message)
        if denial_reason == "resource_expired":
            self.error_type = "stale_resource"
        elif denial_reason in {
            "action_registered_by_multiple_headers",
            "agent_action_missing_header_registration",
            "registered_run_key_missing",
            "action_view_missing_header_registration",
        }:
            self.error_type = "configuration_error"
        else:
            self.error_type = "resource_access_denied"
        self.permission_context = {
            "check_layer": check_layer,
            "model": model,
            "field": field,
            "operation": operation,
            "denial_reason": denial_reason,
            "condition": condition,
        }


class SafeToolExecutionError(ValidationError):
    # 仅经过安全筛选的信息可返回给模型；底层异常和业务记录内容不应直接外泄。
    """A tool error whose structured message is safe to return to the model."""

    def __init__(self, error_type, message, details=None, permission_context=None):
        super().__init__(message)
        self.error_type = error_type
        self.details = details or {}
        self.permission_context = permission_context or None


_ORDER_TERM = re.compile(r"([A-Za-z_][A-Za-z0-9_.]*)(?:\s+(asc|desc))?\Z", re.IGNORECASE)


def normalize_order(order):
    if order is None:
        order = ""
    if not isinstance(order, str):
        raise ValueError("Order must be a string.")
    terms = []
    for raw_term in order.split(","):
        raw_term = raw_term.strip()
        if not raw_term:
            continue
        match = _ORDER_TERM.fullmatch(raw_term)
        if not match:
            raise ValueError("Order must use comma-separated Odoo field names and asc/desc directions.")
        field_name, direction = match.groups()
        terms.append(f"{field_name} {(direction or 'asc').lower()}")
    if not any(term.split()[0] == "id" for term in terms):
        terms.append("id asc")
    return ", ".join(terms) or "id asc"


def build_list_arch(field_names, order):
    root = ET.Element("list", {
        "create": "false",
        "edit": "false",
        "delete": "false",
        "default_order": order,
    })
    for field_name in field_names:
        ET.SubElement(root, "field", {"name": field_name})
    return ET.tostring(root, encoding="unicode")


def build_result_list_arch(columns, order, displayed_keys=None):
    """Build a List View from logical result columns and typed storage slots."""
    displayed_keys = set(displayed_keys) if displayed_keys is not None else {
        column["key"] for column in columns if column.get("visible", True)
    }
    sorted_slots = {
        term.strip().split()[0]
        for term in order.split(",")
        if term.strip()
    }
    root = ET.Element("list", {
        "create": "false",
        "edit": "false",
        "delete": "false",
        "default_order": order,
    })
    for column in columns:
        key = column["key"]
        if key not in displayed_keys and column["slot"] not in sorted_slots:
            continue
        attributes = {"name": column["slot"], "string": column["label"]}
        if column.get("type") == "url":
            attributes["widget"] = "url"
        if key not in displayed_keys:
            attributes["invisible"] = "1"
        ET.SubElement(root, "field", attributes)
    return ET.tostring(root, encoding="unicode")


def build_result_search_arch(columns):
    """Build the native Search View for searchable logical result columns."""
    root = ET.Element("search")
    for column in columns:
        if not column.get("searchable", True):
            continue
        ET.SubElement(root, "field", {
            "name": column["slot"],
            "string": column["label"],
        })
    return ET.tostring(root, encoding="unicode")


def expired_resource_domain(name_prefix, owner_id, cutoff):
    return [
        ("name", "like", f"{name_prefix}%"),
        ("create_uid", "=", owner_id),
        ("create_date", "<", cutoff),
    ]
