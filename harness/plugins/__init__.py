"""Composition root for optional subscribers.

Core passes read-only hooks (publish, MaaFW node events, the reader, the board on screen), never the device
input or the decision backend. Whatever is not needed to play lives here, not in core.
"""
import logging

from ..config import settings

LOG = logging.getLogger(__name__)


def attach(events, log_dir, primary_routes=(), *, recognition_overlay=False, hooks=None):
    doctor = settings("doctor")
    if hooks is not None:
        try:
            from .capture_latency import CaptureLatency
            hooks.add_node_sink(CaptureLatency(hooks.publish))
        except Exception:
            LOG.exception("Screenshot timing unavailable")
    if getattr(settings("live"), "bench_frames", False):
        from .ledger_samples import PrepFrames
        events.subscribe(PrepFrames(log_dir), "prep_frame", capacity=4, shutdown_timeout=8)
    if doctor.enabled:
        from .doctor import Doctor
        events.subscribe(Doctor(log_dir, doctor), "incident", shutdown_timeout=8)
        from .failure_frames import FailureFrames
        events.subscribe(FailureFrames(log_dir), "step_frame", capacity=8, shutdown_timeout=8)
        from .dirty_frames import DirtyFrames
        events.subscribe(DirtyFrames(log_dir), "holdings_dirty", capacity=8, shutdown_timeout=8)
        if hooks is not None:
            from .retry_frames import RetryFrames
            hooks.add_node_sink(RetryFrames(log_dir))
            from .stop_frames import StopFrames
            stops = StopFrames(log_dir)
            hooks.add_node_sink(stops)
            events.subscribe(stops, "incident", shutdown_timeout=8)
    if getattr(settings("live"), "ledger_samples", False):
        from .ledger_samples import LedgerSamples
        events.subscribe(LedgerSamples(log_dir), "ledger_mismatch", capacity=8)
    if recognition_overlay:
        try:
            from .recognition_overlay import RecognitionOverlay
            overlay = RecognitionOverlay(settings("device").controller)
            events.subscribe(overlay, "recognition", "view", "inspect", "phase", "match_result")
            if hooks is not None:
                from .overlay_watch import OverlayWatch
                hooks.add_node_sink(OverlayWatch(hooks.reader, hooks.publish, hooks.board_on_screen))
        except Exception:
            LOG.exception("Recognition overlay unavailable")
    if settings("recording").enabled:
        try:
            from ..screen.device.recording import start_clip
            from .recording import BossClips
            events.subscribe(BossClips(log_dir, start_clip), "phase", "boss_timing", "match_result",
                             shutdown_timeout=50)
        except Exception:
            LOG.exception("Boss recording unavailable")
    config = settings("hud")
    if not config.enabled:
        return None, None
    try:
        from .broadcast import Broadcast, CardVote
        plugin = Broadcast(config, log_dir)
        events.subscribe(plugin, "capabilities", "decision", "phase", "receipt", "match_result")
        if config.danmaku_primary and primary_routes:
            from tools.obs_hud import PrimaryPoll
            plugin.hud.primary = PrimaryPoll({key: plugin.catalog.bond(key)["name"] for key in primary_routes})
        return CardVote(plugin.hud) if config.danmaku_control else None, plugin.hud.primary
    except Exception:
        LOG.exception("Broadcast unavailable")
    return None, None
