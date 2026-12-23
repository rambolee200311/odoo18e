import json
import logging

_logger = logging.getLogger(__name__)


def _as_text_list(value):
    if not value:
        return ""
    if isinstance(value, list):
        decoded = value
    elif isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            return value
    else:
        return value
    if isinstance(decoded, list):
        return "\n".join(str(item) for item in decoded)
    return value


def _as_json_object_text(value):
    if not value:
        return "{}"
    if isinstance(value, dict):
        decoded = value
    elif isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            return value
    else:
        return value
    if not isinstance(decoded, dict):
        return value
    return json.dumps(decoded, ensure_ascii=False, sort_keys=True)


def migrate(cr, version):
    if not version:
        return
    cr.execute("SELECT id, aliases, model_hints FROM wd_agent_knowledge_document")
    document_rows = cr.fetchall()
    for record_id, aliases, model_hints in document_rows:
        normalized_aliases = _as_text_list(aliases)
        normalized_models = _as_text_list(model_hints)
        if normalized_aliases != aliases or normalized_models != model_hints:
            cr.execute(
                "UPDATE wd_agent_knowledge_document SET aliases = %s, model_hints = %s WHERE id = %s",
                (normalized_aliases, normalized_models, record_id),
            )

    cr.execute("SELECT id, source_refs_json FROM wd_agent_knowledge_version")
    version_rows = cr.fetchall()
    for record_id, source_refs in version_rows:
        normalized = _as_json_object_text(source_refs)
        if normalized != source_refs:
            cr.execute(
                "UPDATE wd_agent_knowledge_version SET source_refs_json = %s WHERE id = %s",
                (normalized, record_id),
            )
    _logger.info(
        "IP-CC-01 metadata type migration complete: documents=%s versions=%s",
        len(document_rows), len(version_rows),
    )
