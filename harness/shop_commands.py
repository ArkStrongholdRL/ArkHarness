"""Atomic shop instructions. LIVE_PREP chooses the instruction and continuation."""

from types import SimpleNamespace

from .encode.encoder import ACT, TEMP
from .execution import device_action
from .ledger import Stop, Unsupported
from .strong import StrongPolicy


class ShopCommands:
    def io_shop(self, expanded):
        from .screen.shop import set_shop_open
        view = set_shop_open(self.tasker, expanded)
        self._collapsed = None if expanded else view["after"]
        self._shop_open = expanded

    def io_shop_entry(self, entry):
        from .screen.session import run
        result = run(self.tasker, entry)
        if not result.succeeded:
            raise Stop(f"Shop entry stopped at {result.last or entry}")
        self._shop_open = True

    def io_upgrade(self):
        self.reader.shop_level_hint = self.state.shop_level
        with device_action(self.state, self.save, "level"):
            result = self._level(ACT["LEVEL"], self.observed)
        self.log({"screen": "prep", "round": self.state.round, "decision": "shop level recovery", "result": result})

    def resolve_visible(self, operations, round_number, stage_id, *, screen_tasks=None):
        from .screen.live_bridge import dispatch
        receipts = []
        for op, uid, *args in operations:
            loc = self.track._loc_by_uid(uid)
            if op == "move":
                if not loc or [loc["area"], loc.get("idx")] != args:
                    raise Unsupported(f"Untracked overflow refill for UID {uid}")
                continue
            if not loc:
                raise Unsupported(f"{op} requires a visible source for UID {uid}")
            piece, area = loc["piece"], loc["area"]
            self._removal = request = SimpleNamespace(
                tasker=self.tasker if screen_tasks is None else screen_tasks, piece=piece, loc=loc,
                rnd=round_number, stage=stage_id, name=self.name(piece.id), equipped=bool(piece.items))
            with device_action(self.state, self.save, op, (area, "temp") if request.equipped else (area,)):
                dispatch(self, "Holding.Send", dict(operation=op, area=area, kind=piece.kind))
            receipts.append({"op": op, "uid": uid, "receipt": request.receipt})
            if self.state.pending_sale_grant is not None or self.state.dirty_areas:
                break
        return receipts

    def io_destroy_item(self):
        from .screen.equip import destroy_item
        r = self._removal
        r.receipt = destroy_item(r.tasker, self.reader, r.loc["idx"], r.name, expected_round=r.rnd)
        self.track.destroy(r.piece.uid)

    def io_sell_hand(self):
        from .screen.hand_sale import sell_hand
        r = self._removal
        self._shop_open = False
        r.receipt = sell_hand(r.tasker, self.slots, r.loc["idx"], r.name, expected_round=r.rnd, by_balance=True)

    def io_sell_board(self):
        from .screen.sell import sell_board
        r = self._removal
        row, col = map(int, r.loc["key"].split(","))
        self._shop_open = False
        r.receipt = sell_board(r.tasker, self.slots, self.board_calibration(r.stage), r.name, row, col,
                               expected_round=r.rnd, stage_confirmed=True, by_balance=True)

    def io_sold(self):
        r = self._removal
        index = next(i for i, piece in enumerate(self.track._owned()) if piece is r.piece)
        if not self.track._sell(index):
            raise Stop(f"Cannot record sale of UID {r.piece.uid}")
        if r.equipped:
            self.mark_holdings_dirty("temp")
        if ("sell", "SERVER_MOST_BOND", r.piece.id) in self.track.unpredicted:
            self.state.pending_sale_grant = r.rnd
            self.state.tracked_deploy_count_round = None
        elif r.loc["area"] == "board":
            self.state.tracked_deploy_count_round = r.rnd

    def _submit_shop(self, send):
        action, state = self.action, self.model_state
        with device_action(self.state, self.save, self.policy_action_name(action), self.action_areas(action, state)):
            receipt = send(action, state)
            self.note_track_gifts()
        receipt.pop("shopObservation", None)
        self._receipt(receipt)

    def io_buy(self):
        self._submit_shop(self._buy)

    def io_sell(self):
        piece = self.track._owned()[self.action - ACT["SELL"]]
        if not piece:
            raise Stop("Empty sale source")
        receipt, = self.resolve_visible([("sell", piece.uid)], self.state.round, self.model_state["match"]["stageId"])
        self.state.sold_bases.append(self.gd.base_id_of(piece.id))
        self.note_track_gifts()
        self._receipt(receipt["receipt"])

    def io_level(self):
        self._submit_shop(self._level)

    def io_refresh(self):
        self._submit_shop(self._refresh)

    def io_freeze(self):
        self._submit_shop(self._freeze)

    def _buy(self, a, st):
        from .screen import shop
        sh, rnd = st["self"]["shop"], st["match"]["round"]
        i = a - ACT["BUY"]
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
                          expected_round=rnd, merge=merge)
        if not self.apply_confirmed_gain(a, st, sl["id"] if sl["kind"] == "chess" else None):
            r = self.uncertain_receipt(r, a, st)
        if consume_equip and not predictable_rack_slot:
            self.mark_holdings_dirty("temp")
        if self.hud is not None:
            self.hud.confirmed(a)
        return r

    def _level(self, action, st):
        from .screen.shop import change_shop
        receipt = change_shop(self.tasker, self.reader, "level")
        self.state.shop_level = self.reader.shop_level_hint = receipt["after"]["level"]
        self.state.shop_level_uncertain = False
        self.state.shop_level_round = receipt["after"]["round"]
        return receipt

    def _refresh(self, action, st):
        from .screen.shop import change_shop
        receipt = change_shop(self.tasker, self.reader, "refresh")
        if receipt["before"]["funds"] == receipt["after"]["funds"]:
            self.state.tactic_free_refreshes = max(self.state.tactic_free_refreshes - 1, 0)
        if self.hud is not None:
            self.hud.confirmed(action)
        return receipt

    def _freeze(self, action, st):
        from .screen.shop import change_shop
        frozen = not st["self"]["shop"].get("frozen") if isinstance(self.policy, StrongPolicy) else True
        receipt = change_shop(self.tasker, self.reader, "freeze", frozen=frozen)
        self.state.freezes += 1
        shop = self.observed["self"]["shop"]
        shop["frozen"] = receipt["after"]["frozen"]
        for slot in shop["slots"]:
            if slot and not slot.get("sold"):
                slot["frozen"] = shop["frozen"]
        return receipt
