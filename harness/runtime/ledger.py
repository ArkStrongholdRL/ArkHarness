"""Holdings synchronization, merge recovery, and ledger updates for live runs."""

from collections import defaultdict

from ..core.checkpoint import restore_track, snapshot_holdings
from ..core.actions import ACT, HAND, TEMP
from ..core.errors import Retry, Stop
from ..planning.layout import as_tile, tile_key
from .prep_holdings import ITEM_GRANTS, prep_read_details, scheduled_rack_slot


class LiveLedgerMixin:
    """Bookkeeping, grant-merge detection, and holdings refresh helpers for Live."""

    @staticmethod
    def single_tactic_grant_bond(buffs):
        if (len(buffs) != 1 or buffs[0]["key"] != "single_special_choice_gain_bond_chess"
                or buffs[0].get("bb", {}).get("count") != 1):
            return None
        return (buffs[0].get("bbStr") or {}).get("bond")

    def read_direct_hand_gain(self, st, *, sale=False):
        from ..screen.live_bridge import dispatch
        self._grant = None
        self._grant_state = st, sale
        dispatch(self, "Grant.Hand", self.facts)
        return self._grant

    def io_grant_hand(self):
        from ..screen.hand import read_hand

        slot = self.track._handslot("chess")
        candidates = self.grant_merge_candidates(None)
        slots = {loc["idx"] for sources in candidates.values() for loc in sources if loc["area"] == "hand"}
        if slot >= 0:
            slots.add(slot)
        read = read_hand(self.tasker, self.reader, sorted(slots) or [HAND - 1], skip_bare=True)
        cap = (self.gd.stage(read["stageId"]) or {}).get("options", {}).get("characterLimit") or 0
        remaining = max(cap, self.state.deploy_cap_floor) - self.track.deployed_chess_count()
        observed = next((row for row in read["slots"] if row["screenSlot"] == slot), None)
        self._grant_read = read, candidates, remaining, slot, observed
        self.facts.update(grantDirect=bool(observed and observed["status"] == "occupied"
                                           and read["remaining"] == remaining))

    def io_grant_direct(self):
        st, sale = self._grant_state
        _, _, _, slot, observed = self._grant_read
        self._grant = self.record_hand_grant(st, observed["id"], slot, sale)

    def record_hand_grant(self, st, cid, slot, sale):
        operator = self.gd.chess(cid)
        if (not operator or self.gd.is_golden(cid)
                or self.track._completes_chess_merge(cid)):
            return None
        effects = [self.gd.garrison(gid) or {} for gid in operator.get("garrisonIds") or ()]
        on_gain = [effect for effect in effects if effect.get("eventType") == "SERVER_GAIN"]
        if any(effect.get("effectType") not in ITEM_GRANTS for effect in on_gain):
            return None
        self.track._acquire_chess(cid, "sell" if sale else "choice", st)
        if on_gain:
            self.mark_holdings_dirty("temp")
        return {"id": cid, "handSlot": slot}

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

    def mark_unknown_sale_grant(self):
        self.mark_holdings_dirty("hand")
        if self.grant_can_merge_on_board():
            self.mark_holdings_dirty("board", "temp")
        self.state.tracked_deploy_count_round = None

    def finish_sale_grant(self, s):
        rnd = s["match"]["round"]
        grant = self.read_direct_hand_gain(s, sale=True) if self.state.pending_sale_grant == rnd else None
        if grant is None:
            self.mark_unknown_sale_grant()
        self.track.unpredicted[:] = [event for event in self.track.unpredicted
                                    if event[:2] != ("sell", "SERVER_MOST_BOND")]
        self.state.pending_sale_grant = None
        self.save()
        self.log({"screen": "prep", "round": rnd, "decision": "sale operator grant",
                  "result": grant or {"reads": self.state.dirty_areas}})

    def io_grant_candidates(self):
        read, candidates, remaining, slot, _ = self._grant_read
        self._grant_pairs = []
        observed = {row["screenSlot"]: row for row in read["slots"]}
        for cid, sources in candidates.items():
            elite = self.gd.golden_id_of(cid)
            tiles = {tuple(map(int, loc["key"].split(","))): loc["piece"].dir
                     for loc in sources if loc["area"] == "board"}
            if read["remaining"] != remaining + max(0, len(tiles) - 1):
                continue
            slots = {loc["idx"] for loc in sources if loc["area"] == "hand"}
            if slot >= 0:
                slots.add(slot)
            hand_target = None if tiles else max(slots, default=None)
            if not tiles and hand_target is None:
                continue
            if any(observed[i]["id"] != elite if i == hand_target else observed[i]["status"] != "empty" for i in slots):
                continue
            self._grant_pairs.append((cid, elite, sources, tiles, hand_target))
        self.facts.update(grantMatches=len(self._grant_pairs))
        self._grant_target = None

    def io_grant_tiles(self):
        (_, _, _, tiles, _), = self._grant_pairs
        self.facts.update(grantTiles=len(tiles))

    def io_grant_inspect(self):
        from ..screen.board_read import inspect_board_positions

        (_, elite, _, tiles, _), = self._grant_pairs
        read = self._grant_read[0]
        hud = (read["round"], read["funds"], read["remaining"])
        board = self.board_calibration(read["stageId"])
        visible = inspect_board_positions(self.tasker, self.reader, board, list(tiles), hud)
        occupied = [point for point in tiles if visible[point]]
        if len(occupied) != 1 or visible[occupied[0]]["id"] != elite:
            raise Stop(f"Could not identify {elite} on grant tiles {list(tiles)}")
        self._grant_target = occupied[0]

    def io_grant_record(self):
        st, sale = self._grant_state
        (cid, elite, sources, tiles, hand_target), = self._grant_pairs
        target = self._grant_target
        equipped = any(loc["piece"].items for loc in sources)
        gained = self.track._acquire_chess(cid, "sell" if sale else "choice", st)
        if target is not None:
            self.track.move(gained.uid, target, tiles[target])
        if equipped:
            self.mark_holdings_dirty("temp")
        self._grant = {"id": elite, "handSlot": hand_target, "merged": True, "tile": target}

    def uncertain_receipt(self, receipt, action, st):
        """The click was verified on screen but bookkeeping disagrees: trust the screen, mark the area for a re-read."""
        self.note_uncertain_action(action, st)
        return {**receipt, "bookkeeping": "uncertain; affected holdings are re-read before the next decision"}

    def mark_holdings_dirty(self, *areas):
        self.state.dirty_areas = sorted(set(self.state.dirty_areas).union(areas))
        if "temp" in areas:
            self.state.dirty_rack_slot = None

    def note_track_gifts(self):
        item_gifts = []
        for _, effect, _ in self.track.unpredicted + self.track.guessed:
            if effect in ITEM_GRANTS:
                item_gifts.append(effect)
            else:
                self.mark_holdings_dirty("hand")
        if not item_gifts:
            return
        rack_was_clean = "temp" not in self.state.dirty_areas
        previous_slot = self.state.dirty_rack_slot
        self.mark_holdings_dirty("temp")
        slots = self.track.gift_rack_slots
        if item_gifts == ["SERVER_POOL_EQUIP"] and len(slots) == 1:
            slot = slots[0]
            if rack_was_clean or previous_slot == slot:
                self.state.dirty_rack_slot = slot

    def chess_gain_areas(self, chess_id):
        areas = {"hand"}
        chess = self.gd.chess(chess_id) or {}
        effects = [self.gd.garrison(gid) or {} for gid in chess.get("garrisonIds") or []]
        if any(e.get("eventType") == "SERVER_GAIN"
               and (e.get("effectKey") or e.get("effectType")) in ITEM_GRANTS for e in effects):
            areas.add("temp")
        if self.track._completes_chess_merge(chess_id):
            for loc in self.track._chess_locs():
                if loc["piece"].id == chess_id:
                    if loc["area"] == "board":
                        areas.add("board")
                    if loc["piece"].items:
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

    def tactic_chess_purchase(self, chess_id):
        if chess_id and self.state.tactic_upgrades.get("chess") and not self.gd.is_golden(chess_id):
            return self.gd.golden_id_of(chess_id)
        return None

    def apply_confirmed_gain(self, action, st, chess_id):
        purchased_chess_id = self.tactic_chess_purchase(chess_id) if ACT["BUY"] <= action < ACT["SELL"] else None
        acquired_id = purchased_chess_id or chess_id
        consumed = self.track.merge_chess_sources(acquired_id) if acquired_id else []
        sources = {loc["key"]: loc["piece"].dir for loc in consumed if loc["area"] == "board"}
        hand_slots = [loc["idx"] for loc in consumed if loc["area"] == "hand"]
        before = snapshot_holdings(self.track) if len(sources) > 1 else None
        if not self.track.apply(action, st, after_buy=self.apply_tactic_purchase, purchased_chess_id=purchased_chess_id):
            return False
        if purchased_chess_id:
            self.state.tactic_upgrades["chess"] -= 1
        if before is not None or sources and hand_slots:
            self.state.pending_board_merges.append(
                {"id": self.gd.golden_id_of(chess_id), "sources": sources, "before": before, "handSlots": hand_slots})
        return True

    def apply_tactic_purchase(self, piece):
        remaining = self.state.tactic_upgrades.get(piece.kind, 0)
        if not remaining or self.gd.is_golden(piece.id):
            return
        if piece.kind == "chess":
            upgraded = self.gd.golden_id_of(piece.id)
        else:
            item = self.gd.item(piece.id) or {}
            upgraded = item.get("upgradeChessId") or item.get("goldenId")
            if not self.gd.item(upgraded):
                return
            self.mark_holdings_dirty("temp")
        if upgraded:
            piece.id = upgraded
            self.track._recompute()
            self.state.tactic_upgrades[piece.kind] = remaining - 1

    def io_deploy_delta(self):
        own = self.observed["self"]
        self._delta = dict(observed=own["deployCount"], tracked=self.track.deployed_chess_count(), merge=None)
        self.facts.update(handDirty="hand" in self.state.dirty_areas,
                          lostCount=self._delta["tracked"] - self._delta["observed"],
                          deltaHud=all(type(own.get(field)) is int for field in ("funds", "deployCap")))

    def io_delta_candidates(self):
        pairs = defaultdict(list)
        for key, piece in self.track.board.items():
            if piece.kind == "chess" and not self.gd.is_golden(piece.id):
                pairs[self.gd.base_id_of(piece.id)].append(key)
        candidates = []
        token_owners = {piece.owner for piece in (*self.track.board.values(), *self.track.hand, *self.track.temp)
                        if piece and piece.kind == "token"}
        for base, keys in pairs.items():
            elite = self.gd.golden_id_of(base)
            if len(keys) != 2 or not elite or self.gd.merge_count(base) != 3:
                continue
            if (any(self.track.board[key].items or self.track.board[key].uid in token_owners for key in keys)
                    or self.track._placeable_tokens(elite)):
                continue
            candidates.append((elite, keys))
        self._pairs = candidates
        self.facts.update(pairCount=len(candidates))

    def io_delta_inspect(self):
        from ..screen.board_read import inspect_board_positions

        (elite, keys), = self._pairs
        match, own = self.observed["match"], self.observed["self"]
        hud = (match["round"], own["funds"], own["deployCap"] - own["deployCount"])
        board = self.board_calibration(match["stageId"])
        tiles = [as_tile(key) for key in keys]
        visible = inspect_board_positions(self.tasker, self.reader, board, tiles, hud)
        occupied = [key for key in keys if (visible[as_tile(key)] or {}).get("id") == elite]
        empty = [key for key in keys if visible[as_tile(key)] is None]
        if len(occupied) != 1 or len(empty) != 1:
            raise Stop(f"Cannot locate {elite} on the two recorded tiles {keys}")
        self.track.board[occupied[0]] = self.track._new("chess", elite, dir=self.track.board[occupied[0]].dir)
        del self.track.board[empty[0]]
        self._delta["merge"] = {"id": elite, "observed": occupied[0], "cleared": empty[0]}

    def io_delta_record(self):
        self.save()
        self.log({"screen": "preparation", "round": self.state.round, "decision": "deployment count recovery",
                  "result": self._delta})

    def io_merge(self):
        self.facts.update(sourceCount=len(self.state.pending_board_merges[0]["sources"]))

    def io_merge_source(self):
        from ..screen.deploy import resolve_drag_source

        merge = self.state.pending_board_merges[0]
        sources, elite = merge["sources"], merge["id"]
        predicted = [self.track.board[key] for key in sources if key in self.track.board]
        if len(predicted) != 1 or predicted[0].id != elite:
            raise Stop(f"Round {self.state.round}: drag candidates {list(sources)} disagree with the ledger for {elite}")
        board = self.board_calibration(self.observed["match"]["stageId"])
        tile = resolve_drag_source(self.tasker, board, tuple(map(as_tile, sources)), self.gd.tier_of(elite),
                                   facings=tuple(sources.values()))
        self._shop_open = False
        before = merge.get("before")
        prior_count = sum(p["kind"] == "chess" for p in before["board"].values()) if before else None
        deployed = self.observed["self"]["deployCount"]
        self.facts.update(bothSources=tile is None, pendingMerges=len(self.state.pending_board_merges),
                          priorCountMatches=prior_count is not None and deployed == prior_count,
                          extraDeployed=deployed - self.track.deployed_chess_count() if deployed is not None else None)
        if tile is not None:
            self.track.move(predicted[0].uid, tile, sources[tile_key(tile)])

    def io_merge_restore(self):
        pending = self.state.pending_board_merges
        merge, = pending
        restore_track(self.track, {"track": merge["before"]})
        pending.clear()
        self._last_purchase = None
        self.facts.update(merges=False, expanded=self._shop_open)
        self.save()
        self.log({"screen": "preparation", "round": self.state.round, "decision": "restore unmerged pair",
                  "result": {"candidates": list(merge["sources"]), "deployCount": self.observed["self"]["deployCount"]}})

    def io_merge_record(self, source):
        pending = self.state.pending_board_merges
        merge = pending[0]
        keys = [k for k in merge["sources"] if k in self.track.board and self.track.board[k].id == merge["id"]]
        if len(keys) != 1:
            raise Stop(f"Missing unique ledger position for {merge['id']}")
        pending.pop(0)
        self.facts.update(merges=bool(pending), expanded=self._shop_open)
        self.save()
        self.log({"screen": "preparation", "round": self.state.round, "decision": "board merge",
                  "result": {"ids": [merge["id"]], "source": source, "tile": keys[0],
                             "candidates": list(merge["sources"])}})

    def board_ledger(self, rnd):
        layout = {tuple(map(int, tile.split(","))): (self.name(piece.id), piece.dir)
                  for tile, piece in self.track.board.items()}
        step = self.state.layout_step
        if step and step["round"] == rnd and step["target"] is not None:
            layout.setdefault(tuple(step["target"]), (self.name(step["id"]), None))
        return layout

    def apply_round_promotions(self, rnd):
        if type(rnd) is not int:
            return
        promotions = self.track.apply_due_promotions(rnd)
        if promotions:
            self.save()
            self.log({"screen": "preparation", "round": rnd, "decision": "Doctor Projection", "result": promotions})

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
        previous, plan, grants = self._read_plan
        self.facts.update(roundGap=previous is not None and 0 < previous < self.state.round - 1,
                          deployKnown=type(self.observed["self"].get("deployCount")) is int,
                          bandKnown=bool(self.gd.band(self.state.band_id)))
        self.facts.update(grants=grants, grantOnly=plan == {
            "hand": "operator grant at prep start", "temp": "a merge could return equipped items",
            "board": "fielded operator could merge"})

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

    def io_grant(self):
        gain = self.read_direct_hand_gain(self.observed)
        if not gain:
            raise Stop("Unidentified preparation grant")
        rnd = self.state.round
        self._read_plan = (rnd - 1, {}, 0)
        self.log({"screen": "preparation", "round": rnd, "decision": "prep operator grant", "result": gain})

    def refresh_holdings(self, s, board, *, shop_view=None, read_plan=None, force=False):
        """Carry the ledger into prep and read only areas affected by unknown changes."""
        from ..screen.holdings import reconcile_holdings, scan_holdings

        rnd = s["match"]["round"]
        funds = s["self"]["funds"]
        shop = s["self"]["shop"]
        if (shop_view is None and self._shop_open and type(funds) is int
                and (shop.get("slots") or shop.get("rewardPending"))):
            shop_view = {"round": rnd, "funds": funds, "expanded": True}
        previous, plan, _ = read_plan if read_plan is not None else self.holdings_plan(s, force=force)
        for area in self.state.dirty_areas:
            plan[area] = "uncertain change in this area"
        if previous == rnd - 1 and "board" not in plan:
            self.track.replenish_summons()
        scan_ms = 0
        rack_slots = None
        self.facts["holdingsApplied"] = True
        if plan:
            if not force and "temp" in plan and self.state.dirty_rack_slot is not None:
                rack_slots = [self.state.dirty_rack_slot]
                plan["temp"] = "single equipment grant"
            elif plan.get("temp") == "scheduled fixed equipment":
                scheduled = scheduled_rack_slot(self.track, self.state.band_id, rnd)
                if scheduled is not None:
                    rack_slots = [scheduled[0]]
            layout = self.board_ledger(rnd) if "board" in plan and not force else None
            known_summons = () if force else tuple(
                i for i, p in enumerate(self.track.hand) if p and p.kind == "token")
            scan = scan_holdings(self.tasker, self.reader, board, areas=set(plan), rack_slots=rack_slots,
                                 saved_hand={i: p.id for i, p in enumerate(self.track.hand) if p},
                                 saved_ids={tuple(map(int, k.split(","))): p.id for k, p in self.track.board.items()
                                            if p.kind == "chess"},
                                 saved_facings={tuple(map(int, k.split(","))): p.dir for k, p in self.track.board.items()
                                                if p.kind == "chess" and p.dir},
                                 board_summons={tuple(map(int, k.split(","))): p.dir for k, p in self.track.board.items()
                                                if p.kind == "token"},
                                 known_layout=layout, known_summons=known_summons,
                                 shop_view=shop_view, keep_shop_open=shop_view is not None)
            if view := scan.get("shopView"):
                self._shop_open = view["expanded"]
            if (scan["round"], scan["funds"]) != (rnd, s["self"]["funds"]):
                raise Retry("preparation round or funds changed during holdings refresh")
            rec = reconcile_holdings(self.track, scan, deploy_cap=s["self"]["deployCap"])
            self.facts["holdingsApplied"] = rec["applied"]
            if not rec["applied"]:
                # Reconciliation is atomic. Even a scheduled read must remain pending
                # if its observations were not committed to the ledger.
                self.state.dirty_areas = sorted(set(self.state.dirty_areas).union(plan))
                self.save()
                self.log({"screen": "preparation", "round": rnd, "decision": "calibration",
                          "result": {**rec, "reads": plan, "hand": scan["hand"]}})
                return {"applied": False, "scanMs": scan["totalMs"], "reads": plan}
            if "board" in plan:
                self.state.layout_step = None
            scan_ms += scan["totalMs"]
        self.state.dirty_areas.clear()
        self.state.dirty_rack_slot = None
        self.state.holdings_round = rnd
        self._fresh_opening = False
        self.track.guessed.clear()
        self.track.gift_rack_slots.clear()
        self.track.unpredicted.clear()
        return {"scanMs": scan_ms, "boardSource": scan["boardSource"] if plan else "track",
                **({"fieldIdentities": scan.get("fieldIdentities", 0)} if plan and scan["facingSource"] == "field" else {}),
                "facingSource": scan["facingSource"] or "track" if plan else "track", "reads": plan,
                **({"rackSlots": rack_slots} if rack_slots is not None else {})}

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

    def refresh_dirty_holdings(self, s, *, shop_view=None, force=False):
        rnd = s["match"]["round"]
        holdings = self.refresh_holdings(s, self.board_calibration(s["match"]["stageId"]), shop_view=shop_view,
                                         force=force)
        self.log({"screen": "preparation", "round": rnd, "decision": "holdings refresh", "result": holdings})
        self.save()
