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
from pathlib import Path
from queue import Empty, SimpleQueue

from maa.custom_recognition import CustomRecognition

from . import engine
from .adapters import alpha_layout
from .catalog import GAME_DATA, load
from .config import settings
from .core.errors import Stop
from .core.events import Events
from .paths import ASSETS
from .plugins.recognition_overlay import ARROWS, StagePrompt, field_label, top1

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs" / "observe"
TICK_SECONDS = 1.0


class ObserveRecognition(CustomRecognition):
    """Bound to ArkReadScreen for one ReadScreen task: keeps the scene, HUD read and frame together."""

    def __init__(self, reader, *, manual=False, leader_rounds=()):
        super().__init__()
        self.reader = reader
        self.manual = manual
        self.leader_rounds = leader_rounds
        self.scene = self.state = self.image = None
        self.view = None
        self.boss_right = False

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
            if ((self.state or {}).get("match") or {}).get("round") in self.leader_rounds:
                self.boss_right = frame.hit("Screen.BossRight")  # Same test as live: which side the leader board is on.
        return self.AnalyzeResult((0, 0, 1, 1), {"state": None})


class Occupants:
    """An episode number per position that changes whenever the occupant may have changed.

    A position ends its episode after EMPTY_TICKS confidently empty reads. A new episode starts when it is
    occupied again, or when the model becomes sure of a name other than the one it was sure of before
    (or other than the player's label, when the model was never sure). Labels and samples are tied to an
    episode, so a piece that leaves never lends its label to the next one.
    """
    EMPTY_TICKS = 2

    def __init__(self):
        self.cells, self.count = {}, 0

    @staticmethod
    def empty(row):
        return row is None or row.get("p_empty", 0 if row.get("occupied", True) else 1) >= FIELD_PARAMS["occupancy"]

    def update(self, reads, named=None):
        """reads maps each position read this tick to its row, or to None when the model dropped it as empty."""
        named = named or {}
        for position, row in reads.items():
            cell = self.cells.setdefault(position, {"episode": None, "anchor": None, "empty": 0})
            if self.empty(row):
                cell["empty"] += 1
                if cell["empty"] >= self.EMPTY_TICKS:
                    cell.update(episode=None, anchor=None)
                continue
            cell["empty"] = 0
            name = top1(row)
            sure = row.get("confidence", 0) >= FIELD_PARAMS["identity"]
            expected = cell["anchor"] or named.get(position)
            if cell["episode"] is None or (sure and expected and name != expected):
                self.count += 1
                cell.update(episode=self.count, anchor=name if sure else None)
            elif sure:
                cell["anchor"] = name

    def episode(self, position):
        return self.cells.get(position, {}).get("episode")


class Review:
    """The player's corrections. The observation thread owns them; the overlay only queues edits.

    A label belongs to the occupant it was made on (its episode) and lapses when that occupant leaves.
    A label that the cell is empty also lapses once the cell reads confidently occupied.
    Edits processed on a tick are kept in `annotations` for the sample plugin, which binds them to the
    frame the player was looking at.
    """

    def __init__(self, *, ask_all=False):
        self.pending = None  # The stage prompt; cells are corrected through their chips instead.
        self.requests = SimpleQueue()
        self.manual = None
        self.clicks = SimpleQueue()  # (prompt, choice) for the stage prompt
        self.edits = SimpleQueue()   # (source, position, kind, value, ref) from a chip menu; ref = (frame, episode)
        self.ask_all = ask_all       # A frozen manual board offers every chip for correction.
        self.occupants = Occupants()
        self.labels = {}             # position -> (episode, {"operator", "dir", "gold", "tier", "occupied"})
        self.annotations = []
        self.scope = None
        self.frame = None

    def select_stage(self, game, stages):
        prompt = StagePrompt(game, stages)
        if self.pending != prompt:
            self.pending = prompt
        while True:
            try:
                clicked, choice = self.clicks.get_nowait()
            except Empty:
                return None
            if clicked is self.pending and choice in stages:
                self.pending = None
                return choice

    def update(self, scope, rows, bench=(), tiles=None, frame=None):
        """Track the occupants, drop lapsed labels, then apply the queued edits.

        tiles are the board positions read this tick; one missing from rows was dropped by the model as empty.
        """
        if scope != self.scope:
            self.scope, self.labels, self.occupants = scope, {}, Occupants()
        self.frame = frame
        reads = {tile: None for tile in tiles or ()}
        reads.update({(r["row"], r["col"]): r for r in rows})
        reads.update({(r["slot"],): r for r in bench})
        self.occupants.update(reads, self.names)
        self.labels = {pos: (episode, label) for pos, (episode, label) in self.labels.items()
                       if self.occupants.episode(pos) == episode
                       and not (label.get("occupied") is False and pos in reads and reads[pos] is not None
                                and 1 - reads[pos].get("p_empty", 0) >= FIELD_PARAMS["occupancy"])}
        self.annotations = []
        while True:
            try:
                source, position, kind, value, ref = self.edits.get_nowait()
            except Empty:
                break
            position = tuple(position)
            self.annotations.append((source, position, kind, value, ref))
            episode = self.occupants.episode(position)
            if episode is None or kind == "open" or (ref and ref[1] != episode):
                continue  # A menu opened on an occupant that has since left: only its frame's sample takes the edit.
            label = dict(self.labels.get(position, (episode, {}))[1])
            if kind == "undo":
                self.labels.pop(position, None)
                continue
            if kind == "empty":
                label = {"occupied": False}
            else:
                label.pop("occupied", None)
                if kind == "dir":
                    from .screen.deploy import field_facing
                    value = field_facing(scope[-1], value)  # The menu shows screen arrows; labels keep board facings.
                label[kind] = value
            self.labels[position] = (episode, label)

    def label(self, position):
        return self.labels.get(position, (None, {}))[1]

    @property
    def empty(self):
        return {pos for pos in self.labels if self.label(pos).get("occupied") is False}

    @property
    def names(self):
        return {pos: self.label(pos)["operator"] for pos in self.labels if self.label(pos).get("operator")}

    def facing(self, position):
        return self.label(position).get("dir")

    def weak(self, row):
        return (row.get("confidence", 0) < FIELD_PARAMS["identity"]
                or "substitute" in row and (
                    len(row["candidates"].get(str(row["tier"]), ())) != 1
                    or row.get("tier_confidence", 0) < FIELD_PARAMS["occupancy"])
                or 1 - row.get("p_empty", 0) < FIELD_PARAMS["occupancy"]
                or ("row" in row and row.get("dir_confidence", 1) < FIELD_PARAMS["direction"]))

    def on_board(self, row):
        pos = row["row"], row["col"]
        return pos not in self.empty and (pos in self.names or 1 - row.get("p_empty", 0) >= FIELD_PARAMS["occupancy"])

    def corrected(self, row, position):
        """The row as the player sees it: labels applied, and flagged when its chip takes corrections."""
        label = self.label(position)
        if label.get("occupied") is False:
            return dict(row, occupied=False)
        ask = self.ask_all or bool(label) or self.weak(row)
        if ask:  # The chip names the frame and occupant it shows; its edits carry them back.
            row = dict(row, ask=True, ref=[self.frame, self.occupants.episode(position)])
        if label.get("operator"):
            row = dict(row, occupied=True, operator=label["operator"], playerName=label["operator"])
        if label.get("dir"):
            row = dict(row, dir=label["dir"], dir_confidence=1.0)
        for key in ("gold", "tier"):
            if key in label:
                row = dict(row, **{key: label[key]})
        if "gold" in label and "tier" in label:  # The score covers both, so one label alone vouches for neither.
            row = dict(row, tier_confidence=1.0)
        return row


class Observer:
    samples = None
    boss_right = False
    ticks = 0  # Frame id: each read gets its own, so a label names the frame it was made on.
    asking = 0  # Chips on screen that take corrections.

    def __init__(self, events, *, stop_event=None, review=None, samples=None):
        alpha_layout.prepare()
        self.events, self.stop_event = events, stop_event
        self.gd = load()
        self.stage = self.round = self.band = None
        self.game, self.frame_key = 0, None
        self.bench_rows, self.field_rows = [], []
        self.notes = ()
        self.status = ()
        self.review = review or Review()
        self.samples = samples
        self.roster = ()
        self.board_pieces, self.hand_pieces, self.hand_slots = [], [], []
        self.own = {}  # The latest preparation HUD read: lp, funds, deploy cap.
        self.enemies = self.preview = self.forecast = None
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
        screen = session(ADB_PATH, ADB_ADDRESS, controller=controller, catalog=GAME_DATA, log_dir=LOGS / "maa")
        return screen.tasker, screen.reader

    def read(self, *, manual=False):
        from .screen.session import run as run_task, task_recognition
        self.reader.stage_hint = self.stage
        recognition = ObserveRecognition(self.reader, manual=manual,
                                         leader_rounds=(self.gd.boss_round, self.gd.hidden_round))
        with task_recognition(self.tasker, "ArkReadScreen", recognition):
            run_task(self.tasker, "ReadScreen")
        return recognition

    def stage_choices(self):
        return tuple(sorted(key for key in self.reader.stages if key.startswith("act3autochess_m")
                            and (ASSETS / "calib" / f"board.{key.split('_')[-1]}.json").is_file()))

    def manual_tick(self):
        request = None
        while not self.review.requests.empty():
            request = self.review.requests.get_nowait()
        if request in ("resume", "scan") and self.review.manual and self.samples:
            self.samples.flush(self.publish)  # The frozen board's labels are final.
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
            self.review.manual = Review(ask_all=True)
            self.boss_right = seen.boss_right  # The frozen board's own side decides its calibration.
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
            if self.samples and seen.state is not None:
                self.samples.flush(self.publish)  # Preparation is over: this round's labels are final.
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
            self.boss_right = seen.boss_right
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
            header += hud[:1]  # Life only: the game's own HUD shows the funds, and the header has room for one.
            if self.asking:
                prompts.append(f"{self.asking} 处识别不确定  ·  点击橙色名牌修正")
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
        if self.samples and seen.scene == "preparation":
            reads = {("field", (r["row"], r["col"])): r for r in self.field_rows}
            reads.update({("hand", (r["slot"],)): r for r in self.bench_rows})
            episodes = {key: self.review.occupants.episode(key[1]) for key in reads}
            field = (self.board() or {}).get("deployField", "normal")
            context = dict(kind="observe", game=self.game, round=self.round, stage=self.stage,
                           mirrored=field == "bossRight")
            self.samples.capture(self.publish, context, seen.view, seen.image, reads, episodes,
                                 self.review.annotations, frame=self.ticks)
        if not self.events.wants("observed"):
            return
        prep = seen.scene == "preparation"
        data = {"t": time.time(), "scene": seen.scene, "view": seen.view, "stage": self.stage, "band": self.band, "state": seen.state,
                "benchRows": self.bench_rows if prep else None,
                # Confidently empty tiles are left out: they repeat every tick and say nothing new.
                "fieldRows": [r for r in self.field_rows if not Occupants.empty(r)] if prep else None,
                # Catalog ids of the top-1 reads, so offline tools need no model vocabulary or catalog.
                "pieces": {"hand": self.hand_slots, "board": self.board_pieces} if prep else None,
                "shown": [*self.status, *self.notes]}
        if prep:
            data["playerLabels"] = [dict(position=list(pos), episode=episode, **label)
                                    for pos, (episode, label) in sorted(self.review.labels.items())]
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
        from .screen.board.field import deployment_rows, recognizer, report_field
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
        field, points = "normal", {}
        if board and view in board["views"]:
            field = board.get("deployField", "normal")
            points = board_points(board, deployment_tiles(self.reader.stages[self.stage], field), view=view)
            self.field_rows = deployment_rows(model, self.reader, image, self.stage, points, FIELD_PARAMS,
                                               field=field, view=view)
        from .screen.deploy import field_facing
        self.ticks += 1
        self.review.update((self.game, self.stage, field), self.field_rows, bench, tiles=points, frame=self.ticks)
        # A cell the player named stays a piece even when the model calls it unoccupied on this tick.
        candidates = [r for r in self.field_rows if r.get("occupied", True) or (r["row"], r["col"]) in self.review.names]
        occupied = [r for r in candidates if self.review.on_board(r)]
        hand = [self.review.corrected(r, (r["slot"],)) if r["occupied"] else r for r in bench]
        report_bench(self.reader, hand, view=view)
        self.hand_slots = [self.piece(row) if row["occupied"] else None for row in hand]
        self.hand_pieces = [piece for piece in self.hand_slots if piece]
        displayed = [self.review.corrected(r, (r["row"], r["col"])) if r in candidates else r for r in self.field_rows]
        self.asking = sum(1 for r in [*hand, *displayed] if r.get("ask") and r.get("occupied", True))
        report_field(self.reader, displayed, self.stage, points, FIELD_PARAMS, board=board, view=view)
        if not points:
            self.roster = ()
            return
        self.roster = []
        for row in sorted(occupied, key=lambda r: (r["row"], r["col"])):
            y, x = row["row"], row["col"]
            row = self.review.corrected(row, (y, x))
            manual = self.review.facing((y, x))
            direction = row.get("dir")
            arrow = ARROWS.get(field_facing(field, direction), "?")
            if manual:
                arrow += "*"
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
        from .screen.board.field import substitute_identity
        from .screen.read import clean
        name = top1(row)
        if row.get("substitute") and not row.get("operator"):
            identity = substitute_identity(self.reader, row)
            return {"kind": "chess", "id": identity["id"], "items": []} if identity else None
        entries = [(key, data) for kind, key, data in self.reader.shop_names.get(clean(name or ""), ()) if kind == "chess"]
        exact = [key for key, data in entries
                 if data.get("tier") == row.get("tier") and bool(data.get("isGolden")) == row.get("gold")]
        key = next(iter(exact or [key for key, _ in entries]), None)
        return {"kind": "chess", "id": key, "items": []} if key else None

    def forecast_lines(self):
        """The loss of the current roster against this round's enemies, after an automatic formation."""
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
        from .core.actions import TEMP
        config = {"modeId": self.gd.mode_id}
        try:
            if self.preview is None or self.preview[0] != self.enemies:
                found = engine.engine_for(self.gd.mode_id).preview(self.round, self.enemies[1], partial=True)
                if found["preview"] is None:
                    return ["扣血预测失败：没有与画面相符的敌情"]
                self.preview = self.enemies, [{key: enemy[key] for key in ("enemyKey", "count", "fly", "elite", "boss", "gate")}
                                              for enemy in found["preview"]]
            match = {"round": self.round, "stageId": self.stage, "bossId": None, "disabledBonds": []}
            roster = {"hand": self.hand_slots, "temp": [None] * TEMP, "board": self.board_pieces, "shop": {}}
            session = engine.engine_for(self.gd.mode_id).session(
                {"config": config, "match": match, "self": roster}, version=self.gd.raw["config"]["version"]["id"])
            held = session.view()["state"]["self"]
            own = {"lp": self.own.get("lp"), "funds": 0, "bandId": self.band, "deployCap": self.own.get("deployCap"),
                   "shop": {"level": (self.own.get("shop") or {}).get("level"), "slots": []}, "bounties": [],
                   "hand": held["hand"], "temp": held["temp"], "board": held["board"], "nextEnemies": self.preview[1],
                   "bonds": derive_bonds(held["board"], self.gd, held["hand"])}
            state = {"config": config, "self": own, "match": match}
            row = alpha_layout.evaluate(state)
        except RuntimeError as error:
            return [f"扣血预测失败：{error}"]
        lp = own["lp"]
        self.forecast_row = {"loss": row["loss"], "leaks": row["leaks"], "defeated": lp is not None and row["loss"] >= lp}
        verdict = "预测出局" if self.forecast_row["defeated"] else f"预测扣血 {row['loss']}"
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
        side = "bossRight" if self.boss_right else "bossLeft"
        names = [f"board.{short}.{side}.json"] if leader else [f"board_{stage}.json", f"board.{short}.json", "board.json"]
        for name in names:
            path = ASSETS / "calib" / name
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
        if self.samples:
            self.samples.flush(self.publish)


# Boxes keep the top-1 name. Only occupied tiles participate in forecasts and direction prompts.
FIELD_PARAMS = {"identity": 0.6, "direction": 0.8, "occupancy": 0.8}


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
    review = Review()
    overlay = RecognitionOverlay(settings("device").controller, style="box", review=review)
    events.subscribe(overlay, "recognition", "view", "inspect", "notes", "status", "phase", "match_result")
    samples = None
    if settings("live").observe_record:
        from .plugins.observe_log import ObservationLog
        from .plugins.observe_samples import RoundSamples
        log = ObservationLog(LOGS)
        samples = RoundSamples(log.root, FIELD_PARAMS)
        events.subscribe(samples, "samples", capacity=16, shutdown_timeout=10)
        events.subscribe(log, "observed", "manual_board", capacity=256, shutdown_timeout=10)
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
