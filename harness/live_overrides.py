"""Commander, economy and facing rules enabled by the live CLI."""

if __name__ == "__main__":
    from .launch import parse_launch
    launch = parse_launch(live=True)

from .core.actions import ACT, SHOP, TEMP, action_name
from .core.execution import device_action
from .adapters.opening import NEWSIM_TRAINING_COMMANDERS
from .live import Live, main


# Minimum remaining rounds are exclusive and measured to the Final Assault.
DOLL_MIN_ROUNDS_LEFT = {
    "chess_item_2_05_e_a": 5,  # 精打细算玩偶
    "chess_item_2_07_e_a": 1,  # 见钱眼开玩偶
}
TALULAH_IDS = {"chess_char_6_16_a", "chess_char_6_16_b"}


def doll_id(gd, item_id):
    record = gd.item(item_id) or {}
    base_id = record.get("baseId") or item_id
    return base_id if base_id in DOLL_MIN_ROUNDS_LEFT else None


class LiveOverrides(Live):
    def opening_commander_options(self, state, game):
        if self.newsim:
            return super().opening_commander_options(state, game)
        ids = NEWSIM_TRAINING_COMMANDERS
        candidates = {self.gd.band(cid)["name"]: cid for cid in ids}
        return ids[0], candidates, {"forced": ids[0], "allowed": list(ids), "pairs": []}

    def opening_commander_fallbacks(self, options):
        return tuple(options)

    def income_shop_offers(self, st):
        rounds_left = self.gd.boss_round - st["match"]["round"]
        slots = st["self"]["shop"].get("slots") or []
        for slot, offer in enumerate(slots[:SHOP]):
            if not offer or offer.get("sold") or offer.get("kind") != "item":
                continue
            base_id = doll_id(self.gd, offer.get("id"))
            price = offer.get("price")
            if base_id is not None and rounds_left > DOLL_MIN_ROUNDS_LEFT[base_id] and type(price) is int:
                yield slot, price

    def preferred_prep_action(self, st, mask):
        funds = st["self"].get("funds")
        if type(funds) is int:
            return next((ACT["BUY"] + slot for slot, price in self.income_shop_offers(st)
                         if funds >= price and mask[ACT["BUY"] + slot]), None)
        return None

    income_rules = True

    def io_income_offers(self):
        e = self.end
        own = e.st["self"]
        funds = own.get("funds")
        offers = [(slot, price) for slot, price in self.income_shop_offers(e.st)
                  if slot not in e.bought and type(funds) is int]
        e.slot = next((slot for slot, price in offers if funds >= price), None)
        self.facts.update(incomeAffordable=e.slot is not None, incomeOffer=bool(offers),
                          incomeFrozen=bool(own["shop"].get("frozen")))

    def io_income_buy(self):
        e = self.end
        receipt = self._income_send(ACT["BUY"] + e.slot, self._buy)
        e.bought.add(e.slot)
        own = e.st["self"]
        own["shop"]["slots"][e.slot]["sold"] = True
        funds = receipt["fundsBefore"]
        own["funds"] = funds - receipt["price"] if receipt["submitted"] and funds is not None else funds

    def io_income_freeze(self):
        self._income_send(ACT["FREEZE"], self._freeze)

    def _income_send(self, action, send):
        e = self.end
        name = action_name(action)
        with device_action(self.state, self.save, name, self.action_areas(action, e.st)):
            receipt = send(action, e.st)
            self.note_track_gifts()
            self.state.actions += 1
        self.log({"screen": "prep", "round": e.rnd, "decision": "end shop rule",
                  "action": name, "result": receipt})
        self.end_pending()
        return receipt

    def io_income_items(self):
        e = self.end
        carrier = next((piece for piece in (*self.track.board.values(), *self.track.hand)
                        if piece and piece.kind == "chess" and not piece.items), None)
        item = next((piece for piece in self.track.temp[:TEMP]
                     if piece and piece.kind == "item" and doll_id(self.gd, piece.id)), None)
        e.doll, e.carrier = item, carrier
        self.facts.update(incomeItem=bool(item and carrier))

    def io_income_equip(self):
        e = self.end
        operation = {"item": e.doll.uid, "target": e.carrier.uid}
        receipt = self.apply_equipment(operation, self.board_calibration(e.stage), e.rnd)
        self.log({"screen": "prep", "round": e.rnd, "decision": "equip income doll", "result": receipt})
        self.end_pending()

    def end_operations(self, ops):
        doll_uids = {piece.uid for piece in self.track.temp
                     if piece and piece.kind == "item" and doll_id(self.gd, piece.id)}
        return [op for op in ops if op["op"] != "equip" or op["item"] not in doll_uids]

    def leader_facing_overrides(self, state):
        return {piece["uid"]: "RIGHT" for piece in state["pieces"] if piece["id"] in TALULAH_IDS}


if __name__ == "__main__":
    main(LiveOverrides, launch=launch)
