"""Reconcile visible holdings with persistent identities and equipment."""

from base64 import b64encode
from collections import Counter

from ..core.actions import ACT, TEMP
from ..core.errors import Retry, Stop
from .prep_holdings import effect_rack_slots, item_grants, ITEM_GRANTS, prep_read_details, scheduled_rack_slot


class LiveLedgerMixin:
    """Prepare inventory inputs and consume the observations selected by Pipeline."""

    _probe_slots = frozenset()
    _plain_gain = None  # (game, round) of an operator gained since the last shop read without a merge in the ledger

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
            self.state.dirty_rack_slots = []
        if "hand" in areas:
            self.state.dirty_hand_slots = []

    def mark_rack_slots(self, slots):
        """Rescan only these rack slots. A whole-rack scan already owed stays whole."""
        whole = "temp" in self.state.dirty_areas and not self.state.dirty_rack_slots
        earlier = set(self.state.dirty_rack_slots)
        self.mark_holdings_dirty("temp")
        if slots and not whole:
            self.state.dirty_rack_slots = sorted(earlier.union(slots))

    def merging_operators(self, count):
        """Owned operators that ``count`` random recruits could complete a merge with."""
        owned = [(area, piece) for area, pieces in (("hand", self.track.hand), ("board", self.track.board.values()))
                 for piece in pieces if piece and piece.kind == "chess" and not self.gd.is_golden(piece.id)]
        copies = Counter(piece.id for _, piece in owned)
        return [(area, piece) for area, piece in owned if copies[piece.id] + count >= self.gd.merge_count(piece.id) > 0]

    def free_hand_slots(self, count):
        """Recruits fill the rightmost free hand slots. None when there are too few."""
        free = [i for i in range(len(self.track.hand) - 1, -1, -1) if self.track.hand[i] is None][:count]
        return sorted(free) if count > 0 and len(free) == count else None

    def recruit_slots(self, count):
        """The slots that describe the whole change, when no owned copy could merge with a recruit."""
        return None if self.merging_operators(count) else self.free_hand_slots(count)

    def merge_hidden_by(self, slots, scan):
        """A recruit that completed a merge leaves its slot empty or turns up elite. A slot the ledger has
        since filled with a later gain proves nothing, since that gain lands there when the recruit merged away."""
        seen = {row["screenSlot"]: row for row in scan["hand"] or ()}
        return bool(self.merging_operators(len(slots))) and any(
            self.track.hand[slot] is not None
            or (row := seen.get(slot, {})).get("status") != "occupied" or self.gd.is_golden(row.get("id"))
            for slot in slots)

    def mark_random_operators(self, count=1):
        """The one rule for random recruits, whatever granted them."""
        whole = "hand" in self.state.dirty_areas and not self.state.dirty_hand_slots
        earlier = set(self.state.dirty_hand_slots)
        free = self.free_hand_slots(count)
        if free and not whole:
            # A recruit seen in its slot proves nothing merged, so read that first and widen only if it is not there.
            self.mark_holdings_dirty("hand")
            self.state.dirty_hand_slots = sorted(earlier.union(free))
            return
        merging = self.merging_operators(count)
        areas = {"hand"} | {area for area, _ in merging}
        if any(piece.items for _, piece in merging):
            areas.add("temp")
        self.mark_holdings_dirty(*areas)

    def note_track_gifts(self):
        item_gifts, recruits = [], 0
        for event, effect, _ in self.track.unpredicted + self.track.guessed:
            if effect in ITEM_GRANTS:
                item_gifts.append(effect)
            elif event == "sell" and effect == "SERVER_MOST_BOND":
                recruits += 1
            else:
                self.mark_holdings_dirty("hand")  # How many an on-gain effect grants is not tracked.
        if recruits:
            self.mark_random_operators(recruits)
        if not item_gifts:
            return
        slots = self.track.gift_rack_slots
        single = item_gifts == ["SERVER_POOL_EQUIP"] and len(slots) == 1 and slots[0] is not None
        self.mark_rack_slots(slots if single else None)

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
        """Apply known gains and flag ambiguous merge positions for the next decision."""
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
        cid = upgraded or chess_id
        sources = self.track.merge_chess_sources(cid)
        if not buying and not sources and not self.promotion_offers_twice():
            self._plain_gain = self.state.game, self.state.round
        if sum(loc["area"] == "board" for loc in sources) > 1:
            self.mark_holdings_dirty("board")
        return self.track._acquire_chess(cid, "buy" if buying else "reward", st) is not None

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
        offer = purchase["state"]["self"]["shop"]["slots"][purchase["slot"]]
        if offer["kind"] == "chess" and not purchase["merge"]:
            self._plain_gain = self.state.game, purchase["round"]
        self.state.pending_purchase = None
        self.save()
        if not landed:
            self.log({"screen": "preparation", "round": s["match"]["round"], "decision": "purchase not recorded",
                      "result": {"slot": purchase["slot"], "landed": landed}})

    def promotion_offers_twice(self):
        """Whether one merge can open two free recruitments, so that the second one says nothing about the first pick."""
        buffs = (self.gd.band(self.state.band_id) or {}).get("buffs") or ()
        return any(buff.get("key") == "promote_char_extra_award" for buff in buffs)

    def note_missed_merge(self, s):
        """A free recruitment right after an operator was gained means that three copies merged. If the ledger saw no
        merge coming, one of its copies is missing or misnamed. It cannot tell which, so everything is read again."""
        gain, self._plain_gain = self._plain_gain, None
        shop = s["self"]["shop"]
        if gain != (self.state.game, s["match"]["round"]) or not (shop.get("rewardPending") or shop.get("rewardOffer")):
            return False
        self.mark_holdings_dirty("hand", "board", "temp")
        self.reader.preparation_frame = (None, None)  # the merge can still be playing on this frame
        self.save()
        self.log({"screen": "preparation", "round": s["match"]["round"], "decision": "merge missing from ledger",
                  "result": {"reads": list(self.state.dirty_areas)}})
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
        self._item_effects = []
        plan, grants = prep_read_details(self.track, self.state.band_id, rnd, previous, deployed,
                                         force=force, item_effects=self._item_effects)
        self._probe_slots = set()
        if (self.gd.mode.get("type") == "MULTI" and previous is not None and previous < rnd and "hand" not in plan
                and ("hand" not in self.state.dirty_areas or self.state.dirty_hand_slots)):
            # A teammate's beacon puts operators into our hand, which no command of ours records.
            owed = set(self.state.dirty_hand_slots)
            self._probe_slots = {i for i, piece in enumerate(self.track.hand) if piece is None} - owed
            if self._probe_slots:
                self.mark_holdings_dirty("hand")
                self.state.dirty_hand_slots = sorted(owed | self._probe_slots)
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

    def confirm_promotions(self, scan, doubted, board, shop_view):
        """Read the doubted slots again with model identities withheld, so their detail panels are opened."""
        from ..screen.holdings import scan_holdings
        areas = {key.split(":")[0] for key in doubted}
        slots = sorted(int(key.split(":")[1]) for key in doubted if key.startswith("hand:"))
        view = scan.get("shopView") or shop_view
        self.reader.doubted = doubted
        try:
            again = scan_holdings(self.tasker, self.reader, board, areas=areas, hand_slots=slots or None,
                                  shop_view=view, keep_shop_open=shop_view is not None)
        finally:
            self.reader.doubted = frozenset()
        if "hand" in areas:
            rows = {row["screenSlot"]: row for row in again["hand"]}
            scan["hand"] = [rows.get(row["screenSlot"], row) for row in scan["hand"]]
        if "board" in areas:
            scan["board"] = again["board"]
        scan["totalMs"] += again["totalMs"]
        if again.get("shopView"):
            scan["shopView"] = again["shopView"]

    def refresh_holdings(self, s, board, *, shop_view=None, read_plan=None, force=False, lazy_view=False):
        """Build the round roster from the screen and refresh changed areas between decisions."""
        from ..screen.holdings import reconcile_holdings, scan_holdings, unconfirmed_promotions

        rnd = s["match"]["round"]
        funds = s["self"]["funds"]
        shop = s["self"]["shop"]
        observation, image = getattr(self.reader, "preparation_frame", (None, None))
        self.reader.preparation_frame = (None, None)
        frame = image if observation is s and shop_view is None else None
        if (shop_view is None and (self._shop_open or frame is not None) and type(funds) is int
                and (shop.get("slots") or shop.get("rewardPending"))):
            shop_view = {"round": rnd, "funds": funds, "expanded": True}
        previous, plan, grants = read_plan if read_plan is not None else self.holdings_plan(s, force=force)
        scheduled_hand, scheduled_temp = plan.get("hand"), plan.get("temp")
        for area in self.state.dirty_areas:
            plan[area] = "uncertain change in this area"
        if previous == rnd - 1:
            self.track.replenish_summons()
        scan_ms = 0
        rack_slots = hand_slots = None
        if not force and "hand" in plan:
            if "hand" in self.state.dirty_areas:
                if scheduled_hand is None:
                    hand_slots = self.state.dirty_hand_slots or None
            elif scheduled_hand in {"operator grant at prep start", "scheduled squad operator"}:
                hand_slots = self.recruit_slots(grants)
        refill = self.track.hand_refill_slots()
        if refill and ("hand" not in plan or hand_slots is not None):
            # A refill is owed even if a teammate probe covers the same slot.
            self._probe_slots = set(self._probe_slots).difference(refill)
            hand_slots = sorted(set(hand_slots or ()).union(refill))
            plan.setdefault("hand", "pending operator refill")
        self.facts["holdingsApplied"] = True
        if plan:
            owed_whole = "temp" in self.state.dirty_areas and not self.state.dirty_rack_slots
            if not force and "temp" in plan and not owed_whole:
                granted = []
                if scheduled_temp == "scheduled fixed equipment":
                    scheduled = scheduled_rack_slot(self.track, self.state.band_id, rnd)
                    granted = None if scheduled is None else [scheduled[0]]
                elif scheduled_temp == "equipment effect at prep start":
                    granted = effect_rack_slots(self.track, self._item_effects)
                elif scheduled_temp is not None:
                    granted = None
                if granted is not None:
                    rack_slots = sorted({*granted, *self.state.dirty_rack_slots}) or None
                    if rack_slots:
                        plan["temp"] = "known rack slots"
            if force:
                self.track.reviews.clear()
            known_summons = tuple(
                i for i, p in enumerate(self.track.hand) if p and p.kind == "token")
            self.reader.ledger_carriers = {tuple(map(int, key.split(","))): piece.id
                                           for key, piece in self.track.board.items() if piece.items}
            self.reader.ledger_rack = [piece.id if piece else None for piece in self.track.temp]
            scan = scan_holdings(self.tasker, self.reader, board, areas=set(plan), rack_slots=rack_slots,
                                 hand_slots=hand_slots,
                                 reviewed=self.track.reviewed_slots(rnd),
                                 saved_ids={tuple(map(int, k.split(","))): p.id for k, p in self.track.board.items()
                                            if p.kind == "chess" and previous == rnd and not force},
                                 saved_facings={tuple(map(int, k.split(","))): p.dir for k, p in self.track.board.items()
                                                if p.kind == "chess" and p.dir},
                                 board_summons={tuple(map(int, k.split(","))): p.dir for k, p in self.track.board.items()
                                                if p.kind == "token"},
                                 known_summons=known_summons,
                                 ledger_ids={} if force else {
                                     **{f"board:{key}": piece.id for key, piece in self.track.board.items()},
                                     **{f"hand:{i}": piece.id for i, piece in enumerate(self.track.hand) if piece}},
                                 shop_view=shop_view, keep_shop_open=shop_view is not None,
                                 shop_frame=frame, deployed=s["self"].get("deployCount"),
                                 deploy_cap=s["self"].get("deployCap"), lazy_view=lazy_view)
            # A probed slot that stays empty is the normal case; only an owed recruit can have merged away.
            expected = [slot for slot in hand_slots or () if slot not in self._probe_slots]
            if expected and self.merge_hidden_by(expected, scan):
                self.mark_holdings_dirty("hand", "board", "temp")
                view = scan.get("shopView") or shop_view
                if view:
                    self._shop_open = view["expanded"]
                result = self.refresh_holdings(s, board, shop_view=shop_view and view, read_plan=read_plan,
                                               force=force, lazy_view=lazy_view)
                return {**result, "scanMs": result["scanMs"] + scan["totalMs"]}
            if doubted := unconfirmed_promotions(self.track, scan):
                self.confirm_promotions(scan, doubted, board, shop_view)
            if view := scan.get("shopView"):
                self._shop_open = view["expanded"]
            if scan["round"] != rnd:
                raise Retry("preparation round changed during holdings refresh")
            s["self"]["funds"] = scan["funds"]  # a read just after a purchase can still show the old balance
            rack_grants = (item_grants(self.track, self._item_effects, include_gains=True)
                           if scan["temp"] is not None else None)
            rec = reconcile_holdings(self.track, scan, deploy_cap=s["self"]["deployCap"],
                                     lenient=self.a.lenient, item_grants=rack_grants, recruit_grants=grants)
            self.facts["holdingsApplied"] = rec["applied"]
            # What the screen disagreed with, so trusting the tracker between reads can be audited from the log.
            track_diff = {key: rec[key] for key in ("newPiecesAt", "missing", "kept", "droppedItems", "unresolved",
                                                    "mergedEquipment") if rec.get(key)}
            self.publish_disagreements(rec.get("kept"))
            if not rec["applied"] and self.a.lenient and not refill:
                # Keep the previous ledger and play on instead of stopping on one unreadable slot.
                self.facts["holdingsApplied"] = True
                self.log({"screen": "preparation", "round": rnd, "decision": "calibration ignored",
                          "result": {**rec, "reads": plan}})
            elif not rec["applied"]:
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
        self.state.dirty_rack_slots = []
        self.state.dirty_hand_slots = []
        self.state.holdings_round = rnd
        self._fresh_opening = False
        self.track.guessed.clear()
        self.track.gift_rack_slots.clear()
        self.track.unpredicted.clear()
        return {"scanMs": scan_ms, "boardSource": scan["boardSource"] if plan else "track",
                **({"fieldIdentities": scan.get("fieldIdentities", 0)} if plan and scan["facingSource"] == "field" else {}),
                "facingSource": scan["facingSource"] or "track" if plan else "track", "reads": plan,
                **({"rackSlots": rack_slots} if rack_slots is not None else {}),
                **({"rackOverflow": self.track.rack_overflow,
                    "unidentifiedRackSlots": sorted(self.track.unknown_rack)} if "temp" in plan else {}),
                **({"pendingRecruits": self.track.pending_recruits} if self.track.pending_recruits else {}),
                **({"handSlots": hand_slots} if hand_slots is not None else {}),
                **({"trackDiff": track_diff} if plan and track_diff else {})}

    def io_layout(self):
        step, baseline = self.state.layout_step, self.state.layout_before
        rnd, stage = self.observed["match"]["round"], self.observed["match"]["stageId"]
        self._pending_step = step if step and "uid" in step else None
        scope = self._pending_step or baseline or step
        if (scope.get("stageId"), scope.get("round")) != (stage, rnd):
            if not self.a.lenient:
                raise Stop(f"Round {rnd}: interrupted layout belongs to round {scope.get('round')} on {scope.get('stageId')}")
            self.mark_holdings_dirty("hand", "board", "temp")
            baseline = self._pending_step = None
        self.facts.update(layoutBaseline=baseline is not None, layoutPending=self._pending_step is not None,
                          layoutDirty="board" in self.state.dirty_areas,
                          layoutDelta=self.observed["self"].get("deployCount") != self.track.deployed_chess_count())

    def recover_or_rescan(self, recover, board, first, second):
        """Lenient mode replaces an unexplained layout with a full read of the screen."""
        try:
            return recover(self.tasker, self.reader, board, self.track, first, self.observed, second)
        except (RuntimeError, ValueError) as error:
            if not self.a.lenient:
                raise
            self.mark_holdings_dirty("hand", "board", "temp")
            return {"applied": False, "rescan": str(error)}

    def io_layout_batch(self):
        from .layout_recovery import recover_layout_batch
        board = self.board_calibration(self.observed["match"]["stageId"])
        result = self.recover_or_rescan(recover_layout_batch, board, self.state.layout_before, self._pending_step)
        self.log({"screen": "preparation", "round": self.state.round, "decision": "layout recovery", "result": result})

    def io_layout_step(self):
        from .layout_recovery import recover_layout_step
        board = self.board_calibration(self.observed["match"]["stageId"])
        result = self.recover_or_rescan(recover_layout_step, board, self._pending_step, self.state.layout_before)
        self.log({"screen": "preparation", "round": self.state.round, "decision": "layout step recovery", "result": result})

    def io_layout_clear(self):
        self.state.layout_step = self.state.layout_before = None
        self.facts["layoutInterrupted"] = False
        self.save()

    def refresh_dirty_holdings(self, s, *, shop_view=None, force=False):
        rnd = s["match"]["round"]
        holdings = self.refresh_holdings(s, self.board_calibration(s["match"]["stageId"]), shop_view=shop_view,
                                         force=force, lazy_view=not force)
        self.log({"screen": "preparation", "round": rnd, "decision": "holdings refresh", "result": holdings})
        self.save()
