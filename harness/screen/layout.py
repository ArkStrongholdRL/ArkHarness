"""Execute a chosen layout on the calibrated board using MFW action receipts."""

from collections.abc import Callable
from functools import partial
from time import perf_counter

from maa.tasker import Tasker

from ..layout import LayoutStep, as_tile, calibrated_layout_tiles, plan_layout
from ..track import Track
from .deploy import deploy, move_board
from .read import Reader
from .session import run_sequence
from .withdraw import WithdrawNotSent, withdraw_board


def execute_model_move(tasker, reader, board, track, action, rnd, *, board_open=False):
    """Translate one model move into the existing MaaFW drag or withdraw task."""
    from ..ledger import Unsupported
    from .deploy import place_operator, tile_point

    uid, to = action["uid"], action["to"]
    loc = track._loc_by_uid(uid)
    if not loc or loc["area"] not in ("hand", "board"):
        raise Unsupported(f"No visible move source for {action}")
    piece = loc["piece"]
    name = (track.gd.chess(piece.id) or track.gd.token(piece.id) or {}).get("name")
    options = dict(expected_round=rnd, board_open=board_open, stage_confirmed=True, summon=piece.kind == "token")
    if to["area"] == "hand":
        source = as_tile(loc["key"])
        occupant = track.hand[to["idx"]]
        if occupant and occupant.kind == "chess":
            # A board-to-hand swap is the inverse drag of the hand operator.
            return execute_model_move(tasker, reader, board, track, {
                "uid": occupant.uid, "to": {"area": "board", "row": source[0], "col": source[1]},
                "dir": piece.dir or "RIGHT"}, rnd, board_open=board_open)
        # The game auto-packs empty hand slots on withdrawal.
        slot = track.withdraw_slot(uid)
        receipt = withdraw_board(tasker, reader.slots, board, name, *source, slot, **options)
        track.bench(uid)
        return receipt
    tile, direction = (to["row"], to["col"]), action["dir"]
    if loc["area"] == "hand":
        receipt = deploy(tasker, reader.slots, board, reader.stages, loc["idx"], name,
                         *tile, direction, **options)
    else:
        source = tile_point(board, *as_tile(loc["key"]), view_name="normal")
        receipt = place_operator(tasker, board, reader.stages, source, name, *tile, direction,
                                 from_board=True, **options)
    track.move(uid, tile, direction, hand_swap=True)
    return receipt


class LayoutUnverified(RuntimeError):
    def __init__(self, message: str, receipts: list[dict], areas: tuple[str, ...]):
        super().__init__(message)
        self.receipts = tuple(receipts)
        self.areas = areas


def execute_layout(tasker: Tasker, reader: Reader, calibration: dict, track: Track,
                   screen: dict, state: dict, result: dict, *,
                   operator_names: dict[int, str] | None = None,
                   before_step: Callable[[LayoutStep], None] | None = None,
                   on_step: Callable[[], None] | None = None) -> dict:
    """Dispatch the planned moves and update the tracker from the input receipts."""
    start = perf_counter()
    match = screen["match"]
    current_round = match.get("round")
    if (match.get("stageId") != calibration["stageId"] or type(current_round) is not int
            or state["deployCap"] != screen["self"].get("deployCap")):
        raise ValueError("Layout and calibration must match the current stage, round and capacity")
    leader = current_round in {round_number for round_number in (
        (screen.get("config") or {}).get("bossRound") or track.gd.boss_round,
        (screen.get("config") or {}).get("hiddenRound") or track.gd.hidden_round,
    ) if round_number is not None}
    if leader and calibration.get("deployField") != "bossLeft":
        raise ValueError("The solo leader round requires its own left-field calibration")
    if not leader and calibration.get("deployField", "normal") != "normal":
        raise ValueError("The normal round requires normal field calibration")
    if not all(calibration["views"].get(view) for view in ("normal", "drag")):
        raise ValueError("Layout requires both preparation and drag calibration")
    steps = plan_layout(track, state, result, calibrated_layout_tiles(calibration))
    names = {}
    for step in steps:
        piece = track._loc_by_uid(step.uid)["piece"]
        name = (operator_names or {}).get(step.uid) or (track.gd.chess(piece.id) or track.gd.token(piece.id) or {}).get("name")
        if not name:
            raise ValueError(f"No displayed operator name for UID {step.uid}")
        names[step.uid] = name

    receipts = []
    current_step = None

    def execute_step(screen_tasks, step):
        nonlocal current_step
        current_step = step
        loc = track._loc_by_uid(step.uid)
        live_source = as_tile(loc["key"]) if loc and loc["area"] == "board" else None
        if loc is None or live_source != step.source:
            raise RuntimeError(f"Tracked source changed for UID {step.uid}")
        if step.target is None and track.withdraw_slot(step.uid) != step.hand_slot:
            raise RuntimeError("The expected free hand slot changed before withdrawal")
        if step.source is None and (loc["area"] != "hand" or loc["idx"] != step.hand_slot):
            raise RuntimeError(f"UID {step.uid} is no longer in the planned hand slot")
        action_start = perf_counter()
        name = names[step.uid]
        if before_step:
            before_step(step)
        if step.target is None:
            try:
                receipt = withdraw_board(screen_tasks, reader.slots, calibration, name, *step.source, step.hand_slot,
                                         expected_round=current_round, stage_confirmed=True,
                                         summon=loc["piece"].kind == "token", board_open=bool(receipts))
            except WithdrawNotSent:
                if on_step:
                    on_step()
                raise
            track.bench(step.uid)
            operation = "bench"
        elif step.source is None:
            receipt = deploy(screen_tasks, reader.slots, calibration, reader.stages, step.hand_slot,
                             name, *step.target, step.direction, expected_round=current_round,
                             stage_confirmed=True, board_open=bool(receipts))
            track.move(step.uid, step.target, step.direction)
            operation = "deploy"
        else:
            receipt = move_board(screen_tasks, calibration, reader.stages, name, *step.source,
                                 *step.target, step.direction, expected_round=current_round,
                                 stage_confirmed=True, board_open=bool(receipts))
            track.move(step.uid, step.target, step.direction)
            operation = "move"
        receipts.append({"op": operation, "uid": step.uid, "ms": round((perf_counter() - action_start) * 1000),
                         "receipt": receipt})
        if on_step:
            on_step()
    try:
        run_sequence(tasker, [partial(execute_step, step=step) for step in steps], name="Layout.DeploySequence")
    except RuntimeError as error:
        if current_step is None:
            raise
        step = current_step
        areas = ("board", "hand") if step.source is None or step.target is None else ("board",)
        raise LayoutUnverified(f"Layout stopped after {len(receipts)} completed action(s), UID {step.uid}, "
                               f"source {step.source}, target {step.target}, hand slot {step.hand_slot}: {error}",
                               receipts, areas) from error
    return {"stageId": calibration["stageId"], "round": current_round, "board": result["board"],
            "actions": receipts, "totalMs": round((perf_counter() - start) * 1000)}
