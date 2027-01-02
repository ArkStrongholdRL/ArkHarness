"""Execute a chosen layout on the calibrated board using MFW action receipts."""

from collections.abc import Callable
from functools import partial
from time import perf_counter

from maa.tasker import Tasker

from ...planning.layout import LayoutStep, as_tile, calibrated_layout_tiles, issue_move, plan_layout
from ...core.errors import Unsupported
from ...core.track import Track, position
from ..deploy import FACING_OFFSETS, deploy
from ..read import Reader
from ..live_bridge import dispatch
from ..session import run_sequence
from ..withdraw import WithdrawNotSent, withdraw_board


class Motion:
    """Translate the selected pipeline operation to a calibrated device command."""

    def __init__(self, tasker, reader, board, track, uid, to, direction, rnd,
                 *, name=None, chained=False):
        self.tasker, self.reader, self.board, self.track = tasker, reader, board, track
        self.uid, self.to, self.direction = uid, to, direction
        self.loc = track._loc_by_uid(uid)
        if not self.loc:
            raise Unsupported(f"No visible move source for UID {uid}")
        self.name = name or self.display_name(self.loc["piece"])
        self.options = dict(expected_round=rnd,
                            summon=self.loc["piece"].kind == "token", chained=chained)
        if to["area"] == "hand":
            occupant = track.hand[to["idx"]]
        else:
            tile = f"{to['row']},{to['col']}"
            occupant = track.board.get(tile) if tile != self.loc.get("key") else None
        self.facts = dict(source=self.loc["area"], destination=to["area"],
                          occupied=bool(occupant and occupant.kind == "chess"))

    def send(self, on_placement):
        dispatch(self, "Motion.Send", self.facts)
        issue_move(self.track, position(self.loc), self.to, self.direction, submitted=True)
        if on_placement is not None:
            on_placement({**self.receipt, "op": self.op}, screen_tasks=self.tasker)

    def display_name(self, piece):
        return (getattr(self.reader, "stand_in_names", {}).get(piece.id)
                or (self.track.gd.chess(piece.id) or self.track.gd.token(piece.id) or {}).get("name"))

    def io_swap(self):
        # A swap uses the hand operator as the physical drag source.
        row, col = as_tile(self.loc["key"])
        self.direction = self.loc["piece"].dir or "RIGHT"
        piece = self.track.hand[self.to["idx"]]
        self.uid, self.name = piece.uid, self.display_name(piece)
        self.loc = self.track._loc_by_uid(self.uid)
        self.to = dict(area="board", row=row, col=col)
        self.options["summon"] = False
        self.facts.update(source="hand", destination="board")

    def io_withdraw(self):
        slot = self.track.withdraw_slot(self.uid)
        self.receipt = withdraw_board(self.tasker, self.reader.slots, self.board, self.name,
                                      *as_tile(self.loc["key"]), slot)
        self.to = dict(area="hand", idx=slot)
        self.op = "bench"

    def io_deploy(self):
        tile = self.to["row"], self.to["col"]
        self.receipt = deploy(self.tasker, self.reader.slots, self.board, self.reader.stages,
                              self.loc["idx"], self.name, *tile, self.direction, **self.options)
        self.op = "deploy"

    def io_shift(self, release=None):
        from ..deploy import expanded_tile_point, place_operator, tile_point

        tile = self.to["row"], self.to["col"]
        row, col = as_tile(self.loc["key"])
        source = tile_point(self.board, row, col, view_name="normal")
        swap = release == "swap"
        previous = self.loc["piece"].dir
        if swap and self.direction not in FACING_OFFSETS:
            self.direction = previous
        self.receipt = place_operator(self.tasker, self.board, self.reader.stages, source, self.name,
                                      *tile, self.direction, from_board=True, swap=swap, **self.options,
                                      open_source=expanded_tile_point(self.board, row, col))
        self.receipt.update(fromRow=row, fromCol=col)
        if swap and self.receipt["facing"] is None:
            self.direction = previous
        self.op = "move"

    def io_invalid(self):
        raise Unsupported(f"Unsupported movement for UID {self.uid}: {self.facts}")


def execute_model_move(tasker, reader, board, track, action, rnd, *, on_placement=None, chained=False):
    motion = Motion(tasker, reader, board, track, action["uid"], action["to"], action.get("dir"), rnd,
                    chained=chained)
    motion.send(on_placement)
    return motion.receipt


class LayoutUnverified(RuntimeError):
    def __init__(self, message: str, receipts: list[dict], areas: tuple[str, ...]):
        super().__init__(message)
        self.receipts = tuple(receipts)
        self.areas = areas


def execute_layout(tasker: Tasker, reader: Reader, calibration: dict, track: Track,
                   screen: dict, state: dict, result: dict, *,
                   operator_names: dict[int, str] | None = None,
                   before_step: Callable[[LayoutStep], None] | None = None,
                   on_step: Callable[[], None] | None = None,
                   on_placement: Callable[..., None] | None = None,
                   keep: frozenset[int] = frozenset()) -> dict:
    """Dispatch each planned move and issue it to Core in order."""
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
    if leader and calibration.get("deployField") not in ("bossLeft", "bossRight"):
        raise ValueError("The leader round requires a leader field calibration")
    if not leader and calibration.get("deployField", "normal") != "normal":
        raise ValueError("The normal round requires normal field calibration")
    if not all(calibration["views"].get(view) for view in ("normal", "drag")):
        raise ValueError("Layout requires both preparation and drag calibration")
    steps = plan_layout(track, state, result, calibrated_layout_tiles(calibration), keep)
    names = {}
    for step in steps:
        piece = track._loc_by_uid(step.uid)["piece"]
        name = (getattr(reader, "stand_in_names", {}).get(piece.id) or (operator_names or {}).get(step.uid)
                or (track.gd.chess(piece.id) or track.gd.token(piece.id) or {}).get("name"))
        if not name:
            raise ValueError(f"No displayed operator name for UID {step.uid}")
        names[step.uid] = name

    receipts = []
    current_step = None

    def execute_motion(screen_tasks, step):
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
        to = (dict(area="hand", idx=step.hand_slot) if step.target is None else
              dict(area="board", row=step.target[0], col=step.target[1]))
        motion = Motion(screen_tasks, reader, calibration, track, step.uid, to, step.direction, current_round,
                        name=name, chained=bool(receipts))
        try:
            motion.send(on_placement)
        except WithdrawNotSent:
            if on_step:
                on_step()
            raise
        receipts.append({"op": motion.op, "uid": step.uid, "ms": round((perf_counter() - action_start) * 1000),
                         "receipt": motion.receipt})
        if on_step:
            on_step()
        return motion.direction

    def execute_step(screen_tasks, step):
        direction = execute_motion(screen_tasks, step)
        # PlacementWithoutSwipe leaves the dragged operator facing its old way.
        if step.swap and direction != step.direction:
            execute_motion(screen_tasks, LayoutStep(step.uid, step.target, step.target, None, step.direction))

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
