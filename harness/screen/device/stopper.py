"""Stop the running MaaFramework tasks on request, but never in the middle of a drag.

Tasker.post_stop also stops the controller, and a swipe or a touch sequence that is cut short drops the piece
wherever the finger happened to be. This watcher follows the device tasker's node actions, counts touches that
are down and swipes in flight, and posts the stop only when the device is idle. Once stopped, MaaFramework
refuses new inputs, so no drag can begin after the check.

Pipeline actions raise node events, not controller events, so the watcher listens on the tasker's contexts.
"""

import threading

from maa.context import ContextEventSink
from maa.event_sink import NotificationType

SWIPES = {"Swipe", "MultiSwipe"}
# A touch_up that never arrives (a failed action) must not block the stop forever.
IDLE_TIMEOUT = 10.0


def _action(context, name):
    """The effective action of a node, including runtime overrides; Starting events carry only the name."""
    try:
        node = context.get_node_data(name) or {}
    except Exception:  # a node the context cannot resolve is not a drag
        return None, {}
    action = node.get("action") or {}
    return action.get("type"), action.get("param") or {}


class GracefulStop(ContextEventSink):
    def __init__(self, tasker):
        super().__init__()
        self.tasker = tasker
        self.changed = threading.Condition()
        self.held: set[int] = set()
        self.swipes: set[int] = set()

    def on_raw_notification(self, context, msg, details):
        if not msg.startswith("Node.Action."):
            return
        action_id = details.get("action_id")
        with self.changed:
            if msg == "Node.Action.Starting":
                kind, param = _action(context, details.get("name"))
                if kind in SWIPES:
                    self.swipes.add(action_id)
                elif kind == "TouchDown":
                    # Count the touch from Starting so a stop requested mid-call still waits for its release.
                    self.held.add(int(param.get("contact", 0)))
            else:
                result = details.get("action_details") or {}
                kind, contact = result.get("action"), int((result.get("detail") or {}).get("contact", 0))
                self.swipes.discard(action_id)
                if kind == "TouchUp" or (kind == "TouchDown" and msg == "Node.Action.Failed"):
                    self.held.discard(contact)
            self.changed.notify_all()

    def idle(self):
        return not self.held and not self.swipes

    def watch(self, requested: threading.Event):
        requested.wait()
        with self.changed:
            self.changed.wait_for(self.idle, IDLE_TIMEOUT)
        self.tasker.post_stop()
        # Live.Step runs on a separate routing tasker; its custom actions wait on the device tasker above.
        router = getattr(getattr(self.tasker, "screen_recognizers", None), "router", None)
        if router is not None:
            router.post_stop()


def stop_on(tasker, requested: threading.Event) -> GracefulStop:
    stopper = GracefulStop(tasker)
    tasker.add_context_sink(stopper)
    threading.Thread(target=stopper.watch, args=(requested,), daemon=True, name="graceful-stop").start()
    return stopper
