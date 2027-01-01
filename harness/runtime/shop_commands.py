"""Atomic shop instructions. LIVE_PREP chooses the instruction and continuation."""

from types import SimpleNamespace

from ..core.actions import ACT, TEMP
from ..core.track import position
from ..core.execution import device_action
from ..core.errors import Stop, Unsupported


class ShopCommands:
    _paid_shop = None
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

    def remove_visible(self, op, uid, round_number, stage_id, *, project=False):
        from ..screen.live_bridge import dispatch
        loc = self.track._loc_by_uid(uid)
        if not loc:
            raise Unsupported(f"{op} requires a visible source for UID {uid}")
        piece, area = loc["piece"], loc["area"]
        self._removal = request = SimpleNamespace(
            tasker=self.tasker, piece=piece, loc=loc, project=project,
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
            self._issue({"op": "destroy", "from": position(r.loc)}, affected=(r.loc["area"],))
        else:
            self.mark_holdings_dirty("temp")

    def io_sell_hand(self):
        from ..screen.hand_sale import sell_hand
        r = self._removal
        self._shop_open = False
        r.receipt = sell_hand(r.tasker, self.slots, r.loc["idx"], r.name, expected_round=r.rnd, reader=self.reader,
                              base_price=self.gd.sell_price(r.piece.id))
        self._shop_open = r.receipt.get("expanded", False)

    def io_sell_board(self):
        from ..screen.sell import sell_board
        r = self._removal
        row, col = map(int, r.loc["key"].split(","))
        self._shop_open = False
        r.receipt = sell_board(r.tasker, self.slots, self.board_calibration(r.stage), r.name, row, col,
                               reader=self.reader, expected_round=r.rnd, base_price=self.gd.sell_price(r.piece.id))
        self._shop_open = r.receipt.get("expanded", False)
        if self._shop_open and r.piece.kind == "chess":
            # The game may keep showing the count from before this sale.
            rnd, counts = self._presale_counts or (None, frozenset())
            self._presale_counts = (r.rnd, (counts if rnd == r.rnd else frozenset())
                                    | {self.track.deployed_chess_count()})

    def io_sold(self):
        r = self._removal
        model = self.model_state if r.project else self.end.st
        sale = {"op": "sell", "from": position(r.loc), "id": r.piece.id,
                "price": r.receipt.get("price"), "estimated": r.receipt.get("estimated", False)}
        result = self.simulate(model, sale, funds=r.receipt["before"].get("funds"))
        if result:
            r.receipt["after"]["funds"] = result["patch"].get("funds")

    def _submit_shop(self, send):
        action, state = self.action, self.model_state
        with device_action(self.state, self.save, self.policy_action_name(action), self.action_areas(action, state)):
            receipt = send(action, state)
        receipt.pop("shopObservation", None)
        self._receipt(receipt)
        return receipt

    def io_buy(self):
        slot = self.command["slot"]
        local = self._paid_shop if self._shop_open else None
        receipt = self._submit_shop(lambda action, st: self._buy(action, st, slot=slot, paid_shop=local))
        self.facts["purchaseNeedsFrame"] = bool(receipt.get("submitted") and not (local and self._local_purchase))
        self.facts["purchaseLocal"] = False
        if receipt.get("shopChanged") or not self._paid_shop or not self._paid_shop.purchased(receipt):
            self._paid_shop = None
            return
        if (not local or not self._local_purchase or self.facts["purchaseAnimation"] or self.state.dirty_areas
                or receipt.get("pendingConfirmation") or receipt["slot"] != slot):
            return
        own = self.observed["self"]
        before, price = receipt.get("fundsBefore"), receipt.get("price")
        if (type(before) is not int or before != own.get("funds")
                or type(price) is not int or not 0 <= price <= before):
            return
        # Reuse only the device portrait cache. Core owns the economic result.
        from ..screen.read import unread_fields
        slots = list(own["shop"]["slots"])
        slots[slot] = dict(self._paid_shop.slots[slot])
        path = f"self.shop.slots[{slot}]"
        unread = {key for key in self.observed["unread"] if not key.startswith(path)}
        unread.update(unread_fields(slots[slot], path))
        projected = self.state.session.view()["state"]["self"]
        shop = dict(own["shop"], slots=slots)
        for k in ("refreshPrice", "freeRefreshes", "upgradePrice"):
            if k in projected["shop"]:
                shop[k] = projected["shop"][k]
        updated = dict(own, funds=projected["funds"], shop=shop, bonds=projected.get("bonds", own.get("bonds")))
        self.observed = {**self.observed, "self": updated, "unread": sorted(unread)}
        self.reader.preparation_frame = (None, None)
        self.facts["purchaseLocal"] = True

    def io_sell(self):
        loc = self.track._loc_by_uid(self.command["uid"])
        if not loc:
            raise Stop("Empty sale source")
        piece = loc["piece"]
        receipt = self.remove_visible("sell", piece.uid, self.state.round, self.model_state["match"]["stageId"],
                                      project=True)
        self.state.sold_bases.append(self.gd.base_id_of(piece.id))
        self._receipt(receipt["receipt"])

    def io_level(self):
        self._submit_shop(self._level)

    def io_refresh(self):
        self._submit_shop(self._refresh)

    def io_freeze(self):
        self._submit_shop(lambda action, st: self._freeze(action, st, frozen=self.command["frozen"]))

    def _buy(self, a, st, *, slot=None, paid_shop=None):
        """Feed only submitted input to Core, including end-of-turn purchases."""
        from ..screen import shop
        sh, rnd = st["self"]["shop"], st["match"]["round"]
        i = a - ACT["BUY"] if slot is None else slot
        slots = sh.get("slots") or []
        sl = slots[i] if i < len(slots) else None
        if not sl or not sl.get("id") or type(sl.get("price")) is not int:
            raise Stop(f"buy slot {i} does not have a verified ID and price")
        self._local_purchase = False
        r = shop.buy_slot(self.tasker, self.reader, i, expected_id=sl.get("id"), expected_price=sl.get("price"),
                          expected_round=rnd, paid_shop=paid_shop)
        self.facts["purchaseAnimation"] = False
        if r.get("submitted") is False:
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
        result = self.simulate(st, dict(op="buy", slot=i, id=sl["id"], price=sl["price"]),
                               funds=r.get("fundsBefore"))
        patch = result["patch"] if result else {}
        self._local_purchase = bool(result and result["status"] == "exact" and "funds" in patch
                                    and not r.get("shopChanged") and not r.get("pendingConfirmation"))
        self.facts["purchaseAnimation"] = bool(not result or any(patch.get("merges", {}).values()))
        if "funds" in patch:
            r["fundsAfter"] = patch["funds"]
        return r

    def _project_control(self, st, op, receipt):
        result = self.simulate(st, dict(op=op, price=receipt["price"]))
        patch = result["patch"] if result else {}
        receipt["after"] = dict(receipt["before"], funds=patch.get("funds"), level=patch.get("level"))
        receipt["estimated"] = True

    def _level(self, action, st):
        from ..screen.shop import submit_shop_control
        receipt = submit_shop_control(self.tasker, "level", st)
        if receipt["clicked"]:
            self._project_control(st, "upgrade", receipt)
        # Keep the last observed tier until the next ordinary shop observation.
        self.state.shop_level = receipt["before"]["level"]
        self.state.pending_upgrade_round = receipt["before"]["round"]
        self.state.shop_level_uncertain = True
        self.reader.shop_level_hint = None
        receipt["estimated"] = True
        return receipt

    def _refresh(self, action, st):
        from ..screen.shop import submit_shop_control
        receipt = submit_shop_control(self.tasker, "refresh", st, projected_trade=self.facts.get("purchaseLocal", False))
        if not receipt["clicked"]:
            return receipt
        self._paid_shop = None
        self._project_control(st, "refresh", receipt)
        return receipt

    def _freeze(self, action, st, *, frozen=True):
        from ..screen.shop import change_shop
        receipt = change_shop(self.tasker, self.reader, "freeze", frozen=frozen)
        if receipt.get("clicked"):
            self.simulate(st, dict(op="freeze"), funds=receipt["before"].get("funds"),
                          shop_read={"frozen": receipt["before"]["frozen"]})
        self.state.freezes += 1
        shop = self.observed["self"]["shop"]
        shop["frozen"] = receipt["after"]["frozen"]
        if self._paid_shop is not None:
            self._paid_shop.frozen = shop["frozen"]
        for slot in shop["slots"]:
            if slot and not slot.get("sold"):
                slot["frozen"] = shop["frozen"]
        return receipt
