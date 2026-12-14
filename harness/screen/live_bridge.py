"""Bind a live observation and instruction port to a MaaFW task."""
import json
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from .session import _NestedTasks, run


class Facts(CustomRecognition):
    """Match scalar observation fields. Alternatives and priorities live in the bundle."""

    def __init__(self, port):
        super().__init__()
        self.port = port

    def analyze(self, context, argv):
        try:
            fields = self.port.facts
            for key, expected in json.loads(argv.custom_recognition_param).items():
                if key == "stopRequested":
                    event = getattr(self.port.live, "stop_event", None)
                    value = event is not None and event.is_set()
                else:
                    value = fields[key]
                if value not in (expected if isinstance(expected, list) else [expected]):
                    return None
            return (0, 0, 1, 1)
        except Exception as error:
            self.port.error = error
            return None


class Port(CustomAction):
    def __init__(self, live, facts):
        super().__init__()
        self.context = None
        self.live = live
        self.facts = facts
        self.error = None

    def run(self, context, argv):
        if self.error is not None:
            return False
        session = self.live.tasker.screen_recognizers
        previous = self.context
        try:
            op, *args = json.loads(argv.custom_action_param)
            self.context = _NestedTasks(context, session)
            getattr(self.live, "io_" + op)(*args)
            return True
        except BaseException as error:
            self.error = error
            return False
        finally:
            self.context = previous


def router(tasker):
    """Separate task histories. MaaFW 5 nested callbacks see their parent task ID.

    This controller supplies a tiny constant frame to data-only Pipeline nodes.
    Only the device Tasker can send inputs or obtain screenshots.
    """
    from maa.tasker import Tasker
    import numpy as np
    from .native import OfflineController
    controller = OfflineController(np.zeros((4, 4, 3), dtype=np.uint8))
    controller.set_screenshot_use_raw_size(True)
    controller.post_connection().wait()
    flow = Tasker()
    if not flow.bind(tasker.screen_recognizers.resource, controller):
        raise RuntimeError("Cannot bind MaaFW live routing tasker")
    return flow


def dispatch(live, entry, facts):
    session = live.tasker.screen_recognizers
    if session.live.active is None:
        if session.router is None:
            session.router = router(live.tasker)
        tasker = session.router
    else:
        tasker = session.live.active.context
    port = Port(live, facts)
    previous = session.live.active, session.facts.active
    session.live.active, session.facts.active = port, Facts(port)
    try:
        result = run(tasker, entry)
        if port.error is not None:
            raise port.error
        if not result.succeeded:
            raise RuntimeError(f"{entry} stopped at {result.last or entry}")
        return result.last
    finally:
        session.live.active, session.facts.active = previous


class NextScreen(CustomRecognition):
    """An entry anchor for passive observation, with no device action."""

    def __init__(self, screen, rnd):
        super().__init__()
        self.screen, self.rnd = screen, rnd

    def analyze(self, context, argv):
        from .native import Frame
        from .state import screen_snapshot, LIVE_SCREENS
        snapshot = screen_snapshot(Frame(context, argv.image))
        screen = LIVE_SCREENS.get(snapshot["screen"])
        if screen and (screen != self.screen or snapshot.get("round") not in (None, self.rnd)):
            return (0, 0, 1, 1)
        return None


def wait_for_entry(tasker, screen, rnd):
    from .session import task_recognition
    with task_recognition(tasker, "ArkNavigation", NextScreen(screen, rnd)):
        # A transition banner clears within seconds; any other wait may span a whole teammate turn or battle.
        result = run(tasker, "Live.WaitTransition" if screen == "transition" else "Live.Wait")
    if not result.finished("Live.Changed", "Live.StopRequested"):
        raise RuntimeError(f"Timed out waiting for the next screen after {screen}")
