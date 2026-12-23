"""Transaction-independent, redacted diagnostics for Agent runtime events."""

import json
import re
from collections.abc import Mapping
from datetime import date, datetime, timezone


_REDACTED = "[REDACTED]"
_SENSITIVE_KEY_PARTS = (
    "apikey", "password", "passwd", "secret", "authorization", "cookie",
    "sessionid", "accesstoken", "refreshtoken", "conversation", "resultref", "runkey",
    "email", "phone", "mobile",
    "address", "iban", "bankaccount", "creditcard", "ssn", "taxid", "vat",
    "privatekey", "filecontent", "filedata", "binary", "datas", "fileid",
)


def _redact_secret_assignment(match):
    return f"{match.group(1)}{match.group(2)}{_REDACTED}"


_SECRET_PATTERNS = (
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*"), "Bearer " + _REDACTED),
    (
        re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret)(\s*[:=]\s*)[\"']?[^\s,;\"']+"),
        _redact_secret_assignment,
    ),
    (re.compile(r"\b(?:sk|rk|sess)-[A-Za-z0-9_-]{12,}\b"), _REDACTED),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), _REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{8,}\b"), _REDACTED),
    (re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE), _REDACTED),
    (re.compile(r"(?<!\w)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\w)"), _REDACTED),
)


def _to_jsonable(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, bytes):
        return _REDACTED
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_to_jsonable(item) for item in value]
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        try:
            return _to_jsonable(model_dump(mode="json", exclude_none=True))
        except TypeError:
            return _to_jsonable(model_dump())
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        return _to_jsonable(to_dict())
    return str(value)


def sanitize_for_log(value, key=""):
    """Keep diagnostic structure/content while removing common secrets and PII."""
    normalized_key = re.sub(r"[^a-z0-9]", "", str(key).lower())
    if any(part in normalized_key for part in _SENSITIVE_KEY_PARTS):
        return _REDACTED

    value = _to_jsonable(value)
    if isinstance(value, dict):
        return {item_key: sanitize_for_log(item_value, item_key) for item_key, item_value in value.items()}
    if isinstance(value, list):
        return [sanitize_for_log(item) for item in value]
    if isinstance(value, str):
        sanitized = value
        for pattern, replacement in _SECRET_PATTERNS:
            sanitized = pattern.sub(replacement, sanitized)
        return sanitized
    return value


def log_runtime_event(logger, event):
    """Write one JSON line to Odoo's configured logfile, outside ORM transactions."""
    try:
        payload = {
            "logged_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            **event,
        }
        safe_payload = sanitize_for_log(payload)
        logger.info("WD_AGENT_RUNTIME %s", json.dumps(safe_payload, ensure_ascii=False, separators=(",", ":")))
        flush_logger_handlers(logger)
        return True
    except Exception:
        # 诊断日志失败不得改变 Agent 执行结果。若可行则记录精简兜底信息，
        # 但不要重试写入原始载荷。
        try:
            logger.error("WD_AGENT_RUNTIME_LOG_WRITE_FAILED")
        except Exception:
            pass
        return False


_SAFE_ARGUMENT_VALUE_KEYS = frozenset({
    "model", "modelname", "operation", "viewtype", "resultmode", "field",
    "fieldname", "columnkey", "sourcefield", "sourcepath", "fieldpath",
})
_SAFE_ARGUMENT_LIST_KEYS = frozenset({"fields", "fieldnames", "fieldpaths"})
_SAFE_ARGUMENT_NUMERIC_KEYS = frozenset({"limit", "offset", "pagesize"})


def _argument_value_shape(value):
    if isinstance(value, Mapping):
        return {"type": "object", "keys": sorted(str(key) for key in value)}
    if isinstance(value, (list, tuple)):
        return {"type": "array", "count": len(value)}
    if isinstance(value, str):
        return {"type": "string", "length": len(value)}
    return {"type": type(value).__name__}


def _domain_shape(domain):
    """Preserve domain field/operator diagnostics while omitting operand data."""
    conditions = []
    stack = [domain]
    while stack:
        node = stack.pop()
        if not isinstance(node, (list, tuple)):
            continue
        if len(node) == 3 and isinstance(node[0], str) and node[0] not in {"&", "|", "!"}:
            conditions.append({
                "field": node[0],
                "operator": node[1] if isinstance(node[1], str) else type(node[1]).__name__,
                "value_type": type(node[2]).__name__,
            })
        else:
            stack.extend(node)
    return {"type": type(domain).__name__, "condition_count": len(conditions), "conditions": conditions}


def summarize_function_arguments(arguments):
    """Summarize Function parameters without retaining business values or secrets."""
    if not isinstance(arguments, Mapping):
        return {"argument_type": type(arguments).__name__}
    summary = {}
    for raw_key, value in arguments.items():
        key = str(raw_key)
        normalized_key = re.sub(r"[^a-z0-9]", "", key.lower())
        if normalized_key in {"domain", "filterdomain"}:
            summary[key] = _domain_shape(value)
        elif normalized_key in _SAFE_ARGUMENT_VALUE_KEYS:
            if isinstance(value, str):
                summary[key] = sanitize_for_log(value[:160], key)
            else:
                summary[key] = _argument_value_shape(value)
        elif normalized_key in _SAFE_ARGUMENT_LIST_KEYS and isinstance(value, (list, tuple)):
            summary[key] = [
                sanitize_for_log(item[:160], "field") if isinstance(item, str)
                else _argument_value_shape(item)
                for item in value[:100]
            ]
        elif normalized_key in _SAFE_ARGUMENT_NUMERIC_KEYS and type(value) is int:
            summary[key] = value
        else:
            summary[key] = _argument_value_shape(value)
    return summary


def summarize_function_result(result):
    """Keep result shape and row counts, never the returned business values."""
    if isinstance(result, Mapping):
        summary = {
            "type": "object",
            "keys": sorted(str(key) for key in result),
            "value_types": {str(key): type(value).__name__ for key, value in result.items()},
        }
        records = result.get("records")
        if isinstance(records, (list, tuple)):
            summary["record_count"] = len(records)
        return summary
    if isinstance(result, (list, tuple)):
        return {"type": "array", "count": len(result)}
    return _argument_value_shape(result)


def _safe_exception_for_traceback(exc, seen=None):
    """Clone exception metadata for logging, keeping traceback frames but not raw values."""
    seen = seen if seen is not None else set()
    if id(exc) in seen:
        return None
    seen.add(id(exc))
    try:
        safe_exc = type(exc).__new__(type(exc))
        BaseException.__init__(safe_exc, "[exception message redacted]")
    except Exception:
        safe_exc = RuntimeError(f"{type(exc).__name__}: [exception message redacted]")
    cause = getattr(exc, "__cause__", None)
    context = getattr(exc, "__context__", None)
    if cause:
        safe_exc.__cause__ = _safe_exception_for_traceback(cause, seen)
    if context:
        safe_exc.__context__ = _safe_exception_for_traceback(context, seen)
    safe_exc.__suppress_context__ = bool(getattr(exc, "__suppress_context__", False))
    safe_exc.__traceback__ = exc.__traceback__
    return safe_exc


def log_function_failure(logger, exc, event, *, include_traceback=True):
    """Write a redacted ERROR record, adding traceback only for unexpected errors."""
    safe_event = sanitize_for_log(event)
    exception_context = {
        "exception_type": type(exc).__name__,
        **({
            "error_type": getattr(exc, "error_type", None),
        } if getattr(exc, "error_type", None) else {}),
    }
    payload = {
        "logged_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        **safe_event,
        **exception_context,
    }
    rendered = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if include_traceback:
        safe_exc = _safe_exception_for_traceback(exc)
        logger.exception(
            "WD_AGENT_FUNCTION_FAILED %s",
            rendered,
            exc_info=(type(safe_exc), safe_exc, exc.__traceback__),
        )
    else:
        logger.error("WD_AGENT_FUNCTION_FAILED %s", rendered)
    flush_logger_handlers(logger)


def response_usage(response):
    details = response_usage_details(response)
    return {
        "input_tokens": details["input_tokens"],
        "output_tokens": details["output_tokens"],
        "cached_input_tokens": details["cached_input_tokens"],
    }


def response_usage_details(response):
    """Return only usage counters actually supplied by the Provider."""
    empty_usage = {
        "usage_received": False,
        "input_tokens": None,
        "cached_input_tokens": None,
        "cache_write_input_tokens": None,
        "output_tokens": None,
        "reasoning_tokens": None,
        "total_tokens": None,
    }
    try:
        usage = getattr(response, "usage", None)
        if not usage:
            return empty_usage
        if isinstance(usage, Mapping):
            input_details = usage.get("input_tokens_details") or {}
            output_details = usage.get("output_tokens_details") or {}
            input_tokens = usage.get("input_tokens")
            output_tokens = usage.get("output_tokens")
            total_tokens = usage.get("total_tokens")
        else:
            input_details = getattr(usage, "input_tokens_details", None)
            output_details = getattr(usage, "output_tokens_details", None)
            input_tokens = getattr(usage, "input_tokens", None)
            output_tokens = getattr(usage, "output_tokens", None)
            total_tokens = getattr(usage, "total_tokens", None)
        if isinstance(input_details, Mapping):
            cached_tokens = input_details.get("cached_tokens")
            cache_write_tokens = input_details.get("cache_write_tokens")
        else:
            cached_tokens = getattr(input_details, "cached_tokens", None)
            cache_write_tokens = getattr(input_details, "cache_write_tokens", None)
        if isinstance(output_details, Mapping):
            reasoning_tokens = output_details.get("reasoning_tokens")
        else:
            reasoning_tokens = getattr(output_details, "reasoning_tokens", None)
        return {
            "usage_received": True,
            "input_tokens": input_tokens,
            "cached_input_tokens": cached_tokens,
            "cache_write_input_tokens": cache_write_tokens,
            "output_tokens": output_tokens,
            "reasoning_tokens": reasoning_tokens,
            "total_tokens": total_tokens,
        }
    except Exception:
        return empty_usage


def response_output(response):
    try:
        output = getattr(response, "output", None)
        if output is not None:
            return _to_jsonable(output)
        model_dump = getattr(response, "model_dump", None)
        if callable(model_dump):
            payload = _to_jsonable(response)
            return payload.get("output", payload) if isinstance(payload, dict) else payload
        return str(response)
    except Exception as exc:
        return {"serialization_error": type(exc).__name__}


def flush_logger_handlers(logger):
    """Flush configured Odoo handlers after a diagnostic event."""
    current_logger = logger
    flushed = set()
    while current_logger:
        for handler in current_logger.handlers:
            if id(handler) not in flushed:
                handler.flush()
                flushed.add(id(handler))
        if not current_logger.propagate:
            break
        current_logger = current_logger.parent
