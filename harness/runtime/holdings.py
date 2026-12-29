"""Reconcile visible holdings with persistent identities and equipment."""

from base64 import b64encode
from collections import Counter
from time import perf_counter

from ..core.actions import ACT, TEMP
from ..core.errors import HoldingsFundsChanged, Retry, Stop
from .prep_holdings import (ITEM_GRANTS, can_carry_roster, pool_draws, prep_read_details, resolve_command_merge,
                            scheduled_gain, scheduled_pool_slots, supply_gain)
from .equipment_grants import EquipmentGrants
from .simulation import Simulation


class LiveHoldingsMixin(Simulation, EquipmentGrants):
    """Prepare inventory inputs and consume the observations selected by Pipeline."""

    _supply_hint = None

    @staticmethod
    def single_tactic_grant_bond(buffs):
        if (len(buffs) != 1 or buffs[0]["key"] != "single_special_choice_gain_bond_chess"
                or buffs[0].get("bb", {}).get("count") != 1):
            return None
        return (buffs[0].get("bbStr") or {}).get("bond")

    def grant_merge_candidates(self, bond):
        candidates = {}
        for loc in self.track._chess_locs():
            cid = self.gd.base_id_of(loc["piece"].id)
            operator = self.gd.chess(cid) or {}
            if cid in candidates or bond and bond not in (operator.get("bonds") or ()):
                continue
            if sources := self.track.merge_chess_sources(cid):
                candidates[cid] = sources
        return candidates

    def grant_can_merge_on_board(self, bond=None):
        return any(loc["area"] == "board" for sources in self.grant_merge_candidates(bond).values()
                   for loc in sources)

    def mark_holdings_dirty(self, *areas):
        self._hand_grant = self._supply_hint = None
        self.state.dirty_areas = sorted(set(self.state.dirty_areas).union(areas))
        if "temp" in areas:
            self.state.dirty_rack_slots = None

    def mark_rack_slots(self, slots):
        """Union known destinations without narrowing an earlier unbounded change."""
        state = self.state
        if "temp" in state.dirty_areas and state.dirty_rack_slots is None:
            return
        previous = state.dirty_rack_slots or ()
        self.mark_holdings_dirty("temp")
        if slots and all(type(i) is int and 0 <= i < TEMP for i in slots):
            state.dirty_rack_slots = sorted(set(previous).union(slots))

    def chess_gain_areas(self, chess_id):
        areas = {"hand"}
        chess = self.gd.chess(chess_id) or {}
        effects = [self.gd.garrison(gid) or {} for gid in chess.get("garrisonIds") or []]
        if any(e.get("eventType") == "SERVER_GAIN"
               and (e.get("effectKey") or e.get("effectType")) in ITEM_GRANTS for e in effects):
            areas.add("temp")
        sources = self.track.merge_chess_sources(chess_id)
        if any(loc["area"] == "board" for loc in sources):
            areas.add("board")
        if any(loc["piece"].items for loc in sources):
            areas.add("temp")
        return tuple(sorted(areas))

    def note_uncertain_action(self, action, st):
        self.mark_holdings_dirty(*self.action_areas(action, st))

    def action_areas(self, action, st):
        if ACT["BUY"] <= action < ACT["SELL"]:
            slots = st["self"]["shop"].get("slots") or []
            index = action - ACT["BUY"]
            offer = slots[index] if index < len(slots) else None
            if not offer or not offer.get("id"):
                return ()
            if offer["kind"] == "item":
                return ("temp",)
            return self.chess_gain_areas(offer["id"])
        if ACT["SELL"] <= action < ACT["REWARD"]:
            piece, area, _ = self.owned(action - ACT["SELL"])
            if piece:
                return (area, "temp") if piece.get("items") and area != "temp" else (area,)
        return ()

    def reconcile_reward_entry(self, s):
        own, rnd = s["self"], s["match"]["round"]
        shop = own["shop"]
        if (self.state.pending_equipment_reward or self.state.holdings_round != rnd
                or not (shop.get("rewardPending") or shop.get("rewardOffer"))):
            return
        deployed = own.get("deployCount")
        mismatch = type(deployed) is int and deployed != self.track.deployed_chess_count()
        if not mismatch:
            return
        # A surprise recruitment can move pieces and return gear. The opening
        # animation is not a reliable baseline for the reward's holdings read.
        self.mark_holdings_dirty("hand", "board", "temp")
        self.reader.preparation_frame = (None, None)
        self.save()

    def io_roster_changed(self):
        self.mark_holdings_dirty("board", "hand")
        self.facts.update(boardDirty=True, dirty=True)

    def apply_round_promotions(self, rnd):
        if type(rnd) is not int:
            return
        promotions = self.track.apply_due_promotions(rnd)
        if promotions:
            self.save()
            self.log({"screen": "preparation", "round": rnd, "decision": "Doctor Projection", "result": promotions})

    def publish_disagreements(self, kept):
        """Hook: where the ledger overruled a reading, publish both with the frame that was read."""
        if not kept or not self.events.wants("ledger_mismatch"):
            return
        for area, attribute in (("board", "field_image"), ("hand", "bench_image")):
            cells = [cell for cell in kept if cell["slot"].startswith(area)]
            image = getattr(self.reader, attribute, None)
            if cells and image is not None:
                self.publish("ledger_mismatch", area=area, cells=cells, shape=image.shape,
                             bgr=b64encode(image.tobytes()).decode("ascii"))

    def holdings_plan(self, s, *, force=False):
        rnd = s["match"]["round"]
        previous = self.state.holdings_round or self.state.preview_round
        deployed = s["self"].get("deployCount")
        fresh_checkpoint = (self.a.start == "resume" and self.gd.mode.get("type") == "MULTI"
                            and self.state.pending_action is None and not self._uids())
        if (self._fresh_opening or fresh_checkpoint) and rnd == 1 and deployed == 0 and previous is None:
            # Start from the empty ledger and let the normal grant rules select any areas to read.
            previous = 0
            if fresh_checkpoint:
                self.state.dirty_areas = []
        plan, grants = prep_read_details(self.track, self.state.band_id, rnd, previous, deployed,
                                         force=force)
        return previous, plan, grants

    def io_read_plan(self):
        self._read_plan = self.holdings_plan(self.observed)
        previous, _, _ = self._read_plan
        self.facts.update(roundGap=previous is not None and 0 < previous < self.state.round - 1,
                          deployKnown=type(self.observed["self"].get("deployCount")) is int,
                          bandKnown=bool(self.gd.band(self.state.band_id)))

    def io_interval_plan(self):
        """Encode the union of scheduled holding changes for the requested interval."""
        previous, _, _ = self._read_plan
        rnd = self.state.round
        deployed = self.observed["self"]["deployCount"]
        areas = {}
        grants = 0
        for turn in range(previous + 1, rnd + 1):
            changes, count = prep_read_details(self.track, self.state.band_id, turn, turn - 1, deployed)
            areas.update({area: f"round {turn}: {reason}" for area, reason in changes.items()})
            grants += count
        self._read_plan = (rnd - 1, areas, grants)

    def _round_roster(self, observation, plan, unchanged):
        """Return the areas we can carry and any vacancies still needing a read."""
        from ..screen.vision import roster_conflicts

        # A teammate's beacon can fill any empty slot without a local command.
        probes = set()
        if "hand" in unchanged and self.gd.mode.get("type") == "MULTI":
            probes = {i for i, piece in enumerate(self.track.hand) if piece is None}
        conflicts = roster_conflicts(self.reader, observation, self.track, unchanged, round_start=True,
                                     hand_probes=probes)
        for area in conflicts:
            plan[area] = "visible conflict with projected holdings"
        # A displaced tracked card still requires the normal hand read.
        if probes and "hand" not in conflicts:
            plan["hand"] = "possible teammate transfer"
            return unchanged.difference(plan), sorted(probes)
        return unchanged.difference(plan), None

    def _round_gains(self, observation, frame, plan, grants, supply):
        """Apply predictable grants only after determining the full read scope."""
        from ..screen.vision import rack_conflicts

        rnd = observation["match"]["round"]
        # Never apply part of a scheduled batch when another area could
        # still fail reconciliation and cause the round to be replayed.
        if supply and plan == {"temp": "uncertain change in this area"}:
            gain = supply_gain(self.track, supply, self.reader, frame)
            if gain and self.inject_grants(observation, [dict(kind="item", slot=gain[1], id=supply)]):
                plan.clear()
                return gain, None, None
        rack_slots = None
        if not self.state.dirty_areas and plan.get("temp") == "equipment effect at prep start":
            if len(plan) == 1:
                draws = pool_draws(self.track, self.state.band_id, self.reader, frame)
                if draws and self.inject_grants(observation, draws):
                    plan.clear()
                    return None, None, draws
            rack_slots = scheduled_pool_slots(self.track, self.state.band_id)
        if "temp" not in plan or rack_slots:
            # A predicted draw can mask other new slots if the tracked
            # source was promoted. Check the rest of the rack as well.
            suspect = rack_conflicts(self.reader, frame, self.track.temp, unexpected=.05 if rack_slots else .005)
            if "temp" not in plan and suspect:
                plan["temp"] = "visible conflict with projected rack"
                rack_slots = suspect
            elif rack_slots and set(suspect).difference(rack_slots):
                rack_slots = None
        # Only credit a fixed grant if no other reconciliation could fail and
        # cause this round to be entered again with a partially updated ledger.
        gain = None
        if not self.state.dirty_areas and len(plan) == 1:
            area, reason = next(iter(plan.items()))
            if (reason == "scheduled fixed equipment"
                    or reason == "scheduled squad operator" and grants == 1):
                gain = scheduled_gain(self.track, self.state.band_id, rnd, area)
                if gain:
                    kind, slot, key = gain
                    if kind == "item":
                        expected = list(self.track.temp)
                        expected[slot] = key
                        if rack_conflicts(self.reader, frame, expected):
                            plan[area] = "fixed equipment conflicts with visible rack"
                            return None, None, None
                    if self.inject_grants(observation, [dict(kind=kind, slot=slot, id=key)]):
                        del plan[area]
                    else:
                        gain = None
        return gain, rack_slots, None

    def shop_may_have_changed(self, before):
        """A newly observed promotion can replace the paid shop with recruitment."""
        now = Counter(p.id for p in self.track._all_chess())
        # A previously misidentified elite can mask a merge of its ordinary copies.
        for cid in now:
            if self.gd.is_golden(cid):
                base = self.gd.base_id_of(cid)
                if now[cid] > before[cid] or now[base] < before[base]:
                    return True
        return False

    def refresh_holdings(self, s, board, *, shop_view=None, read_plan=None, force=False, lazy_view=False):
        """Advance the ledger, then reconcile only its unresolved areas."""
        from ..screen.holdings import reconcile_holdings, review_hints, scan_holdings

        rnd = s["match"]["round"]
        funds = s["self"]["funds"]
        shop = s["self"]["shop"]
        observation, image = getattr(self.reader, "preparation_frame", (None, None))
        frame = image if observation is s and shop_view is None else None
        if (shop_view is None and (self._shop_open or frame is not None) and type(funds) is int
                and (shop.get("slots") or shop.get("rewardPending"))):
            shop_view = {"round": rnd, "funds": funds, "expanded": True}
        previous, scheduled, grants = read_plan if read_plan is not None else self.holdings_plan(s, force=force)
        plan = dict(scheduled)
        scan_ms = 0
        grant, self._hand_grant = self._hand_grant, None
        hint, self._supply_hint = self._supply_hint, None
        supply = (hint[2] if hint and hint[:2] == (self.state.game, rnd) and not plan
                  and self.state.dirty_areas == ["temp"] else None)
        hand_slots = None
        if (grant and not force and not plan and previous == rnd and frame is not None
                and shop_view and shop_view["expanded"] and set(self.state.dirty_areas) == {"board", "hand", "temp"}):
            start = perf_counter()
            if self.hand_grant_matches(grant, s, board):
                hand_slots = list(grant.slots)
            scan_ms = round((perf_counter() - start) * 1000)
        rack_slots = (self.state.dirty_rack_slots if not force and "temp" not in plan
                      and previous == rnd == self.state.holdings_round and not self.state.reconnecting else None)
        for area in self.state.dirty_areas:
            plan[area] = "uncertain change in this area"
        unchanged = set()
        if not force and previous == self.state.holdings_round == rnd - 1:
            unchanged = {"hand", "board"}.difference(plan)
        # A clean, consecutive prep can corroborate a fresh visual match at the
        # same tile. Never infer identity from the deployment count alone.
        stable_board = ("board" in unchanged and self.state.stage_id == board["stageId"]
                        and board.get("deployField", "normal") == "normal"
                        and self.state.pending_action is None and not self.state.layout_step
                        and not self.state.layout_before
                        and s["self"].get("deployCount") == self.track.deployed_chess_count())
        carried, gain, draws = set(), None, None
        if previous == rnd - 1:
            self.track.replenish_summons()
        round_slots = None
        if frame is not None and can_carry_roster(self.state, self.track, s, board, previous, shop_view, force=force):
            start = perf_counter()
            carried, round_slots = self._round_roster(s, plan, unchanged)
            gain, rack_slots, draws = self._round_gains(s, frame, plan, grants, supply)
            scan_ms += round((perf_counter() - start) * 1000)
        elif previous != rnd:
            # Leader maps, gaps and recovery lack a continuous normal-field baseline.
            plan.setdefault("hand", "round calibration")
            if not stable_board or self.track.board:
                plan.setdefault("board", "round calibration")
        self.reader.preparation_frame = (None, None)
        reuse = {}
        field = (board or {}).get("deployField", "normal")
        if (not force and previous == self.state.holdings_round and previous in (rnd - 1, rnd)
                and self.state.stage_id == board["stageId"] and field in ("normal", "bossLeft", "bossRight")
                and not self.state.reconnecting
                and not self.state.pending_action and not self.state.layout_step and not self.state.layout_before
                and not any(self.track.temp[TEMP:]) and frame is not None and shop_view and shop_view["expanded"]
                and shop.get("rewardPhase") is False and not shop.get("rewardOffer") and not shop.get("rewardPending")):
            # Keep a baseline only for areas which can be corroborated on this
            # very frame. Scheduled changes across rounds take the regular path.
            eligible = set(plan) if previous == rnd else unchanged
            if "hand" in eligible and "hand" in plan and all(not p or p.kind == "chess" for p in self.track.hand):
                reuse["hand"] = [p.id if p else None for p in self.track.hand]
                if previous == rnd - 1 and plan["hand"] == "visible conflict with projected holdings":
                    from ..screen.vision import round_hand_slots
                    round_slots = round_hand_slots(self.reader, frame, self.track)
            if (field == "normal" and "board" in eligible and "board" in plan and (previous == rnd or stable_board)
                    and all(p.kind == "chess" for p in self.track.board.values())):
                reuse["board"] = {tuple(map(int, key.split(","))): (p.id, p.dir)
                                  for key, p in self.track.board.items()}
        self.facts["shopStale"] = False
        self.facts["holdingsApplied"] = True
        if plan:
            if rack_slots and plan.get("temp") == "uncertain change in this area":
                plan["temp"] = "specific equipment slots"
            elif plan.get("temp") == "scheduled fixed equipment":
                fixed = scheduled_gain(self.track, self.state.band_id, rnd, "temp")
                if fixed is not None:
                    rack_slots = [fixed[1]]
            # Cached identities cannot settle unknown cells. An invalidated
            # whole row requires a complete observation.
            needs = self.state.session.view()["needs"] if self.state.session else {}
            for area in plan:
                path = f"/self/{area}"
                if path in needs or any(k.startswith(path + "/") for k in needs):
                    reuse.pop(area, None)
                    if area == "hand":
                        hand_slots = round_slots = None
                    elif area == "temp" and path in needs:
                        rack_slots = None
            if (force and self.track.reviews and board and self.state.stage_id == board["stageId"]
                    and previous == self.state.holdings_round and previous in (rnd - 1, rnd)
                    and self.state.pending_action is None and not self.state.layout_step and not self.state.layout_before):
                changes, _ = prep_read_details(self.track, self.state.band_id, rnd, previous,
                                               s["self"].get("deployCount"))
                # Leader maps move the board tiles. The collapsed bench keeps its normal camera anchors.
                eligible = {"hand", "board"} if board.get("deployField", "normal") == "normal" else {"hand"}
                unchanged = eligible.difference(changes, self.state.dirty_areas)
            hints = review_hints(self.track, rnd, s["match"].get("stageId"), unchanged, force=force, reused=carried)
            known_summons = tuple(
                i for i, p in enumerate(self.track.hand) if p and p.kind == "token")
            ledger_ids = {} if force else {
                **{f"board:{key}": piece.id for key, piece in self.track.board.items()},
                **{f"hand:{i}": piece.id for i, piece in enumerate(self.track.hand) if piece}}
            self.reader.ledger_rack = [piece.id if piece else None for piece in self.track.temp]
            self.reader.ledger_carriers = {tuple(map(int, key.split(","))): piece.id
                                           for key, piece in self.track.board.items() if piece.items}
            if hand_slots:
                # Resolve the random identity first. A missing card can mean a
                # merge, so defer *all* ledger writes until the scope is known.
                rack_slots = None
                scan = scan_holdings(self.tasker, self.reader, board, areas={"hand"}, hand_slots=hand_slots,
                                     rack_slots=None, ledger_ids=ledger_ids,
                                     reviewed=hints, shop_view=shop_view, keep_shop_open=True, shop_frame=frame,
                                     deployed=s["self"]["deployCount"], deploy_cap=s["self"]["deployCap"],
                                     lazy_view=lazy_view)
                if scan["round"] != rnd:
                    raise Retry("preparation round changed during recruit read")
                if scan["funds"] != funds:
                    raise HoldingsFundsChanged("Funds changed during recruit read")
                if grant.accepts(scan, s["self"], self.track):
                    plan = {"hand": "equipment recruitment"}
                else:
                    hand_slots = rack_slots = None
                    scan_ms += scan["totalMs"]
                    # A view transition invalidates the original shop pixels.
                    if scan["shopView"] is not shop_view:
                        shop_view, frame = scan["shopView"], None
            if not hand_slots:
                scan = scan_holdings(self.tasker, self.reader, board, areas=set(plan), rack_slots=rack_slots,
                                     reviewed=hints, hand_slots=round_slots, ledger_ids=ledger_ids,
                                     saved_ids={tuple(map(int, k.split(","))): p.id for k, p in self.track.board.items()
                                                if p.kind == "chess" and not force and (previous == rnd or stable_board)},
                                     saved_facings={tuple(map(int, k.split(","))): p.dir for k, p in self.track.board.items()
                                                    if p.kind == "chess" and p.dir},
                                     board_summons={tuple(map(int, k.split(","))): p.dir for k, p in self.track.board.items()
                                                    if p.kind == "token"},
                                     known_summons=known_summons,
                                     shop_view=shop_view, keep_shop_open=shop_view is not None,
                                     shop_frame=frame, deployed=s["self"].get("deployCount"),
                                     deploy_cap=s["self"].get("deployCap"), lazy_view=lazy_view, reuse=reuse)
            if view := scan.get("shopView"):
                self._shop_open = view["expanded"]
            if scan["round"] != rnd:
                raise Retry("preparation round changed during holdings refresh")
            if scan["funds"] != s["self"]["funds"]:
                raise HoldingsFundsChanged("Funds changed during holdings refresh")
            before = None
            if (shop.get("rewardPhase") is False and not shop.get("rewardOffer") and not shop.get("rewardPending")
                    and ("board" in plan or "hand" in plan)):
                before = Counter(p.id for p in self.track._all_chess())
            if self.state.session and self.track.layout_changed:
                self.sync_holdings()
            rec = reconcile_holdings(self.track, scan, deploy_cap=s["self"]["deployCap"], hints=hints)
            self.facts["holdingsApplied"] = rec["applied"]
            # What the screen disagreed with, so trusting the tracker between reads can be audited from the log.
            track_diff = {key: rec[key] for key in ("newPiecesAt", "missing", "reusedIdentityAt", "kept", "droppedItems") if rec.get(key)}
            self.publish_disagreements(rec.get("kept"))
            if not rec["applied"]:
                unknown = {p["screenSlot"]: {"occupied": True} for p in scan["hand"] or ()
                           if p["status"] == "occupied" and not p.get("id")
                           and f"hand:{p['screenSlot']}" not in rec["reusedIdentityAt"]}
                if self.state.session and unknown:
                    self.state.session.observe({"self": {}}, hand=unknown)
                # Reconciliation is atomic. Even a scheduled read must remain pending
                # if its observations were not committed to the ledger.
                self.mark_holdings_dirty(*plan)
                self.save()
                self.log({"screen": "preparation", "round": rnd, "decision": "calibration",
                          "result": {**rec, "reads": plan, "hand": scan["hand"]}})
                return {"applied": False, "scanMs": scan_ms + scan["totalMs"], "reads": plan}
            if before is not None and self.shop_may_have_changed(before):
                self.facts["shopStale"] = True
                if self._paid_shop is not None and not self._paid_shop.frozen:
                    self._paid_shop = None
            if scan["board"] is not None and scan.get("remaining") is not None:
                # The board scan just reconciled occupants with remaining
                # slots. Carry that verified count into the same prep plan.
                s["self"]["deployCount"] = s["self"]["deployCap"] - scan["remaining"]
                if "unread" in s:
                    s["unread"] = [key for key in s["unread"] if key != "self.deployCount"]
            if "board" in plan:
                self.state.layout_step = None
            scan_ms += scan["totalMs"]
        elif carried:
            review_hints(self.track, rnd, board["stageId"], unchanged, reused=carried)
        self.state.dirty_areas.clear()
        self.state.dirty_rack_slots = None
        self.state.holdings_round = rnd
        if self.state.session is None:
            self.start_simulation(self.screen_state(s))
        elif plan:
            self.observe_holdings(scan, rec["newPiecesAt"])
        elif self.track.layout_changed:
            self.sync_holdings()
        if plan and scan["temp"] is not None:
            self.state.resolve_doll(self.track)
            resolve_command_merge(self.track, self.state.pending_command_merge)
            self.state.pending_command_merge = None
        if self.state.dirty_areas:
            self.facts["holdingsApplied"] = False
        self._fresh_opening = False
        return {"scanMs": scan_ms, "boardSource": scan["boardSource"] if plan else "track",
                **({"fieldIdentities": scan.get("fieldIdentities", 0)} if plan and scan["facingSource"] == "field" else {}),
                "facingSource": scan["facingSource"] or "track" if plan else "track", "reads": plan,
                **({key: scan[key] for key in ("handSlots", "boardTiles", "reusedSlots", "inspectedTiles")
                    if scan.get(key) is not None and scan[key] != {}} if plan else {}),
                **({"carriedAreas": sorted(carried)} if carried else {}),
                **({"projectedPool": draws} if draws else {}),
                **({"projectedGrant": dict(kind=gain[0], slot=gain[1], id=gain[2])} if gain else {}),
                **({"rackSlots": rack_slots} if rack_slots is not None else {}),
                **({"trackDiff": track_diff} if plan and track_diff else {})}

    def io_layout(self):
        step, baseline = self.state.layout_step, self.state.layout_before
        rnd, stage = self.observed["match"]["round"], self.observed["match"]["stageId"]
        self._pending_step = step if step and "uid" in step else None
        scope = self._pending_step or baseline or step
        if (scope.get("stageId"), scope.get("round")) != (stage, rnd):
            raise Stop(f"Round {rnd}: interrupted layout belongs to round {scope.get('round')} on {scope.get('stageId')}")
        self.facts.update(layoutBaseline=baseline is not None, layoutPending=self._pending_step is not None,
                          layoutDirty="board" in self.state.dirty_areas,
                          layoutDelta=self.observed["self"].get("deployCount") != self.track.deployed_chess_count())

    def io_layout_batch(self):
        from .layout_recovery import recover_layout_batch
        board = self.board_calibration(self.observed["match"]["stageId"])
        result = recover_layout_batch(self.tasker, self.reader, board, self.track, self.state.layout_before,
                                      self.observed, self._pending_step)
        self.log({"screen": "preparation", "round": self.state.round, "decision": "layout recovery", "result": result})

    def io_layout_step(self):
        from .layout_recovery import recover_layout_step
        board = self.board_calibration(self.observed["match"]["stageId"])
        result = recover_layout_step(self.tasker, self.reader, board, self.track, self._pending_step,
                                     self.observed, self.state.layout_before)
        self.log({"screen": "preparation", "round": self.state.round, "decision": "layout step recovery", "result": result})

    def io_layout_clear(self):
        self.state.layout_step = self.state.layout_before = None
        self.save()

    def refresh_dirty_holdings(self, s, *, shop_view=None, force=False, keep_open=False):
        rnd = s["match"]["round"]
        holdings = self.refresh_holdings(s, self.board_calibration(s["match"]["stageId"]), shop_view=shop_view,
                                         force=force, lazy_view=not (force or keep_open))
        self.log({"screen": "preparation", "round": rnd, "decision": "holdings refresh", "result": holdings})
        self.save()
