from odoo import api, models

from ..models.business_api_registry import BusinessAPIError


class ResPartner(models.Model):
    _inherit = "res.partner"

    @api.model
    def _agent_api_lookup_address(self, name):
        """按当前用户可见的联系人名称查找唯一记录并返回地址信息。"""
        partners = self.search(
            [("name", "ilike", name)], order="id asc", limit=2,
        )
        if not partners:
            return {}
        if len(partners) > 1:
            raise BusinessAPIError(
                "ambiguous_contact_name",
                "The contact name matches multiple records visible to the current user. "
                "Ask for a more specific name before retrying.",
            )

        # 查询和字段读取都沿用调用者 Environment，使 ACL、Record Rules
        # 及字段访问限制继续由 Odoo ORM 强制执行。
        values = partners.read(["street", "street2", "city", "zip", "country_id"], load=False)[0]
        country_name = False
        country_code = False
        country_value = values.get("country_id")
        country_id = country_value[0] if isinstance(country_value, (list, tuple)) else country_value
        if country_id:
            countries = self.env["res.country"].browse(country_id).read(["name", "code"], load=False)
            if countries:
                country_name = countries[0].get("name") or False
                country_code = countries[0].get("code") or False
        return {
            "street": values.get("street") or False,
            "street2": values.get("street2") or False,
            "city": values.get("city") or False,
            "zip": values.get("zip") or False,
            "country_name": country_name,
            "country_code": country_code,
        }
