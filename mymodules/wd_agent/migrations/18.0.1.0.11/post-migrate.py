import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    report = env["wd.agent.knowledge.document"]._migrate_static_knowledge()
    _logger.info(
        "IP-CC-01 catalog metadata backfill complete: imported=%s skipped=%s conflicts=%s backfilled=%s",
        len(report["imported"]),
        len(report["skipped"]),
        len(report["conflicts"]),
        report["metadata_backfilled"],
    )
