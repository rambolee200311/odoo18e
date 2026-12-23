import logging

from odoo import SUPERUSER_ID, api


_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    report = env["wd.agent.view.generator"]._migrate_legacy_direct_actions()
    _logger.info("CC-02 legacy direct Agent Action migration complete: %s", report)
