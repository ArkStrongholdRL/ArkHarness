"""Observe mode: read the screen while a person plays. No input is ever sent to the device.

Each tick runs the recognition-only ReadScreen task on one screenshot, then reads the board and the
hand with the field model on that same frame. Every operator is drawn as a box with its top-1 name:
nothing is confirmed through detail panels, because opening one would need a click.
"""

import sys
import time
from pathlib import Path

from maa.custom_recognition import CustomRecognition

from .catalog import NEWSIM_CATALOG, NEWSIM_DATA_DIR, load
from .config import settings
from .core.errors import Stop
from .core.events import Events

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs" / "observe"
TICK_SECONDS = 1.0


class ObserveRecognition(CustomRecognition):
    """Bound to ArkReadScreen for one ReadScreen task: keeps the scene, HUD read and frame together."""

    def __init__(self, reader):
        super().__init__()
        self.reader = reader
        self.scene = self.state = self.image = None

    def analyze(self, context, argv):
        from .screen.native import Frame
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        self.scene, self.state, self.image = frame.scene(), self.reader.read(frame), argv.image.copy()
        return self.AnalyzeResult((0, 0, 1, 1), {"state": None})


class Observer:
    def __init__(self, events, *, stop_event=None):
        paths = settings("paths")
        if paths.newsim_engine is None:
            raise Stop("Set paths.newsim_engine to the V3_1_1 engine and run python -m harness.catalog")
        self.events, self.stop_event = events, stop_event
        self.gd = load(NEWSIM_CATALOG)
        self.catalog_dir = paths.newsim_engine / NEWSIM_DATA_DIR
        self.stage = self.round = None
        self.notes = ()
        self.tasker, self.reader = self._connect()
        self.reader.report_recognition = self.publish

    def publish(self, kind, **data):
        self.events.emit(kind, 0, self.round, None, **data)

    def _connect(self):
        from .screen.capture import ADB_ADDRESS, ADB_PATH, session
        device = settings("device")
        controller = None
        if device.controller == "win32" and not device.win32_ipc:
            from .screen.device.win32 import connect_window
            controller = connect_window("observe")  # Screenshots only: no mouse or keyboard method.
        screen = session(ADB_PATH, ADB_ADDRESS, controller=controller, catalog=self.catalog_dir, log_dir=LOGS / "maa")
        return screen.tasker, screen.reader

    def read(self):
        from .screen.session import run as run_task, task_recognition
        self.reader.stage_hint = self.stage
        recognition = ObserveRecognition(self.reader)
        with task_recognition(self.tasker, "ArkReadScreen", recognition):
            run_task(self.tasker, "ReadScreen")
        return recognition

    def tick(self):
        seen = self.read()
        if seen.state is None:
            return
        match = seen.state["match"]
        if match.get("round") is not None:
            if self.round is not None and match["round"] < self.round:
                self.stage = None  # A new match; its map is read again on the open board.
            self.round = match["round"]
        if match.get("stageId"):
            self.stage = match["stageId"]
        if seen.scene == "preparation":
            self.publish("phase", phase="preparation")
            self.read_holdings(seen.image)
            self.note([] if self.stage else ["地图未识别：棋子挡住了地形标记", "从开局第 1 回合开始观战即可识别"])
        elif seen.scene in ("battle", "result", "lobby"):
            self.publish("phase", phase=seen.scene)

    def note(self, lines):
        if tuple(lines) != self.notes:
            self.notes = tuple(lines)
            self.publish("notes", lines=list(lines))

    def read_holdings(self, image):
        from .screen.board.field import field_rows, recognizer, report_field
        from .screen.board_read import board_points
        from .screen.deploy import deployment_tiles
        from .screen.hand import report_bench
        model = recognizer()
        if model is None:
            raise Stop("Observe mode needs the field model in integrations/field-recognition")
        report_bench(self.reader, model.recognize_bench(image[:, :, ::-1], include_empty=True), style="box")
        board = self.board()
        if board is None:
            return
        field = board.get("deployField", "normal")
        points = board_points(board, deployment_tiles(self.reader.stages[self.stage], field))
        rows = field_rows(model, image, self.stage, points, FIELD_PARAMS, field=field)
        report_field(self.reader, rows, self.stage, points, FIELD_PARAMS, board=board, style="box")

    def board(self):
        from .screen.deploy import read_board
        if self.stage not in self.reader.stages:
            return None
        leader = self.round in (self.gd.boss_round, self.gd.hidden_round)
        short = self.stage.rsplit("_", 1)[-1]
        names = ([f"board.{short}.bossLeft.json", f"board.{short}.bossRight.json"] if leader
                 else [f"board_{self.stage}.json", f"board.{short}.json", "board.json"])
        for name in names:
            path = ROOT / "calib" / name
            if path.is_file() and (board := read_board(path)).get("stageId") == self.stage:
                return board
        return None

    def run(self):
        print("观战模式：只截图识别，不会操作游戏。", file=sys.stderr, flush=True)
        while not (self.stop_event and self.stop_event.is_set()):
            started = time.monotonic()
            try:
                self.tick()
            except Stop:
                raise
            except RuntimeError as error:
                print(f"observe: {error}", file=sys.stderr, flush=True)
            time.sleep(max(0.0, TICK_SECONDS - (time.monotonic() - started)))


# Thresholds only colour the boxes; every read keeps its top-1 name.
FIELD_PARAMS = {"identity": 0.8, "direction": 0.8, "occupancy": 0.8,
                "assistStages": ["act3autochess_m03", "act3autochess_m12"]}


def run(stop_event=None):
    events = Events()
    from .plugins.recognition_overlay import RecognitionOverlay
    overlay = RecognitionOverlay(settings("device").controller)
    events.subscribe(overlay, "recognition", "view", "inspect", "notes", "phase", "match_result")
    try:
        Observer(events, stop_event=stop_event).run()
    finally:
        events.close()
        overlay.close()
    return 0
