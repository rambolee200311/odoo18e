from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    # 密钥和独立能力开关只由系统管理员配置，运行时仍在服务端逐次读取并检查。
    _inherit = "res.config.settings"

    wd_agent_openai_api_key = fields.Char(
        string="OpenAI API Key",
        config_parameter="wd_agent.openai_api_key",
        groups="base.group_system",
    )
    wd_agent_openai_base_url = fields.Char(
        string="OpenAI API Base URL",
        config_parameter="wd_agent.openai_base_url",
        groups="base.group_system",
    )
    wd_agent_model = fields.Char(
        string="Model ID",
        config_parameter="wd_agent.model_id",
        groups="base.group_system",
    )
    wd_agent_hosted_ci_runtime_enabled = fields.Boolean(
        string="Hosted Code Interpreter",
        default=False,
        config_parameter="wd_agent.hosted_ci_runtime_enabled",
        groups="base.group_system",
    )
    wd_agent_local_data_workspace_enabled = fields.Boolean(
        string="Local Data Workspace",
        default=False,
        config_parameter="wd_agent.local_data_workspace_enabled",
        groups="base.group_system",
    )
