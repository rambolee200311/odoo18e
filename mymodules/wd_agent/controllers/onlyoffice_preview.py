from odoo import http
from odoo.addons.onlyoffice_odoo.controllers.controllers import Onlyoffice_Connector


class WdAgentOnlyofficePreviewContext(Onlyoffice_Connector):
    # 只补充现有预览布局依赖的 website 请求上下文，不改变 ONLYOFFICE 文件权限或路由语义。
    """Load the website request context required by the existing preview layout."""

    @http.route(website=True)
    def preview(self, url, title):
        return super().preview(url, title)
