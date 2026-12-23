"""Atomic shop instructions. LIVE_PREP chooses the instruction and continuation."""

from types import SimpleNamespace

from ..core.actions import ACT, TEMP
from ..core.execution import device_action
from ..core.errors import Stop, Unsupported


class ShopCommands:
    _last_purchase = None
    _full_rows = {}  # row -> (game, round, pieces tracked when the game refused a purchase)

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
        r.receipt = destroy_item(r.tasker, self.reader, r.loc["idx"], r.name, expected_round=r.rnd)
        self.track.destroy(r.piece.uid)

    def io_sell_hand(self):
        from ..screen.hand_sale import sell_hand
        r = self._removal
        self._shop_open = False
        r.receipt = sell_hand(r.tasker, self.slots, r.loc["idx"], r.name, expected_round=r.rnd,
                              base_price=self.gd.sell_price(r.piece.id))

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
            self.mark_holdings_dirty("temp")
        if ("sell", "SERVER_MOST_BOND", r.piece.id) in self.track.unpredicted:
            self.mark_holdings_dirty("hand", "board", "temp")

    def _submit_shop(self, send):
        action, state = self.action, self.model_state
        with device_action(self.state, self.save, self.policy_action_name(action), self.action_areas(action, state)):
            receipt = send(action, state)
            self.note_track_gifts()
        receipt.pop("shopObservation", None)
        self._receipt(receipt)

    def io_buy(self):
        self._submit_shop(lambda action, st: self._buy(action, st, slot=self.command["slot"]))

    def io_sell(self):
        loc = self.track._loc_by_uid(self.command["uid"])
        if not loc:
            raise Stop("Empty sale source")
        piece = loc["piece"]
        receipt = self.remove_visible("sell", piece.uid, self.state.round, self.model_state["match"]["stageId"])
        self.state.sold_bases.append(self.gd.base_id_of(piece.id))
        self.note_track_gifts()
        self._receipt(receipt["receipt"])

    def io_level(self):
        self._submit_shop(self._level)

    def io_refresh(self):
        self._submit_shop(self._refresh)

    def io_freeze(self):
        self._submit_shop(lambda action, st: self._freeze(action, st, frozen=self.command["frozen"]))

    def _buy(self, a, st, *, slot=None):
        from ..screen import shop
        sh, rnd = st["self"]["shop"], st["match"]["round"]
        i = a - ACT["BUY"] if slot is None else slot
        slots = sh.get("slots") or []
        sl = slots[i] if i < len(slots) else None
        if not sl or not sl.get("id") or type(sl.get("price")) is not int:
            raise Stop(f"buy slot {i} does not have a verified ID and price")
        item = (self.gd.item(sl["id"]) or {}) if sl.get("kind") == "item" else {}
        consume_equip = (item.get("kind") or "").startswith("consume_on_equip")
        # These items take effect when equipped. A plain purchase just fills a known rack slot.
        predictable_rack_slot = (consume_equip and not self.state.tactic_upgrades.get("item")
                                 and self.track._handslot("item") >= 0
                                 and not any(self.track.temp[TEMP:])
                                 and not self.track._completes_item_merge(sl["id"])
                                 and self.track._item_fusion_partner(sl["id"]) is None)
        merge = (sl.get("kind") == "chess" and not self.tactic_chess_purchase(sl["id"])
                 and self.track._completes_chess_merge(sl["id"]))
        r = shop.buy_slot(self.tasker, self.reader, i, expected_id=sl.get("id"), expected_price=sl.get("price"),
                          expected_round=rnd)
        self.facts["purchaseMerge"] = False
        if r.get("submitted") is False:
            if r.get("reason") == "full":
                # The game refused the purchase, so the tracked row is short of pieces: read it again.
                row, held = ("temp", self.track.temp[:TEMP]) if sl.get("kind") == "item" else ("hand", self.track.hand)
                self.mark_holdings_dirty(row)
                # The toast wins even when the read disagrees. A sale, deployment or equip lowers the count.
                self._full_rows = {**self._full_rows, row: (self.state.game, rnd, sum(map(bool, held)))}
            return r
        # A pending confirmation can complete the purchase already credited on the previous action.
        key = (self.state.game, rnd, i, sl["id"], r["fundsBefore"])
        previous = self._last_purchase
        self._last_purchase = (self.state.actions + 1, key)
        if r.get("pendingConfirmation") and previous == (self.state.actions, key):
            return {**r, "alreadyTracked": True}
        self.facts["purchaseMerge"] = merge
        if not self.record_gain(ACT["BUY"] + i, st, sl["id"] if sl["kind"] == "chess" else None):
            r = self.uncertain_receipt(r, a, st)
        if consume_equip and not predictable_rack_slot:
            self.mark_holdings_dirty("temp")
        return r

    def _level(self, action, st):
        from ..screen.shop import submit_shop_control
        return self._record_level(submit_shop_control(self.tasker, "level", st))

    def _record_level(self, receipt):
        # Keep the last observed tier until the next ordinary shop observation.
        self.state.shop_level = receipt["before"]["level"]
        self.state.pending_upgrade_round = receipt["before"]["round"]
        self.state.shop_level_uncertain = True
        self.reader.shop_level_hint = None
        receipt["estimated"] = True
        return receipt

    def _refresh(self, action, st):
        from ..screen.shop import submit_shop_control
        receipt = submit_shop_control(self.tasker, "refresh", st)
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
