"""End-of-preparation layout planning, execution, summon placement, and battle ready helpers."""

import json
import time
from collections import deque
from types import SimpleNamespace

from ..core.actions import TEMP
from ..core.checkpoint import snapshot_holdings
from ..core.execution import EQUIPMENT_MUTATIONS, device_action
from ..core.errors import Stop, Unsupported


class LiveEndTurnMixin:
    """End-turn formation, equipment tail, summon deployment, and ready flow for Live."""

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

    def log_placement(self, receipt):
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
                      "hand" in self.state.dirty_areas or self.track.guessed or self.track.unpredicted)}
        row = {"screen": "preparation", "round": rnd, "decision": "deployment",
               "placement": receipt, "battleLayout": layout}

        from PIL import Image
        from ..screen.capture import capture

        try:
            image = capture(self.controller)
            name = f"battle-layout-g{self.state.game:02d}-r{rnd:02d}-{time.time_ns()}.png"
            path = self.game_dir() / name
            Image.fromarray(image[:, :, ::-1]).save(path, compress_level=1)
        except (OSError, RuntimeError, ValueError) as error:
            row["screenshotError"] = str(error)
        else:
            row["screenshot"] = layout["screenshot"] = name
            sample = {**layout, "game": self.state.game, "round": rnd, "placement": receipt,
                      "view": "normal", "imageSize": [image.shape[1], image.shape[0]]}
            try:
                path.with_suffix(".json").write_text(json.dumps(sample, ensure_ascii=False), encoding="utf8")
            except (OSError, TypeError, ValueError) as error:
                row["annotationError"] = str(error)
        self.log(row)

    def field_check(self, rnd):
        """Keep one diagnostic frame for disagreements or uncertain field predictions."""
        from PIL import Image
        from ..screen.capture import capture
        from ..screen.board.field import field_differences, recognizer

        stage = self.state.stage_id
        if not stage:
            return {"skipped": "unknown stage"}
        if rnd in (self.gd.boss_round, self.gd.hidden_round):
            return {"skipped": "boss round"}
        if self._shop_open:
            return {"skipped": "shop open"}
        model = recognizer()
        if model is None:
            return {"skipped": "field model unavailable"}
        if model._stage(stage) not in model.stages:
            return {"skipped": f"stage {stage} not in model geometry"}
        board = self.track.to_screen()["self"]["board"]
        try:
            image = capture(self.controller)
        except (OSError, RuntimeError, ValueError) as error:
            return {"skipped": f"capture failed: {error}"}
        started = time.perf_counter()
        rows = model.recognize(image[:, :, ::-1], stage, include_empty=True)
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
                    {"game": self.state.game, "round": rnd, "stageId": stage, "view": "normal", "board": board,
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
            row = {"screen": "preparation", "round": rnd, "decision": "starting battle"}
            if self._prep_timer is not None and self._prep_timer[0] == (self.state.game, rnd):
                row["result"] = {"activePrepMs": round((time.perf_counter() - self._prep_timer[1]) * 1000)}
            if self.a.save_battle_layout:
                row["battleLayout"] = {
                    "stageId": self.state.stage_id,
                    "board": self.track.to_screen()["self"]["board"],
                }
                if self.state.layout_rng and self.state.layout_rng["round"] == rnd:
                    row["battleLayout"].update({
                        key: self.state.layout_rng[key] for key in ("rngState", "rngStateAfter")
                    })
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
            state = self.screen_state(replay_state, include_overflow=True)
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
        from ..planning.layout import calibrated_layout_tiles

        e = self.end
        cmd = self.rules.command_end(e.st)
        if cmd and "effectId" in cmd:
            raise Unsupported(f"battle-mark command {cmd['effectId']} (active command executor not wired)")
        e.board = self.board_calibration(e.stage)
        options = {}
        if e.rnd not in (self.gd.boss_round, self.gd.hidden_round):
            options["normalLayout"] = {"calibratedTiles": sorted(calibrated_layout_tiles(e.board))}
        plan = e.plan = self.backend.plan_end(self.sc, e.st, **options)
        e.rng = {key: plan[key] for key in ("rngState", "rngStateAfter") if key in plan}
        if e.rng:
            self.state.layout_rng = {"round": e.rnd, "stageId": e.stage, **e.rng}
            self.save()
        e.room = next((op for op in plan["ops"] if op["op"] in {"sell", "destroy"}), None)
        self.facts.update(makeRoom=e.room is not None)

    def end_pending(self):
        state = self.state
        self.facts.update(endPending=bool(state.pending_equipment_reward or state.pending_mimic_recruit
                                          or state.dirty_areas))

    def io_end_room(self):
        e = self.end
        uid = e.room["uid"]
        if uid in e.removed:
            raise Stop(f"Layout requested an already removed UID {uid}")
        action = self.remove_visible(e.room["op"], uid, e.rnd, e.stage)
        e.removed.add(uid)
        e.receipts.setdefault("makeRoom", []).append(action)
        self.log({"screen": "prep", "round": e.rnd, "decision": "make room", **e.rng, "result": [action]})
        self.end_pending()

    def io_end_rebuild(self, key, overflow):
        e = self.end
        receipts = [op["receipt"] for op in e.receipts.get(key, [])]
        e.st = self.after_preparation_actions(e.st, receipts, include_overflow=overflow)

    def io_end_roster(self):
        e = self.end
        plan = e.plan
        ops = self.end_operations(plan["ops"])
        e.receipts["sidecar"] = {"ops": ops, "ms": plan.get("ms"), **e.rng}
        e.final = [p for p in plan["board"] if p["kind"] == "chess"]
        e.tokens = deque(p for p in plan["board"] if p["kind"] == "token")
        e.equipment = deque(op for op in ops if op["op"] == "equip")
        e.projected = [p["uid"] for p in e.final if self.track._loc_by_uid(p["uid"]) is None]
        self.facts.update(projected=bool(e.projected), autoEquip=self.mode == "auto")

    def io_end_recruit(self):
        e = self.end
        for operation in e.equipment:
            source = self.track._loc_by_uid(operation["item"])
            target = self.track._loc_by_uid(operation["target"])
            if (source is None or source["area"] != "temp" or target is None
                    or target["area"] not in {"hand", "board"} or target["piece"].kind != "chess"):
                continue
            item_id = source["piece"].id
            effect = next((buff.get("key") for buff in (self.gd.item(item_id) or {}).get("buffs") or []), None)
            if ("hand" in EQUIPMENT_MUTATIONS.get(effect, ())
                    or self.rules.effect_key(item_id) == "use_equip_reward_char_chess"):
                e.equipment = deque([operation])
                return
        raise Stop(f"Projected operators {e.projected} have no executable recruitment equipment")

    def io_end_layout(self):
        e = self.end
        state, layout = self.choose_end_layout(e.st, e.plan, e.board, e.final, e.receipts)
        source = e.receipts.get("adapterLayout", {}).get("source")
        e.receipts["rosterSource"] = source or (
            "leader" if e.board.get("deployField") in ("bossLeft", "bossRight")
            else "normal-rule" if e.receipts.get("normalLayout", {}).get("model") else "legacy"
        )
        e.receipts["rosterUids"] = [entry["uid"] for entry in layout.get("board", [])]
        self.execute_end_layout(e.st, e.board, e.final, state, layout, e.receipts)
        report = e.receipts.get("leaderModel") or e.receipts.get("normalLayout") or {}
        if report.get("lpLoss") is not None and not report.get("executionFallback"):
            self.events.emit("forecast", self.state.game, e.rnd, loss=report["lpLoss"], hp=e.st["self"].get("lp"))

    def after_preparation_actions(self, st, receipts, *, include_overflow=False):
        """Rebuild holdings from the tracker and carry forward verified funds."""
        own = {**st["self"], "deployCount": self.track.deployed_chess_count()}
        for receipt in receipts:
            after = receipt.get("after") or {}
            if after.get("round") == st["match"]["round"] and type(after.get("funds")) is int:
                own["funds"] = after["funds"]
        return self.screen_state({**st, "self": own}, include_overflow=include_overflow, holdings_changed=True)

    def choose_leader_layout(self, screen, projected, board, state):
        from ..planning.layout import calibrated_layout_tiles, plan_layout

        calibrated = calibrated_layout_tiles(board)
        own = {**screen["self"], **{key: projected[key] for key in ("board", "hand", "temp", "bonds")}}
        report = self.sc.request("leaderLayout", {**screen, "self": own},
                                 prepExpiresAt=self.state.prep_expires_at,
                                 template=state["bossTemplate"], calibratedTiles=sorted(calibrated),
                                 facings=self.leader_facing_overrides(state))
        placements = report.pop("board", None)
        if report["status"] != "selected" or placements is None:
            return None, report
        candidate = {"board": placements}
        try:
            plan_layout(self.track, state, candidate, calibrated)
        except ValueError as error:
            return None, {**report, "status": "layout_preflight_failed", "reason": str(error)}
        return candidate, report

    def leader_facing_overrides(self, state):
        """Fixed facings for mobile leader candidates, keyed by operator UID."""
        return {}

    def choose_end_layout(self, st, plan, board, final, receipts):
        """Select a calibrated formation from the sidecar plan."""
        from ..planning.layout import build_layout_state, calibrated_layout_tiles, plan_layout

        rnd = st["match"]["round"]
        result = {"board": [{"uid": p["uid"], "to": [p["row"], p["col"]], "dir": p["dir"]} for p in final]}
        leader = board.get("deployField") in ("bossLeft", "bossRight")
        bonds = plan.get("bonds") if leader else None
        state = build_layout_state(self.track, st, [p["uid"] for p in final],
                                   side="R" if board.get("deployField") == "bossRight" else None,
                                   boss_template=self.state.leader_template, tracked_bonds=bonds,
                                   require_bonds=bonds is not None)
        if "adapterLayout" in plan:
            plan_layout(self.track, state, result, calibrated_layout_tiles(board))
            receipts["adapterLayout"] = plan["adapterLayout"]
            return state, result
        if leader:
            if bonds is None:
                raise Stop("Leader layout requires the projected bond state")
            planned_items = {p["uid"]: p.get("items", []) for p in final}
            for profile in state["pieces"]:
                profile["items"] = planned_items[profile["uid"]]
            strict, report = self.choose_leader_layout(st, plan, board, state)
            if strict is None:
                self.log({"screen": "preparation", "round": rnd, "decision": "leader layout", "result": report})
                raise Stop(f"{report['source']} layout unavailable: {report['status']}")
            result, receipts["leaderModel"] = strict, report
            self.log({"screen": "preparation", "round": rnd, "decision": "leader layout",
                      "result": receipts["leaderModel"]})
        elif plan.get("normalLayout") is not None:
            normal = dict(plan["normalLayout"])
            placements = normal.pop("board", None)
            direct = normal.get("source") == "direct-student"
            adopted = False
            if placements is not None:
                candidate = {"board": placements}
                preflight_started = time.perf_counter()
                try:
                    plan_layout(self.track, state, candidate, calibrated_layout_tiles(board))
                except ValueError as error:
                    normal.update(source="sidecar", executionFallback=str(error))
                else:
                    result = candidate
                    adopted = True
                if direct:
                    normal["preflightMs"] = round((time.perf_counter() - preflight_started) * 1000, 1)
            if direct and not adopted:
                normal["attemptedSource"] = "direct-student"
                normal["executionSource"] = "sidecar" if normal["fallbackAllowed"] else "aborted"
                normal.setdefault("executionFallback", normal.get("reason"))
                normal["rejectedLayout"] = placements
                normal["observedHoldings"] = snapshot_holdings(self.track)
                normal["projectedHoldings"] = {key: plan[key] for key in ("board", "hand", "temp")}
            receipts["normalLayout"] = normal
            self.log({"screen": "preparation", "round": rnd, "decision": "normal layout", "result": normal})
            if not adopted and normal.get("fallbackAllowed") is False:
                reason = normal.get("executionFallback") or normal.get("reason")
                raise Stop(f"Normal rule layout unavailable and fallback violates a map rule: {reason}")

        return state, result

    def execute_end_layout(self, st, board, final, state, layout, receipts):
        """Submit preparation operations and persist each completed placement."""
        from ..screen.board.layout import execute_layout

        rnd = st["match"]["round"]

        def remember_step(step):
            self.state.check_prep_time("layout step")
            self.state.layout_step = {"round": rnd, "stageId": board["stageId"], "uid": step.uid,
                                      "id": self.track._loc_by_uid(step.uid)["piece"].id,
                                      "source": step.source, "target": step.target, "handSlot": step.hand_slot}
            self.save()

        def commit_step():
            self.state.layout_step = None
            self.save()

        layout_started = time.perf_counter()
        with device_action(self.state, self.save, "layout"):
            self.state.layout_before = {"round": rnd, "stageId": board["stageId"],
                                        "holdings": snapshot_holdings(self.track)}
            try:
                receipts["layout"] = execute_layout(self.tasker, self.reader, board, self.track, st, state, layout,
                                                    operator_names={p["uid"]: self.name(p["id"]) for p in final},
                                                    before_step=remember_step, on_step=commit_step,
                                                    on_placement=self.log_placement)
                # The first motion enters Scene.BoardAccess, which folds the shop.
                # An empty plan sends no motion and leaves the current view unchanged.
                if receipts["layout"]["actions"]:
                    self._shop_open = False
            except (RuntimeError, ValueError) as error:
                if "Expected board operator" in str(error):
                    self.state.layout_before = None
                    self.state.layout_step = None
                    self.mark_holdings_dirty("board")
                raise
            self.state.layout_before = None
        if receipts.get("normalLayout", {}).get("model"):
            receipts["normalLayout"]["executionMs"] = round((time.perf_counter() - layout_started) * 1000, 1)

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
        valid = tile in deployment_tiles(stage, field, include_changed=False) and all(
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
        from ..screen.deploy import deploy

        e = self.end
        target, tile, (slot, summon) = e.token
        with device_action(self.state, self.save, "deploy summon"):
            self.state.layout_step = {"round": e.rnd, "stageId": e.stage, "uid": summon.uid, "id": summon.id,
                                      "source": None, "target": tile, "handSlot": slot}
            self.save()
            receipt = deploy(self.tasker, self.reader.slots, e.board, self.reader.stages, slot, self.name(summon.id),
                             *tile, target["dir"], expected_round=e.rnd, summon=True)
            placed = self.track.move(summon.uid, tile, receipt["facing"])
            self.state.layout_step = None
            self._shop_open = False
        if placed:
            self.log_placement({**receipt, "op": "deploy"})
        e.receipts.setdefault("summons", []).append({**receipt, "ownerUid": target.get("ownerUid")})

    def io_end_temp(self):
        e = self.end
        e.st = self.after_preparation_actions(e.st, e.receipts.get("equipment", []), include_overflow=True)
        e.queue = deque(self.rules.resolve_temp(e.st) or ())

    def io_end_tail(self):
        e = self.end
        plan = self.sc.request("tail", e.st, ops=[])
        e.queue = deque((op["op"], op["uid"]) for op in plan["ops"])

    def io_end_head(self):
        self.facts.update(endOp=self.end.queue[0][0] if self.end.queue else None)

    def io_end_refill(self):
        _, uid, area, index = self.end.queue.popleft()
        loc = self.track._loc_by_uid(uid)
        if not loc or (loc["area"], loc.get("idx")) != (area, index):
            raise Unsupported(f"Untracked overflow refill for UID {uid}")

    def io_end_remove(self, key):
        e = self.end
        op, uid = e.queue.popleft()
        action = self.remove_visible(op, uid, e.rnd, e.stage)
        e.receipts.setdefault(key, []).append(action)
        self.end_pending()

    def io_end_ready(self):
        self.end.receipts["ready"] = self.ready_battle(self.end.st)
        self.state.end_round = None
        self.save()

    def io_end_report(self):
        self.log({**self.end.row, "result": self.end.receipts})
        self.end = None
