from odoo import api, models


_AGENT_VIEW_PREFIX = "[BeeSmart Agent View]"


class IrUiView(models.Model):
    _inherit = "ir.ui.view"

    @api.model
    def default_view(self, model, view_type):
        # Agent 结果视图有独立的 Owner/TTL 校验，不能成为业务模型的隐式默认视图。
        """Keep generated Agent views out of Odoo's implicit default selection."""
        view = self.search([
            ("model", "=", model),
            ("type", "=", view_type),
            ("mode", "=", "primary"),
            ("name", "not like", f"{_AGENT_VIEW_PREFIX}%"),
        ], limit=1)
        return view.id
