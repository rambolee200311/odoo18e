"""Shared helpers for the database-backed Agent Business API Registry."""

import re
from contextvars import ContextVar

from odoo.exceptions import AccessError


_API_CODE_RE = re.compile(r"[a-z][a-z0-9]*(?:\.[a-z][a-z0-9_]*)+\Z")
_API_HANDLER_EXECUTION = ContextVar("wd_agent_business_api_handler_execution", default=False)


class BusinessAPIError(AccessError):
    """A safe, structured denial or failure from the unified Business API path."""

    def __init__(self, error_type, message, details=None, permission_context=None):
        super().__init__(message)
        self.error_type = error_type
        self.details = details or {}
        self.permission_context = permission_context or None


def validate_api_code(api_code):
    return isinstance(api_code, str) and bool(_API_CODE_RE.fullmatch(api_code))


def function_name_for_api(api_code):
    return "business_api__" + api_code.replace(".", "_")


def begin_business_api_handler_execution():
    """Mark trusted adapter execution in a context-local, non-user-controlled flag."""
    # 该标记仅供可信 Handler 执行期间识别；LLM 参数和普通 RPC Context 无法设置它。
    return _API_HANDLER_EXECUTION.set(True)


def end_business_api_handler_execution(token):
    _API_HANDLER_EXECUTION.reset(token)


def business_api_handler_is_executing():
    return _API_HANDLER_EXECUTION.get()
