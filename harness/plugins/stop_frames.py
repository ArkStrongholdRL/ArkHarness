"""Keep the frames that led to a terminal stop.

The last screen rarely shows the cause: a read fails on one detail panel and the run stops many taps later.
Frames stay in memory and are written only when the run reports an incident.
"""

from collections import deque
import json
import logging
import threading
from time import time_ns

from maa.context import ContextEventSink
from maa.event_sink import NotificationType
import numpy as np
from PIL import Image

LOG = logging.getLogger(__name__)
DETAILS = 16  # every panel of a full board and hand reread
SCREENS = 8
INCIDENTS = 5  # per run


class StopFrames(ContextEventSink):
    def __init__(self, log_dir):
        self.log_dir = log_dir
        self.details = deque(maxlen=DETAILS)
        self.screens = deque(maxlen=SCREENS)
        self.lock = threading.Lock()
        self.written = 0

    def on_node_recognition(self, context, noti_type, detail):
        # Nested recognitions are named "recognition\\Or\\<uuid>" and read the same frame as their node.
        if noti_type != NotificationType.Succeeded or not detail.name.replace(".", "").isalnum():
            return
        try:
            image = context.tasker.controller.cached_image
            ring = self.details if detail.name.endswith("ReadDetails") else self.screens
            with self.lock:
                if not ring or not np.array_equal(ring[-1][2], image):
                    ring.append((time_ns(), detail.name, image.copy()))
        except Exception:
            LOG.exception("Stop frame unavailable")

    def on_event(self, event):
        if self.written >= INCIDENTS:
            return
        self.written += 1
        with self.lock:
            frames = sorted((*self.details, *self.screens), key=lambda frame: frame[0])
        folder = self.log_dir / f"game{event.game:02d}" / "stops"
        folder.mkdir(parents=True, exist_ok=True)
        for stamp, name, image in frames:
            Image.fromarray(image[:, :, ::-1]).save(folder / f"{stamp}-{name}.png", compress_level=1)
        (folder / f"{time_ns()}-incident.json").write_text(
            json.dumps({"round": event.round, "error": event.data().get("error")}, ensure_ascii=False),
            encoding="utf-8")

    def close(self):
        pass
