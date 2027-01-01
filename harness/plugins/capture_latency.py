"""How long the screenshots the match already takes are taking. Nothing extra is captured."""
from collections import deque
from statistics import median
from time import monotonic, perf_counter

from maa.context import ContextEventSink
from maa.event_sink import NotificationType

SLOW_MS, VERY_SLOW_MS = 250, 500
NO_CAPTURE_MS = 1  # A next list made only of DirectHit nodes takes no screenshot.


def latency_level(ms):
    return "bad" if ms > VERY_SLOW_MS else "warn" if ms > SLOW_MS else "ok"


class CaptureLatency(ContextEventSink):
    """The pipeline's own screenshots raise no controller event, so they are timed between node events.

    MaaFW starts a pipeline node, takes one screenshot, then starts matching its next list. Later polls of
    the same list are skipped: their gap includes the rate-limit sleep.
    """

    def __init__(self, publish):
        super().__init__()
        self.publish = publish
        self.started = {}
        self.samples = deque(maxlen=9)  # A median, so one slow frame does not change the colour.
        self.level, self.published = "ok", 0.0

    def on_node_pipeline_node(self, context, noti_type, detail):
        if noti_type == NotificationType.Starting:
            self.started[detail.task_id] = perf_counter()
        else:
            self.started.pop(detail.task_id, None)

    def on_node_next_list(self, context, noti_type, detail):
        if noti_type != NotificationType.Starting:
            return
        start = self.started.pop(detail.task_id, None)
        if start is None or (elapsed := (perf_counter() - start) * 1000) < NO_CAPTURE_MS:
            return
        self.samples.append(elapsed)
        if len(self.samples) < 3:
            return
        ms = round(median(self.samples))
        level = latency_level(ms)
        changed, self.level = level != self.level, level
        if changed and level != "ok":
            print(f"截图延迟{'过高' if level == 'bad' else '偏高'}：{ms} ms", flush=True)
        if changed or monotonic() - self.published >= 2:
            self.published = monotonic()
            self.publish("capture_latency", ms=ms, level=level)
