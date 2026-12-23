from odoo import api, fields, models
from odoo.exceptions import AccessError


_DEFAULT_THREAD_NAME = "New Agent Thread"


class WdAgentThread(models.Model):
    _name = "wd.agent.thread"
    _description = "BeeSmart Agent Thread"
    _order = "write_date desc, id desc"

    name = fields.Char(required=True, default="New Agent Thread")
    title_state = fields.Selection(
        [
            ("pending", "Pending"),
            ("attempted", "Attempted"),
            ("auto", "Generated"),
            ("manual", "User maintained"),
        ],
        required=True,
        default="pending",
        readonly=True,
        copy=False,
    )
    user_id = fields.Many2one("res.users", required=True, default=lambda self: self.env.user, index=True)
    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company, index=True)
    active = fields.Boolean(default=True, index=True)
    message_ids = fields.One2many("wd.agent.message", "thread_id", string="Messages")
    openai_conversation_id = fields.Char(copy=False, readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        """把用户和公司绑定到当前会话，避免客户端指定其他所有者。"""
        for vals in vals_list:
            vals["user_id"] = self.env.uid
            vals.setdefault("company_id", self.env.company.id)
            name = vals.get("name") or _DEFAULT_THREAD_NAME
            vals["title_state"] = "pending" if name == _DEFAULT_THREAD_NAME else "manual"
        return super().create(vals_list)

    def write(self, vals):
        """用户修改名称时锁定为手工维护；状态字段只由内部 Runtime 方法管理。"""
        if "title_state" in vals:
            raise AccessError("Thread title state is managed by BeeSmart Agent.")
        if "name" in vals:
            vals = {**vals, "title_state": "manual"}
        return super().write(vals)

    def _finish_first_title_attempt(self, generated_title=None):
        """Apply one first-run title result without holding a lock during model I/O."""
        self.ensure_one()
        self.check_access("write")
        with self.env.cr.savepoint():
            self.env.cr.execute(
                "SELECT id FROM wd_agent_thread WHERE id = %s FOR UPDATE",
                [self.id],
            )
            if not self.env.cr.fetchone():
                return False
            self.invalidate_recordset(["name", "title_state"])
            if self.title_state != "pending" or self.name != _DEFAULT_THREAD_NAME:
                return False
            title = generated_title.strip() if isinstance(generated_title, str) else ""
            if title and "\n" not in title and "\r" not in title:
                values = {"name": title, "title_state": "auto"}
            else:
                values = {"title_state": "attempted"}
# 仅此内部状态转换绕过公开写入覆盖逻辑；普通调用仍受原有校验约束。
            super(WdAgentThread, self).write(values)
            return values["title_state"] == "auto"
