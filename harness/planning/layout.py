"""Build the layout model input and plan executable moves from its output."""

from dataclasses import dataclass

from ..core.board import board_tiles
from ..core.errors import SubmittedMoveRejected
from ..core.track import Track, position


DIRECTIONS = {"UP", "RIGHT", "DOWN", "LEFT"}
MONSTR_PROSTHESIS = "token_10050_monstr_prosts"


def tile_key(tile: tuple[int, int]) -> str:
    return f"{tile[0]},{tile[1]}"


def calibrated_layout_tiles(board: dict) -> set[tuple[int, int]]:
    return set.intersection(*({tuple(cell[:2]) for cell in board["views"][view]["groundCenters"]}
                              for view in ("normal", "drag")))


def layout_tiles(stage: dict, view: str) -> dict[str, str]:
    return {tile_key(tile): "ranged" if kind == "rangedOnly" else kind
            for tile, kind in board_tiles(stage, view)}


def piece_features(record: dict) -> dict:
    position = (record.get("position") or "").upper()
    if not position and record.get("chessType") == "DIY":
        raise ValueError("A self-selected operator needs its resolved catalog record")
    cls = {"MELEE": "melee", "RANGED": "ranged"}.get(position, "all")
    placement = cls
    if record.get("rangedTilesOnly") is True:
        placement = "high"
    elif cls == "melee" and record.get("placeOnRanged") is True:
        placement = "all"
    attack = record.get("attackKind")
    heal = record.get("dmgType") == "heal" or attack == "heal"
    block = (record.get("stats") or {}).get("blockCnt")
    block = 1 if block is None else max(0, block)
    return {"cls": cls, "placement": placement, "block": block if cls == "melee" and attack != "none" else 0,
            "heal": heal, "air": bool(record.get("canHitFly")) and not heal and attack != "none",
            "ground": not heal}


def build_layout_state(track: Track, screen: dict, selected_uids: list[int], *,
                       side: str | None = None) -> dict:
    """Use the caller's chosen lineup and the current match/seat facts."""
    match, own = screen["match"], screen["self"]
    stage_id, current_round = match.get("stageId"), match.get("round")
    stage = track.gd.stage(stage_id)
    lp, cap = own.get("lp"), own.get("deployCap")
    if not stage or type(current_round) is not int or type(lp) is not int or type(cap) is not int:
        raise ValueError("Layout needs a known stage, round, life and deployment capacity")
    if (len(selected_uids) != len(set(selected_uids)) or len(selected_uids) > cap
            or any(type(uid) is not int for uid in selected_uids)):
        raise ValueError("Selected UIDs must be unique integers within deployment capacity")
    config = screen.get("config") or {}
    leader_rounds = (config.get("bossRound") or track.gd.boss_round,
                     config.get("hiddenRound") or track.gd.hidden_round)
    view = "normal"
    if current_round in leader_rounds:
        side = side or "L"
        if side not in {"L", "R"}:
            raise ValueError("Leader layout needs a valid field side")
        view = "bossLeft" if side == "L" else "bossRight"

    pieces = []
    for uid in selected_uids:
        loc = track._loc_by_uid(uid)
        if loc is None or loc["area"] not in {"hand", "board"} or loc["piece"].kind != "chess":
            raise ValueError(f"UID {uid} is not an operator available in hand or on the board")
        piece = loc["piece"]
        record = track.gd.chess(piece.id)
        if record is None:
            raise ValueError(f"No operator record for UID {uid}")
        pieces.append({"uid": uid, "id": piece.id, "golden": track.gd.is_golden(piece.id),
                       "items": [item.id for item in piece.items], **piece_features(record),
                       "key": loc.get("key"), "dir": piece.dir if loc["area"] == "board" else None})
    # Terrain is static. Occupancy, including summons, comes from each Core preview below.
    tiles = layout_tiles(stage, view)
    return {"pieces": pieces, "map": tiles, "lp": lp, "deployCap": cap, "side": side}


@dataclass(frozen=True)
class LayoutStep:
    uid: int
    source: tuple[int, int] | None
    target: tuple[int, int] | None
    hand_slot: int | None
    direction: str | None
    swap: bool = False


def keep_identical(track: Track, final: list[dict], reserved=(), summons=()) -> None:
    """Hand each tile to an identical operator already standing on it, so interchangeable copies never trade places.

    Identical means the same operator record, which tells golden apart, with the same equipment.
    `reserved` UIDs are still named by later operations and keep their planned tiles.
    `summons` follow the tile: each one was planned inside the range of whoever ends up standing there.
    """
    def kind(piece):
        return piece.id, tuple(sorted(item.id for item in piece.items))

    standing = {as_tile(key): piece for key, piece in track.board.items() if piece.kind == "chess"}
    planned = {entry["uid"] for entry in final}
    groups = {}
    for entry in final:
        if entry["uid"] not in reserved:
            piece = track._loc_by_uid(entry["uid"])["piece"]
            groups.setdefault(kind(piece), []).append(entry)
    owners = {}
    for key, entries in groups.items():
        # A copy the plan left out may stay where it is instead of a chosen one moving in.
        spare = [p.uid for p in standing.values() if kind(p) == key and p.uid not in planned and p.uid not in reserved]
        members = [entry["uid"] for entry in entries]
        if len(members) + len(spare) < 2:
            continue
        kept = {}
        for i, entry in enumerate(entries):
            piece = standing.get((entry["row"], entry["col"]))
            if piece and piece.uid in (*members, *spare):
                kept[i] = piece.uid
        taken = set(kept.values())
        # Operators already on the board move before any from the hand is deployed in their place.
        on_board = {p.uid for p in standing.values()}
        rest = iter(sorted((uid for uid in members if uid not in taken), key=lambda uid: uid not in on_board))
        for i, entry in enumerate(entries):
            uid = kept[i] if i in kept else next(rest)
            owners[entry["uid"]] = uid
            entry["uid"] = uid
    for summon in summons:
        summon["ownerUid"] = owners.get(summon.get("ownerUid"), summon.get("ownerUid"))


def settled_summons(track: Track, summons: list[dict], final: list[dict]) -> frozenset[int]:
    """Summons already where the plan wants them, beside an owner that does not move. They are left alone."""
    stays = {p["uid"] for p in final
             if (loc := track._loc_by_uid(p["uid"])) and loc.get("key") == tile_key((p["row"], p["col"]))}
    settled = set()
    for wanted in summons:
        piece = track.board.get(tile_key((wanted["row"], wanted["col"])))
        if (piece and piece.kind == "token" and piece.id == wanted["id"] and piece.owner == wanted.get("ownerUid")
                and piece.owner in stays and piece.dir in (None, wanted.get("dir"))):
            settled.add(piece.uid)
    return frozenset(settled)


def plan_layout(track: Track, state: dict, result: dict, calibrated: set[tuple[int, int]],
                keep: frozenset[int] = frozenset()) -> list[LayoutStep]:
    """Preflight the entire board before any MFW movement, including temporary moves."""
    profiles = {piece["uid"]: piece for piece in state["pieces"]}
    targets = {row["uid"]: (tuple(row["to"]), row["dir"]) for row in result["board"]}
    if len(targets) != len(result["board"]) or targets.keys() != profiles.keys():
        raise ValueError("The chosen layout must place each selected UID exactly once")
    target_tiles = {tile for tile, _ in targets.values()}
    if len(target_tiles) != len(targets):
        raise ValueError("Two operators have the same layout destination")
    tiles = state["map"]
    for uid, (tile, direction) in targets.items():
        if len(tile) != 2 or any(type(value) is not int for value in tile) or direction not in DIRECTIONS:
            raise ValueError(f"Invalid layout destination {tile} or facing {direction!r} for UID {uid}")
        if tile not in calibrated:
            raise ValueError(f"Uncalibrated layout destination {tile} for UID {uid}")
        if not permits(tiles, profiles[uid], tile):
            raise ValueError(f"Layout destination {tile} is not deployable for UID {uid} ({profiles[uid]['id']})")
    for key, piece in track.board.items():
        if piece.kind not in {"chess", "token"} or as_tile(key) not in calibrated:
            raise ValueError("Layout requires a calibrated board of trackable pieces")
    for uid, profile in profiles.items():
        loc = track._loc_by_uid(uid)
        if (loc is None or loc["area"] not in {"board", "hand"} or loc["piece"].id != profile["id"]
                or loc.get("key") != profile["key"]
                or loc["area"] == "board" and loc["piece"].dir != profile["dir"]):
            raise ValueError(f"Layout input for UID {uid} differs from current bookkeeping")
    if "ops" in result:
        validate_ops(result["ops"], profiles, targets)

    shadow = Track(track.gd, track.session.fork())
    steps = []
    staged = set()
    remaining = list(targets)
    summons = result.get("summons", ())

    def place(uid, partner=None):
        # A swap can displace the owner even if it is not the dragged unit.
        move = (uid, *targets[uid], partner is not None)
        for dest in summons:
            owner = dest.get("ownerUid")
            if owner is None or owner not in (uid, partner) or not all(shadow.hand):
                continue
            token = next((p for p in shadow.board.values() if p.kind == "token" and p.uid is not None
                          and p.owner == owner and p.id == dest["id"]), None)
            if token is None:
                continue
            order = full_hand_order(shadow, move, token.uid, dest, targets, state, calibrated)
            if order:
                for action in order:
                    simulate(shadow, steps, *action)
                return
        simulate(shadow, steps, *move)

    while True:
        leaving_owners = {piece.uid for piece in shadow.board.values()
                          if piece.kind == "chess" and piece.uid not in targets}
        # Benching an outgoing operator frees deployment capacity. Taking a summon
        # first can consume the last hand slot while the incoming operator is blocked.
        excess = [piece.uid for piece in sorted(shadow.board.values(), key=lambda p: p.kind != "chess")
                  if piece.uid not in targets and piece.uid not in keep and piece.id != MONSTR_PROSTHESIS
                  and (piece.kind != "token" or piece.owner not in leaving_owners)]
        pending = [uid for uid in remaining if not at_destination(shadow._loc_by_uid(uid), targets[uid])]
        if not pending and not excess:
            return steps
        withdrawable = next((uid for uid in excess if shadow.withdraw_slot(uid) >= 0), None)
        if withdrawable is not None:
            simulate(shadow, steps, withdrawable, None, None)
            continue
        # Only the dragged operator gets a direction picker. If just one partner
        # needs to turn, drag that one so the swap completes both placements.
        local = next(((uid, partner) for uid in pending for partner in [swap_partner(shadow, targets, uid)]
                      if partner is not None or in_place(shadow, targets, uid)), None)
        if local is not None:
            uid, partner = local
            if partner is None:
                # Schedule one turn on the final tile even if Core leaves its facing unknown.
                remaining.remove(uid)
            elif (shadow._loc_by_uid(uid)["piece"].dir == targets[uid][1]
                  and shadow._loc_by_uid(partner)["piece"].dir != targets[partner][1]):
                uid, partner = partner, uid
            place(uid, partner)
            continue
        for uid in pending:
            target, _ = targets[uid]
            loc = shadow._loc_by_uid(uid)
            if tile_key(target) not in shadow.board and (loc["area"] == "board"
                    or shadow.deployed_chess_count() < state["deployCap"]):
                place(uid)
                break
        else:
            # Moving the owner may already have freed the tile. If the summon stayed,
            # drag it to its planned destination instead of trying to open its details.
            if move_blocking_summon(shadow, steps, targets, summons, tiles, calibrated):
                continue
            for uid in pending:
                loc = shadow._loc_by_uid(uid)
                if loc["area"] != "board" or uid in staged:
                    continue
                free_hand = shadow.withdraw_slot(uid) >= 0
                if free_hand and loc["key"] == tile_key(targets[uid][0]):
                    simulate(shadow, steps, uid, None, None)
                    staged.add(uid)
                    break
                free = calibrated - target_tiles - {as_tile(key) for key in shadow.board}
                compatible = [tile for tile in free if permits(tiles, profiles[uid], tile)]
                origin = as_tile(loc["key"])
                cols = [tile[1] for tile in calibrated]
                center = (min(cols) + max(cols)) / 2
                spare = min(compatible,
                            key=lambda tile: (abs(tile[0] - origin[0]), abs(tile[1] - center), tile),
                            default=None)
                if spare is not None:
                    simulate(shadow, steps, uid, spare, targets[uid][1])
                    staged.add(uid)
                    break
                if free_hand:
                    simulate(shadow, steps, uid, None, None)
                    staged.add(uid)
                    break
            else:
                # Hand and field are both full: drag an incoming operator onto an outgoing one to exchange them.
                swap = next(((uid, tile) for uid in pending if shadow._loc_by_uid(uid)["area"] == "hand"
                             for tile in sorted((as_tile(key) for key, piece in shadow.board.items()
                                                 if piece.kind == "chess" and piece.uid not in targets),
                                                key=lambda tile: tile != targets[uid][0])
                             if tile in calibrated and permits(tiles, profiles[uid], tile)), None)
                if swap is None:
                    # A summon takes no deployment slot. With the hand full it can stay where it is.
                    if not pending and all(piece.kind == "token" for piece in shadow.board.values()
                                           if piece.uid in excess):
                        return steps
                    raise ValueError("The layout needs a compatible empty board tile or a free hand slot")
                uid, tile = swap
                simulate(shadow, steps, uid, tile, targets[uid][1])


def full_hand_order(shadow: Track, move: tuple, token_uid: int, dest: dict, targets: dict, state: dict,
                    calibrated: set[tuple[int, int]]) -> list[tuple] | None:
    """Keep a fielded summon accessible through its owner's move. Core decides which routes work."""
    goal = dest["row"], dest["col"]
    facing = dest.get("dir")
    reserved = {tile for tile, _ in targets.values()}
    if (goal not in calibrated or tile_key(goal) not in state["map"] or goal in reserved
            or facing not in DIRECTIONS):
        return None

    checkpoint = shadow.session.save()

    def works(order, *, in_hand=False):
        trial = Track(shadow.gd, shadow.session.fork(checkpoint))
        for uid, tile, direction, swap in order:
            loc = trial._loc_by_uid(uid)
            if not loc or loc["area"] not in {"hand", "board"}:
                return False
            if not swap and tile_key(tile) in trial.board and loc.get("key") != tile_key(tile):
                return False
            to = dict(area="board", row=tile[0], col=tile[1])
            action = {"op": "move", "from": position(loc), "to": to, "dir": direction}
            if not trial.session.issue(action)["applied"]:
                return False
        loc = trial._loc_by_uid(token_uid)
        return loc is not None and (loc["area"] == "hand" if in_hand else loc.get("key") == tile_key(goal))

    drop = (token_uid, goal, facing, False)
    if works([move]):
        return [move]
    for order in ([drop, move], [move, drop]):
        if works(order):
            return order

    # A selected bench operator can make room for the normal end-of-turn summon drop.
    if shadow.deployed_chess_count() < state["deployCap"]:
        for uid, (tile, direction) in targets.items():
            if shadow._loc_by_uid(uid)["area"] == "hand" and tile_key(tile) not in shadow.board:
                order = [(uid, tile, direction, False), move]
                if works(order, in_hand=True):
                    return order

    # The destination may be unreachable until the owner moves. Try one shared empty tile.
    free = calibrated - reserved - {as_tile(key) for key in shadow.board} - {goal}
    for tile in sorted(free):
        if tile_key(tile) in state["map"]:
            order = [(token_uid, tile, facing, False), move, drop]
            if works(order):
                return order
    return None


def move_blocking_summon(shadow: Track, steps: list[LayoutStep], targets: dict, summons, tiles: dict,
                         calibrated: set[tuple[int, int]]) -> bool:
    for dest in summons:
        owner = dest.get("ownerUid")
        tile = dest["row"], dest["col"]
        if (owner not in targets or not in_place(shadow, targets, owner)
                or tile not in calibrated or tile_key(tile) not in tiles or tile_key(tile) in shadow.board
                or dest.get("dir") not in DIRECTIONS or any(goal == tile for goal, _ in targets.values())):
            continue
        for goal, _ in targets.values():
            blocker = shadow.board.get(tile_key(goal))
            if (blocker and blocker.kind == "token" and blocker.uid is not None
                    and blocker.owner == owner and blocker.id == dest["id"]):
                simulate(shadow, steps, blocker.uid, tile, dest["dir"])
                return True
    return False


def in_place(shadow: Track, targets: dict, uid: int) -> bool:
    loc = shadow._loc_by_uid(uid)
    return loc["area"] == "board" and loc["key"] == tile_key(targets[uid][0])


def swap_partner(shadow: Track, targets: dict, uid: int) -> int | None:
    """The board operator that stands on this one's target tile and is bound for this one's tile."""
    loc = shadow._loc_by_uid(uid)
    if loc["area"] != "board":
        return None
    other = shadow.board.get(tile_key(targets[uid][0]))
    if other is None or other.kind != "chess" or other.uid == uid or other.uid not in targets:
        return None
    return other.uid if tile_key(targets[other.uid][0]) == loc["key"] else None


def as_tile(key: str) -> tuple[int, int]:
    row, col = key.split(",")
    return int(row), int(col)


def permits(tiles: dict, profile: dict, tile: tuple[int, int]) -> bool:
    kind = tiles.get(tile_key(tile))
    placement = profile["placement"] if "placement" in profile else profile["cls"]
    return (kind == "melee" and placement != "high") or (kind == "ranged" and placement != "melee")


def at_destination(loc: dict, target: tuple) -> bool:
    tile, direction = target
    return loc.get("key") == tile_key(tile) and loc["piece"].dir == direction


def validate_ops(ops: list, profiles: dict, targets: dict) -> None:
    seen = set()
    for op in ops:
        uid = op.get("uid")
        if op.get("op") != "move" or uid not in targets or uid in seen:
            raise ValueError("Layout operations must be unique moves of selected UIDs")
        key = profiles[uid]["key"]
        source = None if op["from"] is None else tuple(op["from"])
        if source != (as_tile(key) if key else None) or (tuple(op["to"]), op["dir"]) != targets[uid]:
            raise ValueError(f"Move for UID {uid} disagrees with the snapshot or final layout")
        seen.add(uid)
    for uid, (tile, direction) in targets.items():
        profile = profiles[uid]
        if (profile["key"], profile["dir"]) != (tile_key(tile), direction) and uid not in seen:
            raise ValueError(f"Layout operations omit a changed position or facing for UID {uid}")


def issue_move(track, source, to, direction, *, submitted=False):
    """Issue the same physical movement in a preview or after a device drag."""
    before = track.session.view()["state"]["self"]
    result = track.session.issue({"op": "move", "from": source, "to": to, "dir": direction})
    if not result["applied"]:
        message = f"Core rejected move from {source}: {result['reason']}"
        if submitted:
            raise SubmittedMoveRejected(message, source.get("area", "board"), to["area"])
        raise RuntimeError(message)
    track.follow_reviews(before)


def simulate(shadow: Track, steps: list[LayoutStep], uid: int, target: tuple | None, direction: str | None,
             swap: bool = False) -> None:
    loc = shadow._loc_by_uid(uid)
    source = as_tile(loc["key"]) if loc["area"] == "board" else None
    hand_slot = loc.get("idx") if source is None else (shadow.withdraw_slot(uid) if target is None else None)
    to = (dict(area="hand", idx=hand_slot) if target is None else
          dict(area="board", row=target[0], col=target[1]))
    issue_move(shadow, position(loc), to, direction)
    steps.append(LayoutStep(uid, source, target, hand_slot, direction, swap))
