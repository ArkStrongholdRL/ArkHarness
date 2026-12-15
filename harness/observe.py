"""Observe mode: read the screen while a person plays. No input is ever sent to the device.

Each tick runs the recognition-only ReadScreen task on one screenshot, then reads the board and the
hand with the field model on that same frame. Boxes show the top-1 name or a player's selection.
No detail panels are opened.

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
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, SimpleQueue

from maa.custom_recognition import CustomRecognition

from .catalog import NEWSIM_CATALOG, NEWSIM_DATA_DIR, NEWSIM_VERSION, load
from .config import settings
from .core.errors import Stop
from .core.events import Events
from .plugins.recognition_overlay import ARROWS, FacingMenu, IdentityPrompt, StagePrompt, field_label, top1

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs" / "observe"
TICK_SECONDS = 1.0


class ObserveRecognition(CustomRecognition):
    """Bound to ArkReadScreen for one ReadScreen task: keeps the scene, HUD read and frame together."""

    def __init__(self, reader, *, manual=False):
        super().__init__()
        self.reader = reader
        self.manual = manual
        self.scene = self.state = self.image = None
        self.view = None

    def analyze(self, context, argv):
        from .screen.native import Frame
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        self.scene, self.image = frame.scene(), argv.image.copy()
        if self.manual:
            from .screen.read import screen_integer
            self.detected_stage = frame.stage_id()
            self.state = {"match": {"round": screen_integer(frame, "Round.Number", r"回合([0-9]+)")}}
        else:
            self.state = self.reader.read(frame)
        if self.scene == "preparation" or self.manual:
            # Reader.read_shop already cached this recognition on the same frame.
            self.view = "shopExpanded" if frame.hit("Shop.Expanded") else "normal"
        return self.AnalyzeResult((0, 0, 1, 1), {"state": None})


@dataclass(frozen=True)
class FacingPrompt:
    scope: tuple
    row: int
    col: int
    name: str
    gold: bool


class FacingReview:
    """Observation thread owns answers. The overlay only submits clicks for a particular prompt."""
    def __init__(self):
        self.pending = None
        self.requests = SimpleQueue()
        self.manual = None
        self.clicks = SimpleQueue()
        self.answers = {}
        self.identities = {}
        self.names = {}
        self.empty = set()

    def choices(self):
        while True:
            try:
                prompt, choice = self.clicks.get_nowait()
            except Empty:
                break
            if prompt is self.pending:
                yield prompt, choice

    def select_stage(self, game, stages):
        self.answers.clear()
        if isinstance(self.pending, IdentityPrompt):
            return None
        prompt = StagePrompt(game, stages)
        if self.pending != prompt:
            self.pending = prompt
        for _, choice in self.choices():
            if choice in stages:
                self.pending = None
                return choice

    def update(self, scope, rows, bench=()):
        # Keep the displayed choices fixed while confidence scores fluctuate.
        occupants = {(r["slot"],): r for r in bench if r["occupied"]}
        occupants.update({(r["row"], r["col"]): r for r in rows})
        current = {(scope[:2] if len(pos) == 1 else scope, pos, top1(r), bool(r.get("gold"))): r
                   for pos, r in occupants.items()}
        self.identities = {k: v for k, v in self.identities.items() if k in current}
        if isinstance(self.pending, IdentityPrompt):
            for prompt, choice in self.choices():
                if prompt.key in current and (choice in (None, "empty") or choice in dict(prompt.candidates)):
                    self.identities[prompt.key] = choice
            if self.pending.key not in current or self.pending.key in self.identities:
                self.pending = None
        self.empty = {k[1] for k, name in self.identities.items() if name == "empty"}
        self.names = {k[1]: name for k, name in self.identities.items() if name and name != "empty"}
        keys = {}
        for r in rows:
            pos = r["row"], r["col"]
            if not self.on_board(r):
                continue
            if name := self.names.get(pos) or top1(r):
                keys[FacingPrompt(scope, *pos, name, bool(r.get("gold")))] = r
        self.answers = {k: v for k, v in self.answers.items() if k in keys}
        opened = isinstance(self.pending, FacingMenu) and self.pending.opened
        choices = self.choices() if isinstance(self.pending, (FacingMenu, FacingPrompt)) else ()
        for prompt, choice in choices:
            self.pending = None
            if isinstance(prompt, FacingMenu):
                opened = choice == "open"
                if choice in keys:
                    self.pending = choice
            elif prompt in keys:
                if choice or prompt not in self.answers:
                    self.answers[prompt] = choice
        candidates = [k for k, r in keys.items() if k not in self.answers and
                      (not r.get("dir") or r.get("dir_confidence", 0) < FIELD_PARAMS["direction"])]
        if not isinstance(self.pending, IdentityPrompt) and self.pending not in keys:
            menu = FacingMenu(tuple(keys), opened) if keys else None
            target = menu if opened else next(iter(candidates), menu)
            if isinstance(self.pending, StagePrompt):
                target = self.pending
            if not opened:
                for key, row in current.items():
                    weak = (row.get("confidence", 0) < FIELD_PARAMS["identity"] or
                            1 - row.get("p_empty", 0) < FIELD_PARAMS["occupancy"])
                    if key not in self.identities and weak and row.get("top"):
                        target = IdentityPrompt(key, key[1], tuple((n, s) for n, s in row["top"]))
                        break
            if self.pending != target:
                self.pending = target
        return {(k.row, k.col): v for k, v in self.answers.items() if v}

    def on_board(self, row):
        pos = row["row"], row["col"]
        return pos not in self.empty and (pos in self.names or 1 - row.get("p_empty", 0) >= FIELD_PARAMS["occupancy"])

    def corrected(self, row, position):
        if position in self.empty:
            return dict(row, occupied=False)
        if isinstance(self.pending, IdentityPrompt) and self.pending.position == position:
            return dict(row, reviewing=True)
        name = self.names.get(position)
        return dict(row, operator=name, playerName=name) if name else row


class Observer:
    samples = None

    def __init__(self, events, *, stop_event=None, review=None, samples=None):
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
        self.status = ()
        self.review = review or FacingReview()
        self.samples = samples
        self.player_directions = []
        self.roster = ()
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

    def read(self, *, manual=False):
        from .screen.session import run as run_task, task_recognition
        self.reader.stage_hint = self.stage
        recognition = ObserveRecognition(self.reader, manual=manual)
        with task_recognition(self.tasker, "ArkReadScreen", recognition):
            run_task(self.tasker, "ReadScreen")
        return recognition

    def stage_choices(self):
        return tuple(sorted(key for key in self.reader.stages if key.startswith("act3autochess_m")
                            and (ROOT / "calib" / f"board.{key.split('_')[-1]}.json").is_file()))

    def manual_tick(self):
        request = None
        while not self.review.requests.empty():
            request = self.review.requests.get_nowait()
        if request == "resume" and self.review.manual:
            self.review.manual = self.snapshot = None
            self.publish("phase", phase="resume")
            self.publish("notes", lines=[])
            self.status = self.notes = ()
        if request == "scan":
            from .plugins.manual_board import ManualBoard
            seen = self.read(manual=True)
            if seen.image is None:
                print("未取得协防画面，请重新按 Ctrl+Alt+F9。", file=sys.stderr, flush=True)
                return True
            self.review.manual = FacingReview()
            self.snapshot = ManualBoard(seen, self.review.manual, self.stage, self.round, FIELD_PARAMS)
            self.publish("phase", phase="manual")
            self.publish("notes", lines=[])
        if self.review.manual is None:
            return False
        self.snapshot.update(self)
        return True

    def tick(self):
        if self.manual_tick():
            return
        seen = self.read()
        if seen.scene != "preparation" or seen.state is None:
            self.review.pending = None
            self.publish("phase", phase=seen.scene if seen.state is not None else "unknown")
        if seen.state is None:
            self.update_status("unknown")
            self.note([])
            return
        match = seen.state["match"]
        if match.get("round") is not None:
            if self.round is not None and match["round"] < self.round:
                # This frame was read with the previous game's hint.
                if match.get("stageId") == self.stage:
                    match["stageId"] = None
                self.stage = self.band = None  # A new match; its map and commander are read again.
                self.game += 1
                self.enemies = self.preview = self.forecast = None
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
            if not self.stage:
                self.stage = self.review.select_stage(self.game, self.stage_choices())
                if self.stage:
                    match["stageId"] = self.stage
            self.read_holdings(seen.image, seen.view)
            self.update_status(seen.scene, seen.view)
            self.show()
        else:
            self.update_status(seen.scene)
            if seen.scene == "enemyPreview":
                kinds = seen.state.get("enemyKinds")
                if self.round is not None and kinds:
                    self.enemies = (self.round, tuple(sorted(kinds)))
                    self.show()
            else:
                self.note([])
        self.record(seen)

    def update_status(self, scene, view=None):
        title = {"preparation": "准备", "enemyPreview": "敌情预览", "battle": "战斗", "result": "结算",
                 "lobby": "大厅", "unknown": "未识别"}.get(scene, scene or "未识别")
        stage = (self.stage or '?').split('_')[-1].upper()
        lines = [f"{title}  ·  第 {self.round or '?'} 回合  ·  {stage}"]
        header = [] if scene == "preparation" else [title]  # Preparation is the usual scene: no need to say so.
        header += [f"第 {self.round or '?'} 回合", stage]
        prompts = []
        if scene == "preparation":
            shop = "商店展开" if view == "shopExpanded" else "商店收起"
            hud = [f"{label} {self.own[k]}" for k, label in (("lp", "生命"), ("funds", "金币"))
                   if self.own.get(k) is not None]
            lines.append("  ·  ".join([shop, *hud]))
            header += hud
            if isinstance(self.review.pending, FacingPrompt):
                p = self.review.pending
                prompts.append(f"左下角选朝向  ·  {p.name} ({p.row},{p.col})")
            elif isinstance(self.review.pending, IdentityPrompt):
                prompts.append(f"左下角选干员  ·  {self.review.pending.location}")
            lines.extend(prompts)
            hand = [f"{r['slot']+1} {self.review.names.get((r['slot'],), top1(r)) or '?'}"
                    for r in self.bench_rows if r["occupied"] and (r["slot"],) not in self.review.empty]
            for label, entries, empty in (("手牌", hand, "空"), ("战场", self.roster, "未读取")):
                lines.append(f"{label}  " + ("   ".join(entries[:2]) if entries else empty))
                lines.extend("        " + "   ".join(entries[i:i+2]) for i in range(2, len(entries), 2))
        if self.status != tuple(lines):
            self.status = tuple(lines)
            self.publish("status", lines=lines + [HOTKEY_HINT], header=" · ".join(header), prompts=prompts,
                         hint=HOTKEY_HINT)
            print("[观战] " + "  ".join(line.strip() for line in lines), file=sys.stderr, flush=True)

    def record(self, seen):
        """Publish this tick's raw reads. The frame is attached only when the reads differ from the last one."""
        if not self.events.wants("observed"):
            return
        prep = seen.scene == "preparation"
        data = {"t": time.time(), "scene": seen.scene, "view": seen.view, "stage": self.stage, "band": self.band, "state": seen.state,
                "benchRows": self.bench_rows if prep else None, "fieldRows": self.field_rows if prep else None,
                # Catalog ids of the top-1 reads, so offline tools need no model vocabulary or catalog.
                "pieces": {"hand": self.hand_slots, "board": self.board_pieces} if prep else None,
                "shown": [*self.status, *self.notes]}
        if prep and self.samples:
            data["playerDirections"] = self.player_directions
            data["playerIdentities"] = [dict(position=pos, operator=name) for pos, name in self.review.names.items()]
            data["playerEmpty"] = sorted(self.review.empty)
            self.samples.capture(self.publish, self.game, self.round, data, seen.image)
        # Confidences jitter with idle animations; a frame is kept only when the discrete reads change.
        key = repr((seen.scene, seen.view, self.stage, self.band, seen.state, self.notes,
                    self.hand_slots if prep else None, self.board_pieces if prep else None))
        if key != self.frame_key and seen.image is not None:
            from PIL import Image
            buffer = io.BytesIO()
            Image.fromarray(seen.image[:, :, ::-1]).save(buffer, "JPEG", quality=90)
            data["frame"] = base64.b64encode(buffer.getvalue()).decode()
        self.frame_key = key
        self.publish("observed", **data)

    def show(self):
        alerts = [] if self.stage else ["地图未识别，请在左下方选择本局地图"]
        forecast, guides = self.forecast_lines(), self.guides()
        panel = {"alerts": alerts, "forecast": self.forecast_card(forecast), "guides": guides}
        self.note(alerts + forecast + guide_lines(guides), panel)

    def note(self, lines, panel=None):
        """Publish the notes as text lines (logs) and, when given, as the structured panel the overlay draws."""
        if tuple(lines) != self.notes or panel != getattr(self, "panel", None):
            self.notes, self.panel = tuple(lines), panel
            self.publish("notes", lines=list(lines), **({"panel": panel} if panel else {}))

    def read_holdings(self, image, view):
        from .screen.board.field import field_rows, recognizer, report_field
        from .screen.board_read import board_points
        from .screen.deploy import deployment_tiles
        from .screen.hand import report_bench
        model = recognizer()
        if model is None:
            raise Stop("Observe mode needs the field model in integrations/field-recognition")
        bench = model.recognize_bench(image[:, :, ::-1], include_empty=True, view=view)
        self.bench_rows = bench
        board = self.board()
        self.board_pieces, self.field_rows = [], []
        self.player_directions = []
        field, points = "normal", {}
        if board and view in board["views"]:
            field = board.get("deployField", "normal")
            points = board_points(board, deployment_tiles(self.reader.stages[self.stage], field), view=view)
            self.field_rows = field_rows(model, image, self.stage, points, FIELD_PARAMS, field=field, view=view)
        candidates = [r for r in self.field_rows if r.get("occupied", True)]
        from .screen.deploy import field_facing
        answers = self.review.update((self.game, self.round, self.stage, field), candidates, bench)
        occupied = [r for r in candidates if self.review.on_board(r)]
        hand = [self.review.corrected(r, (r["slot"],)) for r in bench]
        report_bench(self.reader, hand, view=view)
        self.hand_slots = [self.piece(row) if row["occupied"] else None for row in hand]
        self.hand_pieces = [piece for piece in self.hand_slots if piece]
        displayed = [self.review.corrected(r, (r["row"], r["col"])) for r in self.field_rows]
        report_field(self.reader, displayed, self.stage, points, FIELD_PARAMS, board=board, view=view)
        if not points:
            self.roster = ()
            return
        self.roster = []
        for row in sorted(occupied, key=lambda r: (r["row"], r["col"])):
            y, x = row["row"], row["col"]
            row = self.review.corrected(row, (y, x))
            manual = answers.get((y, x))
            direction = field_facing(field, manual) if manual else row.get("dir")
            arrow = ARROWS.get(field_facing(field, direction), "?")
            if manual:
                arrow += "*"
                self.player_directions.append(dict(row=y, col=x, dir=direction))
            elif row.get("dir_confidence", 0) < FIELD_PARAMS["direction"]:
                arrow = "?"
            label = field_label(row)
            self.roster.append(f"({y},{x}) {label}" + (arrow if label != "?" or arrow != "?" else ""))
            if piece := self.piece(row):
                entry = dict(piece, row=y, col=x, dir=direction)
                if manual:
                    entry["dirSource"] = "player"
                self.board_pieces.append(entry)
        if not self.roster:
            self.roster.append("空")

    def piece(self, row):
        """The catalog chess for a top-1 read, preferring the variant whose tier and gold match the read."""
        from .screen.read import clean
        name = top1(row)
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
            self.forecast_row = None
            lines = self.evaluate()
            self.forecast = key, lines, self.forecast_row
        return self.forecast[1]

    def forecast_card(self, lines):
        """The forecast numbers when these lines came from an evaluation, otherwise the line as a note."""
        if not lines:
            return None
        if self.forecast is not None and self.forecast[1] is lines and len(self.forecast) > 2 and self.forecast[2]:
            row = self.forecast[2]
            return {"loss": row["loss"], "leaks": row["leaks"], "defeated": row["defeated"]}
        return {"note": lines[0]}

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
        self.forecast_row = {key: row[key] for key in ("loss", "leaks", "defeated")}
        verdict = "预测出局" if row["defeated"] else f"预测扣血 {row['loss']}"
        return [f"{verdict}  ·  漏怪 {row['leaks']}（按当前棋子自动布阵估算）"]

    def guides(self):
        """Guides matching the top-1 lineup and the commander: title, matched bonds and missing operators."""
        from .adapters.guides import recommendations
        from .core.bond_derive import derive_bonds
        if self.round is None or not (self.board_pieces or self.hand_pieces or self.band):
            return []
        own = {"board": self.board_pieces, "hand": self.hand_pieces, "temp": [], "bandId": self.band,
               "bonds": derive_bonds(self.board_pieces, self.gd, self.hand_pieces)}
        return [{"title": guide["title"], "bonds": list(guide["matchedBonds"]), "missing": list(guide["missing"])}
                for guide in recommendations({"self": own, "match": {"round": self.round, "disabledBonds": []}}, self.gd)]

    def board(self, stage=None, *, rnd=None):
        from .screen.deploy import read_board
        stage = stage or self.stage
        if stage not in self.reader.stages:
            return None
        leader = (self.round if rnd is None else rnd) in (self.gd.boss_round, self.gd.hidden_round)
        short = stage.rsplit("_", 1)[-1]
        names = ([f"board.{short}.bossLeft.json", f"board.{short}.bossRight.json"] if leader
                 else [f"board_{stage}.json", f"board.{short}.json", "board.json"])
        for name in names:
            path = ROOT / "calib" / name
            if path.is_file() and (board := read_board(path)).get("stageId") == stage:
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


# Boxes keep the top-1 name. Only occupied tiles participate in forecasts and direction prompts.
FIELD_PARAMS = {"identity": 0.8, "direction": 0.8, "occupancy": 0.8,
                "assistStages": ["act3autochess_m03", "act3autochess_m12"]}


HOTKEY_HINT = "Ctrl+Alt+F9  手动识别棋盘"


def guide_lines(guides):
    """The guides as text lines, for the logs."""
    lines = []
    for guide in guides:
        lines.append(f"攻略  {guide['title']}")
        detail = [f"盟约 {'、'.join(guide['bonds'])}"] if guide["bonds"] else []
        if guide["missing"]:
            detail.append(f"缺 {'、'.join(guide['missing'][:6])}")
        if detail:
            lines.append("    " + "  ·  ".join(detail))
    return lines


def run(stop_event=None):
    events = Events()
    from .plugins.recognition_overlay import RecognitionOverlay
    review = FacingReview()
    overlay = RecognitionOverlay(settings("device").controller, style="box", review=review)
    events.subscribe(overlay, "recognition", "view", "inspect", "notes", "status", "phase", "match_result")
    samples = None
    if settings("live").observe_record:
        from .plugins.observe_log import ObservationLog
        from .plugins.observe_samples import UnsureSamples
        samples = UnsureSamples(ROOT / "samples" / "unsure", FIELD_PARAMS)
        events.subscribe(samples, "unsure", capacity=16, shutdown_timeout=10)
        events.subscribe(ObservationLog(LOGS), "observed", "manual_board", capacity=256, shutdown_timeout=10)
        print(f"观战记录保存到 {LOGS}，可在设置中关闭。", file=sys.stderr, flush=True)
    observer = None
    try:
        observer = Observer(events, stop_event=stop_event, review=review, samples=samples)
        observer.run()
    finally:
        if observer is not None:
            observer.close()
        events.close()
        overlay.close()
    return 0
