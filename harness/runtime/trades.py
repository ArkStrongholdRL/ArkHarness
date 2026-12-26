"""Track local purchase balances and identify slots affected by random grants."""

from collections import Counter
from dataclasses import dataclass

from ..core.actions import TEMP


# Only effects that cannot modify this trade, plus extra recruitment
# offers (handled by the next observed reward screen). An unknown effect
# needs the ordinary read path, including effects on later skill levels.
_TRADE_SAFE_EFFECTS = {
    "env_gbuff_new_with_verify", "promote_char_extra_award",
    "preparation_start_gain_chess_from_round", "prep_start_random_equip_in_round",
    "prep_start_gain_chess_from_pool_in_round", "give_coin_in_round",
    "prep_finish_char_bond_add_layer", "coin_carry_over",
    "skill_gain_gold_cd_by_gold", "skill_mark_char_inst_tag",
    "skill_mark_pos_grow_use_cnt", "skill_refresh_shop_high_tier",
    "skill_refresh_shop_board_char", "skill_upgrade_char",
}


@dataclass(frozen=True)
class HandGrant:
    game: int
    round: int
    stage: str
    slots: tuple[int, ...]
    candidates: frozenset[str]
    pool_gifts: tuple[tuple[str, str], ...] = ()
    returned: tuple[int, ...] = ()
    bench_only: bool = False

    def accepts(self, scan, own, track):
        """Check the hand and any returns. A linked pool draw still needs independent evidence."""
        rows = scan["hand"] or ()
        if (scan.get("handSlots") != list(self.slots)
                or sorted(row["screenSlot"] for row in rows) != list(self.slots)
                or scan["remaining"] != own["deployCap"] - own["deployCount"]):
            return False
        if self.returned:
            items = scan.get("temp") or ()
            if (scan.get("rackSlots") != list(self.returned)
                    or sorted(row["screenSlot"] for row in items) != list(self.returned)
                    or any(row.get("status") != "occupied" or not track.temp[row["screenSlot"]]
                           or row.get("id") != track.temp[row["screenSlot"]].id for row in items)):
                return False
        if any(row.get("status") != "occupied" or row.get("kind", "chess") != "chess"
               or row.get("id") not in self.candidates for row in rows):
            return False
        # Two individually harmless rolls can merge together.
        counts = Counter(track.gd.base_id_of(p.id) for p in track._all_chess() if not track.gd.is_golden(p.id))
        for row in rows:
            base = track.gd.base_id_of(row["id"])
            counts[base] += 1
            if counts[base] >= track.gd.merge_count(base) > 1:
                return False
        return True


def grant_slots(hand, count):
    """The game fills free bench slots from the right. Reads use screen order."""
    free = [i for i, piece in enumerate(hand) if piece is None]
    return tuple(free[-count:]) if 0 < count <= len(free) else ()


class TradeLedger:
    # A one-observation hint only. The checkpoint retains all dirty areas so an
    # interruption, including a reward dialog, always takes the wide read path.
    _hand_grant: HandGrant | None = None

    def hand_grant(self, equipment=None, *, sold_id=None, returned=(), hand_sale=False):
        """Bound the possible rolls without choosing a random outcome."""
        state = self.state
        if sold_id:
            effect, count = "SERVER_MOST_BOND", 1
            if self.track.unpredicted != [("sell", effect, sold_id)]:
                return None
        else:
            effect, count = equipment.execution.effect, equipment.params.get("count")
            if (effect not in {"equip_destory_first_bond_char", "use_equip_take_shop"}
                    or type(count) is not int or count not in (1, 2) or self.track.unpredicted):
                return None
        if (state.round != state.holdings_round or state.round != state.prep_round
                or not state.stage_id or state.dirty_areas or state.projected_trade or state.reconnecting
                or state.command_price_unknown or state.shop_level_uncertain or state.tactic_upgrades.get("chess")
                or state.pending_mimic_recruit or state.pending_equipment_reward
                or any(self.track.temp[TEMP:]) or self.track.guessed):
            return None
        slots = grant_slots(self.track.hand, count)
        ending = getattr(self, "end", None) if state.end_round == state.round else None
        model = ending.st if ending else getattr(self, "model_state", None)
        if not model or model["match"].get("round") != state.round or model["match"].get("stageId") != state.stage_id:
            return None
        own = model["self"]
        shop = own["shop"]
        if (not slots or not self._generic_trade_supported(own)
                or shop.get("rewardPhase") is not False or shop.get("rewardOffer") or shop.get("rewardPending")):
            return None
        if sold_id:
            # Tied bonds, pool stock and the random draw are not observable.
            # Check only the tier cap and exclusion, then read the actual ID.
            level = shop.get("level")
            if type(level) is not int:
                return None
            pool = {cid for cid in self.gd.raw["chess"]
                    if self.gd.base_id_of(cid) != self.gd.base_id_of(sold_id)
                    and 0 < self.gd.tier_of(cid) <= level}
        elif effect == "use_equip_take_shop":
            pool = {card.get("id") for card in shop.get("slots") or ()
                    if card and card.get("kind") == "chess" and not card.get("sold")}
        else:
            carrier = equipment.piece
            bonds = (self.gd.chess(carrier.id) or {}).get("bonds")
            level = shop.get("level")
            if not bonds or type(level) is not int or equipment.replace is not None:
                return None
            pool = {cid for cid, row in self.gd.raw["chess"].items()
                    if bonds[0] in (row.get("bonds") or ()) and self.gd.tier_of(cid) <= level}

        pool_gifts = []
        single_draw = (sold_id and not returned and not self.track.legacy_equip_snapshot
                       and self.track._invest_repeat(model) == 1 and self.track._handslot("item") >= 0)

        def supported(cid):
            chess = self.gd.chess(cid)
            if not chess or self.gd.is_golden(cid) or chess.get("isHidden"):
                return False
            # A deck bond may change the economy (read on the next normal
            # observation). Never narrow a gift that could alter other pieces.
            for bid in chess.get("bonds") or ():
                bond = self.gd.bond(bid) or {}
                if bond.get("countMode") == "BOARD":
                    continue
                if bond.get("countMode") != "BOARD_AND_DECK" or any(
                        m.get("effect") not in {"bond_layer_gain_coin", "bond_goods_disc_tier2",
                                                "bond_layer_shop_same_tier", "bond_layer_char_garrison_bonus"}
                        for m in bond.get("layerMilestones") or ()):
                    return False
            draws = []
            for gid in chess.get("garrisonIds") or ():
                trait = self.gd.garrison(gid)
                if not trait or not trait.get("eventType"):
                    return False
                if trait["eventType"] == "SERVER_GAIN" and trait.get("effectKey") != "SERVER_ADD_BOND":
                    if (not single_draw or trait.get("effectKey") != "SERVER_POOL_EQUIP"
                            or (trait.get("bb") or {}).get("count", 1) != 1):
                        return False
                    draws.append(gid)
            if len(draws) == 1:
                pool_gifts.append((cid, draws[0]))
            return len(draws) <= 1

        candidates = frozenset(cid for cid in pool if cid and supported(cid))
        if candidates:
            return HandGrant(state.game, state.round, state.stage_id, slots, candidates,
                             tuple(sorted(pool_gifts)), tuple(returned), hand_sale or equipment is not None)

    def hand_grant_matches(self, grant, observation, board):
        """A hand sale or consumable can grant cards without moving a deployed operator."""
        own, match = observation["self"], observation["match"]
        shop = own["shop"]
        field = board.get("deployField", "normal")
        leader_bench = grant.bench_only and field in ("bossLeft", "bossRight")
        if ((grant.game, grant.round, grant.stage) != (self.state.game, match["round"], board["stageId"])
                or match.get("stageId") != grant.stage or (field != "normal" and not leader_bench)
                or shop.get("rewardPhase") is not False or shop.get("rewardOffer") or shop.get("rewardPending")
                or self.state.reconnecting or self.state.pending_action or type(own.get("deployCap")) is not int
                or own.get("deployCount") != self.track.deployed_chess_count()
                or grant_slots(self.track.hand, len(grant.slots)) != grant.slots):
            return False
        from ..screen.vision import roster_conflicts
        areas = ("hand",) if leader_bench else ("board", "hand")
        return not roster_conflicts(self.reader, observation, self.track, areas, skip_hand_slots=grant.slots, field=field)

    def apply_transaction(self, result, *, observed=None):
        """An accepted receipt is consumed once, in the same checkpoint as its delta."""
        from .transaction import ROWS, apply_rows
        state, patch = self.state, result["patch"]
        if result["sequence"] <= state.trade_sequence:
            return
        state.trade_sequence = result["sequence"]
        if "shop" in result["observe"]:
            self._paid_shop = None
        stale = (result["round"] != state.round or result["uidBase"] != self.track._uid
                 or (observed is not None and result["stage"] and result["stage"] != observed["match"].get("stageId"))
                 or state.reconnecting or state.dirty_areas)
        if stale or "uidBase" not in patch:
            self.invalidate_trade()
            # Without a final UID we cannot install even the deterministic rows.
            affected = set(result["observe"]).union(patch).intersection(ROWS)
            if stale or not affected:
                self.mark_holdings_dirty(*ROWS)
            else:
                self.mark_holdings_dirty(*(affected - {"temp"}))
                if "temp" in affected:
                    self.mark_rack_slots(result.get("rackSlots"))
            state.forget_trade_counters()
            self.log({"decision": "unresolved transaction", "action": result["action"],
                      "reason": result.get("reason", "stale ledger")})
            return
        areas = [area for area in ROWS if area in patch]
        if (observed is not None and "funds" in patch and observed["self"].get("funds") is not None
                and observed["self"]["funds"] != patch["funds"]):
            self.trade_difference(result, "funds", patch["funds"], observed["self"].get("funds"))
            self.mark_holdings_dirty(*set(areas).union(set(result["observe"]).intersection(ROWS)))
            state.forget_trade_counters()
            return
        apply_rows(self.track, patch, result.get("boardSlots", ()))
        state.trade_counters = {"round": state.round, "stats": patch["stats"]}
        pending = state.projected_trade or {}
        state.projected_trade = dict(round=state.round, stage=result["stage"], funds=patch.get("funds"),
                                     unknownFunds="funds" in result["observe"], covered=pending.get("covered", False),
                                     areas=sorted(set(areas).union(pending.get("areas", []))),
                                     action=result["action"], sequence=result["sequence"],
                                     rewards=patch["rewards"],
                                     refreshBefore=pending.get("refreshBefore", state.tactic_free_refreshes))
        state.tactic_free_refreshes = patch["freeRefreshes"]
        for area in result["observe"]:
            if area == "temp":
                self.mark_rack_slots(result.get("rackSlots"))
            elif area in ROWS:
                self.mark_holdings_dirty(area)

    def trade_difference(self, pending, field, expected, actual):
        self.log({"decision": "transaction mismatch", "round": pending["round"],
                  "sequence": pending.get("sequence"), "action": pending.get("action"),
                  "field": field, "expected": expected, "actual": actual})

    def _check_balance(self, pending, funds):
        if pending.get("unknownFunds"):
            return True
        expected = pending.get("fundsRange", pending["funds"])
        if type(funds) is int:
            if "fundsRange" in pending:
                low, high = expected
                if funds >= low and (high is None or funds <= high):
                    return True
            elif funds == expected:
                return True
        self.trade_difference(pending, "funds", expected, funds)
        return False

    def observe_balance(self, funds):
        """Use the balance already attached to the next command's input frame."""
        pending = self.state.projected_trade
        if pending:
            if pending.get("covered") and funds is None:
                return
            if not self._check_balance(pending, funds):
                self.invalidate_trade()
            elif not pending.get("covered") and ("action" not in pending or not pending.get("areas")):
                self.state.projected_trade = None

    def carry_equipment_gain(self, before, gain):
        """Use the drag input to narrow cumulative gains without settling the roster."""
        pending = self.state.projected_trade
        if not pending or before["round"] != pending["round"] or pending.get("unknownFunds"):
            return
        funds = before.get("funds")
        if funds is not None and not self._check_balance(pending, funds):
            self.invalidate_trade()
            return
        low, high = pending.get("fundsRange", (pending["funds"], pending["funds"]))
        if funds is not None:
            low = high = funds
        if low is not None:
            pending["fundsRange"] = [low + gain[0], None if high is None or gain[1] is None else high + gain[1]]

    def carry_balance(self, receipt):
        # Refresh and level commands compute their receipts from the preceding
        # decision. Carry the prediction until the next real observation.
        pending = self.state.projected_trade
        if pending:
            pending["funds"] = receipt["after"]["funds"]
            pending.pop("fundsRange", None)
            pending.pop("unknownFunds", None)

    def invalidate_trade(self):
        pending = self.state.projected_trade
        if pending:
            self.mark_holdings_dirty(*pending["areas"])
            if "refreshBefore" in pending:
                self.state.tactic_free_refreshes = pending["refreshBefore"]
                self.state.forget_trade_counters()
            self.state.projected_trade = None

    def observe_trade(self, observation):
        """Consume only the next regular prep observation. Never request another frame."""
        state = self.state
        pending = state.projected_trade
        if not pending:
            return
        # Round income and scheduled grants belong to the new prep roster.
        rnd = observation["match"]["round"]
        if not state.reconnecting and rnd == pending["round"] + 1:
            state.projected_trade = None
            return
        own = observation["self"]
        shop = own["shop"]
        reward = bool(shop.get("rewardOffer") or shop.get("rewardPending"))
        covered = reward or shop.get("rewardPhase") is not False
        stage = observation["match"].get("stageId")
        if rnd != pending["round"]:
            self.trade_difference(pending, "round", pending["round"], rnd)
            self.invalidate_trade()
            return
        if pending.get("stage") and stage != pending["stage"]:
            self.trade_difference(pending, "stage", pending["stage"], stage)
            self.invalidate_trade()
            return
        funds = own.get("funds")
        visible = not (covered and funds is None)
        if (state.reconnecting or ("action" not in pending and covered)
                or (visible and not self._check_balance(pending, funds))):
            self.invalidate_trade()
            return
        if (pending.get("rewards", {}).get("added") and not reward and shop.get("rewardPhase") is False):
            self.trade_difference(pending, "rewardOffer", "pending", "absent")
            self.invalidate_trade()
            return
        if covered:
            # A visible offer settles the queue prediction, but not the roster.
            pending["covered"] = True
            if reward:
                pending.pop("rewards", None)
            return
        from ..screen.vision import roster_conflicts

        unchecked = set()
        conflicts = roster_conflicts(self.reader, observation, self.track, pending["areas"], unchecked=unchecked)
        state.projected_trade = None
        if unchecked:
            self.mark_holdings_dirty(*unchecked)
        if conflicts:
            self.trade_difference(pending, sorted(conflicts)[0], "projected", "roster conflict")
            state.forget_trade_counters()
            self.mark_holdings_dirty(*conflicts)

    def _generic_trade_supported(self, own):
        band = self.gd.band(self.state.band_id)
        if (not band or own.get("bandId") not in (None, self.state.band_id)
                or (own.get("command") or {}).get("swapped")):
            return False
        return all(buff.get("key") in _TRADE_SAFE_EFFECTS
                   for row in (band, *band.get("skills", ())) for buff in row.get("buffs") or ())
