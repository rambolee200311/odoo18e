import json
import logging
import base64
import time
from pathlib import PurePosixPath

from odoo import _, api, fields, http
from odoo.http import Response, request
from odoo.modules.registry import Registry

from ..models.budget import BudgetSubmissionBlocked

_logger = logging.getLogger(__name__)


def _event(name, payload):
    """将单个进度事件编码为 SSE 字节。"""
    return f"event: {name}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n".encode()


def _safe_name(filename):
    """仅保留附件文件名，去掉客户端路径。"""
    return PurePosixPath((filename or "attachment").replace("\\", "/")).name[:255] or "attachment"


def _validate_knowledge_selection(env, document_ids):
    """Retain only documents visible under the current user's record rules."""
    documents = env["wd.agent.knowledge.document"]
    visible_ids = documents.search([("id", "in", document_ids)]).ids
    visible_set = set(visible_ids)
    active_ids = set(documents.search([
        ("id", "in", visible_ids), ("active", "=", True),
    ]).ids)
    published_ids = set(documents.search([
        ("id", "in", visible_ids),
        ("active", "=", True),
        ("current_published_version_id", "!=", False),
    ]).ids)
    warnings = []
    for document_id in document_ids:
        if document_id not in visible_set:
# 对无权访问的 ID 统一返回相同结果，避免泄露记录是否存在。
            warning_type = "manual_selection_unavailable"
        elif document_id not in active_ids:
            warning_type = "manual_selection_inactive"
        elif document_id not in published_ids:
            warning_type = "manual_selection_without_current_published_version"
        else:
            continue
        warnings.append({"type": warning_type, "document_id": document_id})
    return visible_ids, warnings


def _decode_generated_skill_draft(text, *, skill_mode="private"):
    """Decode the data contract returned by the dedicated Create Skill operation."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("The model returned no Skill Draft data.")
    generated = json.loads(text)
    if not isinstance(generated, dict):
        raise ValueError("The model response is not a Skill Draft object.")
    if skill_mode == "private":
        expected_fields = {
            "name", "description", "markdown_content", "public_skill_codes", "mapping_codes",
        }
    elif skill_mode == "public_draft":
        expected_fields = {"name", "description", "markdown_content", "aliases", "mapping_codes"}
    else:
        raise ValueError("Unsupported Skill generation mode.")
    if set(generated) != expected_fields:
        raise ValueError("The model response does not match the Skill Draft data contract.")
    for key in ("name", "description", "markdown_content"):
        if not isinstance(generated.get(key), str) or not generated[key].strip():
            raise ValueError(f"The Skill Draft is missing {key}.")
    list_fields = ("public_skill_codes", "mapping_codes") if skill_mode == "private" else ("aliases", "mapping_codes")
    for key in list_fields:
        values = generated.get(key)
        if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
            raise ValueError(f"The Skill Draft field {key} must be a list of Catalog codes.")
    result = {
        "name": generated["name"].strip(),
        "description": generated["description"].strip(),
        "markdown_content": generated["markdown_content"],
        "mapping_codes": list(dict.fromkeys(code.strip() for code in generated["mapping_codes"])),
    }
    if skill_mode == "private":
        result["public_skill_codes"] = list(
            dict.fromkeys(code.strip() for code in generated["public_skill_codes"])
        )
    else:
        result["aliases"] = list(dict.fromkeys(value.strip() for value in generated["aliases"]))
    return result


def _persist_assistant_message(dbname, uid, context, values, attachments=()):
    """Persist a completed reply in its own transaction with its own create_date."""
    created_attachments = []
    with Registry(dbname).cursor() as cr:
        env = api.Environment(cr, uid, context)
        message = env["wd.agent.message"].create(values)
        for file_data in attachments:
            attachment = env["ir.attachment"].create({
                "name": file_data["name"],
                "type": "binary",
                "datas": base64.b64encode(file_data["content"]),
                "mimetype": file_data["mimetype"],
                "res_model": "wd.agent.message",
                "res_id": message.id,
                "public": False,
            })
            message.attachment_ids = [(4, attachment.id)]
            created_attachments.append({"id": attachment.id, "name": attachment.name})
        cr.commit()
        return {
            "message_id": message.id,
            "create_date": fields.Datetime.to_string(message.create_date),
            "body": message.body,
            "action_url": message.action_url,
            "attachments": created_attachments,
        }


def _persist_skill_draft_and_assistant(
    dbname, uid, context, generated, values, *, skill_mode="private", target_document_id=None,
    expected_current_version_id=None,
):
    """Create the selected Skill draft and reply atomically after Runtime ends."""
    with Registry(dbname).cursor() as cr:
        env = api.Environment(cr, uid, context)
        with cr.savepoint():
            catalog = env["wd.agent.knowledge.document"]
            if skill_mode == "private":
                document, version, unresolved = catalog._create_generated_private_skill_draft(generated)
            else:
                document, version, unresolved = catalog._create_generated_public_skill_draft(
                    generated, document_id=target_document_id,
                    expected_current_version_id=expected_current_version_id,
                )
            message = env["wd.agent.message"].create({
                **values,
                "body": f"{'Public' if skill_mode == 'public_draft' else 'Private'} Skill Draft 已创建：{document.name}",
            })
        result = {
            "assistant": {
                "message_id": message.id,
                "create_date": fields.Datetime.to_string(message.create_date),
                "body": message.body,
                "action_url": message.action_url,
                "attachments": [],
            },
            "document_id": document.id,
            "version_id": version.id,
            "version_no": version.version_no,
            "document_name": document.name,
            "unresolved_references": unresolved,
        }
        cr.commit()
        return result


class WdAgentController(http.Controller):
    @http.route("/wd_agent/send", type="http", auth="user", methods=["POST"], csrf=True)
    def send(self, **post):
        """接收一条用户消息并以 SSE 返回 Agent 增量事件。"""
        try:
            thread_id = int(post.get("thread_id", ""))
        except (TypeError, ValueError):
            return Response("Invalid thread id", status=400)
        operation = post.get("operation") or "send"
        if operation == "create_skill":
            skill_mode = post.get("skill_mode") or "private"
            target_document_id = post.get("target_document_id") or False
            skill_request = (post.get("skill_request") or "").strip()
            if len(skill_request) > 30000:
                return Response("Skill requirements are too long", status=400)
            if skill_mode not in {"private", "public_draft"}:
                return Response("Invalid Skill generation mode", status=400)
            if target_document_id:
                try:
                    target_document_id = int(target_document_id)
                except (TypeError, ValueError):
                    return Response("Invalid Public Skill selection", status=400)
            return self._create_skill_response(thread_id, skill_mode, target_document_id, skill_request)
        if operation != "send":
            return Response("Invalid operation", status=400)
        body = (post.get("message") or "").strip()
        knowledge_mode = post.get("knowledge_mode") or "auto"
        if knowledge_mode not in {"auto", "manual", "auto_plus_manual", "all"}:
            return Response("Invalid knowledge mode", status=400)
        try:
            submitted_knowledge_ids = json.loads(post.get("knowledge_selection_ids") or "[]")
        except (TypeError, ValueError):
            return Response("Invalid knowledge selection", status=400)
        if not isinstance(submitted_knowledge_ids, list) or any(
            type(item) is not int or item <= 0 for item in submitted_knowledge_ids
        ):
            return Response("Invalid knowledge selection", status=400)
        submitted_knowledge_ids = list(dict.fromkeys(submitted_knowledge_ids))
        context_json = post.get("business_context") or "{}"
        try:
            business_context = json.loads(context_json)
        except (TypeError, ValueError):
            business_context = {}

        uploads = []
        for upload in request.httprequest.files.getlist("files"):
            if not upload or not upload.filename:
                continue
            uploads.append(
                {
                    "name": _safe_name(upload.filename),
                    "mimetype": upload.mimetype or "application/octet-stream",
                    "content": upload.read(),
                }
            )
        if not body and not uploads:
            return Response("A message or attachment is required", status=400)

        dbname = request.cr.dbname
        uid = request.env.uid
        context = dict(request.env.context)
        runtime_browser_origin = request.httprequest.headers.get("Origin", "")
        runtime_request_origin = request.httprequest.host_url

        def stream():
            request_started_at = time.monotonic()
            expected_current_version_id = False
            with Registry(dbname).cursor() as cr:
                runtime_context = {
                    **context,
                    "_wd_agent_runtime_browser_origin": runtime_browser_origin,
                    "_wd_agent_runtime_request_origin": runtime_request_origin,
                }
                env = api.Environment(cr, uid, runtime_context)
                try:
                    thread = env["wd.agent.thread"].browse(thread_id).exists()
                    if not thread:
                        yield _event("error", {"message": _("Thread not found or not accessible.")})
                        return
                    thread.check_access("write")
                    if thread.company_id not in env.user.company_ids:
                        yield _event("error", {"message": _("Thread company is not available to this user.")})
                        return
                    try:
                        env["wd.agent.budget"]._assert_submission_allowed(thread.company_id.id)
                    except BudgetSubmissionBlocked as exc:
                        yield _event("error", {"message": str(exc)})
                        yield _event("done", {"status": "blocked"})
                        return

                    selection_diagnostics = []
                    if knowledge_mode in {"manual", "auto_plus_manual"}:
                        knowledge_ids, selection_diagnostics = _validate_knowledge_selection(
                            env, submitted_knowledge_ids,
                        )
                    else:
                        knowledge_ids = env["wd.agent.knowledge.document"].browse(
                            submitted_knowledge_ids,
                        ).exists().ids
                    message = env["wd.agent.message"].create(
                        {
                            "thread_id": thread.id,
                            "role": "user",
                            "body": body,
                            "knowledge_mode": knowledge_mode,
                            "knowledge_selection_ids": [(6, 0, knowledge_ids)],
                            "context_snapshot": json.dumps(
                                _clean_context(business_context), ensure_ascii=False, default=str
                            ),
                        }
                    )
                    attachment_ids = []
                    for upload in uploads:
                        attachment = env["ir.attachment"].create(
                            {
                                "name": upload["name"],
                                "type": "binary",
                                "datas": base64.b64encode(upload["content"]),
                                "mimetype": upload["mimetype"],
                                "res_model": "wd.agent.message",
                                "res_id": message.id,
                                "public": False,
                            }
                        )
                        attachment_ids.append(attachment.id)
                    message.attachment_ids = [(6, 0, attachment_ids)]
                    accepted_message = {
                        "message_id": message.id,
                        "create_date": fields.Datetime.to_string(message.create_date),
                    }
                    cr.commit()
                    yield _event("accepted", accepted_message)
                    runtime = env["wd.agent.runtime"]
                    final = None
                    incomplete = None
                    try:
                        for kind, data in runtime.run_turn(
                            thread, message, selection_diagnostics=selection_diagnostics,
                        ):
                            if kind == "complete":
                                final = data
                            elif kind == "incomplete":
                                incomplete = data
                            else:
                                yield _event(kind, data)
                    except BudgetSubmissionBlocked as exc:
                        cr.rollback()
                        yield _event("error", {"message": str(exc)})
                        yield _event("done", {"status": "blocked"})
                        return
                    except Exception as exc:
                        cr.commit()
                        assistant = _persist_assistant_message(
                            dbname, uid, context,
                            {
                                "thread_id": thread.id,
                                "role": "assistant",
                                "body": _("Request incomplete (%(exception_type)s).", exception_type=type(exc).__name__),
                            },
                        )
                        yield _event("message", assistant)
                        yield _event("error", {"message": assistant["body"]})
                        yield _event("done", {"status": "failed"})
                        return
                    if final is None and incomplete is None:
                        raise RuntimeError("Agent runtime returned no final result")
                    outcome = final or incomplete
                    usage_payload = {
                        **(outcome.get("usage") or {}),
                        "runtime_elapsed_seconds": outcome.get("elapsed_seconds"),
                        "request_elapsed_seconds": round(time.monotonic() - request_started_at, 3),
                    }
                    if incomplete is not None:
                        usage_payload.update({
                            "response_status": "incomplete",
                            "incomplete_reason": outcome.get("incomplete_reason"),
                        })
# 业务操作仍由 Runtime 按原有语义决定提交或回滚；
# 当前请求事务结束后，才在独立短事务中记录助手回复。
                    cr.commit()
                    assistant = _persist_assistant_message(
                        dbname, uid, context,
                        {
                            "thread_id": thread.id,
                            "role": "assistant",
                                "body": outcome["text"] or (
                                    _("The file was created and attached to this message.")
                                    if outcome["attachments"] else _("Task completed.")
                                ),
                            "provider_response_id": outcome.get("response_id"),
                            "model_id": outcome.get("model"),
                            "usage_json": json.dumps(usage_payload, ensure_ascii=False, default=str),
                            "action_url": outcome.get("action_url"),
                        },
                        outcome["attachments"],
                    )
                    yield _event("message", assistant)
                    yield _event("done", {"status": outcome.get("status", "completed")})
                except Exception as exc:
                    cr.rollback()
                    _logger.error("BeeSmart Agent request failed (%s)", type(exc).__name__)
                    yield _event("error", {
                        "message": _("Request incomplete (%(exception_type)s).", exception_type=type(exc).__name__),
                    })

        return Response(
            stream(),
            direct_passthrough=True,
            headers={
                "Content-Type": "text/event-stream; charset=utf-8",
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    def _create_skill_response(
        self, thread_id, skill_mode="private", target_document_id=False, skill_request="",
    ):
        """Run the dedicated Thread-header operation through the existing Responses/SSE path."""
        dbname = request.cr.dbname
        uid = request.env.uid
        context = dict(request.env.context)

        def stream():
            request_started_at = time.monotonic()
            with Registry(dbname).cursor() as cr:
                env = api.Environment(cr, uid, context)
                try:
                    thread = env["wd.agent.thread"].browse(thread_id).exists()
                    if not thread:
                        yield _event("error", {"message": _("Thread not found or not accessible.")})
                        yield _event("done", {"status": "failed"})
                        return
                    thread.check_access("write")
                    if thread.company_id not in env.user.company_ids:
                        yield _event("error", {"message": _("Thread company is not available to this user.")})
                        yield _event("done", {"status": "failed"})
                        return
                    if skill_mode == "public_draft":
                        env["wd.agent.access"]._check_agent_capability_fresh(
                            "knowledge.manage", user_id=uid,
                        )
                        if target_document_id:
                            target = env["wd.agent.knowledge.document"].browse(target_document_id).exists()
                            if (not target or target.kind != "skill" or target.visibility != "public"
                                    or not target.current_published_version_id):
                                raise ValueError("Regeneration requires an existing published Public Skill.")
                            target._check_can_manage()
                            expected_current_version_id = target.current_published_version_id.id
                    try:
                        env["wd.agent.budget"]._assert_submission_allowed(thread.company_id.id)
                    except BudgetSubmissionBlocked as exc:
                        yield _event("error", {"message": str(exc)})
                        yield _event("done", {"status": "blocked"})
                        return

                    message = env["wd.agent.message"].create({
                        "thread_id": thread.id,
                        "role": "user",
                        "body": (
                            (
                                "Create a Public Skill draft from the business requirements in this Thread."
                                if not target_document_id else
                                "Regenerate a Public Skill draft from this Thread and the selected current version."
                            ) + (f"\n\nBusiness need:\n{skill_request}" if skill_request else "")
                            if skill_mode == "public_draft" else "Create a reusable Private Skill from this Thread."
                        ),
                        "knowledge_mode": "auto",
                        "context_snapshot": "{}",
                    })
                    cr.commit()
                    yield _event("accepted", {
                        "message_id": message.id,
                        "create_date": fields.Datetime.to_string(message.create_date),
                        "operation": "create_skill",
                    })

                    final = None
                    incomplete = None
                    try:
                        runtime = env["wd.agent.runtime"]
                        runtime_kwargs = {"operation": "create_skill"}
                        if skill_mode == "public_draft":
                            runtime_kwargs.update({
                                "skill_generation_mode": "public_draft",
                                "target_document_id": target_document_id or None,
                            })
                        for kind, data in runtime.run_turn(thread, message, **runtime_kwargs):
                            if kind == "complete":
                                final = data
                            elif kind == "incomplete":
                                incomplete = data
                            else:
                                yield _event(kind, data)
                    except BudgetSubmissionBlocked as exc:
                        cr.commit()
                        assistant = _persist_assistant_message(dbname, uid, context, {
                            "thread_id": thread.id, "role": "assistant", "body": str(exc),
                        })
                        yield _event("message", assistant)
                        yield _event("error", {"message": assistant["body"]})
                        yield _event("done", {"status": "blocked"})
                        return
                    except Exception as exc:
                        cr.commit()
                        assistant = _persist_assistant_message(dbname, uid, context, {
                            "thread_id": thread.id,
                            "role": "assistant",
                            "body": _("Create Skill incomplete (%(exception_type)s).", exception_type=type(exc).__name__),
                        })
                        yield _event("message", assistant)
                        yield _event("error", {"message": assistant["body"]})
                        yield _event("done", {"status": "failed"})
                        return

                    if final is None:
                        cr.commit()
                        assistant = _persist_assistant_message(dbname, uid, context, {
                            "thread_id": thread.id,
                            "role": "assistant",
                            "body": _("Create Skill did not return a complete Draft. No knowledge record was created."),
                            "provider_response_id": (incomplete or {}).get("response_id"),
                            "model_id": (incomplete or {}).get("model"),
                        })
                        yield _event("message", assistant)
                        yield _event("error", {"message": assistant["body"]})
                        yield _event("done", {"status": "incomplete"})
                        return

                    try:
                        generated = _decode_generated_skill_draft(final.get("text"), skill_mode=skill_mode)
                    except (TypeError, ValueError, json.JSONDecodeError) as exc:
                        cr.commit()
                        assistant = _persist_assistant_message(dbname, uid, context, {
                            "thread_id": thread.id,
                            "role": "assistant",
                            "body": _("Create Skill did not return a complete, saveable Draft. No knowledge record was created."),
                            "provider_response_id": final.get("response_id"),
                            "model_id": final.get("model"),
                        })
                        _logger.warning(
                            "BeeSmart Agent Create Skill response could not be decoded (%s)",
                            type(exc).__name__,
                        )
                        yield _event("message", assistant)
                        yield _event("error", {"message": assistant["body"]})
                        yield _event("done", {"status": "failed"})
                        return

                    usage_payload = {
                        **(final.get("usage") or {}),
                        "runtime_elapsed_seconds": final.get("elapsed_seconds"),
                        "request_elapsed_seconds": round(time.monotonic() - request_started_at, 3),
                    }
                    cr.commit()
                    try:
                        skill_result = _persist_skill_draft_and_assistant(
                            dbname, uid, context, generated,
                            {
                                "thread_id": thread.id,
                                "role": "assistant",
                                "provider_response_id": final.get("response_id"),
                                "model_id": final.get("model"),
                                "usage_json": json.dumps(usage_payload, ensure_ascii=False, default=str),
                            }, skill_mode=skill_mode, target_document_id=target_document_id or None,
                            expected_current_version_id=expected_current_version_id or None,
                        )
                    except Exception as exc:
                        cr.commit()
                        assistant = _persist_assistant_message(dbname, uid, context, {
                            "thread_id": thread.id,
                            "role": "assistant",
                            "body": _(
                                "Saving the Create Skill Draft failed (%(exception_type)s). No incomplete record was retained.",
                                exception_type=type(exc).__name__,
                            ),
                            "provider_response_id": final.get("response_id"),
                            "model_id": final.get("model"),
                            "usage_json": json.dumps(usage_payload, ensure_ascii=False, default=str),
                        })
                        yield _event("message", assistant)
                        yield _event("error", {"message": assistant["body"]})
                        yield _event("done", {"status": "failed"})
                        return

                    action = {
                        "type": "ir.actions.act_window",
                        "name": _("Public Skill Draft") if skill_mode == "public_draft" else _("Private Skill Draft"),
                        "res_model": "wd.agent.knowledge.version" if skill_mode == "public_draft" else "wd.agent.knowledge.document",
                        "view_mode": "form",
                        "res_id": skill_result["version_id"] if skill_mode == "public_draft" else skill_result["document_id"],
                        "target": "current",
                    }
                    yield _event("message", skill_result["assistant"])
                    yield _event("skill_draft", {
                        "action": action,
                        "document_id": skill_result["document_id"],
                        "version_id": skill_result["version_id"],
                        "version_no": skill_result["version_no"],
                        "skill_mode": skill_mode,
                        "unresolved_references": skill_result["unresolved_references"],
                    })
                    if (skill_result["unresolved_references"].get("public_skill_codes")
                            or skill_result["unresolved_references"].get("mapping_codes")):
                        yield _event("warning", {
                            "message": _("Some suggested references could not be linked. Review and edit them in the Skill form."),
                        })
                    yield _event("done", {"status": "completed"})
                except Exception as exc:
                    cr.rollback()
                    _logger.error("BeeSmart Agent Create Skill request failed (%s)", type(exc).__name__)
                    yield _event("error", {
                        "message": _("Create Skill incomplete (%(exception_type)s).", exception_type=type(exc).__name__),
                    })
                    yield _event("done", {"status": "failed"})

        return Response(
            stream(),
            direct_passthrough=True,
            headers={
                "Content-Type": "text/event-stream; charset=utf-8",
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )


def _clean_context(value):
    """只保存当前业务页面识别信息，不接受任意 ORM 环境上下文。"""
    if not isinstance(value, dict):
        return {}
    result = {}
    model = value.get("active_model")
    if isinstance(model, str) and len(model) <= 128:
        result["active_model"] = model
    for key in ("active_id",):
        item = value.get(key)
        if type(item) is int and item > 0:
            result[key] = item
    ids = value.get("active_ids")
    if isinstance(ids, list):
        result["active_ids"] = [item for item in ids[:200] if type(item) is int and item > 0]
    domain = value.get("domain")
    if isinstance(domain, list):
        result["domain"] = domain[:100]
    return result
