"""Holdings synchronization, merge recovery, and ledger updates for live runs."""

from collections import defaultdict

from .checkpoint import snapshot_holdings
from .encode.encoder import ACT, HAND, TEMP
from .layout import as_tile, tile_key
from .prep_holdings import AREAS, ITEM_GRANTS, prep_read_details, prep_read_plan, scheduled_rack_slot


class Stop(RuntimeError):
    """The current request cannot run with the available configuration or state."""


class Unsupported(Stop):
    """A decision whose executor is not wired yet."""


class Retry(RuntimeError):
    """Resume dispatch from a fresh screen observation."""


class LiveLedgerMixin:
    """Bookkeeping, grant-merge detection, and holdings refresh helpers for Live."""

    @staticmethod
    def single_tactic_grant_bond(buffs):
        if (len(buffs) != 1 or buffs[0]["key"] != "single_special_choice_gain_bond_chess"
                or buffs[0].get("bb", {}).get("count") != 1):
            return None
        return (buffs[0].get("bbStr") or {}).get("bond")

    def read_single_tactic_grant(self, st, buffs):
        """Record one direct recruitment from its predicted hand slot."""
        match = st["match"]
        rnd = match["round"]
        bond = self.single_tactic_grant_bond(buffs)
        if self.state.holdings_round != rnd - 1 or not bond:
            return None
        deployed = self.track.deployed_chess_count()
        plan = prep_read_plan(self.track, self.state.band_id, rnd, self.state.holdings_round, deployed)
        if "hand" in plan:
            return None
        return self.read_direct_hand_gain(st, bond=bond)

    def read_direct_hand_gain(self, st, *, bond=None, sale=False, shop_view=None):
        from .screen.hand import read_hand
        from .screen.shop import set_shop_open

        rnd, stage = st["match"]["round"], st["match"]["stageId"]
        cap = (self.gd.stage(stage) or {}).get("options", {}).get("characterLimit")
        slot = self.track._handslot("chess")
        if {"hand", "board"}.intersection(self.state.dirty_areas) or cap is None:
            return None
        if any(piece and piece.kind != "item" for piece in self.track.temp[TEMP:]):
            return None
        candidates = self.grant_merge_candidates(bond)
        if slot < 0 and not candidates:
            return None
        try:
            view = shop_view or set_shop_open(self.tasker, False)["after"]
            self._shop_open = False
            merge_slots = {loc["idx"] for sources in candidates.values() for loc in sources
                           if loc["area"] == "hand"}
            slots = [slot] if slot >= 0 else sorted(merge_slots) or [HAND - 1]
            read = read_hand(self.tasker, self.reader, slots, skip_bare=True)
            if (read["round"], read["stageId"], read["funds"]) != (rnd, stage, view["funds"]):
                return None
            remaining = max(cap, self.state.deploy_cap_floor) - self.track.deployed_chess_count()
            observed = read["slots"][0]
            if slot >= 0 and read["remaining"] == remaining and observed["status"] == "occupied":
                if grant := self.record_hand_grant(st, observed["id"], slot, bond, sale):
                    return grant
            return self.read_grant_merge(st, read, candidates, remaining, slot, sale)
        except RuntimeError:
            return None

    def record_hand_grant(self, st, cid, slot, bond, sale):
        operator = self.gd.chess(cid)
        if (not operator or self.gd.is_golden(cid)
                or bond is not None and bond not in (operator.get("bonds") or ())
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

    def read_grant_merge(self, st, read, candidates, remaining, slot, sale):
        from .screen.board_read import inspect_board_positions
        from .screen.hand import read_hand

        hud = (read["round"], read["funds"], read["remaining"])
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
            if missing := slots - observed.keys():
                extra = read_hand(self.tasker, self.reader, sorted(missing), skip_bare=True)
                if (extra["round"], extra["funds"], extra["remaining"], extra["stageId"]) != (*hud, read["stageId"]):
                    return None
                observed.update((row["screenSlot"], row) for row in extra["slots"])
            hand_target = None if tiles else max(slots, default=None)
            if not tiles and hand_target is None:
                continue
            if any(observed[i]["id"] != elite if i == hand_target else observed[i]["status"] != "empty" for i in slots):
                continue
            target = None
            if tiles:
                board = self.board_calibration(read["stageId"])
                visible = inspect_board_positions(self.tasker, self.reader, board, list(tiles), hud)
                matched = [point for point, piece in visible.items() if piece and piece["id"] == elite]
                if len(matched) != 1 or any(piece for point, piece in visible.items() if point not in matched):
                    continue
                target = matched[0]
            equipped = any(loc["piece"].items for loc in sources)
            gained = self.track._acquire_chess(cid, "sell" if sale else "choice", st)
            if target is not None:
                self.track.move(gained.uid, target, tiles[target])
            if equipped:
                self.mark_holdings_dirty("temp")
            return {"id": elite, "handSlot": hand_target, "merged": True, "tile": target}
        return None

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

    def recover_untracked_merge(self, s, deployed, shop_view):
        from .screen.board_read import inspect_board_positions
        from .screen.shop import set_shop_open

        if ("hand" not in self.state.dirty_areas
                or self.track.deployed_chess_count() - deployed != 1):
            return None, shop_view
        match, own = s["match"], s["self"]
        if any(type(own.get(field)) is not int for field in ("funds", "deployCap")):
            return None, shop_view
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
        if not candidates:
            return None, shop_view
        board = self.board_calibration(match["stageId"])
        hud = (match["round"], own["funds"], own["deployCap"] - deployed)
        outcome = None
        if shop_view is None:
            shop_view = set_shop_open(self.tasker, False)["after"]
        self._shop_open = False
        try:
            for elite, keys in candidates:
                tiles = [tuple(map(int, key.split(","))) for key in keys]
                visible = inspect_board_positions(self.tasker, self.reader, board, tiles, hud)
                if not all(tile in visible for tile in tiles):
                    continue
                occupied = [key for key, tile in zip(keys, tiles) if (visible[tile] or {}).get("id") == elite]
                empty = [key for key, tile in zip(keys, tiles) if visible[tile] is None]
                if len(occupied) == len(empty) == 1:
                    outcome = (elite, occupied[0], empty[0])
                    break
        except RuntimeError:
            return None, shop_view
        if outcome is None:
            return None, shop_view
        elite, occupied, empty = outcome
        self.track.board[occupied] = self.track._new("chess", elite, dir=self.track.board[occupied].dir)
        del self.track.board[empty]
        return {"id": elite, "observed": occupied, "cleared": empty}, shop_view

    def finish_board_merges(self, stage):
        """Resolve ambiguous merge positions before a prep decision can use them."""
        from .screen.deploy import resolve_drag_source

        pending = self.state.pending_board_merges
        rnd = self.state.round
        for merge in tuple(pending):
            sources = merge["sources"]
            elite = merge["id"]
            if len(sources) == 1:
                key, = sources
                source = "tracked purchases"
            else:
                predicted = [key for key in sources if key in self.track.board]
                if len(predicted) != 1 or self.track.board[predicted[0]].id != elite:
                    raise Stop(f"Round {rnd}: drag candidates {list(sources)} disagree with the ledger for {elite}")
                piece = self.track.board[predicted[0]]
                candidates = tuple(as_tile(key) for key in sources)
                try:
                    tile = resolve_drag_source(self.tasker, self.board_calibration(stage), candidates,
                                               self.gd.tier_of(elite))
                except (RuntimeError, ValueError) as error:
                    raise Stop(f"Round {rnd}: {error}") from error
                key = tile_key(tile)
                self.track.move(piece.uid, tile, sources[key])
                source = "MaaFW drag source"
            pending.pop(0)
            self.save()
            self.log({"screen": "preparation", "round": rnd, "decision": "board merge",
                      "result": {"ids": [elite], "source": source, "tile": key, "candidates": list(sources)}})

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

    def refresh_holdings(self, s, board, *, shop_view=None):
        """Carry the ledger into prep and read only areas affected by unknown changes."""
        from .screen.holdings import reconcile_holdings, scan_holdings

        rnd = s["match"]["round"]
        funds = s["self"]["funds"]
        shop = s["self"]["shop"]
        if (shop_view is None and self._shop_open and type(funds) is int
                and (shop.get("slots") or shop.get("rewardPending"))):
            shop_view = {"round": rnd, "funds": funds, "expanded": True}
        previous = self.state.holdings_round or self.state.preview_round
        deployed = s["self"].get("deployCount")
        fresh_checkpoint = (self.a.start == "resume" and self.gd.mode.get("type") == "MULTI"
                            and self.state.pending_action is None and not self._uids())
        if (self._fresh_opening or fresh_checkpoint) and rnd == 1 and deployed == 0 and previous is None:
            # Start from the empty ledger and let the normal grant rules select any areas to read.
            previous = 0
            if fresh_checkpoint:
                self.state.dirty_areas = []
        plan, grants = prep_read_details(self.track, self.state.band_id, rnd, previous, deployed)
        if (grants == 1 and not self.state.dirty_areas and not self.initial_holding_ids
                and plan == {"hand": "operator grant at prep start", "temp": "a merge could return equipped items",
                             "board": "fielded operator could merge"}):
            from .screen.shop import set_shop_open

            original_view = set_shop_open(self.tasker, False)
            try:
                gain = self.read_direct_hand_gain(s, shop_view=original_view["after"])
                if gain is not None:
                    self.track.replenish_summons()
                    self.state.holdings_round = previous = rnd
                    self.save()
                    plan.clear()
                    self.log({"screen": "preparation", "round": rnd, "decision": "prep operator grant", "result": gain})
            finally:
                shop_view = original_view["after"]
                if original_view["before"]["expanded"]:
                    shop_view = set_shop_open(self.tasker, True)["after"]
                self._shop_open = shop_view["expanded"]
        for area in self.state.dirty_areas:
            plan[area] = "uncertain change in this area"
        for slot in self.initial_holding_ids:
            area = slot.partition(":")[0]
            if area in AREAS:
                plan.setdefault(area, "verify supplied holding ID")
        if previous == rnd - 1 and "board" not in plan:
            self.track.replenish_summons()
        scan_ms = 0
        rack_slots = None
        if plan:
            scheduled = None
            if ("temp" in plan and self.state.dirty_rack_slot is not None
                    and not any(key.startswith("temp:") for key in self.initial_holding_ids)):
                rack_slots = [self.state.dirty_rack_slot]
                plan["temp"] = "single equipment grant"
            elif plan.get("temp") == "scheduled fixed equipment":
                scheduled = scheduled_rack_slot(self.track, self.state.band_id, rnd)
                if scheduled is not None:
                    rack_slots = [scheduled[0]]
            layout = self.board_ledger(rnd) if "board" in plan else None
            known_summons = tuple(i for i, p in enumerate(self.track.hand) if p and p.kind == "token")
            try:
                scan = scan_holdings(self.tasker, self.reader, board, areas=set(plan), rack_slots=rack_slots,
                                     known_layout=layout, known_summons=known_summons,
                                     shop_view=shop_view, keep_shop_open=shop_view is not None)
            except RuntimeError as error:
                if layout is not None:
                    try:
                        scan = scan_holdings(self.tasker, self.reader, board, areas=set(plan), rack_slots=rack_slots,
                                             known_layout=None, search_board=tuple(layout), allow_full=False,
                                             known_summons=known_summons,
                                             shop_view=shop_view, keep_shop_open=shop_view is not None)
                    except RuntimeError as fallback_error:
                        raise Retry(f"Round {rnd}: targeted holdings read failed: {fallback_error}") from fallback_error
                else:
                    raise Retry(f"Round {rnd}: targeted holdings read failed: {error}") from error
            if view := scan.get("shopView"):
                self._shop_open = view["expanded"]
            if scheduled is not None:
                observed = scan["temp"][0]
                if observed.get("id") != scheduled[1]:
                    rack_slots = None
                    plan["temp"] = "fixed equipment did not match predicted slot"
                    rack = scan_holdings(self.tasker, self.reader, board, areas={"temp"}, shop_view=view)
                    if (rack["round"], rack["funds"]) != (scan["round"], scan["funds"]):
                        raise Retry("preparation round or funds changed during rack refresh")
                    scan.update(temp=rack["temp"], rackSlots=None, totalMs=scan["totalMs"] + rack["totalMs"])
            if (scan["round"], scan["funds"]) != (rnd, s["self"]["funds"]):
                raise Retry("preparation round or funds changed during holdings refresh")
            rec = reconcile_holdings(self.track, scan, deploy_cap=s["self"]["deployCap"],
                                     confirmed_ids=self.initial_holding_ids)
            if rec["issues"]:
                self.log({"screen": "preparation", "round": rnd, "decision": "calibration", "result": rec})
            if "board" in plan:
                self.state.layout_step = None
            scan_ms += scan["totalMs"]
        self.initial_holding_ids.clear()
        self.state.dirty_areas.clear()
        self.state.dirty_rack_slot = None
        self.state.holdings_round = rnd
        self._fresh_opening = False
        self.track.guessed.clear()
        self.track.gift_rack_slots.clear()
        self.track.unpredicted.clear()
        return {"scanMs": scan_ms, "boardSource": scan["boardSource"] if plan else "track",
                "facingSource": scan["facingSource"] or "track" if plan else "track", "reads": plan,
                **({"rackSlots": rack_slots} if rack_slots is not None else {})}

    def recover_preparation_layout(self, s):
        from .layout_recovery import recover_layout_batch, recover_layout_step

        step, baseline = self.state.layout_step, self.state.layout_before
        rnd, stage = s["match"]["round"], s["match"]["stageId"]
        count = s["self"].get("deployCount")
        board = self.board_calibration(stage)
        pending = step if step and "uid" in step else None
        scope = pending or baseline or step
        if (scope.get("stageId"), scope.get("round")) != (stage, rnd):
            raise Stop(f"Round {rnd}: interrupted layout belongs to round {scope.get('round')} on {scope.get('stageId')}")
        try:
            if baseline is not None and ("board" in self.state.dirty_areas
                                         or count != self.track.deployed_chess_count()):
                result = recover_layout_batch(self.tasker, self.reader, board, self.track, baseline, s, pending)
                decision = "layout recovery"
            elif pending:
                result = recover_layout_step(self.tasker, self.reader, board, self.track, pending, s, baseline)
                decision = "layout step recovery"
            else:
                result = None
        except (RuntimeError, ValueError) as error:
            self.state.layout_step = self.state.layout_before = None
            self.mark_holdings_dirty("board", "hand")
            self.save()
            self.log({"screen": "preparation", "round": rnd, "decision": "layout recovery fallback",
                      "result": {"reason": str(error)}})
            return
        self.state.layout_step = self.state.layout_before = None
        self.save()
        if result is not None:
            self.log({"screen": "preparation", "round": rnd, "decision": decision, "result": result})

    def refresh_dirty_holdings(self, s, *, shop_view=None):
        rnd = s["match"]["round"]
        holdings = self.refresh_holdings(s, self.board_calibration(s["match"]["stageId"]), shop_view=shop_view)
        self.log({"screen": "preparation", "round": rnd, "decision": "holdings refresh", "result": holdings})
        self.save()
