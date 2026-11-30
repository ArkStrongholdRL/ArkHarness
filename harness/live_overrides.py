"""Commander, economy and facing rules enabled by the live CLI."""

from .encode.encoder import ACT, SHOP, TEMP, action_name
from .execution import device_action
from .live import Live, main


# Minimum remaining rounds are exclusive and measured to the Final Assault.
DOLL_MIN_ROUNDS_LEFT = {
    "chess_item_2_05_e_a": 5,  # 精打细算玩偶
    "chess_item_2_07_e_a": 1,  # 见钱眼开玩偶
}
TALULAH_IDS = {"chess_char_6_16_a", "chess_char_6_16_b"}
COMMANDER_IDS = ("band_jesica", "band_takecare", "band_bonus")


def doll_id(gd, item_id):
    record = gd.item(item_id) or {}
    base_id = record.get("baseId") or item_id
    return base_id if base_id in DOLL_MIN_ROUNDS_LEFT else None


class LiveOverrides(Live):
    def opening_commander_options(self, state):
        candidates = {self.gd.band(cid)["name"]: cid for cid in COMMANDER_IDS}
        return COMMANDER_IDS[0], candidates, {"forced": COMMANDER_IDS[0], "allowed": list(COMMANDER_IDS), "pairs": []}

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

    def equip_income_dolls(self, s):
        """Use visible dolls on an operator with zero attached equipment."""
        carrier = next((piece for piece in (*self.track.board.values(), *self.track.hand)
                        if piece and piece.kind == "chess" and not piece.items), None)
        if carrier is None:
            return False
        items = [piece for piece in self.track.temp[:TEMP]
                 if piece and piece.kind == "item" and doll_id(self.gd, piece.id)]
        if not items:
            return False
        rnd = s["match"]["round"]
        board = self.board_calibration(s["match"]["stageId"])
        for item in items:
            receipt = self.apply_equipment({"item": item.uid, "target": carrier.uid}, board, rnd)
            self.log({"screen": "prep", "round": rnd, "decision": "equip income doll", "result": receipt})
            if self.state.dirty_areas:
                break
        return True

    def read_after_end_rule(self, match):
        observed = self.read()
        current = observed["match"]
        if (current["round"], current["stageId"]) != (match["round"], match["stageId"]):
            raise RuntimeError("Preparation changed during an END rule")
        if self.state.dirty_areas:
            holdings = self.refresh_holdings(observed, self.board_calibration(current["stageId"]))
            self.log({"screen": "preparation", "round": current["round"],
                      "decision": "holdings refresh", "result": holdings})
            self.save()
        return observed

    def finish_income_shop(self, st):
        match = st["match"]
        rnd = match["round"]
        bought_slots = set()
        while True:
            own = st["self"]
            shop = own["shop"]
            funds = own.get("funds")
            if type(funds) is not int:
                return st
            affordable = None
            freeze = False
            for slot, price in self.income_shop_offers(st):
                if slot in bought_slots:
                    continue
                if funds >= price:
                    affordable = slot
                    break
                freeze = not shop.get("frozen")
            if affordable is None and not freeze:
                return st
            action = ACT["FREEZE"] if affordable is None else ACT["BUY"] + affordable
            name = action_name(action)
            with device_action(self.state, self.save, name, self.action_areas(action, st)):
                receipt = self.execute_action(action, st)
                self.note_track_gifts()
                self.state.actions += 1
                if action == ACT["FREEZE"]:
                    self.state.freezes += 1
            self.log({"screen": "prep", "round": rnd, "decision": "end shop rule",
                      "action": name, "result": receipt})
            observed = self.read_after_end_rule(match)
            if action == ACT["FREEZE"]:
                return self.screen_state(observed, preparation=True)
            bought_slots.add(affordable)
            # A consumed item can pull another doll from the overflow into the rack.
            while self.equip_income_dolls(observed):
                observed = self.read_after_end_rule(match)
            st = self.screen_state(observed, preparation=True)

    def end_flow(self, st, row):
        return super().end_flow(self.finish_income_shop(st), row)

    def plan_end(self, st, receipts):
        st, result = super().plan_end(st, receipts)
        doll_uids = {piece.uid for piece in self.track.temp
                     if piece and piece.kind == "item" and doll_id(self.gd, piece.id)}
        result["ops"] = [op for op in result["ops"] if op["op"] != "equip" or op["item"] not in doll_uids]
        return st, result

    def apply_leader_facing(self, state, result):
        talulah = {piece["uid"] for piece in state["pieces"] if piece["id"] in TALULAH_IDS}
        for placement in (*result["board"], *result.get("ops", [])):
            if placement["uid"] in talulah:
                placement["dir"] = "RIGHT"


if __name__ == "__main__":
    main(live_type=LiveOverrides)
