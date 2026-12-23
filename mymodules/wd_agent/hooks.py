import logging


_logger = logging.getLogger(__name__)


def post_init_hook(env):
    # 首装时把受信任的静态知识同步到 Catalog；同步报告区分导入、跳过和冲突。
    """Seed the fixed public Mapping and Skill catalog on first installation."""
    report = env["wd.agent.knowledge.document"]._migrate_static_knowledge()
    _logger.info(
        "BeeSmart Agent initial Knowledge Catalog import complete: "
        "imported=%s skipped=%s conflicts=%s",
        len(report["imported"]),
        len(report["skipped"]),
        len(report["conflicts"]),
    )
