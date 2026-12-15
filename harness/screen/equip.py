"""Drag a named equipment item to a hand or board operator through MaaFramework."""

import argparse
import json
from pathlib import Path

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.define import MaaAdbInputMethodEnum
from maa.tasker import Tasker

from ..core.execution import EquipmentDragUncleared
from .board_read import read_board_tiles
from .capture import add_session_args, session
from .deploy import read_board, tile_point
from .native import Frame, completed_data
from .session import run as run_task, task_recognition
from .read import CATALOG, ROOT, Reader, clean, screen_integer


class EquipRecognition(CustomRecognition):
    def __init__(self, expected_gain: int | None, *, expected_round: int | None = None,
                 stage: str | None = None, gain_range: tuple[int, int | None] | None = None):
        super().__init__()
        self.expected_gain = expected_gain
        self.gain_range = gain_range
        self.expected_round = expected_round
        self.stage = stage
        self.highlight_roi = None
        self.hand_second_highlight_roi = None
        self.expanded_hand_highlight_roi = None
        self.samples = None
        self.sample = None

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        if kind == "handHighlight":
            if any(frame.hit("Equip.TargetHighlight", roi=roi)
                   for roi in (self.highlight_roi, self.hand_second_highlight_roi)):
                return (0, 0, 1, 1)
            return None
        if kind == "expandedHandHighlight":
            if (self.expanded_hand_highlight_roi is not None and frame.hit("Shop.Expanded")
                    and frame.hit("Equip.TargetHighlight", roi=self.expanded_hand_highlight_roi)):
                return (0, 0, 1, 1)
            return None
        if self.stage is not None and frame.stage_id() != self.stage:
            return None
        current_round = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
        funds = screen_integer(frame, "Screen.Funds")
        if current_round is None or funds is None:
            return None
        if self.expected_round is not None and current_round != self.expected_round:
            return None
        state = {"round": current_round, "funds": funds}
        if kind == "before" and self.samples is not None:
            self.sample = self.samples.capture(frame, current_round, funds, "equip",
                                               slot=self.item_slot, name=self.item_name)
        return self.AnalyzeResult((0, 0, 1, 1), state) if kind == "before" else None


def equip_to_hand(tasker: Tasker, calibration: dict, item_slot: int, hand_slot: int,
                  name: str, *, expected_gain: int | None = None,
                  expected_round: int | None = None, opens_choice: bool = False,
                  gain_range: tuple[int, int | None] | None = None, samples=None) -> dict:
    centers = calibration["hand"]["centersByView"]
    targets = centers["drag"]
    if type(hand_slot) is not int or not 0 <= hand_slot < len(targets):
        raise ValueError("A valid zero-based hand slot is required")
    recognition = EquipRecognition(expected_gain, expected_round=expected_round, gain_range=gain_range)
    recognition.samples = samples
    result = drag_equipment(tasker, calibration, item_slot, name, targets[hand_slot], recognition,
                            entry="Equip.Hand", opens_choice=opens_choice,
                            expanded_hand_target=centers["shopExpanded"][hand_slot])
    return {"handSlot": hand_slot, **result}


def equip_to_board(tasker: Tasker, reader: Reader, board: dict, item_slot: int, name: str,
                   row: int, col: int, operator_name: str, *, expected_gain: int | None = None,
                   expected_round: int | None = None, opens_choice: bool = False,
                   gain_range: tuple[int, int | None] | None = None) -> dict:
    """Drag to the verified board occupant and return the observed release result."""
    validate_equipment(reader.slots, item_slot, name, expected_gain)
    operator_name = clean(operator_name)
    if not operator_name:
        raise ValueError("An exact displayed operator name is required")
    target = tile_point(board, row, col)
    tracked = expected_round is not None
    if not tracked:
        snapshot = read_board_tiles(tasker, reader, board, inspect_tiles={(row, col)})
        if len(snapshot["pieces"]) != 1 or snapshot["pieces"][0]["name"] != operator_name:
            raise RuntimeError("The expected board equipment recipient was not verified; no drag was sent")
        expected_round = snapshot["round"]
    recognition = EquipRecognition(expected_gain, expected_round=expected_round,
                                   stage=None if tracked else board["stageId"], gain_range=gain_range)
    recognition.samples = getattr(reader, "rack_samples", None)
    result = drag_equipment(tasker, reader.slots, item_slot, name, target, recognition, entry="Equip.Board",
                            tracked=tracked, opens_choice=opens_choice)
    return {"stageId": board["stageId"], "row": row, "col": col,
            "operatorName": operator_name, "attachmentVerified": False, **result}


def destroy_item(tasker: Tasker, reader: Reader, item_slot: int, name: str, *,
                 expected_round: int) -> dict:
    """Drag an item to the visible destroy control."""
    recognition = EquipRecognition(None, expected_round=expected_round)
    result = drag_equipment(tasker, reader.slots, item_slot, name, (1188, 650), recognition,
                            entry="Equip.Destroy")
    return {**result, "destroyed": True}


def validate_equipment(calibration: dict, item_slot: int, name: str, expected_gain: int | None) -> None:
    sources = calibration["equipment"]["centersByView"]["shopExpanded"]
    if type(item_slot) is not int or not 0 <= item_slot < len(sources) or not clean(name):
        raise ValueError("A valid zero-based equipment slot and displayed item name are required")
    if expected_gain is not None and (type(expected_gain) is not int or expected_gain < 0):
        raise ValueError("Expected funds gain must be a nonnegative integer")


def drag_equipment(tasker: Tasker, calibration: dict, item_slot: int, name: str, target: tuple[int, int],
                   recognition: EquipRecognition, *, entry: str, tracked: bool = False,
                   opens_choice: bool = False, expanded_hand_target: tuple[int, int] | None = None) -> dict:
    validate_equipment(calibration, item_slot, name, recognition.expected_gain)
    name = clean(name)
    equipment = calibration["equipment"]
    sources = equipment["centersByView"]["shopExpanded"]
    sx, sy = sources[item_slot]
    dx, dy = equipment["liftOffset"]
    tx, ty = target
    x, y, width, height = equipment["targetHighlightROI"]
    highlight_roi = [tx + x, ty + y, width, height]
    override = {
        "Equip.Pick": {"target": [sx, sy]},
        "Equip.Lift": {"target": [sx + dx, sy + dy]},
        "Equip.Hover": {"target": [tx, ty]},
        "Equip.TargetHighlight": {"roi": highlight_roi},
        "Board.CancelMove": {"target": [35, 690]},
    }
    terminal = "Equip.Submitted"
    if expanded_hand_target is not None:
        ex, ey = expanded_hand_target
        hx, hy, hw, hh = equipment["expandedHandHighlightROI"]
        second_x, second_y = equipment["handSecondHighlightOffset"]
        recognition.highlight_roi = highlight_roi
        recognition.hand_second_highlight_roi = [tx + x + second_x, ty + y + second_y, width, height]
        recognition.expanded_hand_highlight_roi = [ex + hx, ey + hy, hw, hh]
        override["Equip.Hover"]["next"] = ["Equip.Drop", "Equip.HoverExpandedHand"]
        override["Equip.Drop"] = {"all_of": ["Equip.DragHint", {
            "recognition": "Custom", "custom_recognition": "ArkEquip", "custom_recognition_param": "handHighlight"
        }]}
        override["Equip.HoverExpandedHand"] = {"target": [ex, ey]}
        override["Equip.DropExpandedHand"] = {"next": [terminal]}
    if tracked:
        override["Equip.Hover"]["next"] = ["Equip.DropTracked"]
        override["Equip.DropTracked"] = {"next": [terminal]}
    elif entry == "Equip.Destroy":
        override["Equip.Lift"]["next"] = ["Equip.DestroyHover"]
        override["Equip.DestroyHover"] = {"target": [tx, ty]}
    if not tracked:
        override.setdefault("Equip.Drop", {})["next"] = [terminal]
    with task_recognition(tasker, "ArkEquip", recognition):
        recognition.item_slot, recognition.item_name = item_slot, name
        job = run_task(tasker, entry, override)
    before = completed_data(job.nodes, "Equip.Pick")
    if recognition.samples is not None and before is not None:
        recognition.samples.save(recognition.sample)
    if not job.finished(terminal) or before is None:
        completed = {node.name for node in job.nodes if node.completed}
        last_drag_node = next((node.name for node in reversed(job.nodes)
                               if node.completed and node.name.startswith("Equip.") ),
                              "(none)")
        detail = f"{entry}, rack slot {item_slot}, item {name}, target {target}, last completed step {last_drag_node}"
        if expanded_hand_target is not None:
            detail += f", expanded hand target {expanded_hand_target}"
        if {"Equip.Drop", "Equip.DropExpandedHand", "Equip.DropTracked", "Equip.DestroyDrop"}.intersection(completed):
            raise RuntimeError(f"Equipment input sequence did not finish ({detail})")
        if "Equip.Pick" in job.names and "Board.CancelDrag" not in completed:
            raise EquipmentDragUncleared(f"Equipment drag cancellation failed ({detail})")
        raise RuntimeError(f"Equip did not reach a verified item and highlighted target ({detail})")
    after = None
    if not opens_choice and recognition.gain_range is None:
        after = {**before, "funds": before["funds"] + (recognition.expected_gain or 0)}
    return {"itemSlot": item_slot, "name": name, "before": before, "after": after}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--item-slot", required=True, type=int)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--hand-slot", type=int)
    target.add_argument("--tile", nargs=2, type=int, metavar=("ROW", "COL"))
    parser.add_argument("--name", required=True)
    parser.add_argument("--operator", help="Exact displayed operator name for --tile")
    parser.add_argument("--board", type=Path, default=ROOT / "calib/board.json")
    add_session_args(parser, catalog=CATALOG)
    parser.add_argument("--expected-gain", type=int, help="Require this change in funds after equipping")
    args = parser.parse_args()
    if args.tile is not None and not args.operator:
        parser.error("--tile requires --operator")
    try:
        screen_session = session(args.adb, args.address, args.ocr_resource,
                                 input_methods=MaaAdbInputMethodEnum.Maatouch, catalog=args.catalog)
        tasker, reader = screen_session.tasker, screen_session.reader
        slots = reader.slots
        if args.tile is None:
            result = equip_to_hand(tasker, slots, args.item_slot, args.hand_slot, args.name,
                                   expected_gain=args.expected_gain)
        else:
            result = equip_to_board(tasker, reader, read_board(args.board),
                                    args.item_slot, args.name, *args.tile, args.operator,
                                    expected_gain=args.expected_gain)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
