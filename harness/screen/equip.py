"""Drag a named equipment item to a hand or board operator through MaaFramework."""

import argparse
import json
import re
from pathlib import Path

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.define import MaaAdbInputMethodEnum
from maa.tasker import Tasker

from ..execution import EquipmentDragUncleared
from .board_read import read_board_tiles
from .capture import add_session_args, session
from .deploy import read_board, tile_point
from .equipment_read import read_equipment_slots
from .native import Frame, completed_data
from .session import run as run_task, task_recognition
from .read import CATALOG, ROOT, Reader, clean, integer
from .slot_scan import empty_slot_row, empty_slots


def equipment_funds_match(gained: int, expected: int | None,
                          gain_range: tuple[int, int | None] | None) -> bool:
    if expected is not None and gained != expected:
        return False
    if gain_range is None:
        return True
    low, high = gain_range
    return gained >= low and (high is None or gained <= high)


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
        self.rack_centers = ()
        self.item_slot = None

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        if kind == "boardHover":
            if frame.hit("Equip.TargetHighlight", roi=self.highlight_roi):
                return None
            return (0, 0, 1, 1)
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
        if frame.scene() != "preparation" or self.stage is not None and frame.stage_id() != self.stage:
            return None
        current_round = integer(frame.text("ArkRoundNumber"), r"回合([0-9]+)")
        funds = integer(frame.text("Screen.Funds"))
        if current_round is None or funds is None:
            return None
        if self.expected_round is not None and current_round != self.expected_round:
            return None
        state = {"round": current_round, "funds": funds}
        if kind == "before":
            opened = completed_data(argv.task_detail.nodes, "Equip.OpenShop")
            if opened is not None and state != opened:
                return None
        elif kind in ("after", "cancelled"):
            before = completed_data(argv.task_detail.nodes, "Equip.Pick")
            if before is None or current_round != before["round"]:
                return None
            if kind == "cancelled":
                if funds != before["funds"] or frame.hit("Equip.DragHint"):
                    return None
            elif frame.hit("Equip.DragHint") or not equipment_funds_match(
                    funds - before["funds"], self.expected_gain, self.gain_range):
                return None
            elif (self.item_slot is not None and not frame.hit("Shop.DismissibleDetails")
                  and empty_slots(argv.image, "rack", self.rack_centers, [self.item_slot])):
                state["emptySlot"] = empty_slot_row(self.item_slot)
        else:
            return None
        return self.AnalyzeResult((0, 0, 1, 1), state)


def equip_to_hand(tasker: Tasker, calibration: dict, item_slot: int, hand_slot: int,
                  name: str, *, expected_gain: int | None = None,
                  expected_round: int | None = None, opens_choice: bool = False,
                  gain_range: tuple[int, int | None] | None = None) -> dict:
    centers = calibration["hand"]["centersByView"]
    targets = centers["drag"]
    if type(hand_slot) is not int or not 0 <= hand_slot < len(targets):
        raise ValueError("A valid zero-based hand slot is required")
    result = drag_equipment(tasker, calibration, item_slot, name, targets[hand_slot],
                            EquipRecognition(expected_gain, expected_round=expected_round, gain_range=gain_range),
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
    result = drag_equipment(tasker, reader.slots, item_slot, name, target, recognition, entry="Equip.Board",
                            tracked=tracked, opens_choice=opens_choice)
    return {"stageId": board["stageId"], "row": row, "col": col,
            "operatorName": operator_name, "attachmentVerified": False, **result}


def verify_equipment_receipt(tasker: Tasker, reader: Reader, result: dict) -> None:
    if result.get("sourceCleared") or (result.get("fundsGainVerified")
                                       and result["after"]["funds"] > result["before"]["funds"]):
        return
    verify_rack_source(tasker, reader, result)


def verify_rack_source(tasker: Tasker, reader: Reader, result: dict) -> None:
    rack = read_equipment_slots(tasker, reader, [result["itemSlot"]], skip_bare=True)
    after = result["after"]
    slot = rack["slots"][0]
    cleared = slot["status"] == "empty" or (slot.get("id") and clean(slot.get("name") or "") != clean(result["name"]))
    if not cleared or (rack["round"], rack["funds"]) != (after["round"], after["funds"]):
        raise RuntimeError(
            f"Equipment release could not be reconciled: slot={slot}, "
            f"observed round/funds={(rack['round'], rack['funds'])}, expected={after}"
        )
    result["sourceCleared"] = True
    result["slotAfter"] = slot


def destroy_item(tasker: Tasker, reader: Reader, item_slot: int, name: str, *,
                 expected_round: int, replacement_id: str | None = None) -> dict:
    """Drag one verified item to the visible destroy control and read its former slot."""
    if replacement_id is not None and any(kind == "item" and item_id == replacement_id
                                         for kind, item_id, _ in reader.shop_names.get(clean(name), [])):
        raise ValueError("The replacement and original item would be indistinguishable at this slot")
    recognition = EquipRecognition(0, expected_round=expected_round)
    result = drag_equipment(tasker, reader.slots, item_slot, name, (1188, 650), recognition,
                            entry="Equip.Destroy")
    if replacement_id is None and result.get("sourceCleared"):
        return {**result, "destroyed": True}
    try:
        rack = read_equipment_slots(tasker, reader, [item_slot], skip_bare=replacement_id is None)
        slot = rack["slots"][0]
        after = result["after"]
        expected = (slot["status"] == "empty" if replacement_id is None
                    else slot["status"] == "occupied" and replacement_id in slot["candidateIds"])
        if not expected or (rack["round"], rack["funds"]) != (after["round"], after["funds"]):
            raise RuntimeError("The rack slot did not match the expected outcome")
    except RuntimeError as error:
        raise RuntimeError(f"Item release was attempted; destruction is unverified: {error}") from error
    return {**result, "destroyed": True, "slotAfter": slot}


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
    recognition.rack_centers = sources
    recognition.item_slot = item_slot
    sx, sy = sources[item_slot]
    dx, dy = equipment["liftOffset"]
    tx, ty = target
    x, y, width, height = equipment["targetHighlightROI"]
    highlight_roi = [tx + x, ty + y, width, height]
    override = {
        "Equip.Pick": {"target": [sx, sy]},
        "Equip.Lift": {"target": [sx + dx, sy + dy]},
        "Equip.Hover": {"target": [tx, ty]},
        "Equip.ItemName": {"expected": "^" + re.escape(name) + "$"},
        "Equip.TargetHighlight": {"roi": highlight_roi},
        "Board.CancelMove": {"target": [35, 690]},
        "Board.CancelDrag": {"next": ["Equip.Cancelled"], "timeout": 3500},
    }
    terminal = "Equip.DialogReleased" if opens_choice else "Equip.Returned"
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
    elif entry == "Equip.Board":
        recognition.highlight_roi = highlight_roi
        override["Equip.Hover"] = {"target": [tx, ty], "all_of": [
            "Equip.ItemName", "Equip.DragHint",
            {"recognition": "Custom", "custom_recognition": "ArkEquip", "custom_recognition_param": "boardHover"},
        ]}
    elif entry == "Equip.Destroy":
        override["Equip.Lift"]["next"] = ["Equip.DestroyHover"]
    if opens_choice and not tracked:
        override.setdefault("Equip.Drop", {})["next"] = [terminal]
    with task_recognition(tasker, "ArkEquip", recognition):
        job = run_task(tasker, entry, override)
    before = completed_data(job.nodes, "Equip.Pick")
    after = completed_data(job.nodes, "Equip.Returned")
    if not job.finished(terminal) or before is None or (not opens_choice and after is None):
        completed = {node.name for node in job.nodes if node.completed}
        last_drag_node = next((node.name for node in reversed(job.nodes)
                               if node.completed and node.name.startswith("Equip.") and node.name != "Equip.Cancelled"),
                              "(none)")
        detail = f"{entry}, rack slot {item_slot}, item {name}, target {target}, last completed step {last_drag_node}"
        if expanded_hand_target is not None:
            detail += f", expanded hand target {expanded_hand_target}"
        if {"Equip.Drop", "Equip.DropExpandedHand", "Equip.DropTracked", "Equip.DestroyDrop"}.intersection(completed):
            raise RuntimeError(f"Equipment was released, but its expected postcondition was not verified ({detail})")
        if "Equip.Pick" in job.names and "Equip.Cancelled" not in completed:
            raise EquipmentDragUncleared(f"Could not verify equipment drag cancellation ({detail})")
        raise RuntimeError(f"Equip did not reach a verified item and highlighted target ({detail})")
    empty_slot = after.pop("emptySlot", None) if after is not None else None
    return {
        "itemSlot": item_slot, "name": name,
        "before": before, "after": after,
        "fundsGainVerified": recognition.expected_gain is not None or recognition.gain_range is not None,
        **({"sourceCleared": True, "slotAfter": empty_slot} if empty_slot is not None else {}),
    }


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
