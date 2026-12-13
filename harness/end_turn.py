"""End-of-preparation layout planning, execution, summon placement, and battle ready helpers."""

import time
from subprocess import SubprocessError

from .checkpoint import snapshot_holdings
from .execution import EQUIPMENT_MUTATIONS, device_action
from .ledger import Stop, Unsupported


class LiveEndTurnMixin:
    """End-turn formation, equipment tail, summon deployment, and ready flow for Live."""

    _boss_recording = None
    _boss_recording_key = None

    def start_boss_recording(self, rnd):
        from .screen.capture import ADB_ADDRESS, ADB_PATH
        from .screen.recording import ScreenRecording

        key = self.state.game, rnd
        if key == self._boss_recording_key:
            return
        self.stop_boss_recording()
        self._boss_recording_key = key
        path = self.game_dir() / f"boss-r{rnd}-{time.time_ns()}.mp4"
        try:
            self._boss_recording = ScreenRecording(ADB_PATH, ADB_ADDRESS, path)
        except (OSError, RuntimeError, SubprocessError) as error:
            self.log({"screen": "battle", "round": rnd, "decision": "boss recording failed", "error": str(error)})
            return
        self.log({"screen": "battle", "round": rnd, "decision": "boss recording started", "result": {"file": path.name}})

    def stop_boss_recording(self):
        recording, self._boss_recording = self._boss_recording, None
        if recording is None:
            return
        _, rnd = self._boss_recording_key
        try:
            recording.finish()
        except (OSError, RuntimeError, SubprocessError) as error:
            self.log({"screen": "battle", "round": rnd, "decision": "boss recording failed", "error": str(error),
                      "result": {"deviceFile": recording.remote}})
            return
        self.log({"screen": "battle", "round": rnd, "decision": "boss recording saved",
                  "result": {"file": recording.path.name}})

    def boss_clock(self, rnd):
        from .screen.boss_timing import BossTiming

        if rnd is None or rnd not in (self.gd.boss_round, self.gd.hidden_round):
            return None
        data = self.state.boss_timing
        if data is None or data["round"] != rnd:
            data = {"round": rnd, "modeId": self.state.mode_id,
                    "template": self.state.leader_template,
                    "bossId": self.state.hidden_boss_id if rnd == self.gd.hidden_round else self.state.boss_id}
            self.state.boss_timing = data

        def report(phase):
            if phase == "start":
                self.start_boss_recording(rnd)
            elif phase == "end":
                self.stop_boss_recording()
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
            try:
                receipt = self.flow("ready-battle", screen_tasks=screen_tasks, expected_round=rnd, boss_timing=timing)
            except RuntimeError as error:
                self.log({**row, "decision": "ready unverified", "error": str(error)})
                raise
            self.log(row)
            self.state.prep_round = None
        if self.hud is not None:
            self.hud.phase(self.state.game, rnd, "battle", f"第 {rnd} 回合开战")
        if timing is not None:
            state = self.screen_state(replay_state, include_overflow=True)
            self.log({"screen": "battle", "round": rnd, "decision": "boss replay input", "state": state})
        return receipt

    def plan_end(self, st, receipts):
        """Make room for the sidecar's chosen formation using verified visible operations."""
        from .layout import calibrated_layout_tiles

        match = st["match"]
        stage, rnd = match["stageId"], match["round"]
        options = {}
        if getattr(self.a, "normal_layout", False) and rnd not in (self.gd.boss_round, self.gd.hidden_round):
            calibrated = calibrated_layout_tiles(self.board_calibration(stage))
            options["normalLayout"] = {"calibratedTiles": sorted(calibrated)}
        for _ in range(len(self._uids()) + 1):
            plan = self.sc.request("end", st, **options)
            rng = {key: plan[key] for key in ("rngState", "rngStateAfter") if key in plan}
            if rng:
                self.state.layout_rng = {"round": rnd, "stageId": stage, **rng}
                self.save()
            room = next((op for op in plan["ops"] if op["op"] in {"sell", "destroy"}), None)
            if room is None:
                return st, plan
            actions = self.resolve_visible([(room["op"], room["uid"])], rnd, stage)
            receipts.setdefault("makeRoom", []).extend(actions)
            self.log({"screen": "prep", "round": rnd, "decision": "make room", **rng, "result": actions})
            if self.state.pending_sale_grant is not None:
                return st, None
            if not self.state.dirty_areas:
                st = self.after_preparation_actions(st, [action["receipt"] for action in actions])
                continue
            observed = self.read()
            if (observed["match"]["round"], observed["match"]["stageId"]) != (rnd, stage):
                raise RuntimeError("Preparation changed while making room for the layout")
            if self.state.dirty_areas:
                self.refresh_holdings(observed, self.board_calibration(stage))
            st = self.screen_state(observed)
        raise RuntimeError("The layout continued to request room after all visible sources were considered")

    def after_preparation_actions(self, st, receipts, *, include_overflow=False):
        """Rebuild holdings from the tracker and carry forward verified funds."""
        own = {**st["self"], "deployCount": self.track.deployed_chess_count()}
        for receipt in receipts:
            after = receipt.get("after") or {}
            if after.get("round") == st["match"]["round"] and type(after.get("funds")) is int:
                own["funds"] = after["funds"]
        return self.screen_state({**st, "self": own}, include_overflow=include_overflow, holdings_changed=True)

    def choose_leader_layout(self, screen, projected, board, state):
        from .layout import calibrated_layout_tiles, plan_layout

        calibrated = calibrated_layout_tiles(board)
        own = {**screen["self"], **{key: projected[key] for key in ("board", "hand", "temp", "bonds")}}
        report = self.sc.request("leaderLayout", {**screen, "self": own},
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

    def end_flow(self, st, row):
        """Plan the final formation, then execute preparation through ready."""
        rnd = st["match"]["round"]
        if self.state.end_round != rnd:
            self.state.end_round = rnd
            self.save()
        cmd = self.rules.command_end(st)
        if cmd and "effectId" in cmd:
            raise Unsupported(f"battle-mark command {cmd['effectId']} (active command executor not wired)")
        receipts = {}
        st, r = self.plan_end(st, receipts)
        if r is None:
            return
        receipts["sidecar"] = {
            "ops": r["ops"], "ms": r.get("ms"),
            **{key: r[key] for key in ("rngState", "rngStateAfter") if key in r},
        }
        board = self.board_calibration(st["match"]["stageId"])
        final = [p for p in r["board"] if p["kind"] == "chess"]
        projected_uids = [p["uid"] for p in final if self.track._loc_by_uid(p["uid"]) is None]
        if projected_uids:
            for operation in r["ops"]:
                if operation["op"] != "equip":
                    continue
                source = self.track._loc_by_uid(operation["item"])
                target = self.track._loc_by_uid(operation["target"])
                if (source is None or source["area"] != "temp" or target is None
                        or target["area"] not in {"hand", "board"} or target["piece"].kind != "chess"):
                    continue
                item_id = source["piece"].id
                effect = next((buff.get("key") for buff in (self.gd.item(item_id) or {}).get("buffs") or []), None)
                if ("hand" not in EQUIPMENT_MUTATIONS.get(effect, ())
                        and self.rules.effect_key(item_id) != "use_equip_reward_char_chess"):
                    continue
                receipts["equipment"] = [self.apply_equipment(operation, board, rnd)]
                self.log({**row, "result": receipts})
                return
            raise Stop(f"Projected operators {projected_uids} have no executable recruitment equipment")
        state, layout = self.choose_end_layout(st, r, board, final, receipts)
        receipts["rosterSource"] = ("leader" if board.get("deployField") == "bossLeft"
                                    else "normal-rule" if receipts.get("normalLayout", {}).get("model")
                                    else "legacy")
        receipts["rosterUids"] = [entry["uid"] for entry in layout.get("board", [])]
        self.execute_end_layout(st, r, board, final, state, layout, receipts)
        if not (self.state.pending_equipment_reward or self.state.pending_mimic_recruit
                or self.state.pending_sale_grant is not None or self.state.dirty_areas):
            self.state.end_round = None
        self.log({**row, "result": receipts})
        if self.state.pending_equipment_reward:
            self.finish_reward(self.read())

    def choose_end_layout(self, st, plan, board, final, receipts):
        """Select a calibrated formation from the sidecar plan."""
        from .layout import build_layout_state, calibrated_layout_tiles, plan_layout

        rnd = st["match"]["round"]
        result = {"board": [{"uid": p["uid"], "to": [p["row"], p["col"]], "dir": p["dir"]} for p in final]}
        leader = board.get("deployField") == "bossLeft"
        bonds = plan.get("bonds") if leader else None
        state = build_layout_state(self.track, st, [p["uid"] for p in final],
                                   boss_template=self.state.leader_template, tracked_bonds=bonds,
                                   require_bonds=bonds is not None)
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

    def execute_end_layout(self, st, plan, board, final, state, layout, receipts):
        """Submit preparation operations and persist each completed placement."""
        from functools import partial

        from .screen.layout import execute_layout
        from .screen.session import run_sequence

        rnd = st["match"]["round"]

        def remember_step(step):
            self.state.layout_step = {"round": rnd, "stageId": board["stageId"], "uid": step.uid,
                                      "id": self.track._loc_by_uid(step.uid)["piece"].id,
                                      "source": step.source, "target": step.target, "handSlot": step.hand_slot}
            self.save()

        def commit_step():
            self.state.layout_step = None
            self.save()

        needs_replan = False

        def lay_out(screen_tasks):
            layout_started = time.perf_counter()
            with device_action(self.state, self.save, "layout"):
                self.state.layout_before = {"round": rnd, "stageId": board["stageId"],
                                            "holdings": snapshot_holdings(self.track)}
                try:
                    receipts["layout"] = execute_layout(screen_tasks, self.reader, board, self.track, st, state, layout,
                                                        operator_names={p["uid"]: self.name(p["id"]) for p in final},
                                                        before_step=remember_step, on_step=commit_step)
                except (RuntimeError, ValueError) as error:
                    if "Expected board operator" in str(error):
                        self.state.layout_before = None
                        self.state.layout_step = None
                        self.mark_holdings_dirty("board")
                    raise
                self.state.layout_before = None
            if receipts.get("normalLayout", {}).get("model"):
                receipts["normalLayout"]["executionMs"] = round((time.perf_counter() - layout_started) * 1000, 1)

        def equip_one(screen_tasks, operation):
            nonlocal needs_replan
            if needs_replan:
                return
            try:
                receipt = self.apply_equipment(operation, board, rnd, screen_tasks=screen_tasks)
            except Unsupported as error:
                if self.mode != "auto":
                    raise
                receipts.setdefault("skippedEquipment", []).append({**operation, "reason": str(error)})
                return
            receipts.setdefault("equipment", []).append(receipt)
            needs_replan = bool(self.state.pending_equipment_reward or self.state.pending_mimic_recruit
                                or receipt.get("replan") or self.state.dirty_areas)

        def finish_layout(screen_tasks):
            if needs_replan:
                return
            self.place_summons(board, [p for p in plan["board"] if p["kind"] == "token"], rnd, receipts, screen_tasks=screen_tasks)
            st2 = self.after_preparation_actions(st, receipts.get("equipment", []), include_overflow=True)
            res = self.rules.resolve_temp(st2)
            if res:
                receipts["temp"] = self.resolve_visible(res, rnd, st["match"]["stageId"], screen_tasks=screen_tasks)
                if self.state.pending_sale_grant is not None or self.state.dirty_areas:
                    return
                st2 = self.after_preparation_actions(
                    st2, [action["receipt"] for action in receipts["temp"]], include_overflow=True)
            tail = self.sc.request("tail", st2, ops=[])
            if tail["ops"]:
                receipts["tail"] = self.resolve_visible([(op["op"], op["uid"]) for op in tail["ops"]],
                                                         rnd, st["match"]["stageId"], screen_tasks=screen_tasks)
                if self.state.pending_sale_grant is not None or self.state.dirty_areas:
                    return
                st2 = self.after_preparation_actions(
                    st2, [action["receipt"] for action in receipts["tail"]], include_overflow=True)
            receipts["ready"] = self.ready_battle(st2, screen_tasks=screen_tasks)

        equipment = [partial(equip_one, operation=op) for op in plan["ops"] if op["op"] == "equip"]
        run_sequence(self.tasker, [lay_out, *equipment, finish_layout], name="Layout.EndPreparation")

    def place_summons(self, board, planned, rnd, receipts, *, screen_tasks=None):
        tasker = self.tasker if screen_tasks is None else screen_tasks
        if not planned:
            return
        from .screen.deploy import deploy, deployment_tiles

        field = board.get("deployField", "normal")
        stage = self.reader.stages[board["stageId"]]
        legal_tiles = deployment_tiles(stage, field, include_changed=False)
        device_tiles = {tuple(device["pos"]): device["name"] for device in stage.get("devices", [])
                        if field == "normal" and device.get("active", True) and not device.get("hidden")
                        and device.get("pos") and device.get("name")}
        calibrated_tiles = set.intersection(*({tuple(cell[:2]) for cell in board["views"][view]["groundCenters"]}
                                              for view in ("normal", "drag")))
        for target in planned:
            tile = (target["row"], target["col"])
            owner_uid = target.get("ownerUid")
            owner = self.track._loc_by_uid(owner_uid)
            stack = next(((i, p) for i, p in enumerate(self.track.hand)
                          if p and p.kind == "token" and p.id == target["id"] and p.owner == owner_uid), None)
            if tile in device_tiles:
                receipts.setdefault("skippedSummons", []).append({**target, "reason": f"Destination has {device_tiles[tile]}"})
                continue
            if tile not in legal_tiles or tile not in calibrated_tiles:
                receipts.setdefault("skippedSummons", []).append({**target, "reason": "Destination is not calibrated"})
                continue
            if not owner or owner["area"] != "board" or stack is None:
                receipts.setdefault("skippedSummons", []).append({**target, "reason": "No matching deployed owner or hand stack"})
                continue
            slot, summon = stack
            if f"{tile[0]},{tile[1]}" in self.track.board:
                receipts.setdefault("skippedSummons", []).append({**target, "reason": "Destination occupied"})
                continue
            step = {"round": rnd, "stageId": board["stageId"], "uid": summon.uid, "id": summon.id,
                    "source": None, "target": tile, "handSlot": slot}
            with device_action(self.state, self.save, "deploy summon"):
                self.state.layout_step = step
                self.save()
                receipt = deploy(tasker, self.reader.slots, board, self.reader.stages, slot, self.name(summon.id),
                                 *tile, target["dir"], expected_round=rnd, stage_confirmed=True, summon=True)
                self.track.move(summon.uid, tile, receipt["facing"])
                self.state.layout_step = None
                self._shop_open = False
            receipts.setdefault("summons", []).append({**receipt, "ownerUid": owner_uid})
