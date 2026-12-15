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
        self.stage = self.round = self.band = None
        self.notes = ()
        self.board_pieces, self.hand_pieces = [], []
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
                self.stage = self.band = None  # A new match; its map and commander are read again.
            self.round = match["round"]
        if match.get("stageId"):
            self.stage = match["stageId"]
        if seen.scene == "preparation":
            self.publish("phase", phase="preparation")
            if self.band is None:
                from .screen.command import identify_commander
                self.band = identify_commander(self.tasker)
            self.read_holdings(seen.image)
            lines = [] if self.stage else ["地图未识别：棋子挡住了地形标记", "从开局第 1 回合开始观战即可识别"]
            self.note(lines + self.guide_lines())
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
        bench = model.recognize_bench(image[:, :, ::-1], include_empty=True)
        report_bench(self.reader, bench, style="box")
        self.hand_pieces = [piece for row in bench if row["occupied"] and (piece := self.piece(row))]
        board = self.board()
        self.board_pieces = []
        if board is None:
            return
        field = board.get("deployField", "normal")
        points = board_points(board, deployment_tiles(self.reader.stages[self.stage], field))
        rows = field_rows(model, image, self.stage, points, FIELD_PARAMS, field=field)
        report_field(self.reader, rows, self.stage, points, FIELD_PARAMS, board=board, style="box")
        occupied = [row for row in rows if 1 - row.get("p_empty", 0) >= FIELD_PARAMS["occupancy"]]
        self.board_pieces = [dict(piece, row=row["row"], col=row["col"], dir=row.get("dir"))
                             for row in occupied if (piece := self.piece(row))]

    def piece(self, row):
        """The catalog chess for a top-1 read, preferring the variant whose tier and gold match the read."""
        from .screen.read import clean
        name = row.get("operator") or next((name for name, _ in row.get("top") or ()), None)
        entries = [(key, data) for kind, key, data in self.reader.shop_names.get(clean(name or ""), ()) if kind == "chess"]
        exact = [key for key, data in entries
                 if data.get("tier") == row.get("tier") and bool(data.get("isGolden")) == row.get("gold")]
        key = next(iter(exact or [key for key, _ in entries]), None)
        return {"kind": "chess", "id": key, "items": []} if key else None

    def guide_lines(self):
        from .adapters.guides import recommendations
        from .core.bond_derive import derive_bonds
        if self.round is None or not (self.board_pieces or self.hand_pieces or self.band):
            return []
        own = {"board": self.board_pieces, "hand": self.hand_pieces, "temp": [], "bandId": self.band,
               "bonds": derive_bonds(self.board_pieces, self.gd, self.hand_pieces)}
        lines = []
        for guide in recommendations({"self": own, "match": {"round": self.round, "disabledBonds": []}}, self.gd):
            lines.append(f"攻略  {guide['title']}")
            detail = [f"盟约 {'、'.join(guide['matchedBonds'])}"] if guide["matchedBonds"] else []
            if guide["missing"]:
                detail.append(f"缺 {'、'.join(guide['missing'][:6])}")
            if detail:
                lines.append("    " + "  ·  ".join(detail))
        return lines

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
