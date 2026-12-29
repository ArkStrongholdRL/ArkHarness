"""Place a named operator from the hand or another calibrated board tile."""

import json
from math import hypot
from pathlib import Path

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker
import numpy as np

from ..core.board import board_tiles
from .native import Frame
from .hand import expanded_hand_center
from .read import clean, read_json
from .device.hud import MACOS, PC
from .session import run as run_task, task_recognition


# The down swipe must extend past the bottom of the picker outline.
FACING_OFFSETS = {"UP": (0, -182), "RIGHT": (182, 0), "DOWN": (0, 235 if PC else 205), "LEFT": (-182, 0)}



def facing_outline_center(image, estimate: tuple[int, int]) -> tuple[int, int] | None:
    """Find the opposing vertices of the white picker outline near the cancel anchor."""
    brightness = image.min(axis=2)
    # Resampling can dim the thin outline. Prefer the original high-contrast edges.
    return (_outline_center(brightness >= 238, estimate)
            or _outline_center(brightness >= 220, estimate)
            or _clipped_outline_center(brightness >= 220, estimate))


def _clipped_outline_center(white, estimate):
    """At the left edge the horizontal vertex may be off-screen. Use the two vertical tips."""
    x, y = estimate
    height, width = white.shape
    if x > 270 or not white[max(0, y - 125):y + 125, :3].any():
        return None
    # Perspective shifts the bottom tip towards the edge. Both diagonals must
    # meet at each tip, with sustained white edges at several distances.
    tips = []
    steps = np.array([6, 12, 18, 24, 30, 36])
    offsets = np.rint(np.arange(0.6, 1.71, 0.05)[:, None] * steps).astype(int)
    for sign in (-1, 1):
        ys = y + sign * np.arange(145, 256)
        ys = ys[(ys >= 0) & (ys < height)]
        left = max(0, x - 175)
        rows, cols = np.nonzero(white[ys, left:x + 70])
        if not len(rows):
            return None
        xx = (cols + left)[:, None, None, None]
        yy = ys[rows, None, None, None] - sign * steps[None, None, :, None]
        for side in (-1, 1):
            xs = xx + side * offsets[None, :, :, None] + np.arange(-2, 3)
            hits = white[yy, np.clip(xs, 0, width - 1)]
            valid = hits.any(axis=-1).all(axis=-1).any(axis=-1)
            xx, yy = xx[valid], yy[valid]
        if not len(xx):
            return None
        tips.append((int(np.median(xx)), int(np.median(yy[..., 0, 0])) + sign * int(steps[0])))
    (tx, ty), (bx, by) = tips
    if not 0 <= tx - bx <= 150 or not 300 <= by - ty <= 480:
        return None
    return (tx + bx) // 2, (ty + by) // 2


def _outline_center(white, estimate):
    x, y = estimate
    height, width = white.shape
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

    parents = parents | {path}
    geometry = _read_board((path.parent / board["groundGeometry"]).resolve(), parents)
    if "mirrorHeightsFrom" in board:
        # Tile keys are already player-relative. Only the horizontal pixel offset changes sign.
        source = _read_board((path.parent / board["mirrorHeightsFrom"]).resolve(), parents)
        if source["stageId"] != board["stageId"]:
            raise ValueError(f"Mirrored terrain must belong to the same stage at {path}")
        board["views"] = {
            name: {"status": "shared", "heightCorrection": [
                {**item, "dx": -item["dx"]} for item in view["heightCorrection"]
            ]}
            for name, view in source["views"].items() if view
        }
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
    return {tile for tile, _ in board_tiles(stage, field, include_changed=include_changed)}


class DirectionPickerMissing(RuntimeError):
    """Released the tile without ever observing a facing control."""


class DeployRecognition(CustomRecognition):
    def __init__(self):
        super().__init__()
        self.picker_center = None
        self.saw_picker = False
        self.facing_reason = "The direction picker did not open after releasing the drag"

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        if kind == "resumeFacing":
            if self.picker_center is None or not frame.hit("Scene.DirectionPicker"):
                return None
        if kind in ("facing", "resumeFacing"):
            anchor = self.facing_anchor(frame)
            if anchor:
                self.saw_picker = True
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
        return None

    def facing_anchor(self, frame: Frame) -> tuple[int, int] | None:
        # Use the cancel control to bound the search. The outline varies in scale across rows.
        result = frame.node("Board.FacingCancelIcon")
        if result is None or not result.hit or result.box is None:
            return None
        dx, dy = frame.attach("Board.FacingCancelIcon")["pickerCenter"]
        x, y, width, height = result.box
        cx, cy = x + width // 2 + dx, y + height // 2 + dy
        return (cx, cy) if 0 <= cx < 1280 and 0 <= cy < 720 else None



def picker_icon_roi(target: tuple[int, int]) -> list[int]:
    """The picker opens on the released tile, so its cancel control sits up and left of it."""
    x, y = target
    left, top = max(0, x - 240), max(0, y - 215)
    return [left, top, max(80, x - 95 - left), max(80, y - 80 - top)]


def field_facing(field: str, facing: str) -> str:
    """Convert between own-board and screen directions. Mirroring is its own inverse."""
    return {"LEFT": "RIGHT", "RIGHT": "LEFT"}.get(facing, facing) if field == "bossRight" else facing


def facing_override(facing: str) -> dict:
    if facing not in FACING_OFFSETS:
        raise ValueError("A valid facing direction is required")
    dx, dy = FACING_OFFSETS[facing]
    return {"begin": True, "end": True, "end_offset": [dx, dy, 0, 0]}


def completed_facing_swipes(nodes) -> int:
    return sum(node.name == "Board.ChooseFacing" and node.action is not None and node.action.success for node in nodes)


def drag_waypoints(source: tuple[int, int], target: tuple[int, int], *, from_board: bool) -> dict:
    sx, sy = source
    dx, dy = target[0] - sx, target[1] - sy
    distance = hypot(dx, dy)
    nudge = {"target": [sx, sy]}
    lift = [sx, sy - 80]
    # Keep the lift for in-place turns, allowing for normal/drag calibration drift.
    if (PC or MACOS) and from_board and distance >= 32:
        nudge["target_offset"] = [round(6 * dx / distance), round(6 * dy / distance), 0, 0]
        lift = [sx + round(dx / 2), sy + round(dy / 2)]
    return {"Board.NudgeHand": nudge, "Board.LiftHand": {"target": lift}}


def place_operator(tasker: Tasker, board: dict, stages: dict, source: tuple[int, int],
                   name: str, row: int, col: int, facing: str, *, from_board: bool = False,
                   expected_round: int | None = None, summon: bool = False, chained: bool = False, swap: bool = False,
                   open_source: tuple[int, int] | None = None) -> dict:
    name = clean(name)
    if not name:
        raise ValueError("An exact displayed operator name is required")
    stage = board["stageId"]
    field = board.get("deployField", "normal")
    if (row, col) not in deployment_tiles(stages[stage], field, include_changed=False):
        raise ValueError(f"Tile ({row}, {col}) is outside the {field} deployable area of {stage}")
    x, y = tile_point(board, row, col)
    physical = field_facing(field, facing)
    direction = facing_override(physical)
    source_x, source_y = source
    recognition = DeployRecognition()
    direction["next"] = []
    with task_recognition(tasker, "ArkDeploy", recognition):
        override = {
            "Board.PickHand": {"target": [source_x, source_y]},
            **drag_waypoints(source, (x, y), from_board=from_board),
            "Board.CancelMove": {"target": [35, 675] if from_board else [source_x, source_y]},
            "Board.MoveToTile": {"target": [x, y]},
            "Board.ChooseFacing": direction,
            "Board.PlacementWithoutSwipe": {"enabled": summon or swap},
        }
        turn = not MACOS and from_board and source == tile_point(board, row, col, view_name="normal")
        if turn:
            # Leaving and returning to the same tile must register as a drag, even
            # while the unit is settling after a swap. Use the existing pickup path.
            override["Board.PickHand"]["next"] = ["Board.NudgeHand"]
            # A just-closed picker can linger in the frame. Wait before
            # navigation captures it, not between recognition and a retry:
            # a second swipe on the bare tile would move the operator.
            override["Board.ChooseFacing"] = {**direction, "post_delay": 350}
        if chained:
            # The previous step of one layout sequence left the board open: try the pickup first and fall back
            # to the full navigation (panel recovery included) only when the board is not ready.
            override["Board.Deploy"] = {"next": ["Board.Begin", "Scene.Navigate"]}
        if not MACOS:
            # A full-width search costs about 250 ms per frame, including the frames before the picker is drawn.
            override["Board.FacingCancelIcon"] = {"roi": picker_icon_roi((x, y))}
        if open_source:
            # The bench can be picked up with the shop open, and the game restores that view after the drop.
            override["Board.Deploy"] = {**override.get("Board.Deploy", {}), "anchor": {
                "Scene.Access": "Scene.PrepAccess", "Scene.Command": "Board.Begin"}}
            override["Board.Begin"] = {"all_of": [{"recognition": "Or", "any_of": [
                "Scene.BoardVisible", "Scene.RackVisible"]}], "next": ["Board.PickHandOpen", "Board.PickHand"]}
            override["Board.PickHandOpen"] = {"enabled": True, "target": list(open_source)}
            override["Board.LiftHandOpen"] = {"target": [open_source[0], open_source[1] - 80]}
        if summon or swap:
            override["Board.ReleaseTarget"] = {"post_delay": 350}
        job = run_task(tasker, "Board.Deploy", override)
    names = job.names
    swipes = completed_facing_swipes(job.nodes)
    faced = job.finished("Board.ChooseFacing") and swipes
    no_facing = (summon or swap) and job.finished("Board.PlacementWithoutSwipe")
    if faced or no_facing:
        if faced:
            retry = {**direction, "pre_delay": 0} if turn else direction
            tasker.screen_recognizers.pending_facing = (recognition, retry)
        return {"name": name, "stageId": stage, "row": row, "col": col, "round": expected_round,
                "facing": facing if faced else None, "facingSwipes": swipes, "submitted": True}
    if "Board.ReleaseTarget" in names:
        released = any(node.name == "Board.ReleaseTarget" and node.action is not None and node.action.success
                       for node in job.nodes)
        if ((MACOS or from_board) and released and not (summon or swap)
                and not recognition.saw_picker and "Board.ChooseFacing" not in names):
            raise DirectionPickerMissing(recognition.facing_reason)
        raise RuntimeError(recognition.facing_reason)
    if "Board.PickHand" in names or "Board.PickHandOpen" in names:
        raise RuntimeError("No tile release was sent; drag recovery requested")
    raise RuntimeError("No deployment gesture was sent: the preparation board was not recognized")


def deploy(tasker: Tasker, slots: dict, board: dict, stages: dict, hand_slot: int,
           name: str, row: int, col: int, facing: str, *, expected_round: int | None = None,
           summon: bool = False, chained: bool = False) -> dict:
    if type(hand_slot) is not int or not 0 <= hand_slot < slots["hand"]["capacity"]:
        raise ValueError("A valid zero-based screen hand slot is required")
    source = tuple(slots["hand"]["centersByView"]["normal"][hand_slot])
    if MACOS:
        # Start on the body of the operator, above the bottom edge of the bench.
        source = source[0], source[1] - 24
    return {"handSlot": hand_slot, **place_operator(
        tasker, board, stages, source, name, row, col, facing, expected_round=expected_round,
        summon=summon, chained=chained,
        open_source=None if MACOS or summon else expanded_hand_center(slots, hand_slot, board.get("deployField")))}
