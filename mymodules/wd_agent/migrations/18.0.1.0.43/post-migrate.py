import logging


_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return

    from odoo import SUPERUSER_ID, api

    env = api.Environment(cr, SUPERUSER_ID, {})
    agent_views = env["ir.ui.view"].with_context(active_test=False).search([
        ("name", "=like", "[BeeSmart Agent View]%"),
        ("mode", "=", "primary"),
        ("type", "in", ["list", "search"]),
        ("priority", "<", 1000),
    ])
    count = len(agent_views)
    if agent_views:
        agent_views.write({"priority": 1000})
    _logger.info("BeeSmart Agent migration 18.0.1.0.43: raised priority on %s generated views", count)
