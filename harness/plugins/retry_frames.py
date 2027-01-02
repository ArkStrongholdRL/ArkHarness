"""Keep the frame behind every guarded retry tap, whether the guard allowed it or not."""

import logging
from time import time_ns

from maa.context import ContextEventSink
from maa.event_sink import NotificationType
from PIL import Image

LOG = logging.getLogger(__name__)
GATES = ("Scene.Reopen", "Scene.Retry", "Scene.EnterBountyConfirmation")
LIMIT = 200


class RetryFrames(ContextEventSink):
    def __init__(self, log_dir):
        self.folder = log_dir / "retries"
        self.seen = set()

    def on_node_recognition(self, context, noti_type, detail):
        if noti_type == NotificationType.Starting or not detail.name.startswith(GATES):
            return
        allowed = noti_type == NotificationType.Succeeded
        # A refused guard is polled repeatedly: keep its first frame only.
        key = detail.task_id, detail.name, allowed
        if key in self.seen or len(self.seen) >= LIMIT:
            return
        self.seen.add(key)
        try:
            image = context.tasker.controller.cached_image
            self.folder.mkdir(parents=True, exist_ok=True)
            result = "retried" if allowed else "refused"
            Image.fromarray(image[:, :, ::-1]).save(self.folder / f"{time_ns()}-{detail.name}-{result}.png")
        except Exception:
            LOG.exception("Retry frame unavailable")
