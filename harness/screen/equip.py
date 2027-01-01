"""Drag a named equipment item to a hand or board operator through MaaFramework."""

import json

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..core.execution import EquipmentDragCancelled, EquipmentDragUncleared
from .board_read import read_board_tiles
from .deploy import tile_point
from .equipment_read import equipment_recognizer, rack_shift, scan_rack
from .native import Frame, completed_data
from .session import run as run_task, task_recognition
from .read import Reader, clean


class EquipRecognition(CustomRecognition):
    def __init__(self, expected_gain: int | None, *, expected_round: int | None = None,
                 gain_range: tuple[int, int | None] | None = None):
        super().__init__()
        self.expected_gain = expected_gain
        self.gain_range = gain_range
        self.expected_round = expected_round
        self.highlight_roi = None
        self.hand_second_highlight_roi = None
        self.expanded_hand_highlight_roi = None
        self.samples = None
        self.sample = None
        self.expected_item = None
        self.funds = None

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        if kind == "sourceChanged":
            if not self.expected_item or equipment_recognizer() is None:
                return None
            x, y = self.source
            empty, icons, gold, _ = scan_rack(argv.image, [(x + rack_shift(frame), y)])
            expected = self.expected_item
            candidates = icons.get(0, ())
            wrong_grade = len(candidates) > 1 and 0 in gold and gold[0] != expected.get("isGolden", False)
            if empty or wrong_grade or (candidates and expected["id"] not in candidates):
                return self.AnalyzeResult((0, 0, 1, 1), {"empty": bool(empty), "ids": sorted(icons.get(0, ())),
                                                        "gold": gold.get(0)})
            return None
        if kind == "handHighlight":
            # The detail panel can shade the slot under the pointer. Only
            # accept a dim glow inside a matching equipment slot frame. The
            # item description may run over the slot, so neither match is exact.
            slots = (self.highlight_roi, self.hand_second_highlight_roi)
            if any(frame.hit("Equip.TargetHighlight", roi=roi) for roi in slots) or any(
                    frame.hit("Equip.DimSlot", roi=roi)
                    and frame.hit("Equip.DimHighlight", roi=list(frame.node("Equip.DimSlot", roi=roi).box))
                    for roi in slots):
                return (0, 0, 1, 1)
            return None
        if kind == "expandedHandHighlight":
            if (self.expanded_hand_highlight_roi is not None and frame.hit("Shop.Expanded")
                    and frame.hit("Equip.TargetHighlight", roi=self.expanded_hand_highlight_roi)):
                return (0, 0, 1, 1)
            return None
        if kind != "before":
            return None
        current_round, funds = self.expected_round, self.funds
        if self.samples is not None and current_round is not None:
            self.sample = self.samples.capture(frame, current_round, funds, "equip",
                                               slot=self.item_slot, name=self.item_name)
        return self.AnalyzeResult((0, 0, 1, 1), {"round": current_round, "funds": funds})


def equip_to_hand(tasker: Tasker, calibration: dict, item_slot: int, hand_slot: int,
                  name: str, *, expected_gain: int | None = None,
                  expected_round: int | None = None, opens_choice: bool = False,
                  gain_range: tuple[int, int | None] | None = None, samples=None, funds=None,
                  field: str = "normal") -> dict:
    centers = calibration["hand"]["centersByView"]
    targets = centers["drag"]
    if type(hand_slot) is not int or not 0 <= hand_slot < len(targets):
        raise ValueError("A valid zero-based hand slot is required")
    recognition = EquipRecognition(expected_gain, expected_round=expected_round, gain_range=gain_range)
    recognition.samples = samples
    recognition.funds = funds
    result = drag_equipment(tasker, calibration, item_slot, name, targets[hand_slot], recognition,
                            entry="Equip.Hand", opens_choice=opens_choice,
                            expanded_hand_target=centers["shopExpanded"][hand_slot], field=field)
    return {"handSlot": hand_slot, **result}


def equip_to_board(tasker: Tasker, reader: Reader, board: dict, item_slot: int, name: str,
                   row: int, col: int, operator_name: str, *, expected_gain: int | None = None,
                   expected_round: int | None = None, opens_choice: bool = False,
                   gain_range: tuple[int, int | None] | None = None, funds=None) -> dict:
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
    recognition = EquipRecognition(expected_gain, expected_round=expected_round, gain_range=gain_range)
    recognition.samples = getattr(reader, "rack_samples", None)
    recognition.funds = funds
    result = drag_equipment(tasker, reader.slots, item_slot, name, target, recognition, entry="Equip.Board",
                            tracked=tracked, opens_choice=opens_choice, field=board.get("deployField", "normal"))
    return {"stageId": board["stageId"], "row": row, "col": col,
            "operatorName": operator_name, "attachmentVerified": False, **result}


def destroy_item(tasker: Tasker, reader: Reader, item_slot: int, name: str, *,
                 expected_round: int, expected_item=None) -> dict:
    """Drag an item to the visible destroy control."""
    recognition = EquipRecognition(None, expected_round=expected_round)
    recognition.expected_item = expected_item
    result = drag_equipment(tasker, reader.slots, item_slot, name, (1188, 650), recognition,
                            entry="Equip.Destroy")
    return {**result, "destroyed": result.get("submitted") is not False}


def validate_equipment(calibration: dict, item_slot: int, name: str, expected_gain: int | None) -> None:
    sources = calibration["equipment"]["centersByView"]["shopExpanded"]
    if type(item_slot) is not int or not 0 <= item_slot < len(sources) or not clean(name):
        raise ValueError("A valid zero-based equipment slot and displayed item name are required")
    if expected_gain is not None and (type(expected_gain) is not int or expected_gain < 0):
        raise ValueError("Expected funds gain must be a nonnegative integer")


def drag_equipment(tasker: Tasker, calibration: dict, item_slot: int, name: str, target: tuple[int, int],
                   recognition: EquipRecognition, *, entry: str, tracked: bool = False,
                   opens_choice: bool = False, expanded_hand_target: tuple[int, int] | None = None,
                   field: str | None = None) -> dict:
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
        "Equip.PickRight": {"target": [sx, sy]},
        "Equip.LiftRight": {"target": [sx + dx, sy + dy]},
        "Equip.PickLeft": {"target": [sx, sy]},
        "Equip.LiftLeft": {"target": [sx + dx, sy + dy]},
        "Equip.Hover": {"target": [tx, ty]},
        "Equip.TargetHighlight": {"roi": highlight_roi},
        "Board.CancelMove": {"target": [35, 690]},
    }
    terminal = "Equip.Submitted"
    # Only ordinary fields have the folded rack calibrated. Elsewhere the shop is opened first.
    folded = equipment["centersByView"].get("normal") if field == "normal" else None
    if folded:
        fx, fy = folded[item_slot]
        override["Equip.PickFolded"] = {"enabled": True, "target": [fx, fy]}
        override["Equip.LiftFolded"] = {"target": [fx + dx, fy + dy]}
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
        override["Equip.Lift"]["next"] = override["Equip.LiftRight"]["next"] = override["Equip.LiftLeft"]["next"] = ["Equip.DestroyHover"]
        override["Equip.DestroyHover"] = {"target": [tx, ty]}
    if not tracked:
        override.setdefault("Equip.Drop", {})["next"] = [terminal]
    with task_recognition(tasker, "ArkEquip", recognition):
        recognition.source = (sx, sy)
        recognition.item_slot, recognition.item_name = item_slot, name
        job = run_task(tasker, entry, override)
    if job.finished("Equip.DestroySourceChanged"):
        return {"itemSlot": item_slot, "name": name, "submitted": False, "reason": "rack changed",
                "observed": completed_data(job.nodes, "Equip.DestroySourceChanged")}
    picks = ("Equip.Pick", "Equip.PickRight", "Equip.PickLeft", "Equip.PickFolded")
    before = completed_data(job.nodes, *picks)
    if recognition.samples is not None and recognition.sample is not None and before is not None:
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
        if set(picks).intersection(job.names) and "Board.CancelDrag" not in completed:
            raise EquipmentDragUncleared(f"Equipment drag cancellation failed ({detail})")
        message = f"Equipment drag did not reach its target ({detail})"
        if (entry in ("Equip.Hand", "Equip.Board") and "Equip.Hover" in completed
                and {"Board.CancelMove", "Board.CancelDrag"} <= completed
                and not {"Equip.Drop", "Equip.DropExpandedHand", "Equip.DropTracked", "Equip.DestroyDrop"}.intersection(job.names)):
            raise EquipmentDragCancelled(message)
        raise RuntimeError(message)
    after = None
    if not opens_choice and recognition.gain_range is None:
        funds = before["funds"]
        after = {**before, "funds": funds + (recognition.expected_gain or 0) if type(funds) is int else None}
    return {"itemSlot": item_slot, "name": name, "before": before, "after": after}
