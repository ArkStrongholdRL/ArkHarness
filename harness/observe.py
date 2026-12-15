"""Observe mode: read the screen while a person plays. No input is ever sent to the device.

Each tick runs the recognition-only ReadScreen task on one screenshot, then reads the board and the
hand with the field model on that same frame. Every operator is drawn as a box with its top-1 name:
nothing is confirmed through detail panels, because opening one would need a click.

The side panel lists the matching guides and the loss forecast. The forecast needs this round's enemy
kinds, which only the enemy preview panel shows, so the player is asked to open it once per round.

Every tick is also published as an "observed" event with the raw reads (top-k, confidences) and the
notes shown to the player. A frame rides along only when what was read changed. Subscribers such as
plugins/observe_log.py store them; actions are inferred offline, so nothing here depends on them.
"""

import base64
import io
import sys
import time
from pathlib import Path

from maa.custom_recognition import CustomRecognition

from .catalog import NEWSIM_CATALOG, NEWSIM_DATA_DIR, NEWSIM_VERSION, load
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
        self.engine = paths.newsim_engine
        self.stage = self.round = self.band = None
        self.game, self.frame_key = 0, None
        self.bench_rows, self.field_rows = [], []
        self.notes = ()
        self.board_pieces, self.hand_pieces, self.hand_slots = [], [], []
        self.own = {}  # The latest preparation HUD read: lp, funds, deploy cap.
        self.enemies = self.preview = self.forecast = None
        self.sc = None
        self.tasker, self.reader = self._connect()
        self.reader.report_recognition = self.publish

    def publish(self, kind, **data):
        self.events.emit(kind, self.game, self.round, None, **data)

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
                self.game += 1
            self.round = match["round"]
        if match.get("stageId"):
            self.stage = match["stageId"]
        mode = seen.state["config"].get("modeId")
        if mode and mode != self.gd.mode_id:
            self.gd = self.gd.for_mode(mode)
        if seen.scene == "preparation":
            self.publish("phase", phase="preparation")
            if self.band is None:
                from .screen.command import identify_commander
                self.band = identify_commander(self.tasker)
            self.own = seen.state["self"]
            self.read_holdings(seen.image)
            self.show()
        elif seen.scene == "enemyPreview":
            kinds = seen.state.get("enemyKinds")
            if self.round is not None and kinds:
                self.enemies = (self.round, tuple(sorted(kinds)))
                self.show()
        elif seen.scene in ("battle", "result", "lobby"):
            self.publish("phase", phase=seen.scene)
        self.record(seen)

    def record(self, seen):
        """Publish this tick's raw reads. The frame is attached only when the reads differ from the last one."""
        if not self.events.wants("observed"):
            return
        prep = seen.scene == "preparation"
        data = {"t": time.time(), "scene": seen.scene, "stage": self.stage, "band": self.band, "state": seen.state,
                "benchRows": self.bench_rows if prep else None, "fieldRows": self.field_rows if prep else None,
                # Catalog ids of the top-1 reads, so offline tools need no model vocabulary or catalog.
                "pieces": {"hand": self.hand_slots, "board": self.board_pieces} if prep else None,
                "shown": list(self.notes)}
        # Confidences jitter with idle animations; a frame is kept only when the discrete reads change.
        key = repr((seen.scene, self.stage, self.band, seen.state, self.notes,
                    self.hand_slots if prep else None, self.board_pieces if prep else None))
        if key != self.frame_key and seen.image is not None:
            from PIL import Image
            buffer = io.BytesIO()
            Image.fromarray(seen.image[:, :, ::-1]).save(buffer, "JPEG", quality=90)
            data["frame"] = base64.b64encode(buffer.getvalue()).decode()
        self.frame_key = key
        self.publish("observed", **data)

    def show(self):
        lines = [] if self.stage else ["地图未识别：棋子挡住了地形标记", "从开局第 1 回合开始观战即可识别"]
        self.note(lines + self.forecast_lines() + self.guide_lines())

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
        self.bench_rows = bench
        report_bench(self.reader, bench)
        self.hand_slots = [self.piece(row) if row["occupied"] else None for row in bench]
        self.hand_pieces = [piece for piece in self.hand_slots if piece]
        board = self.board()
        self.board_pieces, self.field_rows = [], []
        if board is None:
            return
        field = board.get("deployField", "normal")
        points = board_points(board, deployment_tiles(self.reader.stages[self.stage], field))
        rows = self.field_rows = field_rows(model, image, self.stage, points, FIELD_PARAMS, field=field)
        report_field(self.reader, rows, self.stage, points, FIELD_PARAMS, board=board)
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

    def forecast_lines(self):
        """The loss of the current roster against this round's enemies, after the engine's quick formation."""
        if self.round is None or not (self.board_pieces or self.hand_pieces):
            return []
        if self.round in (self.gd.boss_round, self.gd.hidden_round):
            return ["首领回合暂不预测扣血"]
        if self.enemies is None or self.enemies[0] != self.round:
            return ["打开敌情预览，即可预测本回合扣血"]
        if not self.stage:
            return []
        key = (self.enemies, self.stage, self.band, repr(self.hand_slots), repr(self.board_pieces),
               self.own.get("lp"), self.own.get("deployCap"))
        if self.forecast is None or self.forecast[0] != key:
            self.forecast = key, self.evaluate()
        return self.forecast[1]

    def evaluate(self):
        from .core.bond_derive import derive_bonds
        from .core.track import Track
        from .sidecar import Sidecar, SidecarError
        if self.sc is None:
            self.sc = Sidecar(str(self.engine), version=NEWSIM_VERSION)
        config = {"modeId": self.gd.mode_id}
        try:
            if self.preview is None or self.preview[0] != self.enemies:
                found = self.sc.request("preview", {"config": config}, kinds=list(self.enemies[1]), allowPartial=True,
                                        round=self.round, bossId=None, bounties=[], factions=None)
                self.preview = self.enemies, [{key: enemy[key] for key in ("enemyKey", "count", "fly", "elite", "boss", "gate")}
                                              for enemy in found["preview"]]
            track = Track(self.gd, legacy_equip_snapshot=False)
            track.calibrate({"self": {"hand": self.hand_slots, "temp": [], "board": self.board_pieces}})
            held = track.to_screen()["self"]
            own = {"lp": self.own.get("lp"), "funds": 0, "bandId": self.band, "deployCap": self.own.get("deployCap"),
                   "shop": {"level": (self.own.get("shop") or {}).get("level"), "slots": []}, "bounties": [],
                   "hand": held["hand"], "temp": held["temp"], "board": held["board"], "nextEnemies": self.preview[1],
                   "bonds": derive_bonds(held["board"], self.gd, held["hand"])}
            state = {"config": config, "self": own,
                     "match": {"round": self.round, "stageId": self.stage, "bossId": None, "disabledBonds": []}}
            row = self.sc.request("evaluateLineup", state, actions=[])
        except SidecarError as error:
            return [f"扣血预测失败：{str(error).split(': ', 1)[-1]}"]
        verdict = "预测出局" if row["defeated"] else f"预测扣血 {row['loss']}"
        return [f"{verdict}  ·  漏怪 {row['leaks']}（按当前棋子自动布阵估算）"]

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

    def close(self):
        if self.sc is not None:
            self.sc.close()


# Thresholds only colour the boxes; every read keeps its top-1 name.
FIELD_PARAMS = {"identity": 0.8, "direction": 0.8, "occupancy": 0.8,
                "assistStages": ["act3autochess_m03", "act3autochess_m12"]}


def run(stop_event=None):
    events = Events()
    from .plugins.recognition_overlay import RecognitionOverlay
    overlay = RecognitionOverlay(settings("device").controller, style="box")
    events.subscribe(overlay, "recognition", "view", "inspect", "notes", "phase", "match_result")
    if settings("live").observe_record:
        from .plugins.observe_log import ObservationLog
        events.subscribe(ObservationLog(LOGS), "observed", capacity=256, shutdown_timeout=10)
        print(f"观战记录保存到 {LOGS}，可在设置中关闭。", file=sys.stderr, flush=True)
    observer = None
    try:
        observer = Observer(events, stop_event=stop_event)
        observer.run()
    finally:
        if observer is not None:
            observer.close()
        events.close()
        overlay.close()
    return 0
