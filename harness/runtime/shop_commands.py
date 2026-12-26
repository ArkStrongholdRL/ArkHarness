"""Atomic shop instructions. LIVE_PREP chooses the instruction and continuation."""

from types import SimpleNamespace

from ..core.actions import ACT, SHOP, TEMP
from ..core.bond_derive import can_derive_bonds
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
            self.track.destroy(r.piece.uid)
        else:
            self.mark_rack_slots(None)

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

    def io_sold(self):
        r = self._removal
        if r.project:
            from .transaction import project
            funds = r.receipt["before"].get("funds")
            self.observe_balance(funds)
            if funds == self.model_state["self"].get("funds"):
                action = dict(op="sell", area=r.loc["area"], uid=r.piece.uid,
                              id=r.piece.id, price=r.receipt.get("price"))
                if result := project(self.state, self.track, self.model_state, action):
                    self.apply_transaction(result)
                    return
        index = next(i for i, piece in enumerate(self.track._owned()) if piece is r.piece)
        # A hidden piece could refill the vacated slot before the sale gift.
        can_narrow = r.project and not self.state.dirty_areas and not any(self.track.temp[TEMP:])
        returned = list(r.piece.items)
        bounded = (returned and not any(self.track.temp[TEMP:])
                   and self.track.temp[:TEMP].count(None) >= len(returned))
        if not self.track._sell(index):
            raise Stop(f"Cannot record sale of UID {r.piece.uid}")
        slots = [i for i, item in enumerate(self.track.temp[:TEMP]) if item in returned]
        intact = bounded and len(slots) == len(returned)
        if ("sell", "SERVER_MOST_BOND", r.piece.id) in self.track.unpredicted:
            # A returned item can share the narrow read only if it survived
            # the sale, has a unique destination and did not fuse or overflow.
            grant = None
            if can_narrow and (not r.equipped or intact):
                grant = self.hand_grant(sold_id=r.piece.id, returned=slots, hand_sale=r.loc["area"] == "hand")
            self.mark_holdings_dirty("hand", "board", "temp")
            self._hand_grant = grant
        elif r.equipped:
            if intact:
                self.mark_rack_slots(slots)
            else:
                self.mark_holdings_dirty("temp")

    def _submit_shop(self, send):
        action, state = self.action, self.model_state
        with device_action(self.state, self.save, self.policy_action_name(action), self.action_areas(action, state)):
            receipt = send(action, state)
            self.note_track_gifts()
        receipt.pop("shopObservation", None)
        self._receipt(receipt)
        return receipt

    def io_buy(self):
        slot = self.command["slot"]
        local = self._paid_shop if self._predictable_purchase(slot) else None
        receipt = self._submit_shop(lambda action, st: self._buy(action, st, slot=slot, paid_shop=local,
                                                                  observed_next=True))
        self.facts["purchaseLocal"] = False
        if receipt.get("shopChanged") or not self._paid_shop or not self._paid_shop.purchased(receipt):
            self._paid_shop = None
            return
        if (not local or self.facts["purchaseAnimation"] or self.state.dirty_areas or self.state.pending_purchase
                or receipt.get("pendingConfirmation") or receipt["slot"] != slot):
            return
        own = self.observed["self"]
        before, price = receipt.get("fundsBefore"), receipt.get("price")
        if (type(before) is not int or before != own.get("funds")
                or type(price) is not int or not 0 <= price <= before):
            return
        # The holdings ledger already applied this purchase. Preserve the
        # previous decision snapshot and drop the now stale preparation image.
        from ..screen.read import unread_fields
        slots = list(own["shop"]["slots"])
        slots[slot] = dict(self._paid_shop.slots[slot])
        path = f"self.shop.slots[{slot}]"
        unread = {key for key in self.observed["unread"] if not key.startswith(path)}
        unread.update(unread_fields(slots[slot], path))
        pending = self.state.projected_trade
        balance = pending["funds"] if pending else before - price
        updated = dict(own, funds=balance, shop=dict(own["shop"], slots=slots))
        self.observed = {**self.observed, "self": updated, "unread": sorted(unread)}
        self.reader.preparation_frame = (None, None)
        self.facts["purchaseLocal"] = True

    def _predictable_purchase(self, slot):
        """Only a plain addition to the hand or rack can skip the next observation."""
        row, state = self._paid_shop, self.state
        if (not row or not self._shop_open or row.game != state.game or row.mode != state.mode_id
                or row.round != state.round or state.prep_round != state.round or row.level != state.shop_level
                or state.shop_level_uncertain or state.command_price_unknown or state.pending_equipment_reward
                or state.pending_mimic_recruit or state.dirty_areas or state.reconnecting
                or not 0 <= slot < len(row.slots) or not row.slots[slot]):
            return False
        own = self.model_state["self"]
        shop = own["shop"]
        if (shop.get("rewardPhase") is not False or shop.get("rewardPending") or shop.get("rewardOffer")
                or any(not s or not s.get("sold") and (not s.get("id") or type(s.get("price")) is not int)
                       for s in row.slots)):
            return False
        card = row.slots[slot]
        kind, key = card.get("kind"), card.get("id")
        if (kind not in ("item", "chess") or not key or state.tactic_upgrades.get(kind)
                or self.track._handslot(kind) < 0 or any(self.track.temp[TEMP:])):
            return False
        band = self.gd.band(state.band_id)
        # Spending and purchase effects can grant pieces, refund money or
        # change the prices of offers other than the purchased one.
        if not band or any(buff.get("key") in {
                None, "skill_cost_reduce_on_buy_bond",
                "gain_band_skill_from_pool_in_prep", "gain_bond_cnt_shop_up_discount",
                "buy_bond_char_cnt_gain_equip", "buy_bond_char_gain_coin", "round_buy_bond_char_price",
                "skill_next_equip_buy_discount", "band_coin_cost_gain_random_char_by_shop_level",
                "band_cost_coin_reach_cnt_gain_chess_from_pool", "first_buy_in_round_char_price_change",
        } for buff in band.get("buffs") or ()):
            return False
        if kind == "item":
            item = self.gd.item(key)
            return bool(item and not self.track._completes_item_merge(key)
                        and self.track._item_fusion_partner(key) is None)
        chess = self.gd.chess(key)
        if not chess or not chess.get("bonds") or self.track._completes_chess_merge(key):
            return False
        if any((self.gd.garrison(gid) or {}).get("eventType") in (None, "SERVER_GAIN")
               for gid in chess.get("garrisonIds") or ()):
            return False
        # A hand member can activate a layer payout or a permanent discount.
        if any((self.gd.bond(b) or {}).get("countMode") not in ("BOARD", "BOARD_ALL_CHESS") for b in chess["bonds"]):
            return False
        return can_derive_bonds(own["board"], own["hand"], self.gd)

    def io_sell(self):
        loc = self.track._loc_by_uid(self.command["uid"])
        if not loc:
            raise Stop("Empty sale source")
        piece = loc["piece"]
        receipt = self.remove_visible("sell", piece.uid, self.state.round, self.model_state["match"]["stageId"],
                                      project=True)
        self.state.sold_bases.append(self.gd.base_id_of(piece.id))
        self.note_track_gifts()
        self._receipt(receipt["receipt"])

    def io_level(self):
        self._submit_shop(self._level)

    def io_refresh(self):
        self._submit_shop(self._refresh)

    def io_freeze(self):
        self._submit_shop(lambda action, st: self._freeze(action, st, frozen=self.command["frozen"]))

    def _buy(self, a, st, *, slot=None, paid_shop=None, observed_next=False):
        """Click one offer. Settle from the next observation unless a plain purchase can be projected."""
        from ..screen import shop
        from ..screen.device.hud import AVD
        sh, rnd = st["self"]["shop"], st["match"]["round"]
        i = a - ACT["BUY"] if slot is None else slot
        slots = sh.get("slots") or []
        sl = slots[i] if i < len(slots) else None
        if not sl or not sl.get("id") or type(sl.get("price")) is not int:
            raise Stop(f"buy slot {i} does not have a verified ID and price")
        merge = sl.get("kind") == "chess" and self.track._completes_chess_merge(sl["id"])
        r = shop.buy_slot(self.tasker, self.reader, i, expected_id=sl.get("id"), expected_price=sl.get("price"),
                          expected_round=rnd, paid_shop=paid_shop)
        self.observe_balance(r.get("fundsBefore"))
        self.facts["purchaseAnimation"] = False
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
        # A regular observation on AVD can still see the pre-purchase
        # balance and offer. Local projections can proceed immediately.
        needs_observation = observed_next and (not paid_shop or r.get("pendingConfirmation") or r.get("shopChanged"))
        self.facts["purchaseAnimation"] = merge or (AVD and bool(needs_observation))
        offers = [None] * SHOP
        offers[i] = {"id": sl["id"], "kind": sl["kind"]}
        purchase = {"round": rnd, "slot": i, "price": sl["price"], "funds": r["fundsBefore"], "merge": merge,
                    "state": {"self": {"shop": {"slots": offers}, "bonds": st["self"].get("bonds")}}}
        if (r.get("submitted") and r.get("id") == sl["id"] and r.get("price") == sl["price"]
                and r.get("slot") == i and r.get("fundsBefore") == st["self"].get("funds")):
            from .transaction import project
            result = project(self.state, self.track, st, dict(op="buy", slot=i, id=sl["id"], price=sl["price"]))
            if result:
                purchase["transaction"] = result
                patch = result["patch"]
                needs_observation = (needs_observation or result["status"] != "exact" or merge
                                     or patch.get("freeRefreshes") != self.state.tactic_free_refreshes
                                     or patch.get("fundsDelta") != -sl["price"])
        if needs_observation:
            # The next frame may include this purchase. Keep prior roster checks
            # without comparing its new balance to the pre-click amount.
            if self.state.projected_trade:
                self.state.projected_trade["unknownFunds"] = True
            if r.get("shopChanged"):
                purchase["shopChanged"] = True
            self.state.pending_purchase = purchase
        elif merge:
            # Nothing will show whether the click landed, and a golden record never reverts: read the pieces.
            self.note_uncertain_action(ACT["BUY"] + i, st)
        else:
            self.record_purchase(purchase)
        if (paid_shop is not None and r.get("submitted") and not r.get("pendingConfirmation")
              and not self.state.pending_purchase and not self.state.projected_trade and not self.state.dirty_areas and not merge
              and type(r.get("fundsBefore")) is int and r["fundsBefore"] == st["self"].get("funds")
              and r.get("id") == sl["id"] and r.get("price") == sl["price"]):
            # A local purchase may skip the next screen read. Check its expected
            # balance on the next real input/observation, never the projected row.
            self.state.projected_trade = dict(
                round=rnd, stage=st["match"].get("stageId"), funds=r["fundsBefore"] - sl["price"],
                areas=["temp" if sl["kind"] == "item" else "hand"])
        return r

    def _level(self, action, st):
        from ..screen.shop import submit_shop_control
        return self._record_level(submit_shop_control(self.tasker, "level", st))

    def _record_level(self, receipt):
        self.carry_balance(receipt)
        # Keep the last observed tier until the next ordinary shop observation.
        self.state.shop_level = receipt["before"]["level"]
        self.state.pending_upgrade_round = receipt["before"]["round"]
        self.state.shop_level_uncertain = True
        self.reader.shop_level_hint = None
        receipt["estimated"] = True
        return receipt

    def _refresh(self, action, st):
        from ..screen.shop import submit_shop_control
        receipt = submit_shop_control(self.tasker, "refresh", st, projected_trade=bool(self.state.projected_trade))
        if not receipt["clicked"]:
            self._paid_shop = None
            return receipt
        self.carry_balance(receipt)
        counters = self.state.trade_counters
        if counters and counters["round"] == self.state.round and "refreshes" in counters["stats"]:
            counters["stats"]["refreshes"] += 1
        if receipt["before"]["funds"] is not None and receipt["before"]["funds"] == receipt["after"]["funds"]:
            self.state.tactic_free_refreshes = max(self.state.tactic_free_refreshes - 1, 0)
            pending = self.state.projected_trade
            if pending and "refreshBefore" in pending:
                pending["refreshBefore"] = max(pending["refreshBefore"] - 1, 0)
        return receipt

    def _freeze(self, action, st, *, frozen=True):
        from ..screen.shop import change_shop
        receipt = change_shop(self.tasker, self.reader, "freeze", frozen=frozen)
        self.observe_balance(receipt["before"].get("funds"))
        self.state.freezes += 1
        shop = self.observed["self"]["shop"]
        shop["frozen"] = receipt["after"]["frozen"]
        for slot in shop["slots"]:
            if slot and not slot.get("sold"):
                slot["frozen"] = shop["frozen"]
        return receipt
