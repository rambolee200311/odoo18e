from odoo import fields, models


# Message 是 Thread 的持久化历史；附件只通过关联表挂接，读取仍受 Thread Owner 约束。
class WdAgentMessage(models.Model):
    _name = "wd.agent.message"
    _description = "BeeSmart Agent Message"
    _order = "id"

    thread_id = fields.Many2one("wd.agent.thread", required=True, ondelete="cascade", index=True)
    role = fields.Selection([("user", "User"), ("assistant", "Assistant")], required=True, index=True)
    body = fields.Text()
    context_snapshot = fields.Text()
    knowledge_mode = fields.Selection(
        [
            ("auto", "Auto"),
            ("manual", "Manual"),
            ("auto_plus_manual", "Auto + Manual"),
            ("all", "All"),
        ],
        required=True,
        default="auto",
        copy=False,
    )
    knowledge_selection_ids = fields.Many2many(
        "wd.agent.knowledge.document",
        "wd_agent_message_knowledge_rel",
        "message_id",
        "document_id",
        string="Manually Selected Knowledge",
        copy=False,
    )
    knowledge_manifest_json = fields.Text(readonly=True, copy=False)
    attachment_ids = fields.Many2many(
        "ir.attachment",
        "wd_agent_message_attachment_rel",
        "message_id",
        "attachment_id",
        string="Attachments",
    )
    provider_response_id = fields.Char(readonly=True)
    model_id = fields.Char(readonly=True)
    usage_json = fields.Text(readonly=True)
    action_url = fields.Char(copy=False, readonly=True)
