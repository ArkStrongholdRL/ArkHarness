"""End-of-preparation layout planning, execution, summon placement, and battle ready helpers."""

import json
import time
from collections import deque
from types import SimpleNamespace

from ..core.actions import TEMP
from ..core.execution import device_action
from ..core.errors import Unsupported


# The least preparation time trading leaves for the end turn. A slower device is measured above it.
DEPLOY_RESERVE_SECONDS = 25
# Planning and variance on top of the measured layout.
END_MARGIN_SECONDS = 5
# Enough for every battle of the default rehearsal on a desktop processor.
REHEARSAL_SECONDS = 5


class LiveEndTurnMixin:
    """End-turn formation, equipment tail, summon deployment, and ready flow for Live."""

    # How long the last few formations took to place, from the plan to the ready click.
    _end_seconds = ()
    end = None

    def deploy_reserve(self) -> float:
        return max((DEPLOY_RESERVE_SECONDS, *(seconds + END_MARGIN_SECONDS for seconds in self._end_seconds)))

    def note_end_duration(self):
        """Also called when the clock runs out mid-layout, as a lower bound."""
        if started := getattr(self.end, "started", None):
            self._end_seconds = (*self._end_seconds[-2:], time.perf_counter() - started)
            self.end.started = None

    def boss_clock(self, rnd):
        from ..screen.navigation.boss_timing import BossTiming

        if rnd is None or rnd not in (self.gd.boss_round, self.gd.hidden_round):
            return None
        data = self.state.boss_timing
        if data is None or data["round"] != rnd:
            data = {"round": rnd, "modeId": self.state.mode_id,
                    "template": self.state.leader_template,
                    "bossId": self.state.hidden_boss_id if rnd == self.gd.hidden_round else self.state.boss_id}
            self.state.boss_timing = data

        def report(phase):
            self.events.emit("boss_timing", self.state.game, rnd, phase=phase)
            result = {"phase": phase, **data}
            if phase == "end":
                started, ended = data.get("startedAt"), data["endedAt"]
                zero_at = data.get("zeroAt")
                result["reachedZero"] = True if zero_at is not None else None
                if zero_at is not None:
                    result["secondsAfterZero"] = round(ended - zero_at, 3)
                if started is not None:
                    result["wallSeconds"] = round(ended - started, 3)
                start_timer, end_timer = data.get("startTimer"), data.get("endTimer")
                if end_timer is None and ended - data.get("lastTimerAt", 0) <= 1.5:
                    end_timer = data["lastTimer"]
                    result["endTimerFromPreviousFrame"] = end_timer
                if end_timer is not None and end_timer > 0 and zero_at is None:
                    result["reachedZero"] = False
                    if start_timer is not None:
                        result["countdownSeconds"] = start_timer - end_timer
                        result["killRemaining"] = end_timer if data.get("outcome") == "cleared" else None
                if data.get("endLife") is None and ended - data.get("lastLifeAt", 0) <= 1.5:
                    result["endLifeFromPreviousFrame"] = data["lastLife"]
            self.log({"screen": "battle", "round": rnd, "decision": "boss timing", "result": result})
            self.save()

        return BossTiming(data, report)

    def equipment_labels(self):
        """Only the visible rack, excluding equipped items and the overflow queue."""
        slots = []
        for slot, piece in enumerate(self.track.temp[:TEMP]):
            if piece is None:
                slots.append(None)
                continue
            item = self.gd.item(piece.id) or {}
            slots.append(dict(screenSlot=slot, kind=piece.kind, id=piece.id, name=item.get("name") or piece.id,
                              tier=item.get("tier"), isGolden=item.get("isGolden")))
        return slots

    def log_placement(self, receipt, *, screen_tasks=None):
        """Snapshot the ledger at the same step as the training frame, without device reads for labels."""
        if not self.a.save_battle_layout:
            return
        rnd = self.state.round
        holdings = self.track.to_screen()["self"]
        hand = holdings["hand"]
        for slot, piece in enumerate(hand):
            if piece is not None:
                piece.update(screenSlot=slot, name=self.name(piece["id"]))
                if piece["kind"] == "chess":
                    chess = self.gd.chess(piece["id"]) or {}
                    piece.update(tier=chess.get("tier"), isGolden=chess.get("isGolden"))
        layout = {"stageId": receipt["stageId"], "board": holdings["board"], "hand": hand,
                  "equipment": self.equipment_labels(), "handSource": "track", "handUncertain": bool(
                      "hand" in self.state.dirty_areas)}
        row = {"screen": "preparation", "round": rnd, "decision": "deployment",
               "placement": receipt, "battleLayout": layout}

        from PIL import Image
        from ..screen.capture import capture
        from ..screen.board.field import field_view

        try:
            image = capture(self.controller)
            view = field_view(screen_tasks if screen_tasks is not None else self.tasker, image)
            name = f"battle-layout-g{self.state.game:02d}-r{rnd:02d}-{time.time_ns()}.png"
            path = self.game_dir() / name
            Image.fromarray(image[:, :, ::-1]).save(path, compress_level=1)
        except (OSError, RuntimeError, ValueError) as error:
            row["screenshotError"] = str(error)
        else:
            row["screenshot"] = layout["screenshot"] = name
            sample = {**layout, "game": self.state.game, "round": rnd, "placement": receipt,
                      "view": view, "imageSize": [image.shape[1], image.shape[0]]}
            try:
                path.with_suffix(".json").write_text(json.dumps(sample, ensure_ascii=False), encoding="utf8")
            except (OSError, TypeError, ValueError) as error:
                row["annotationError"] = str(error)
        self.log(row)

    def field_check(self, rnd):
        """Keep one diagnostic frame for disagreements or uncertain field predictions."""
        from PIL import Image
        from ..screen.capture import capture
        from ..screen.board.field import field_differences, field_view, recognizer

        stage = self.state.stage_id
        if not stage:
            return {"skipped": "unknown stage"}
        if rnd in (self.gd.boss_round, self.gd.hidden_round):
            return {"skipped": "boss round"}
        model = recognizer()
        if model is None:
            return {"skipped": "field model unavailable"}
        if model._stage(stage) not in model.stages:
            return {"skipped": f"stage {stage} not in model geometry"}
        board = self.track.to_screen()["self"]["board"]
        try:
            image = capture(self.controller)
            view = field_view(self.tasker, image)
        except (OSError, RuntimeError, ValueError) as error:
            return {"skipped": f"field frame unavailable: {error}"}
        started = time.perf_counter()
        rows = model.recognize(image[:, :, ::-1], stage, view=view, include_empty=True)
        elapsed = round((time.perf_counter() - started) * 1000, 1)
        tiles, unsure, diffs = field_differences(board, rows, self.name)
        result = {"tiles": tiles, "unsure": len(unsure), "unsureTiles": unsure, "diffs": len(diffs), "ms": elapsed}
        if diffs or unsure:
            category = "mismatch" if diffs else "unsure"
            name = f"field-{category}-g{self.state.game:02d}-r{rnd:02d}-{time.time_ns()}"
            path = self.game_dir() / f"{name}.png"
            try:
                Image.fromarray(image[:, :, ::-1]).save(path, compress_level=1)
                path.with_suffix(".json").write_text(json.dumps(
                    {"game": self.state.game, "round": rnd, "stageId": stage, "view": view, "board": board,
                     "recognition": [r for r in rows if r.get("occupied", True)],
                     "unsureEmpty": [r for r in rows if not r.get("occupied", True)
                                     and (r["row"], r["col"]) in unsure],
                     "unsureTiles": unsure, "diffs": diffs}, ensure_ascii=False), encoding="utf8")
            except (OSError, TypeError, ValueError) as error:
                result["saveError"] = str(error)
            else:
                result["screenshot"] = path.name
        return result

    def ready_battle(self, replay_state, *, screen_tasks=None):
        with device_action(self.state, self.save, "ready"):
            rnd = self.state.round
            timing = self.boss_clock(rnd)
            state = self.screen_state(replay_state, include_overflow=True, holdings_changed=True)
            if self.state.session:
                projected = self.state.session.view()["state"]["self"]
                for key in ("funds", "command", "tacticUpgrades"):
                    if key in projected:
                        state["self"][key] = projected[key]
            row = {"screen": "preparation", "round": rnd, "decision": "starting battle",
                   "state": state, "ledger": self.ledger_view()}
            if self._prep_timer is not None and self._prep_timer[0] == (self.state.game, rnd):
                row["result"] = {"activePrepMs": round((time.perf_counter() - self._prep_timer[1]) * 1000)}
            if self.a.save_battle_layout:
                row["battleLayout"] = {
                    "stageId": self.state.stage_id,
                    "board": self.track.to_screen()["self"]["board"],
                }
            if self.a.field_check:
                row["fieldCheck"] = self.field_check(rnd)
            try:
                receipt = self.flow("ready-battle", screen_tasks=screen_tasks, expected_round=rnd, boss_timing=timing)
            except RuntimeError as error:
                self.log({**row, "decision": "ready unverified", "error": str(error)})
                raise
            self.log(row)
            self.state.prep_round = None
        self.publish("phase", phase="battle")
        if timing is not None:
            self.log({"screen": "battle", "round": rnd, "decision": "boss replay input", "state": state})
        return receipt

    def begin_end(self, st, row):
        match = st["match"]
        self.end = SimpleNamespace(st=st, row=row, rnd=match["round"], stage=match["stageId"],
                                   receipts={}, removed=set(), bought=set())
        self.state.end_round = match["round"]
        self.save()
        self.facts.update(incomeRules=self.income_rules)

    income_rules = False

    def end_operations(self, ops):
        return ops

    def io_end_plan(self):
        e = self.end
        cmd = self.rules.command_end(e.st)
        if cmd and "effectId" in cmd:
            raise Unsupported(f"battle-mark command {cmd['effectId']} (active command executor not wired)")
        e.board = self.board_calibration(e.stage)
        left = self.state.prep_seconds_left()
        seconds = 1.0 if left is None else min(REHEARSAL_SECONDS, max(0.0, left - self.deploy_reserve()))
        e.plan = self.backend.plan_end(e.st, seconds=seconds)
        # A replan keeps the first start, so the whole placement is measured.
        e.started = getattr(e, "started", None) or time.perf_counter()

    def end_pending(self):
        state = self.state
        self.facts.update(endPending=bool(state.pending_equipment_reward or state.dirty_areas))

    def io_end_rebuild(self, key, overflow):
        e = self.end
        receipts = [op["receipt"] for op in e.receipts.get(key, [])]
        e.st = self.after_preparation_actions(e.st, receipts, include_overflow=overflow)

    def io_end_roster(self):
        e = self.end
        plan = e.plan
        ops = self.end_operations(plan["ops"])
        e.receipts["plan"] = {"ops": ops}
        e.final = [p for p in plan["board"] if p["kind"] == "chess"]
        e.tokens = deque(p for p in plan["board"] if p["kind"] == "token")
        e.equipment = deque(op for op in ops if op["op"] == "equip")
        self.facts.update(autoEquip=self.mode == "auto")

    def io_end_layout(self):
        e = self.end
        state, layout = self.choose_end_layout(e.st, e.plan, e.board, e.final)
        e.receipts["adapterLayout"] = e.plan["adapterLayout"]
        e.receipts["rosterSource"] = e.plan["adapterLayout"]["source"]
        e.receipts["rosterUids"] = [entry["uid"] for entry in layout["board"]]
        from ..planning.layout import settled_summons

        keep = settled_summons(self.track, list(e.tokens), e.final)
        self.execute_end_layout(e.st, e.board, e.final, state, layout, e.receipts, keep)
        e.tokens = deque(p for p in e.tokens
                         if (standing := self.track.board.get(f"{p['row']},{p['col']}")) is None or standing.uid not in keep)

    def after_preparation_actions(self, st, receipts, *, include_overflow=False):
        """Read the latest Core view and carry forward verified funds."""
        own = {**st["self"], "deployCount": self.track.deployed_chess_count()}
        for receipt in receipts:
            after = receipt.get("after") or {}
            if after.get("round") == st["match"]["round"] and type(after.get("funds")) is int:
                own["funds"] = after["funds"]
        return self.screen_state({**st, "self": own}, include_overflow=include_overflow, holdings_changed=True)

    def choose_end_layout(self, st, plan, board, final):
        """The planned formation, checked against the calibrated board before any motion."""
        from ..planning.layout import build_layout_state, keep_identical

        keep_identical(self.track, final, {op.get("target") for op in self.end.equipment}, self.end.tokens)
        result = {"board": [{"uid": p["uid"], "to": [p["row"], p["col"]], "dir": p["dir"]} for p in final],
                  "summons": [p for p in plan["board"] if p["kind"] == "token"]}
        state = build_layout_state(self.track, st, [p["uid"] for p in final],
                                   side="R" if board.get("deployField") == "bossRight" else None)
        return state, result

    def execute_end_layout(self, st, board, final, state, layout, receipts, keep=frozenset()):
        """Submit preparation operations and persist each completed placement."""
        from ..screen.board.layout import execute_layout

        rnd = st["match"]["round"]

        def remember_step(step):
            self.state.check_prep_time("layout step")
            self.state.layout_step = {"round": rnd, "stageId": board["stageId"],
                                      "source": step.source, "target": step.target, "handSlot": step.hand_slot,
                                      "direction": step.direction}
            self.save()

        def commit_step():
            self.state.layout_step = None
            self.save()

        with device_action(self.state, self.save, "layout"):
            self.state.layout_before = {"round": rnd, "stageId": board["stageId"]}
            receipts["layout"] = execute_layout(self.tasker, self.reader, board, self.track, st, state, layout,
                                                operator_names={p["uid"]: self.name(p["id"]) for p in final},
                                                before_step=remember_step, on_step=commit_step, keep=keep,
                                                on_placement=self.log_placement)
            # Each motion reports the camera it leaves behind.
            # An empty plan sends no motion and leaves the current view unchanged.
            if actions := receipts["layout"]["actions"]:
                self._shop_open = actions[-1]["receipt"].get("expanded", False)
            self.state.layout_before = None
            self.state.deferred_field = None

    def io_end_equipment(self):
        self.facts.update(hasEquipment=bool(self.end.equipment))

    def io_end_equip(self):
        e = self.end
        operation = e.equipment.popleft()
        try:
            receipt = self.apply_equipment(operation, e.board, e.rnd)
        except Unsupported as error:
            e.unsupported = error
            e.skipped = {**operation, "reason": str(error)}
            self.facts.update(unsupportedEquip=True)
            return
        e.receipts.setdefault("equipment", []).append(receipt)
        self.facts.update(unsupportedEquip=False, replan=bool(receipt.get("replan")))
        self.end_pending()

    def io_end_skip_equipment(self):
        self.end.receipts.setdefault("skippedEquipment", []).append(self.end.skipped)

    def io_end_unsupported(self):
        raise self.end.unsupported

    def io_end_tokens(self):
        self.facts.update(hasToken=bool(self.end.tokens))

    def io_end_token(self):
        from ..screen.deploy import deployment_tiles

        e = self.end
        target = e.tokens.popleft()
        tile = target["row"], target["col"]
        owner_uid = target.get("ownerUid")
        owner = self.track._loc_by_uid(owner_uid)
        stack = next(((i, p) for i, p in enumerate(self.track.hand)
                      if p and p.kind == "token" and p.id == target["id"] and p.owner == owner_uid), None)
        e.token = target, tile, stack
        board = e.board
        field = board.get("deployField", "normal")
        stage = self.reader.stages[board["stageId"]]
        device = next((d["name"] for d in stage.get("devices", []) if field == "normal"
                       and d.get("active", True) and not d.get("hidden") and d.get("name")
                       and tuple(d.get("pos") or ()) == tile), None)
        valid = tile in deployment_tiles(stage, field) and all(
            any(tuple(cell[:2]) == tile for cell in board["views"][view]["groundCenters"])
            for view in ("normal", "drag"))
        self.facts.update(tokenDevice=bool(device), tokenValid=valid, tokenStack=stack is not None,
                          tokenOwner=bool(owner and owner["area"] == "board"),
                          tokenOccupied=f"{tile[0]},{tile[1]}" in self.track.board)
        e.device = device

    def io_end_skip_token(self, reason):
        e = self.end
        e.receipts.setdefault("skippedSummons", []).append({**e.token[0], "reason": reason.format(device=e.device)})

    def io_end_drop(self):
        from ..planning.layout import issue_move
        from ..screen.deploy import deploy

        e = self.end
        target, tile, (slot, summon) = e.token
        with device_action(self.state, self.save, "deploy summon"):
            self.state.layout_step = {"round": e.rnd, "stageId": e.stage,
                                      "source": None, "target": tile, "handSlot": slot, "direction": target["dir"]}
            self.save()
            receipt = deploy(self.tasker, self.reader.slots, e.board, self.reader.stages, slot, self.name(summon.id),
                             *tile, target["dir"], expected_round=e.rnd, summon=True)
            issue_move(self.track, dict(area="hand", slot=slot), dict(area="board", row=tile[0], col=tile[1]),
                       receipt["facing"] or target["dir"], submitted=True)
            self.state.layout_step = None
            self._shop_open = receipt.get("expanded", False)
        self.log_placement({**receipt, "op": "deploy"})
        e.receipts.setdefault("summons", []).append({**receipt, "ownerUid": target.get("ownerUid")})

    def io_end_ready(self):
        self.end.receipts["ready"] = self.ready_battle(self.end.st)
        self.note_end_duration()
        self.settle_ready()

    def io_confirm_ready(self):
        """A restart found the ready confirmation still open."""
        self.io_phase_entry("Battle.ConfirmReady")
        self.settle_ready()

    def settle_ready(self):
        self.state.end_round = None
        # The game settles the overflow queue itself. Read what it left instead of choosing what to give up.
        if any(self.track.temp[TEMP:]):
            self.mark_holdings_dirty("hand", "temp", why="overflow left to the game")
        self.save()

    def io_end_report(self):
        self.log({**self.end.row, "result": self.end.receipts})
        self.end = None
