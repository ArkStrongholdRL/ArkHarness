"""Reconcile visible holdings with persistent identities and equipment."""

from base64 import b64encode

from ..core.actions import ACT, TEMP
from ..core.errors import Retry, Stop
from .prep_holdings import ITEM_GRANTS, prep_read_details, scheduled_rack_slot


class LiveLedgerMixin:
    """Prepare inventory inputs and consume the observations selected by Pipeline."""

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

    def uncertain_receipt(self, receipt, action, st):
        """An input receipt alone cannot establish the resulting inventory."""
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

    def tactic_chess_purchase(self, chess_id):
        # A copy that completes a merge turns elite by itself and leaves the tactic unused.
        if (chess_id and self.state.tactic_upgrades.get("chess") and not self.gd.is_golden(chess_id)
                and not self.track._completes_chess_merge(chess_id)):
            return self.gd.golden_id_of(chess_id)
        return None

    def record_gain(self, action, st, chess_id):
        """The ledger applies every known gain, merges included. Screen reads resolve only random rolls."""
        if not chess_id:
            return self.track.apply(action, st, after_buy=self.apply_tactic_purchase)
        buying = ACT["BUY"] <= action < ACT["SELL"]
        if buying and self.track._handslot("chess") < 0:
            # The game sells no operator into a full hand, so the tracked hand is wrong.
            self.mark_holdings_dirty("hand")
            return True
        upgraded = self.tactic_chess_purchase(chess_id) if buying else None
        if upgraded:
            self.state.tactic_upgrades["chess"] -= 1
        return self.track._acquire_chess(upgraded or chess_id, "buy" if buying else "reward", st) is not None

    def record_purchase(self, purchase):
        """Enter a purchase into the ledger, merges included."""
        st, i = purchase["state"], purchase["slot"]
        offer = st["self"]["shop"]["slots"][i]
        item = (self.gd.item(offer["id"]) or {}) if offer["kind"] == "item" else {}
        consume_equip = (item.get("kind") or "").startswith("consume_on_equip")
        # These items take effect when equipped. A plain purchase just fills a known rack slot.
        predictable_rack_slot = (consume_equip and not self.state.tactic_upgrades.get("item")
                                 and self.track._handslot("item") >= 0
                                 and not any(self.track.temp[TEMP:])
                                 and not self.track._completes_item_merge(offer["id"])
                                 and self.track._item_fusion_partner(offer["id"]) is None)
        if not self.record_gain(ACT["BUY"] + i, st, offer["id"] if offer["kind"] == "chess" else None):
            self.note_uncertain_action(ACT["BUY"] + i, st)
        if consume_equip and not predictable_rack_slot:
            self.mark_holdings_dirty("temp")

    @staticmethod
    def purchase_landed(purchase, s):
        """True or False as the shop observation shows it; None when it shows neither."""
        own, i = s["self"], purchase["slot"]
        shop = own["shop"]
        if s["match"]["round"] != purchase["round"]:
            return None
        if purchase["merge"] and (shop.get("rewardPending") or shop.get("rewardOffer")):
            return True
        offers = shop.get("slots") or []
        offer = offers[i] if i < len(offers) else None
        if offer and offer.get("sold"):
            return True
        same = bool(offer) and offer.get("id") == purchase["state"]["self"]["shop"]["slots"][i]["id"]
        if same and own.get("funds") == purchase["funds"]:
            return False
        if not same and purchase["price"] and own.get("funds") == purchase["funds"] - purchase["price"]:
            return True
        return None

    def settle_purchase(self, s):
        """Resolve the clicked purchase from the observation the next decision reads anyway."""
        purchase = self.state.pending_purchase
        if not purchase:
            return
        landed = self.purchase_landed(purchase, s)
        if landed:
            self.record_purchase(purchase)
            self.note_track_gifts()
        elif landed is None:
            self.note_uncertain_action(ACT["BUY"] + purchase["slot"], purchase["state"])
        else:
            self.backend.purchase_failed(self.state.game, purchase["round"])
        self.state.pending_purchase = None
        self.save()
        if not landed:
            self.log({"screen": "preparation", "round": s["match"]["round"], "decision": "purchase not recorded",
                      "result": {"slot": purchase["slot"], "landed": landed}})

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

    def refresh_holdings(self, s, board, *, shop_view=None, read_plan=None, force=False, lazy_view=False):
        """Build the round roster from the screen and refresh changed areas between decisions."""
        from ..screen.holdings import reconcile_holdings, scan_holdings

        rnd = s["match"]["round"]
        funds = s["self"]["funds"]
        shop = s["self"]["shop"]
        observation, image = getattr(self.reader, "preparation_frame", (None, None))
        self.reader.preparation_frame = (None, None)
        frame = image if observation is s and shop_view is None else None
        if (shop_view is None and (self._shop_open or frame is not None) and type(funds) is int
                and (shop.get("slots") or shop.get("rewardPending"))):
            shop_view = {"round": rnd, "funds": funds, "expanded": True}
        previous, plan, _ = read_plan if read_plan is not None else self.holdings_plan(s, force=force)
        for area in self.state.dirty_areas:
            plan[area] = "uncertain change in this area"
        if previous != rnd:
            plan.setdefault("hand", "round roster")
            plan.setdefault("board", "round roster")
        if previous == rnd - 1:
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
            if force:
                self.track.reviews.clear()
            known_summons = tuple(
                i for i, p in enumerate(self.track.hand) if p and p.kind == "token")
            self.reader.ledger_carriers = {tuple(map(int, key.split(","))): piece.id
                                           for key, piece in self.track.board.items() if piece.items}
            scan = scan_holdings(self.tasker, self.reader, board, areas=set(plan), rack_slots=rack_slots,
                                 reviewed=self.track.reviewed_slots(rnd),
                                 saved_ids={tuple(map(int, k.split(","))): p.id for k, p in self.track.board.items()
                                            if p.kind == "chess" and previous == rnd and not force},
                                 saved_facings={tuple(map(int, k.split(","))): p.dir for k, p in self.track.board.items()
                                                if p.kind == "chess" and p.dir},
                                 board_summons={tuple(map(int, k.split(","))): p.dir for k, p in self.track.board.items()
                                                if p.kind == "token"},
                                 known_summons=known_summons,
                                 shop_view=shop_view, keep_shop_open=shop_view is not None,
                                 shop_frame=frame, deployed=s["self"].get("deployCount"),
                                 deploy_cap=s["self"].get("deployCap"), lazy_view=lazy_view)
            if view := scan.get("shopView"):
                self._shop_open = view["expanded"]
            if (scan["round"], scan["funds"]) != (rnd, s["self"]["funds"]):
                raise Retry("preparation round or funds changed during holdings refresh")
            rec = reconcile_holdings(self.track, scan, deploy_cap=s["self"]["deployCap"])
            self.facts["holdingsApplied"] = rec["applied"]
            # What the screen disagreed with, so trusting the tracker between reads can be audited from the log.
            track_diff = {key: rec[key] for key in ("newPiecesAt", "missing", "kept", "droppedItems") if rec.get(key)}
            self.publish_disagreements(rec.get("kept"))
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

    def refresh_dirty_holdings(self, s, *, shop_view=None, force=False):
        rnd = s["match"]["round"]
        holdings = self.refresh_holdings(s, self.board_calibration(s["match"]["stageId"]), shop_view=shop_view,
                                         force=force, lazy_view=not force)
        self.log({"screen": "preparation", "round": rnd, "decision": "holdings refresh", "result": holdings})
        self.save()
