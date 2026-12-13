"""Composition root for optional subscribers. No device or decision backend is passed in."""
import logging

from ..config import settings

LOG = logging.getLogger(__name__)


def attach(events, log_dir, newsim):
    config = settings("hud")
    if not config.enabled:
        return None
    try:
        from .broadcast import Broadcast, CardVote
        plugin = Broadcast(config, log_dir, newsim)
        events.subscribe(plugin, "decision", "phase", "receipt", "match_result")
        if config.danmaku_control:
            return CardVote(plugin.hud)
    except Exception:
        LOG.exception("Broadcast unavailable")
    return None
