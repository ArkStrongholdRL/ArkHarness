"""Read-only, bounded live event streams. A subscriber never receives the live session."""
from collections import deque
from dataclasses import dataclass
import json
import logging
from threading import Condition, Thread

LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Event:
    kind: str
    game: int
    round: int | None
    command_id: str | None
    payload: bytes

    def data(self):
        return json.loads(self.payload)


def _encode(value):
    if hasattr(value, "tolist"):
        return value.tolist()
    return str(value)


class Subscription:
    def __init__(self, plugin, kinds, capacity, shutdown_timeout):
        self.shutdown_timeout = shutdown_timeout
        self.plugin, self.kinds = plugin, frozenset(kinds)
        self.pending = deque(maxlen=capacity)
        self.condition = Condition()
        self.closed = False
        self.worker = Thread(target=self._run, name=f"events-{type(plugin).__name__}", daemon=True)
        self.worker.start()

    def push(self, event):
        with self.condition:
            if self.closed:
                return
            if len(self.pending) == self.pending.maxlen:
                # Preserve results and recording boundaries over replaceable frames.
                for i, old in enumerate(self.pending):
                    if old.kind not in ("match_result", "boss_timing"):
                        del self.pending[i]
                        break
                else:
                    if event.kind not in ("match_result", "boss_timing"):
                        return
            self.pending.append(event)
            self.condition.notify()

    def _run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or self.pending)
                if not self.pending:
                    break
                event = self.pending.popleft()
            try:
                self.plugin.on_event(event)
            except Exception:
                LOG.exception("Subscriber failed on %s", event.kind)
        try:
            self.plugin.close()
        except Exception:
            LOG.exception("Subscriber shutdown failed")

    def stop(self):
        with self.condition:
            self.closed = True
            self.condition.notify()


class Events:
    def __init__(self):
        self.subscriptions = []

    def subscribe(self, plugin, *kinds, capacity=32, shutdown_timeout=2):
        if capacity < 1:
            raise ValueError("An event buffer must hold at least one event")
        sub = Subscription(plugin, kinds, capacity, shutdown_timeout)
        self.subscriptions.append(sub)
        return sub

    def wants(self, kind):
        return any(kind in sub.kinds for sub in self.subscriptions)

    def emit(self, kind, game, rnd, command_id=None, **data):
        if not self.wants(kind):
            return
        try:
            payload = json.dumps(data, ensure_ascii=False, default=_encode).encode()
            event = Event(kind, game, rnd, command_id, payload)
            for sub in self.subscriptions:
                if kind in sub.kinds:
                    sub.push(event)
        except Exception:
            LOG.exception("Could not publish %s", kind)

    def close(self):
        subscriptions, self.subscriptions = self.subscriptions, []
        for sub in subscriptions:
            sub.stop()
        for sub in subscriptions:
            sub.worker.join(timeout=sub.shutdown_timeout)
            if sub.worker.is_alive():
                LOG.warning("Subscriber still draining: %s", sub.worker.name)
