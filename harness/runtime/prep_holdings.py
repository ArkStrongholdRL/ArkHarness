"""Choose which holdings need a screen read at the start of regulation prep."""

from collections import Counter
from copy import deepcopy

from ..core.bond_derive import can_derive_bonds, piece_bonds
from ..core.track import AREAS, TEMP, Track


CHESS_GRANTS = {"SERVER_POOL_CHAR", "SERVER_MOST_BOND"}
ITEM_GRANTS = {
    "SERVER_GAIN_EQUIP", "SERVER_GAIN_RANDOM_EQUIP", "SERVER_GAIN_RANDOM_EQUIP_CHESS_IN_POOL",
    "SERVER_POOL_EQUIP", "SERVER_UPGRADE_SELF_EQUIP",
}
TRIGGER_GAIN = {"SERVER_TRIGGER_ANOTHER", "SERVER_TRIGGER_FRONT_COUNT"}
FRONT = {"UP": (1, 0), "RIGHT": (0, 1), "DOWN": (-1, 0), "LEFT": (0, -1)}
FIXED_GRANT = "preparation_start_gain_chess_from_round"
PERIODIC_GRANT = "preparation_start_gain_chess_every_n_round"


def command_merge_candidate(track, gains):
    """The first fixed gift can consume a worn copy before later gifts enter the rack."""
    for gain in gains:
        if (gain.get("effectKey") or gain.get("effectType")) != "SERVER_GAIN_EQUIP":
            continue
        key = (gain.get("bbStr") or {}).get("chess")
        if not key or not track._completes_item_merge(key) or track._item_fusion_partner(key):
            continue
        copies = track._item_locs(key)
        if len(copies) != 1 or copies[0]["area"] != "equipped":
            continue
        item = track.gd.item(key)
        golden = item.get("upgradeChessId") or item["goldenId"]
        return dict(id=key, uid=copies[0]["piece"].uid, holder=copies[0]["holder"].uid,
                    golden=golden, before=len(track._item_locs(golden)))


def resolve_command_merge(track, pending):
    """Only a net new golden item on the rack can retire the original worn copy."""
    if not pending:
        return
    golden = pending["golden"]
    if (not any(piece and piece.id == golden for piece in track.temp[:TEMP])
            or len(track._item_locs(golden)) <= pending["before"]):
        return
    for loc in track._item_locs(pending["id"]):
        if (loc["area"] == "equipped" and loc["holder"].uid == pending["holder"]
                and loc["piece"].uid == pending["uid"]):
            track._detach(loc)
            return


def command_grants_equipment(track, piece, gains, observation):
    """Include possible milestone equipment when replaying on-gain traits."""
    gd = track.gd
    own = observation["self"]
    bonds = {b["bondId"]: b for b in own.get("bonds") or ()}
    investor = bonds.get("investShip")
    if investor is None:
        # A partial bond HUD can omit an active investor when the roster
        # includes a DIY operator with unknown bonds.
        repeat = 1 if can_derive_bonds(own["board"], own["hand"], gd) else None
    elif investor.get("active") is False:
        repeat = 1
    elif investor.get("active") and type(investor.get("layers")) is int and not investor.get("layerReadFailed"):
        repeat = track._invest_repeat(observation)
    else:
        repeat = None
    added = Counter()
    for gain in gains:
        key = gain.get("effectKey") or gain.get("effectType")
        if key in ITEM_GRANTS:
            return True
        if not key or not key.startswith("SERVER_ADD_BOND"):
            continue
        if key == "SERVER_ADD_BOND_CHESS_ALL":
            items = [item.id for item in piece.items]
            if any(not gd.item(item) for item in items):
                return True
            targets = piece_bonds(gd, piece.id, items)
        else:
            targets = ((gain.get("bbStr") or {}).get("bond") or "").split(",")
        if not targets or not all(targets):
            return True
        count = (gain.get("bb") or {}).get("count")
        # Dynamic grants depend on prior triggers outside this observation.
        fixed = (key in {"SERVER_ADD_BOND", "SERVER_ADD_BOND_CHESS_ALL"}
                 and type(count) is int and repeat is not None)
        for target in targets:
            bond = gd.bond(target)
            if not bond:
                return True
            if fixed:
                added[target] += count * repeat
            for milestone in bond.get("layerMilestones") or ():
                if milestone.get("effect") != "bond_layer_added_reward_equip":
                    continue
                record = bonds.get(target, {})
                before, step = record.get("layers"), milestone.get("layer")
                if (not fixed or record.get("layerReadFailed") or type(before) is not int or before < 0
                        or type(step) is not int or step <= 0 or milestone.get("mode") != "every"):
                    return True
                if before // step != (before + added[target]) // step:
                    return True
    return False


def can_carry_roster(state, track, observation, board, previous, view, *, force):
    """A contiguous, settled preparation may inherit all unmodified areas."""
    match, own = observation["match"], observation["self"]
    rnd, shop = match["round"], own["shop"]
    return (not force and previous == rnd - 1 == state.holdings_round
            and state.stage_id == match.get("stageId") == board["stageId"]
            and board.get("deployField", "normal") == "normal"
            and bool(track.gd.band(state.band_id))
            and not (state.reconnecting or state.pending_action or state.layout_step or state.layout_before
                     or state.projected_trade or state.pending_mimic_recruit or state.pending_equipment_reward
                     or track.guessed or track.unpredicted or any(track.temp[TEMP:]))
            and view is not None and view["expanded"] and shop.get("rewardPhase") is False
            and not (shop.get("rewardOffer") or shop.get("rewardPending") or shop.get("levelPreview"))
            and type(own.get("deployCount")) is int and own["deployCount"] == track.deployed_chess_count())


def scheduled_gain(track: Track, band_id: str, rnd: int, area: str):
    """Predict a single fixed addition. No hidden queue, fusion, promotion or on-gain side effects."""
    due = [buff for buff in (track.gd.band(band_id) or {}).get("buffs", [])
           if buff.get("key") == FIXED_GRANT and (buff.get("bb") or {}).get("round") == rnd]
    if len(due) != 1 or due[0]["bb"].get("count", 1) != 1 or any(track.temp[TEMP:]):
        return None
    params = due[0].get("bbStr") or {}
    key = params.get("chess")
    if not key or track.legacy_equip_snapshot:
        return None
    if area == "temp" and params.get("type") == "equip":
        item = track.gd.item(key)
        if not item or item.get("mergeable") or item.get("canFuse") or track._item_fusion_partner(key):
            return None
        kind = "item"
    elif area == "hand" and params.get("type") == "char":
        chess = track.gd.chess(key)
        if not chess or track._completes_chess_merge(key) or any(
                (track.gd.garrison(gid) or {}).get("eventType") in (None, "SERVER_GAIN")
                for gid in chess.get("garrisonIds") or ()):
            return None
        kind = "chess"
    else:
        return None
    slot = track._handslot(kind)
    return (kind, slot, key) if slot >= 0 else None


def scheduled_pool(track: Track, band_id: str):
    """Only narrow a single direct draw with no competing gifts."""
    for buff in (track.gd.band(band_id) or {}).get("buffs") or ():
        if buff.get("key") in {FIXED_GRANT, PERIODIC_GRANT, "prep_start_random_equip_in_round",
                               "prep_start_gain_chess_from_pool_in_round", "gain_bond_char_per_round"}:
            return None
    effects = []
    for piece in track.board.values():
        for gid in (track.gd.chess(piece.id) or {}).get("garrisonIds") or ():
            effect = track.gd.garrison(gid) or {}
            if effect.get("eventType") != "SERVER_PREP_START":
                continue
            key = effect.get("effectKey") or effect.get("effectType")
            if key == "SERVER_POOL_EQUIP":
                effects.append(effect)
            elif key in ITEM_GRANTS or key in TRIGGER_GAIN:
                return None
    return effects[0] if len(effects) == 1 else None


def scheduled_pool_slots(track: Track, band_id: str):
    effect = scheduled_pool(track, band_id)
    if not effect or any(track.temp[TEMP:]):
        return None
    # On a bare rack even a merge with equipped gear can only populate
    # the rightmost count slots. Occupied racks may also lose a partner.
    if any(track.temp) and track._pool_gift_rack_slot(effect) is None:
        return None
    count = (effect.get("bb") or {}).get("count", 1)
    free = [i for i, item in enumerate(track.temp[:TEMP]) if not item]
    return free[-count:] if type(count) is int and 0 < count <= len(free) else None


def pool_draws(track, band_id, reader, frame, *, gift=None):
    """Resolve a complete batch on a trial ledger before committing any draw."""
    from ..screen.recognition.rack_templates import rack_glow, rack_icon
    from ..screen.vision import rack_rows

    effect = gift if gift is not None else scheduled_pool(track, band_id)
    if not effect or track.legacy_equip_snapshot or any(track.temp[TEMP:]):
        return None
    params = effect.get("bbStr") or {}
    count = (effect.get("bb") or {}).get("count", 1)
    if gift is not None and (count != 1 or params.get("conditionkey")):
        return None
    if (params.get("conditionkey") not in (None, "character_target_inboard")
            or type(count) is not int or not 1 <= count <= track.temp[:TEMP].count(None)):
        return None
    pool = (track.gd.raw.get("choices", {}).get("pools") or {}).get(params.get("pool")) or {}
    candidates = set(pool.get("items") or ())
    candidates.update(row[0] for row in pool.get("weighted") or () if row)
    by_icon = {}
    for key in candidates:
        item = track.gd.item(key) or {}
        label = item.get("iconId")
        if not label or label in by_icon or item.get("isGolden") or item.get("canFuse"):
            return None
        by_icon[label] = key
    if not by_icon:
        return None

    centers = reader.slots["equipment"]["centersByView"]["shopExpanded"]
    trial = deepcopy(track, {id(track.gd): track.gd})
    draws = []
    for _ in range(count):
        slot = trial._handslot("item")
        if slot < 0:
            return None
        center = centers[slot]
        label = rack_icon(frame, center, by_icon)
        if not label:
            return None
        key = by_icon[label]
        # A consumed rack copy can change the destination or hide an earlier
        # draw. The final frame alone cannot establish the original sequence.
        if trial._completes_item_merge(key) and any(
                loc["area"] != "equipped" for loc in trial._item_locs(key)):
            return None
        result = trial._acquire_item(key)
        if not result or trial.temp[slot] is not result or trial.gd.item(result.id).get("iconId") != label:
            return None
        draw = dict(slot=slot, id=key, result=result.id)
        if trial.gd.is_golden(result.id) != rack_glow(frame, center):
            if gift is None:
                return None
            # The icon names the item, but only its details can settle the variant.
            draw["needsDetails"] = True
        draws.append(draw)
    empty = {row["slot"]: row["p_empty"] for row in rack_rows(reader, frame)}
    if gift is not None and empty.get(draws[0]["slot"], 1) > .05:
        return None
    if not rack_consistent(trial.temp, empty):
        return None
    return draws


def rack_consistent(rack, empty):
    """A missing row or a strong occupancy contradiction invalidates the batch."""
    return all(i in empty and (empty[i] < .995 if piece else empty[i] > .05)
               for i, piece in enumerate(rack[:TEMP]))


def supply_gain(track, key, reader, frame):
    """A submitted draft and an occupied destination must agree on a simple addition."""
    from ..screen.vision import rack_rows

    slot = track._handslot("item")
    if (slot < 0 or track.legacy_equip_snapshot or any(track.temp[TEMP:]) or not track.gd.item(key)
            or track._completes_item_merge(key) or track._item_fusion_partner(key)):
        return None
    empty = {row["slot"]: row["p_empty"] for row in rack_rows(reader, frame)}
    expected = list(track.temp)
    expected[slot] = key
    if empty.get(slot, 1) > .05 or not rack_consistent(expected, empty):
        return None
    return "item", slot, key


def prep_read_details(track: Track, band_id: str | None, current_round: int, tracked_round: int | None,
                      deploy_count: int | None, *, force: bool = False) -> tuple[dict[str, str], int]:
    """Plan reads from the previous known roster and deterministic round schedule."""
    if force or tracked_round not in (current_round - 1, current_round) or not track.gd.band(band_id):
        reason = "requested or uncertain holdings" if force else "initial calibration"
        return dict.fromkeys(AREAS, reason), 0
    board = {tuple(map(int, key.split(","))): piece for key, piece in track.board.items()
             if piece.kind == "chess"}
    reads = {}
    if deploy_count != len(board):
        reads["board"] = "deployment count unreadable" if deploy_count is None else "deployment count changed"
        if tracked_round != current_round and type(deploy_count) is int and deploy_count < len(board):
            reads["hand"] = "a planned deployment may still be in hand"
    if tracked_round == current_round:
        return reads, 0
    gd = track.gd

    grants = 0
    for buff in gd.band(band_id).get("buffs") or []:
        key, params = buff.get("key"), buff.get("bb") or {}
        round_start = params.get("round")
        if key == "gain_bond_char_per_round" and isinstance(round_start, int):
            interval = max(1, params.get("preround") or 1)
            due = current_round >= round_start and (current_round - round_start) % interval == 0
        elif key == PERIODIC_GRANT and isinstance(round_start, int):
            due = round_start > 0 and current_round % round_start == 0
        else:
            due = round_start == current_round
        if not due:
            continue
        if key == "prep_start_random_equip_in_round":
            reads["temp"] = "scheduled random squad equipment"
        if key in {FIXED_GRANT, PERIODIC_GRANT, "prep_start_gain_chess_from_pool_in_round", "gain_bond_char_per_round"}:
            if (buff.get("bbStr") or {}).get("type") == "equip":
                reason = "scheduled fixed equipment" if key == FIXED_GRANT else "scheduled squad equipment"
                reads["temp"] = "multiple squad equipment grants" if "temp" in reads else reason
            else:
                reads["hand"] = "scheduled squad operator"
                grants += params.get("count") or 1

    def effects(piece, event):
        record = gd.chess(piece.id) or {}
        return [g for gid in record.get("garrisonIds") or [] if (g := gd.garrison(gid))
                and g.get("eventType") == event]

    row_counts = Counter(row for row, _ in board)
    for (row, col), piece in board.items():
        effects_to_read = []
        for effect in effects(piece, "SERVER_PREP_START"):
            key = effect.get("effectKey") or effect.get("effectType")
            params, cond = effect.get("bb") or {}, effect.get("bbStr") or {}
            if cond.get("conditionkey") == "character_same_row" and row_counts[row] < params.get("check_count", 0):
                continue
            if key in TRIGGER_GAIN and cond.get("event") == "SERVER_GAIN":
                directions = (FRONT[piece.dir],) if piece.dir in FRONT else FRONT.values()
                for dr, dc in directions:
                    for step in range(1, (params.get("count") or 1) + 1):
                        if target := board.get((row + dr * step, col + dc * step)):
                            effects_to_read.extend(effects(target, "SERVER_GAIN"))
            else:
                effects_to_read.append(effect)
        for effect in effects_to_read:
            key = effect.get("effectKey") or effect.get("effectType")
            if key in CHESS_GRANTS:
                reads["hand"] = "operator grant at prep start"
                grants += (effect.get("bb") or {}).get("count") or 1
            if key == "SERVER_UPGRADE_SELF_EQUIP":
                equipped = [(gd.item(item.id) or {}) for item in piece.items]
                if not any(not item.get("isGolden") and gd.item(item.get("upgradeChessId") or item.get("goldenId"))
                           for item in equipped):
                    continue
            if key in ITEM_GRANTS:
                reads["temp"] = "equipment effect at prep start"

    # A settlement transformation can replace a fielded operator and return its gear.
    all_chess = list(board.values()) + [p for p in track.hand + track.temp if p and p.kind == "chess"]
    if any(b.get("key") == "char_chess_transformation_equip"
           for piece in all_chess for item in piece.items for b in (gd.item(item.id) or {}).get("buffs", [])):
        return dict.fromkeys(AREAS, "post-battle transformation"), 0

    copies = Counter(gd.base_id_of(p.id) for p in all_chess if not gd.is_golden(p.id))
    if grants:
        merge_bases = {base for base, count in copies.items() if count + grants >= gd.merge_count(base) > 0}
        if any(not gd.is_golden(p.id) and gd.base_id_of(p.id) in merge_bases for p in board.values()):
            reads["board"] = "fielded operator could merge"
        if any(p.items and not gd.is_golden(p.id) and gd.base_id_of(p.id) in merge_bases for p in all_chess):
            reads["temp"] = "a merge could return equipped items"

    victoria = "victoriaShip"
    members = {gd.base_id_of(p.id) for p in board.values() if victoria in (gd.chess(p.id) or {}).get("bonds", [])}
    thresholds = (gd.bond(victoria) or {}).get("thresholds") or []
    if thresholds and len(members) >= thresholds[0]:
        reads["temp"] = "active Victoria milestone can grant equipment"
    overflow = [piece for piece in track.temp[TEMP:] if piece]
    if any(piece.kind != "item" for piece in overflow):
        reads.setdefault("hand", "tracked overflow can refill the bench")
    if any(piece.kind == "item" for piece in overflow):
        reads["temp"] = "tracked overflow can refill the rack"
    return reads, grants
