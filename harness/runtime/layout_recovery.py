"""Reconcile interrupted layout operations using only their affected positions."""

from ..core.track import TEMP, Track
from ..planning.layout import as_tile, issue_move, tile_key
from ..screen.board_read import inspect_board_positions
from ..screen.holdings import HoldingsRead
from ..screen.hand import read_hand
from ..screen.live_bridge import dispatch


def step_position(tile, hand_slot):
    if tile is None:
        return {"area": "hand", "slot": hand_slot}
    return {"area": "board", "row": tile[0], "col": tile[1]}


def replay_step(track, step):
    source = step_position(step["source"], step["handSlot"])
    target = step_position(step["target"], step["handSlot"])
    issue_move(track, source, target, step["direction"])


def layout_outcomes(track, step):
    source, target = step["source"], step["target"]
    piece = track.at(step_position(source, step["handSlot"]))
    if piece is None:
        raise ValueError("Interrupted layout source is empty")
    if source is not None and source == target:
        # A turn cannot move the unit. Keep the last recorded facing for replanning.
        return None
    if target is None and track.withdraw_slot(piece.uid) != step["handSlot"]:
        raise ValueError("Interrupted withdrawal no longer matches its destination slot")
    changed = Track(track.gd, track.session.fork())
    replay_step(changed, step)
    return changed


def matches_piece(observed, expected):
    if observed is None:
        return expected is None
    return observed.get("status", "occupied") == "occupied" and expected is not None and (observed.get("id") == expected.id
                                     or observed.get("id") is None and expected.id in observed.get("candidateIds", ()))


def recover_layout_step(tasker, reader, board, track, step, screen, baseline=None):
    changed = layout_outcomes(track, step)
    piece = track.at(step_position(step["source"], step["handSlot"]))
    summon_slot = step["handSlot"] if piece.kind == "token" else None
    previous = previous_move_outcome(track, step, baseline)
    return reconcile_layout(tasker, reader, board, track, track, screen, step,
                            pending=step, possible=changed, summon_slot=summon_slot, previous=previous)


def previous_move_outcome(track, step, baseline):
    """A recorded move may have left its unit on the next step's destination."""
    if not baseline or not step["source"] or not step["target"]:
        return None
    key = tile_key(step["target"])
    before = Track(track.gd, track.session.fork(baseline["liveSession"]))
    original = before.board.get(key)
    if original is None or original.kind != "chess" or key in track.board:
        return None
    loc = track._loc_by_uid(original.uid)
    if not loc or loc["area"] != "board" or loc["piece"].id != original.id:
        return None
    # A missed move leaves the original tile and facing intact. This candidate
    # is a correction, so an unknown facing is valid here.
    preview = track.session.fork()
    preview.observe({"self": {}}, board={
        as_tile(loc["key"]): None,
        tuple(step["target"]): {"kind": original.kind, "id": original.id, "dir": original.dir},
    })
    return key, Track(track.gd, preview)


def recover_layout_batch(tasker, reader, board, track, baseline, screen, pending=None):
    before = Track(track.gd, track.session.fork(baseline["liveSession"]))
    possible = layout_outcomes(track, pending) if pending else None
    return reconcile_layout(tasker, reader, board, track, before, screen, baseline,
                            pending=pending, possible=possible, require_count=True)


class InterruptedRead(HoldingsRead):
    """Use the standard view graph with only checkpoint-specific slots and tiles."""

    def io_hand(self):
        self.hand = read_hand(self.tasker, self.reader, self.slots, skip_bare=True, known_summons=self.summons)

    def io_board(self):
        self.field = inspect_board_positions(self.tasker, self.reader, self.board, self.tiles, self.hud)


def reconcile_layout(tasker, reader, board, track, changed, screen, scope, *, pending,
                     summon_slot=None, possible=None, require_count=False, previous=None):
    rnd, own = screen["match"]["round"], screen["self"]
    if scope["round"] != rnd or scope["stageId"] != board["stageId"]:
        raise RuntimeError("The interrupted layout step is from a different preparation round or stage")
    funds, cap, count = (own.get(key) for key in ("funds", "deployCap", "deployCount"))
    if any(type(value) is not int for value in (funds, cap, count)):
        raise RuntimeError("Preparation HUD is incomplete for layout recovery")
    def signature(piece):
        return (piece.kind, piece.id, piece.count) if piece else None

    outcomes = [(False, track)]
    if changed is not track:
        outcomes.append((True, changed))
    if possible is not None:
        outcomes.append((True, possible))
    if previous is not None:
        outcomes.append((False, previous[1]))
    alternatives = [candidate for _, candidate in outcomes if candidate is not track]
    if require_count:
        outcomes = [(applied, candidate) for applied, candidate in outcomes
                    if candidate.deployed_chess_count() == count]
    if not outcomes:
        raise RuntimeError(f"No saved layout outcome matches the live deployment count ({count})")
    if (require_count and possible is not None and len(outcomes) == 1 and outcomes[0][1] is possible
            and count == track.deployed_chess_count() + 1):
        replay_step(track, pending)
        return {"applied": True, "source": "deployment-count", "handSlots": [], "rackSlots": [], "tiles": []}
    slots = sorted({i for candidate in alternatives for i, (before, after) in enumerate(zip(track.hand, candidate.hand))
                    if signature(before) != signature(after)} | ({summon_slot} if summon_slot is not None else set()))
    rack_slots = sorted({i for candidate in alternatives
                         for i, (before, after) in enumerate(zip(track.temp[:TEMP], candidate.temp[:TEMP]))
                         if signature(before) != signature(after)})
    keys = sorted({k for candidate in alternatives for k in track.board.keys() | candidate.board.keys()
                   if signature(track.board.get(k)) != signature(candidate.board.get(k))})
    tiles = [as_tile(key) for key in keys]
    if not (tiles or slots or rack_slots):
        # With no observable changes, retain the recorded facing and UID assignments.
        return {"applied": False, "handSlots": [], "rackSlots": [], "tiles": []}
    areas = {area for area, selected in (("hand", slots), ("board", tiles), ("temp", rack_slots)) if selected}
    summons = (summon_slot,) if summon_slot is not None else ()
    request = InterruptedRead(tasker, reader, board, areas, rack_slots, None, summons, None, True)
    request.slots, request.tiles, request.hud = slots, tiles, (rnd, funds, cap - count)
    dispatch(request, "Holdings.Start", request.facts)
    hand, observed_board, rack = request.hand, request.field or {}, request.temp
    if hand and (hand["stageId"], hand["round"], hand["funds"], hand["remaining"]) != (
            board["stageId"], rnd, funds, cap - count):
        raise RuntimeError("The affected hand slots were not read in the original preparation state")
    observed_hand = {row["screenSlot"]: None if row["status"] == "empty" else row
                     for row in hand["slots"]} if hand else {}
    if rack and (rack["round"], rack["funds"]) != (rnd, funds):
        raise RuntimeError("The affected rack slots were not read in the original preparation state")
    observed_rack = {row["screenSlot"]: None if row["status"] == "empty" else row
                     for row in rack["slots"]} if rack else {}
    if observed_hand.keys() != set(slots) or observed_rack.keys() != set(rack_slots):
        raise RuntimeError("The affected holding slots could not all be read")
    if observed_board.keys() != set(tiles):
        raise RuntimeError("The affected board tiles could not all be read")

    def matches(candidate):
        return (all(matches_piece(observed_hand[i], candidate.hand[i]) for i in slots)
                and all(matches_piece(observed_rack[i], candidate.temp[i]) for i in rack_slots)
                and all(matches_piece(observed_board[tile], candidate.board.get(key)) for key, tile in zip(keys, tiles)))

    verified = [(applied, candidate) for applied, candidate in outcomes if matches(candidate)]
    if len(verified) != 1:
        observed = {tile: ((piece.get("id") or piece.get("name") or "unknown") if piece else "empty")
                    for tile, piece in observed_board.items()}
        raise RuntimeError(f"Could not determine the interrupted layout outcome for hand slots {slots}; "
                           f"observed tiles: {observed}")
    applied, candidate = verified[0]
    if candidate is possible:
        replay_step(track, pending)
    elif candidate is not track:
        correct_positions(track, candidate, observed_hand, observed_rack, observed_board)
    result = {"applied": applied, "handSlots": slots, "rackSlots": rack_slots, "tiles": tiles}
    if previous is not None and candidate is previous[1]:
        result["previousMoveReverted"] = previous[0]
    return result


def correct_positions(track, candidate, hand, rack, board):
    """Correct only the cells identified by the recovery read."""
    def observed(piece, tile_read=None):
        if piece is None:
            return None
        cell = dict(kind=piece.kind, id=piece.id)
        if tile_read is not None:
            # Omitting dir would keep the missed move's predicted facing for this UID.
            cell["dir"] = tile_read.get("facing", piece.dir)
        return cell

    before = track.session.view()["state"]["self"]
    track.session.observe({"self": {}},
                          hand={i: observed(candidate.hand[i]) for i in hand},
                          rack={i: observed(candidate.temp[i]) for i in rack},
                          board={tile: observed(candidate.board.get(tile_key(tile)), row) for tile, row in board.items()})
    track.follow_reviews(before)
