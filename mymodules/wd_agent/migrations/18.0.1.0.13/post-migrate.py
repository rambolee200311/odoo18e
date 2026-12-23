import logging

from odoo import SUPERUSER_ID, api


_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    report = env["wd.agent.knowledge.document"]._backfill_legacy_skill_selection_metadata()
    _logger.info("IP-CC-02 legacy Skill Auto metadata backfill: %s", report)
