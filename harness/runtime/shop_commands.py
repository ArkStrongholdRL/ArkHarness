"""Atomic shop instructions. LIVE_PREP chooses the instruction and continuation."""

from types import SimpleNamespace

from ..core.actions import ACT, SHOP, TEMP
from ..core.execution import device_action
from ..core.errors import Stop, Unsupported


class ShopCommands:
    _full_rows = {}  # row -> (game, round, pieces tracked when the game refused a purchase)
    _upgrade_sent = None  # (game, round, level, funds, quoted price) of the last upgrade click
    _upgrade_refused = None, 0  # the same key, and how often in a row the click changed nothing

    def io_shop(self, expanded):
        self.state.check_prep_time("shop")
        from ..screen.shop import set_shop_open
        view = set_shop_open(self.tasker, expanded)
        self._collapsed = None if expanded else view["after"]
        self._shop_open = self.facts["expanded"] = expanded

    def io_shop_entry(self, entry):
        self.state.check_prep_time(entry)
        self.io_phase_entry(entry)
        self._shop_open = self.facts["expanded"] = self.facts["phaseNode"] in ("Scene.RackVisible", "Scene.OpenRack")

    def io_upgrade(self):
        from ..screen.shop import change_shop
        self.reader.shop_level_hint = self.state.shop_level
        with device_action(self.state, self.save, "level_confirm"):
            result = change_shop(self.tasker, self.reader, "level", entry="Shop.ResumeUpgrade")
            self.state.pending_upgrade_round = None
            result["estimated"] = True
        self.log({"screen": "prep", "round": self.state.round, "decision": "shop level recovery", "result": result})

    def remove_visible(self, op, uid, round_number, stage_id):
        from ..screen.live_bridge import dispatch
        loc = self.track._loc_by_uid(uid)
        if not loc:
            raise Unsupported(f"{op} requires a visible source for UID {uid}")
        piece, area = loc["piece"], loc["area"]
        self._removal = request = SimpleNamespace(
            tasker=self.tasker, piece=piece, loc=loc,
            rnd=round_number, stage=stage_id, name=self.name(piece.id), equipped=bool(piece.items))
        with device_action(self.state, self.save, op, (area, "temp") if request.equipped else (area,)):
            dispatch(self, "Holding.Send", dict(operation=op, area=area, kind=piece.kind))
        return {"op": op, "uid": uid, "receipt": request.receipt}

    def io_destroy_item(self):
        from ..screen.equip import destroy_item
        r = self._removal
        r.receipt = destroy_item(r.tasker, self.reader, r.loc["idx"], r.name, expected_round=r.rnd,
                                 expected_item=self.gd.item(r.piece.id))
        if r.receipt["destroyed"]:
            self.track.destroy(r.piece.uid)
        else:
            self.mark_rack_slots(None)

    def io_sell_hand(self):
        from ..screen.hand_sale import sell_hand
        r = self._removal
        self._shop_open = False
        r.receipt = sell_hand(r.tasker, self.slots, r.loc["idx"], r.name, expected_round=r.rnd,
                              base_price=self.gd.sell_price(r.piece.id))
        self._shop_open = r.receipt.get("expanded", False)

    def io_sell_board(self):
        from ..screen.sell import sell_board
        r = self._removal
        row, col = map(int, r.loc["key"].split(","))
        self._shop_open = False
        r.receipt = sell_board(r.tasker, self.slots, self.board_calibration(r.stage), r.name, row, col,
                               expected_round=r.rnd, base_price=self.gd.sell_price(r.piece.id))

    def io_sold(self):
        r = self._removal
        index = next(i for i, piece in enumerate(self.track._owned()) if piece is r.piece)
        if not self.track._sell(index):
            raise Stop(f"Cannot record sale of UID {r.piece.uid}")
        if r.equipped:
            # A predicted return can shift every subsequent source if an earlier
            # equip or merge was missed. Resolve the rack in the next holdings phase.
            self.mark_rack_slots(None)
        self.note_track_gifts()

    def _submit_shop(self, send):
        action, state = self.action, self.model_state
        with device_action(self.state, self.save, self.policy_action_name(action), self.action_areas(action, state)):
            receipt = send(action, state)
            self.note_track_gifts()
        receipt.pop("shopObservation", None)
        self._receipt(receipt)

    def io_buy(self):
        self._submit_shop(lambda action, st: self._buy(action, st, slot=self.command["slot"], observed_next=True))

    def io_sell(self):
        loc = self.track._loc_by_uid(self.command["uid"])
        if not loc:
            raise Stop("Empty sale source")
        piece = loc["piece"]
        receipt = self.remove_visible("sell", piece.uid, self.state.round, self.model_state["match"]["stageId"])
        self.state.sold_bases.append(self.gd.base_id_of(piece.id))
        self.note_track_gifts()
        self.facts["shopKept"] = self._shop_survives_sale(piece, receipt["receipt"])
        if not self.facts["shopKept"]:
            receipt["receipt"]["reread"] = self._shop_read_blockers() or ["on-sell effect or unknown funds"]
        self._receipt(receipt["receipt"])

    def _shop_survives_sale(self, piece, receipt):
        """Whether the next decision can use the offers read before this sale."""
        blockers = self._shop_read_blockers()
        if blockers and not (blockers == ["dirty"] and self.state.dirty_areas == ["temp"]):
            return False
        garrisons = (self.gd.chess(piece.id) or {}).get("garrisonIds") or ()
        if any((self.gd.garrison(gid) or {}).get("eventType") == "SERVER_CHESS_SOLD" for gid in garrisons):
            return False
        funds = receipt["after"]["funds"]
        if funds is None:
            return False
        # The balance on screen lags the click, so keep the receipt's and do not reread it.
        expanded = receipt.get("expanded", False)
        self._collapsed = None if expanded else {"round": self.state.round, "funds": funds, "expanded": False}
        self._shop_open = self.facts["expanded"] = expanded
        self._bonds_stale = self._bonds_stale or expanded  # the bond bar was read before this sale
        self.observed["self"]["funds"] = funds
        return True

    def _shop_read_blockers(self) -> list:
        """What is waiting on the screen that only a shop observation would settle."""
        shop = self.observed["self"]["shop"]
        waiting = {"dirty": sorted(self.state.dirty_areas), "unpredicted": self.track.unpredicted,
                   "guessed": self.track.guessed, "equipmentReward": self.state.pending_equipment_reward,
                   "mimic": self.state.pending_mimic_recruit, "noOffers": not shop.get("slots"),
                   "shopReward": shop.get("rewardPending") or shop.get("rewardOffer"),
                   "levelPreview": shop.get("levelPreview")}
        return [name for name, value in waiting.items() if value]

    def io_level(self):
        self._submit_shop(self._level)

    def io_refresh(self, entry):
        self._submit_shop(lambda action, st: self._refresh(action, st, entry))

    def io_freeze(self):
        self._submit_shop(lambda action, st: self._freeze(action, st, frozen=self.command["frozen"]))

    def _buy(self, a, st, *, slot=None, observed_next=False):
        """Click one offer. With a shop observation coming, the ledger waits for it before recording the piece."""
        from ..screen import shop
        sh, rnd = st["self"]["shop"], st["match"]["round"]
        i = a - ACT["BUY"] if slot is None else slot
        slots = sh.get("slots") or []
        sl = slots[i] if i < len(slots) else None
        if not sl or not sl.get("id") or type(sl.get("price")) is not int:
            raise Stop(f"buy slot {i} does not have a verified ID and price")
        merge = sl.get("kind") == "chess" and self.track._completes_chess_merge(sl["id"])
        r = shop.buy_slot(self.tasker, self.reader, i, expected_id=sl.get("id"), expected_price=sl.get("price"),
                          expected_round=rnd)
        self.facts["purchaseMerge"] = False
        if r.get("submitted") is False:
            self.backend.purchase_failed(self.state.game, rnd)
            if r.get("reason") == "sold":
                # The previous observation can precede settlement. A sold slot invalidates
                # the affected holdings, but does not authorize another purchase.
                self.note_uncertain_action(ACT["BUY"] + i, st)
            if r.get("reason") == "full":
                # The game refused the purchase, so the tracked row is short of pieces: read it again.
                row, held = ("temp", self.track.temp[:TEMP]) if sl.get("kind") == "item" else ("hand", self.track.hand)
                self.mark_holdings_dirty(row)
                # The toast wins even when the read disagrees. A sale, deployment or equip lowers the count.
                self._full_rows = {**self._full_rows, row: (self.state.game, rnd, sum(map(bool, held)))}
            return r
        self.facts["purchaseMerge"] = merge
        offers = [None] * SHOP
        offers[i] = {"id": sl["id"], "kind": sl["kind"]}
        purchase = {"round": rnd, "slot": i, "price": sl["price"], "funds": r["fundsBefore"], "merge": merge,
                    "state": {"self": {"shop": {"slots": offers}, "bonds": st["self"].get("bonds")}}}
        if observed_next:
            self.state.pending_purchase = purchase
        elif merge:
            # Nothing will show whether the click landed, and a golden record never reverts: read the pieces.
            self.note_uncertain_action(ACT["BUY"] + i, st)
        else:
            self.record_purchase(purchase)
        return r

    def _level(self, action, st):
        from ..screen.shop import submit_shop_control
        return self._record_level(submit_shop_control(self.tasker, "level", st), st["self"]["shop"].get("upgradePrice"))

    def _record_level(self, receipt, price=None):
        # Keep the last observed tier until the next ordinary shop observation.
        self.state.shop_level = receipt["before"]["level"]
        self.state.pending_upgrade_round = receipt["before"]["round"]
        self.state.shop_level_uncertain = True
        self.reader.shop_level_hint = None
        before = receipt["before"]
        self._upgrade_sent = self.state.game, before.get("round"), before.get("level"), before.get("funds"), price
        receipt["estimated"] = True
        return receipt

    def note_upgrade_result(self, rnd, level, funds):
        """Count upgrade clicks that left both the level and the balance alone."""
        sent, self._upgrade_sent = self._upgrade_sent, None
        if sent is None or funds is None or sent[:4] != (self.state.game, rnd, level, funds):
            self._upgrade_refused = None, 0
            return
        key, times = self._upgrade_refused
        self._upgrade_refused = sent, times + 1 if key == sent else 1

    def refused_upgrade_price(self, rnd, level, funds, price):
        """The least the upgrade can cost while the shop still quotes the price the game refused twice.

        One unchanged frame can still be the shop catching up with the click. Any other quote is a new offer:
        a commander passive can lower the price in the middle of a round.
        """
        key, times = self._upgrade_refused
        if (times < 2 or funds is None or key[:3] != (self.state.game, rnd, level) or price != key[4]
                or funds > key[3]):
            return None
        return key[3] + 1

    def _refresh(self, action, st, entry):
        from ..screen.shop import submit_shop_control
        receipt = submit_shop_control(self.tasker, "refresh", st, entry=entry)
        if receipt["before"]["funds"] is not None and receipt["before"]["funds"] == receipt["after"]["funds"]:
            self.state.tactic_free_refreshes = max(self.state.tactic_free_refreshes - 1, 0)
        return receipt

    def _freeze(self, action, st, *, frozen=True):
        from ..screen.shop import change_shop
        receipt = change_shop(self.tasker, self.reader, "freeze", frozen=frozen)
        self.state.freezes += 1
        shop = self.observed["self"]["shop"]
        shop["frozen"] = receipt["after"]["frozen"]
        for slot in shop["slots"]:
            if slot and not slot.get("sold"):
                slot["frozen"] = shop["frozen"]
        return receipt
