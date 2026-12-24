"""Predict deterministic trades. The game supplies every actual reward choice."""

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass

from ..core.actions import ACT, TEMP
from ..core.bond_derive import can_derive_bonds
from ..sidecar import SidecarError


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


def _inventory(own):
    # JS allocates its own UIDs. Compare placement, variants and equipment,
    # preserving the Python identities (including the owner's summon links).
    def piece(p):
        if p:
            return p["kind"], p["id"], tuple(p.get("items") or ()), p.get("count"), p.get("dir")
    return ([piece(p) for p in own["hand"]], [piece(p) for p in own["temp"]],
            {(p["row"], p["col"]): piece(p) for p in own["board"]})


def _trade_matches(before, trial, holdings):
    """The simulator defaults missing facings to RIGHT. Do not persist this default."""
    actual = _inventory(holdings)
    projected = _inventory(trial.to_screen()["self"])
    for tile, piece in projected[2].items():
        if piece[-1] is not None or actual[2].get(tile) != (*piece[:-1], "RIGHT"):
            continue
        key = f"{tile[0]},{tile[1]}"
        original = before.board.get(key)
        current = trial.board[key]
        if (original and original.dir is None and original.uid == current.uid and original.id == current.id
                and original.kind == current.kind == "chess"
                and [(p.uid, p.id) for p in original.items] == [(p.uid, p.id) for p in current.items]):
            actual[2][tile] = piece
    return actual == projected


def _changed_slots(before, after, previous):
    """Accumulate destinations, including cards consumed again by a later merge."""
    left, right = before.move_position(), after.move_position()
    hand = {i for i, (a, b) in enumerate(zip(left["hand"], right["hand"])) if a != b}
    board = {key for key in left["board"].keys() | right["board"].keys()
             if left["board"].get(key) != right["board"].get(key)}
    return {"hand": sorted(hand.union(previous.get("hand", ()))),
            "board": sorted(board.union(previous.get("board", ())))}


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
        if (state.mode_id != "mode_single_20"
                or state.round != state.holdings_round or state.round != state.prep_round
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
        if (not slots or not self.newsim or not self._generic_trade_supported(own)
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

    def observe_balance(self, funds):
        """Use the balance already attached to the next command's input frame."""
        pending = self.state.projected_trade
        if pending and not pending["offers"]:
            if funds != pending["funds"]:
                self.invalidate_trade()
            else:
                self.finish_trade(pending)

    def finish_trade(self, pending):
        self.state.projected_trade = None
        if pending.get("rackSlots"):
            self.mark_rack_slots(pending["rackSlots"])

    def carry_balance(self, receipt):
        # Refresh and level commands compute their receipts from the preceding
        # decision. Carry the prediction until the next real observation.
        pending = self.state.projected_trade
        if pending:
            pending["funds"] = receipt["after"]["funds"]

    def invalidate_trade(self):
        pending = self.state.projected_trade
        if pending:
            self.mark_holdings_dirty(*pending["areas"])
            self.state.projected_trade = None

    def observe_trade(self, observation):
        """Consume only the next regular prep observation. Never request another frame."""
        state = self.state
        pending = state.projected_trade
        if not pending:
            return
        own = observation["self"]
        shop = own["shop"]
        reward = bool(shop.get("rewardOffer") or shop.get("rewardPending"))
        # A selected card can be followed by another free choice. Only
        # extend an existing chain on an explicit reward screen. A sale
        # or an ordinary purchase must never start one this way.
        extra = (pending.get("picked") and reward and shop.get("rewardPhase") is True
                 and not state.pending_equipment_reward and not state.pending_mimic_recruit)
        if (observation["match"]["round"] != pending["round"] or state.reconnecting
                or pending.get("stage") and observation["match"].get("stageId") != pending["stage"]
                or type(pending["funds"]) is not int
                or own.get("funds") != pending["funds"]
                or (reward != bool(pending["offers"]) and not extra)
                or not reward and shop.get("rewardPhase") is not False):
            self.invalidate_trade()
            return
        if reward:
            pending["offers"] = 1
        else:
            from ..screen.vision import roster_conflicts

            conflicts = roster_conflicts(self.reader, observation, self.track, pending["areas"],
                                         changed=pending.get("changed"))
            self.finish_trade(pending)
            if conflicts:
                self.mark_holdings_dirty(*conflicts)
                return
        # This receipt was followed by the expected balance and reward phase.
        # Apply the increment once, including when another pick is pending.
        if granted := pending.pop("freeGranted", 0):
            state.refresh_counters = pending.pop("refreshCounters")
            state.tactic_free_refreshes += granted
            shop.update(refreshPrice=0, freeRefreshes=state.tactic_free_refreshes)

    def _generic_trade_supported(self, own):
        band = self.gd.band(self.state.band_id)
        if (not band or own.get("bandId") not in (None, self.state.band_id)
                or (own.get("command") or {}).get("swapped")):
            return False
        return all(buff.get("key") in _TRADE_SAFE_EFFECTS
                   for row in (band, *band.get("skills", ())) for buff in row.get("buffs") or ())

    def _trade_projection(self, st, trade, track, funds):
        state = self.state
        if (state.mode_id != "mode_single_20" or not self._generic_trade_supported(st["self"])
                or state.command_price_unknown or state.shop_level_uncertain or state.reconnecting
                or state.pending_equipment_reward or state.pending_mimic_recruit
                or state.round != state.prep_round or state.round != state.holdings_round
                or state.round != st["match"]["round"] or not self.newsim
                or any(track.temp[TEMP:]) or track.guessed):
            return None
        # A single non-fusing pool gift has a known destination even though
        # its identity is unknown. Keep that cell empty until the rack read.
        unknown_slot = None
        if track.unpredicted:
            if (trade["name"] == "sell" or len(track.unpredicted) != 1
                    or track.unpredicted[0][1] != "SERVER_POOL_EQUIP" or len(track.gift_rack_slots) != 1):
                return None
            unknown_slot = track.gift_rack_slots[0]
            if unknown_slot is None or track.temp[unknown_slot] is not None:
                return None
        if state.dirty_areas:
            # A pending rack read can wait through choices that leave all
            # equipment untouched. Do not allocate against an uncertain rack.
            if trade["name"] != "reward" or state.dirty_areas != ["temp"]:
                return None
            if unknown_slot is not None and state.dirty_rack_slots != [unknown_slot]:
                return None
            if self.track.move_position()["temp"] != track.move_position()["temp"]:
                return None
        try:
            result = self.sc.request("projectTrade", st, trade=trade,
                                     refreshCounters=state.refresh_counters)
        except (SidecarError, BrokenPipeError):
            return None
        if not result.get("accepted") or result["funds"] != funds:
            return None
        if unknown_slot is not None:
            result["holdings"]["temp"][unknown_slot] = None
        if not _trade_matches(self.track, track, result["holdings"]):
            return None
        return result

    def project_gain(self, action, st, cid, receipt, sources):
        """Project one confirmed choice, accumulating changes until the paid shop returns."""
        state = self.state
        if state.mode_id != "mode_single_20":
            return False
        own = st["self"]
        buying = ACT["BUY"] <= action < ACT["SELL"]
        pending = state.projected_trade
        gained = self.gd.golden_id_of(cid) if sources else cid
        refresh_trait = any((self.gd.garrison(gid) or {}).get("effectKey") == "SERVER_GAIN_FREE_REFRESH_UPGRADE_COUNT"
                            for gid in (self.gd.chess(gained) or {}).get("garrisonIds") or ())
        if buying:
            if not (sources or refresh_trait) or pending:
                return False
        else:
            # A reward chain can start after an unprojected purchase. Only a
            # real free offer on the current stage may establish a new chain.
            if (own["shop"].get("rewardPhase") is not True
                    or not state.stage_id or st["match"].get("stageId") != state.stage_id
                    or pending and (not pending["offers"] or pending["round"] != state.round
                                    or pending["funds"] != own.get("funds"))):
                return False
        returned = {item.uid for loc in sources for item in loc["piece"].items}
        if (receipt.get("submitted") is not True or receipt.get("pendingConfirmation")
                or receipt.get("id") != cid or receipt.get("round") != state.round
                or receipt.get("kind") != "chess" or type(receipt.get("slot")) is not int
                or type(own.get("funds")) is not int or receipt.get("fundsBefore") != own["funds"]
                or type(receipt.get("price")) is not int or not buying and receipt["price"] != 0
                or (not sources and self.track._handslot("chess") < 0) or any(self.track.temp[TEMP:])
                or len(returned) > self.track.temp[:TEMP].count(None)
                or state.tactic_upgrades.get("chess")):
            return False
        shop = own["shop"]
        slots = (shop if buying else shop.get("rewardOffer") or {}).get("slots") or []
        index = action - (ACT["BUY"] if buying else ACT["REWARD"])
        if (not 0 <= index < len(slots) or (slots[index] or {}).get("id") != cid
                or receipt["slot"] != index or slots[index].get("price") != receipt["price"]
                or slots[index].get("kind") != "chess" or slots[index].get("sold")):
            return False
        trade = dict(name="buy" if buying else "reward", id=cid,
                     slot=receipt["slot"], price=receipt["price"])
        tiles = [loc["key"] for loc in sources if loc["area"] == "board"]
        if len(tiles) > 1:
            if (own.get("deployField", "normal") != "normal" or state.round in (self.gd.boss_round, self.gd.hidden_round)
                    or not state.stage_id or st["match"].get("stageId") != state.stage_id):
                return False
            # 2.8.01 LocalPlayer._BonusWhenOwnedCharChess keeps the largest
            # GridPosition.Encode (row << 16 | col) and its direction.
            trade["mergeTile"] = max(tiles, key=lambda key: tuple(map(int, key.split(","))))
        # Fork only the small mutable roster. Never import generated items or
        # generated offer IDs from the engine, even if a random roll coincides.
        trial = deepcopy(self.track, {id(self.track.gd): self.track.gd})
        if not trial.apply(action, st, merge_tile=trade.get("mergeTile")):
            return False
        funds = own["funds"] - receipt["price"]
        result = self._trade_projection(st, trade, trial, funds)
        if not result or bool(result["offers"]) != bool(sources):
            return False
        areas = set(self.chess_gain_areas(cid))
        batch = pending or {}
        rack = set(batch.get("rackSlots", ()))
        if returned:
            # Each returned item must survive in a previously empty cell.
            # Fusion, displacement or any additional gift needs a wider read.
            destinations = [i for i, p in enumerate(trial.temp[:TEMP]) if p and p.uid in returned]
            if len(destinations) != len(returned) or trial.unpredicted:
                return False
            for i, (old, new) in enumerate(zip(self.track.temp[:TEMP], trial.temp[:TEMP])):
                if i in destinations:
                    if old:
                        return False
                elif (old and (old.uid, old.id, old.count)) != (new and (new.uid, new.id, new.count)):
                    return False
            rack.update(destinations)
        elif trial.unpredicted:
            # note_track_gifts schedules the unknown slot on the real rack.
            areas.add("temp")
        elif "temp" in areas:
            self.mark_holdings_dirty("temp")
        areas.update(batch.get("areas", ()))
        # A free offer without a projected parent, or a merge involving gear
        # or a full bench, needs positive evidence on the final paid frame.
        # Keep ordinary confirmed trades on their existing conflict-only path.
        changed = batch.get("changed")
        if (changed or returned or not buying and not pending or self.track._handslot("chess") < 0
                or len(tiles) > 1 and not own.get("deployField")):
            changed = _changed_slots(self.track, trial, changed or {})
            areas.update(area for area, keys in changed.items() if keys)
        trial.stand_ins = state.stand_ins
        self.track = trial
        picks = batch.get("picks", 0) + int(not buying)
        state.projected_trade = dict(round=state.round, stage=state.stage_id, funds=funds, offers=int(bool(sources)),
                                     picked=not buying, picks=picks, areas=sorted(areas),
                                     rackSlots=sorted(rack), changed=changed)
        if picks:
            receipt["rewardBatchSize"] = picks
        if refresh_trait and result["freeGranted"] > 0 and result["refreshCounters"] != state.refresh_counters:
            state.projected_trade.update(freeGranted=result["freeGranted"], refreshCounters=result["refreshCounters"])
        receipt["requiresReward"] = bool(sources)
        return True

    def project_sale(self, piece, area, receipt):
        """Keep the paid row only for a plain fixed-price sale with a known balance."""
        st = self.model_state
        own = st["self"]
        shop = own["shop"]
        before = receipt.get("before") or {}
        price = self.gd.sell_price(piece.id)
        if (area != "hand" or price is None or receipt.get("price") != price
                or before.get("round") != self.state.round
                or type(before.get("funds")) is not int or before["funds"] != own.get("funds")
                or shop.get("rewardPhase") is not False or shop.get("rewardOffer") or shop.get("rewardPending")
                or not shop.get("slots") or any(not s or not s.get("sold") and
                   (not s.get("id") or type(s.get("price")) is not int) for s in shop["slots"])
                or any(self.track.temp[TEMP:]) or not can_derive_bonds(own["board"], own["hand"], self.gd)
                or any((self.gd.garrison(g) or {}).get("eventType") in (None, "SERVER_CHESS_SOLD")
                       for g in self.gd.chess(piece.id).get("garrisonIds") or ())):
            return False
        funds = before["funds"] + price
        projection = self._trade_projection(st, dict(name="sell", uid=piece.uid), self.track, funds)
        if not projection or projection["offers"] or projection["shopChanged"]:
            return False
        # The shop is collapsed. Continue from the board and let the next
        # command reopen it only when that command needs it.
        self.state.projected_trade = dict(round=self.state.round, funds=funds, offers=0, areas=[area])
        self.observed = {**self.observed, "self": dict(self.observed["self"], funds=funds,
                                                       deployCount=self.track.deployed_chess_count())}
        self.reader.preparation_frame = (None, None)
        self.facts["expanded"] = False
        receipt["localSale"] = True
        return True
