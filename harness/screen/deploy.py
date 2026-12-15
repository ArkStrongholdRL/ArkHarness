"""Place a named operator from the hand or another calibrated board tile."""

import argparse
import json
from pathlib import Path

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.define import MaaAdbInputMethodEnum
from maa.tasker import Tasker
import numpy as np

from .capture import add_session_args, session
from .native import Frame, completed_data
from .read import CATALOG, ROOT, clean, integer, read_json
from .device.hud import PC, load_slots
from .session import run as run_task, task_recognition


# The down swipe must extend past the bottom of the picker outline.
FACING_OFFSETS = {"UP": (0, -182), "RIGHT": (182, 0), "DOWN": (0, 235 if PC else 205), "LEFT": (-182, 0)}
FACING_MARKERS = {"UP": (0, -19), "RIGHT": (34, 4), "DOWN": (0, 25), "LEFT": (-34, 4)}


def facing_outline_center(image, estimate: tuple[int, int]) -> tuple[int, int] | None:
    """Find the opposing vertices of the white picker outline near the cancel anchor."""
    x, y = estimate
    height, width = image.shape[:2]
    white = image.min(axis=2) >= 238
    rows = np.arange(max(0, y - 47), min(height, y + 15))
    steps = np.array([4, 8, 12, 16, 22, 28])
    slopes = np.arange(0.85, 1.61, 0.05)
    inward = np.rint(slopes[:, None] * steps).astype(int)
    edges = []
    for side, bounds in ((1, (x - 270, x - 125)), (-1, (x + 125, x + 270))):
        columns = np.arange(max(0, bounds[0]), min(width, bounds[1]))
        if not len(columns) or not len(rows):
            return None
        sample_x = np.clip(columns[:, None, None, None] + side * inward[None, :, :, None]
                           + np.arange(-2, 3), 0, width - 1)
        sides = []
        for vertical in (-1, 1):
            sample_y = np.clip(rows[:, None, None, None, None] + vertical * steps[None, None, None, :, None],
                               0, height - 1)
            sides.append(white[sample_y, sample_x[None, ...]].any(axis=-1).sum(axis=-1).max(axis=-1))
        scores = np.minimum(*sides)
        edges.append((scores.max(axis=1), columns[scores.argmax(axis=1)]))
    (left_score, left), (right_score, right) = edges
    valid = (left_score >= 5) & (right_score >= 5)
    if not valid.any():
        return None
    row = int(np.where(valid, left_score + right_score, 0).argmax())
    return int((left[row] + right[row]) // 2), int(rows[row])


def read_board(path: Path) -> dict:
    return _read_board(path.resolve(), frozenset())


def _read_board(path: Path, parents: frozenset[Path]) -> dict:
    if path in parents:
        raise ValueError(f"Board calibration has a circular geometry reference at {path}")
    board = read_json(path)
    if "groundGeometry" not in board:
        return board

    geometry = _read_board((path.parent / board["groundGeometry"]).resolve(), parents | {path})
    views = {}
    for name, terrain in board["views"].items():
        if terrain is None:
            views[name] = None
            continue
        if "groundCenters" in terrain:
            views[name] = terrain
            continue
        ground = geometry["views"].get(name)
        if ground is None:
            raise ValueError(f"No shared ground geometry for view {name!r}")
        views[name] = {
            "heightCorrection": ground.get("heightCorrection", []),
            **terrain,
            "groundCenters": ground["groundCenters"],
        }
    return {**board, "views": views}


def tile_point(board: dict, row: int, col: int, *, view_name: str = "drag") -> tuple[int, int]:
    view = board["views"].get(view_name)
    if not view:
        raise ValueError(f"No {view_name} calibration for {board['stageId']} {board.get('deployField', 'normal')}")
    point = next(((x, y) for r, c, x, y in view["groundCenters"] if (r, c) == (row, col)), None)
    if point is None:
        raise ValueError(f"The requested tile is outside the calibrated {view_name} view")
    correction = next((item for item in view["heightCorrection"]
                       if (item["row"], item["col"]) == (row, col)), {})
    return round(point[0] + correction.get("dx", 0)), round(point[1] + correction.get("dy", 0))


def deployment_tiles(stage: dict, field: str, *, include_changed: bool = True) -> set[tuple[int, int]]:
    groups = stage["deployTiles"][field]
    tiles = {tuple(tile) for kind, group in groups.items() for tile in group
             if include_changed or kind in {"melee", "rangedOnly"}}
    if field == "normal":
        return tiles
    # Track keeps the engine's own-board coordinates on both leader fields.
    return {(row + 7, 20 - col if field == "bossRight" else col) for row, col in tiles if 2 <= row <= 5}


class DeployRecognition(CustomRecognition):
    def __init__(self, stage: str, source: tuple[int, int], name: str, target: tuple[int, int],
                 normal_target: tuple[int, int], facing: str, *, from_board: bool = False,
                 expected_round: int | None = None, stage_confirmed: bool = False, summon: bool = False):
        super().__init__()
        self.stage = stage
        self.source = source
        self.name = name
        self.target = target
        self.normal_target = normal_target
        self.facing = facing
        self.from_board = from_board
        self.expected_round = expected_round
        self.stage_confirmed = stage_confirmed
        self.summon = summon
        self.picker_center = None
        self.reason = "The calibrated preparation view was not recognized"
        self.facing_reason = "The direction picker did not open after releasing the drag"

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        if kind == "resumeFacing":
            if self.picker_center is None or not frame.hit("Scene.DirectionPicker"):
                return None
            if integer(frame.text("Round.Number"), r"回合([0-9]+)") != self.expected_round:
                return None
        if kind in ("facing", "resumeFacing"):
            anchor = self.facing_anchor(frame)
            if anchor:
                center = facing_outline_center(frame.image, anchor)
                if center is None:
                    self.facing_reason = "The direction picker opened, but its swipe center could not be located"
                    return None
                if kind == "resumeFacing":
                    if max(abs(a - b) for a, b in zip(center, self.picker_center)) > 20:
                        return None
                    self.picker_center = None
                else:
                    self.picker_center = center
                return (*center, 1, 1)
            return None
        if kind == "noFacing":
            return (0, 0, 1, 1) if not self.facing_anchor(frame) and frame.hit("Rest.Text") else None
        return self.preparation(frame, kind)

    def facing_anchor(self, frame: Frame) -> tuple[int, int] | None:
        # Use the cancel control to bound the search. The outline varies in scale across rows.
        result = frame.node("Board.FacingCancelIcon")
        if result is None or not result.hit or result.box is None:
            return None
        dx, dy = frame.attach("Board.FacingCancelIcon")["pickerCenter"]
        x, y, width, height = result.box
        cx, cy = x + width // 2 + dx, y + height // 2 + dy
        return (cx, cy) if 0 <= cx < 1280 and 0 <= cy < 720 else None

    def preparation(self, frame: Frame, kind: str) -> CustomRecognition.AnalyzeResult | tuple | None:
        # Moving a unit can cover a stage landmark. The map was verified before the drag.
        if not self.stage_confirmed and frame.stage_id() != self.stage:
            self.reason = "The calibration did not match the current preparation view"
            return None
        current_round = self.expected_round
        if not self.stage_confirmed or current_round is None:
            current_round = integer(frame.text("Round.Number"), r"回合([0-9]+)")
            if current_round is None or self.expected_round is not None and current_round != self.expected_round:
                self.reason = f"Expected preparation round {self.expected_round}, read {current_round}"
                return None
        if kind != "pick":
            return None
        if not self.stage_confirmed and has_facing_marker(frame, self.normal_target):
            self.reason = "The destination tile is already occupied"
            return None
        x, y = self.source
        return self.AnalyzeResult((x, y, 1, 1), {"round": current_round})


def field_facing(field: str, facing: str) -> str:
    """Convert between own-board and screen directions. Mirroring is its own inverse."""
    return {"LEFT": "RIGHT", "RIGHT": "LEFT"}.get(facing, facing) if field == "bossRight" else facing


def facing_override(facing: str) -> dict:
    if facing not in FACING_OFFSETS:
        raise ValueError("A valid facing direction is required")
    dx, dy = FACING_OFFSETS[facing]
    return {"begin": True, "end": True, "end_offset": [dx, dy, 0, 0]}


def facing_marker_roi(target: tuple[int, int], facing: str) -> list[int]:
    x, y = target
    dx, dy = FACING_MARKERS[facing]
    return [x + dx - 9, y + dy - 11, 18, 22]


def matches_facing(frame: Frame, target: tuple[int, int], facing: str) -> bool:
    if frame.hit("Board.FacingMarker", roi=facing_marker_roi(target, facing)):
        return True
    if facing != "UP":
        return False
    # A front sprite can hide the middle of the arrow on the far side of the tile.
    x, y = target
    return (frame.hit("Board.FacingMarker", roi=[x - 18, y - 21, 10, 10], count=3)
            and frame.hit("Board.FacingMarker", roi=[x + 12, y - 22, 14, 12], count=4))


def completed_facing_swipes(nodes) -> int:
    return sum(node.name == "Board.ChooseFacing" and node.action is not None and node.action.success for node in nodes)


def resolve_drag_source(tasker: Tasker, board: dict, candidates: tuple[tuple[int, int], tuple[int, int]],
                        tier: int, *, facings: tuple[str | None, str | None]) -> tuple[int, int] | None:
    """Return the unique tile, or None when both recorded tiles match."""
    templates = [f"board/board-operator-tier-{tier}.png", f"shop/shop-card-tier-{tier}.png"]
    override = {}
    for branch, tile, facing in zip(("First", "Second"), candidates, facings, strict=True):
        x, y = tile_point(board, *tile, view_name="normal")
        override[f"Board.DragSource{branch}Tier"] = {
            "roi": [x - 55, y - 115, 47, 57],
            "template": templates,
        }
        if facing in FACING_MARKERS:
            override[f"Board.DragSource{branch}Facing"] = {"roi": facing_marker_roi((x, y), facing)}
    job = run_task(tasker, "Board.ResolveDragSource", override)
    if job.finished("Board.DragSourceAmbiguous"):
        return None
    for branch, tile in zip(("First", "Second"), candidates):
        if job.finished(f"Board.DragSource{branch}"):
            return tile
    raise RuntimeError(f"MaaFW found no drag source at {candidates}")


def place_operator(tasker: Tasker, board: dict, stages: dict, source: tuple[int, int],
                   name: str, row: int, col: int, facing: str, *, from_board: bool = False,
                   expected_round: int | None = None, stage_confirmed: bool = False, summon: bool = False,
                   board_open: bool = False) -> dict:
    name = clean(name)
    if not name:
        raise ValueError("An exact displayed operator name is required")
    stage = board["stageId"]
    field = board.get("deployField", "normal")
    if field != "normal" and (not stage_confirmed or expected_round is None):
        raise ValueError("A leader move requires a verified stage and round")
    if (row, col) not in deployment_tiles(stages[stage], field, include_changed=False):
        raise ValueError(f"Tile ({row}, {col}) is outside the {field} deployable area of {stage}")
    x, y = tile_point(board, row, col)
    physical = field_facing(field, facing)
    direction = facing_override(physical)
    normal_target = tile_point(board, row, col, view_name="normal")
    source_x, source_y = source
    recognition = DeployRecognition(stage, source, name, (x, y), normal_target, facing,
                                    from_board=from_board, expected_round=expected_round,
                                    stage_confirmed=stage_confirmed, summon=summon)
    direction["next"] = []
    with task_recognition(tasker, "ArkDeploy", recognition):
        override = {
            "Board.PickHand": {"target": [source_x, source_y]},
            "Board.NudgeHand": {"target": [source_x, source_y]},
            "Board.LiftHand": {"target": [source_x, source_y - 80]},
            "Board.CancelMove": {"target": [35, 675] if from_board else [source_x, source_y]},
            "Board.MoveToTile": {"target": [x, y]},
            "Board.ChooseFacing": direction,
            "Board.PlacementWithoutSwipe": {"enabled": summon},
        }
        if summon:
            override["Board.ReleaseTarget"] = {
                "post_delay": 350, "next": ["Board.ChooseFacing", "Board.PlacementWithoutSwipe"],
            }
        entry = "Board.DeployKnown" if board_open else "Board.Deploy"
        job = run_task(tasker, entry, override)
    names = job.names
    swipes = completed_facing_swipes(job.nodes)
    faced = job.finished("Board.ChooseFacing") and swipes
    no_facing = summon and job.finished("Board.PlacementWithoutSwipe")
    guard = {"round": expected_round} if board_open else completed_data(job.nodes, "Board.DeployGuard")
    if (faced or no_facing) and guard is not None:
        if faced and expected_round is not None:
            tasker.screen_recognizers.pending_facing = (recognition, direction)
        return {"name": name, "stageId": stage, "row": row, "col": col, **guard,
                "facing": facing if faced else None, "facingSwipes": swipes, "submitted": True}
    if "Board.ReleaseTarget" in names:
        raise RuntimeError(recognition.facing_reason)
    if "Board.PickHand" in names:
        raise RuntimeError(f"No tile release was sent; drag recovery requested: {recognition.reason}")
    raise RuntimeError(f"No deployment gesture was sent: {recognition.reason}")


def deploy(tasker: Tasker, slots: dict, board: dict, stages: dict, hand_slot: int,
           name: str, row: int, col: int, facing: str, *, expected_round: int | None = None,
           stage_confirmed: bool = False, summon: bool = False, board_open: bool = False) -> dict:
    if type(hand_slot) is not int or not 0 <= hand_slot < slots["hand"]["capacity"]:
        raise ValueError("A valid zero-based screen hand slot is required")
    source = tuple(slots["hand"]["centersByView"]["normal"][hand_slot])
    return {"handSlot": hand_slot, **place_operator(
        tasker, board, stages, source, name, row, col, facing, expected_round=expected_round,
        stage_confirmed=stage_confirmed, summon=summon, board_open=board_open)}


def move_board(tasker: Tasker, board: dict, stages: dict, name: str,
               from_row: int, from_col: int, row: int, col: int, facing: str, *,
               expected_round: int | None = None, stage_confirmed: bool = False, board_open: bool = False) -> dict:
    if (from_row, from_col) == (row, col):
        raise ValueError("The source and destination board tiles must differ")
    source = tile_point(board, from_row, from_col, view_name="normal")
    result = place_operator(tasker, board, stages, source, name, row, col, facing,
                            from_board=True, expected_round=expected_round, stage_confirmed=stage_confirmed,
                            board_open=board_open)
    return {"fromRow": from_row, "fromCol": from_col, **result}


def has_facing_marker(frame: Frame, point: tuple[int, int]) -> bool:
    return any(matches_facing(frame, point, direction) for direction in FACING_MARKERS)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--hand-slot", type=int, help="Zero-based screen slot from left to right")
    source.add_argument("--from-row", type=int, help="Engine row of an existing board operator")
    parser.add_argument("--from-col", type=int, help="Engine column of an existing board operator")
    parser.add_argument("--name", required=True, help="Exact displayed operator name")
    parser.add_argument("--row", required=True, type=int, help="Engine tile row")
    parser.add_argument("--col", required=True, type=int, help="Engine tile column")
    parser.add_argument("--facing", required=True, choices=FACING_OFFSETS)
    add_session_args(parser, catalog=CATALOG)
    parser.add_argument("--board", type=Path, default=ROOT / "calib/board.json",
                        help="Calibration file for the current map")
    args = parser.parse_args()
    if (args.from_row is None) != (args.from_col is None):
        parser.error("Use --from-row and --from-col together")
    try:
        tasker = session(args.adb, args.address, args.ocr_resource,
                                 input_methods=MaaAdbInputMethodEnum.Maatouch).tasker
        board = read_board(args.board)
        stages = read_json(args.catalog / "stages.json")
        if args.hand_slot is not None:
            result = deploy(tasker, load_slots(), board, stages, args.hand_slot,
                            args.name, args.row, args.col, args.facing)
        else:
            result = move_board(tasker, board, stages, args.name, args.from_row, args.from_col,
                                args.row, args.col, args.facing)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
