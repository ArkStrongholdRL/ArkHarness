"""Keep resource registration separate from one task's recognition context."""

import json
import os
import re
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock

from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.define import NodeDetail
from maa.tasker import Tasker

from ..config import ALLIANCE_KEY_ENV, ALLIANCE_KEY_PATTERN


SEQUENCE_ACTION = "ArkRunScreenStep"
SCREEN_RECOGNIZERS = (
    "ArkBoardRead",
    "ArkBriefing",
    "ArkCommander",
    "ArkSquad",
    "ArkDeploy",
    "ArkPendingFacing",
    "ArkEquip",
    "ArkEquipChoice",
    "ArkEquipmentRead",
    "ArkHand",
    "ArkHandSale",
    "ArkNavigation",
    "ArkReadScreen",
    "ArkSell",
    "ArkShopBuy",
    "ArkShopControl",
    "ArkShopView",
    "ArkVideoActions",
    "ArkVideoBriefing",
    "ArkWithdraw",
)


class _TaskRecognizer(CustomRecognition):
    def __init__(self, normalize=None):
        super().__init__()
        self.normalize = normalize
        self.active = None

    def analyze(self, context, argv):
        recognition = self.active
        if recognition is not None and self.normalize:
            argv.image = self.normalize(argv.image)
        return recognition.analyze(context, argv) if recognition is not None else None


class _ShopTextCandidate(CustomRecognition):
    """Skip fallback OCR when a mutually exclusive shop label is clear."""

    excludes = {
        "preview": ("Shop.ExpandLabel", "Shop.UpgradeLabel"),
        "expanded": ("Shop.ExpandLabel",),
        "folded": ("Shop.CollapseLabel",),
    }

    def analyze(self, context, argv):
        from .native import Frame
        frame = Frame(context, argv.image)
        if any(frame.hit(node) for node in self.excludes[json.loads(argv.custom_recognition_param)]):
            return None
        return self.AnalyzeResult((0, 0, 1, 1), {})


class _TaskAction(CustomAction):
    def __init__(self):
        super().__init__()
        self.active = None

    def run(self, context, argv):
        action = self.active
        return action.run(context, argv) if action is not None else False


class _AllianceKey(CustomAction):
    """Type the alliance key from the environment, so it never enters a pipeline override or a log."""

    def run(self, context, argv):
        key = os.environ.get(ALLIANCE_KEY_ENV, "")
        if not re.fullmatch(ALLIANCE_KEY_PATTERN, key):
            return False
        return context.tasker.controller.post_input_text(key).wait().succeeded


class SessionRecognizers:
    def __init__(self, resource, normalize=None):
        self.resource = resource
        self.router = None
        self.pending_facing = None
        self.live = _TaskAction()
        self.facts = _TaskRecognizer()
        if not resource.register_custom_action("ArkLive", self.live):
            raise RuntimeError("Could not register ArkLive")
        if not resource.register_custom_recognition("ArkLiveFact", self.facts):
            raise RuntimeError("Could not register ArkLiveFact")
        self._recognizers = {name: _TaskRecognizer(normalize) for name in SCREEN_RECOGNIZERS}
        self._task_lock = Lock()
        for name, recognizer in self._recognizers.items():
            if not resource.register_custom_recognition(name, recognizer):
                raise RuntimeError(f"Could not register {name}")
        self.shop_text_candidate = _ShopTextCandidate()
        if not resource.register_custom_recognition("ArkShopTextCandidate", self.shop_text_candidate):
            raise RuntimeError("Could not register ArkShopTextCandidate")
        self.sequence = _TaskAction()
        if not resource.register_custom_action(SEQUENCE_ACTION, self.sequence):
            raise RuntimeError(f"Could not register {SEQUENCE_ACTION}")
        if not resource.register_custom_action("ArkAllianceKey", _AllianceKey()):
            raise RuntimeError("Could not register ArkAllianceKey")

    @contextmanager
    def bind(self, name, recognition):
        recognizer = self._recognizers[name]
        if not self._task_lock.acquire(blocking=False):
            raise RuntimeError("A screen recognition task is already active in this session")
        try:
            recognizer.active = recognition
            yield
        finally:
            recognizer.active = None
            self._task_lock.release()


@contextmanager
def task_recognition(tasker, name, recognition):
    """Attach callbacks until their synchronous MFW task has finished."""
    session = getattr(tasker, "screen_recognizers", None)
    if session is None:
        raise RuntimeError("Tasker has no screen callbacks; initialize it through the screen session")
    with session.bind(name, recognition):
        yield


@dataclass(frozen=True)
class RunResult:
    succeeded: bool
    nodes: tuple[NodeDetail, ...]

    @property
    def last(self) -> str:
        return self.nodes[-1].name if self.nodes else ""

    @property
    def names(self) -> list[str]:
        return [node.name for node in self.nodes]

    def finished(self, *terminals: str) -> bool:
        return self.succeeded and self.last in terminals

    def failure(self, messages: dict[str, str]) -> str | None:
        return next((messages[node.name] for node in self.nodes if node.name in messages), None)


def run(tasker: "Tasker | _NestedTasks", entry: str, override: dict | None = None) -> RunResult:
    """Wait for the framework task and snapshot its result within the active callback binding."""
    session = getattr(tasker, "screen_recognizers", None)
    if session and session.pending_facing and entry in {
        "Board.Deploy", "Withdraw.Board",
        "Command.Use", "Command.UseClick", "Equip.Hand", "Equip.Board", "Equip.Destroy",
        "Battle.ReadyBattle", "Battle.StartBattle",
    }:
        # Nested tasks share the resource. Keep the previous gesture separate from
        # the next deployment's ArkDeploy binding, and expire it at this entry.
        previous, direction = session.pending_facing
        session.pending_facing = None
        pending = session._recognizers["ArkPendingFacing"]
        pending.active = previous
        try:
            return _run(tasker, entry, {**(override or {}), "Scene.ResumeFacing": {"enabled": True, **direction}})
        finally:
            pending.active = None
    return _run(tasker, entry, override)


def _run(tasker, entry, override):
    if entry in {"Entry.LaunchSoloBriefing", "Entry.LaunchSoloEntrance", "Entry.LaunchMultiEntrance"}:
        print("正在启动游戏，等待进入「卫戍协议」…", file=sys.stderr, flush=True)
    if isinstance(tasker, _NestedTasks):
        result = tasker.run(entry, override)
    else:
        job = (tasker.post_task(entry, override) if override is not None else tasker.post_task(entry)).wait()
        detail = job.get()
        result = RunResult(job.succeeded, tuple(detail.nodes) if detail else ())
    if result.finished("Scene.ActionBoundary", "Scene.PreparationClosing") or (
            result.succeeded and "Scene.CancelInterruptedDrag" in result.names):
        from ..core.execution import SceneBoundary
        raise SceneBoundary(entry)
    return result


class _NestedTasks:
    def __init__(self, context, screen_recognizers):
        self.context = context
        self.screen_recognizers = screen_recognizers

    def run(self, entry, override):
        detail = self.context.run_task(entry, override)
        return RunResult(bool(detail and detail.status.succeeded), tuple(detail.nodes) if detail else ())


class _ScreenSequence(CustomAction):
    def __init__(self, session, steps):
        super().__init__()
        self.session = session
        self.steps = steps
        self.error = None

    def run(self, context, argv):
        try:
            step = self.steps[json.loads(argv.custom_action_param)]
            step(_NestedTasks(context, self.session))
            return True
        except Exception as error:
            self.error = error
            return False


def run_sequence(tasker: "Tasker | _NestedTasks", steps, *, name: str) -> None:
    """Submit a fixed list of operations as a single framework task."""
    if not steps:
        return
    session = tasker.screen_recognizers
    previous = session.sequence.active
    if previous is not None and not isinstance(tasker, _NestedTasks):
        raise RuntimeError("A screen sequence is already active")
    sequence = _ScreenSequence(session, steps)
    names = [f"{name}.{id(sequence)}.{index}" for index in range(len(steps))]
    override = {
        name: {"action": "Custom", "custom_action": SEQUENCE_ACTION, "custom_action_param": index,
               "pre_delay": 0, "post_delay": 0, "max_hit": 1, "next": names[index + 1:index + 2]}
        for index, name in enumerate(names)
    }
    session.sequence.active = sequence
    try:
        result = run(tasker, names[0], override)
        if sequence.error is not None:
            raise sequence.error
        if not result.finished(names[-1]):
            raise RuntimeError(f"Screen sequence stopped at {result.last or names[0]}")
    finally:
        session.sequence.active = previous
