"""Inspect items in equipment slots through MaaFramework without using them."""

import argparse
import json
from functools import partial
from pathlib import Path

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.define import MaaAdbInputMethodEnum
from maa.tasker import Tasker

from .capture import add_session_args, session
from .native import Frame, completed_data
from .read import CATALOG, Reader, catalog_identity, integer
from .session import run as run_task, run_sequence, task_recognition
from .shop import set_shop_open
from .slot_scan import empty_slot_row, empty_slots


def hud_status(frame: Frame) -> tuple[int, int] | None:
    """Round and funds on the expanded preparation HUD. The rack does not depend on the shop level (whose heading OCR is unstable)."""
    if not frame.hit("ArkRestText") or len(frame.rows("Shop.RefreshText")) != 1:
        return None
    current_round = integer(frame.text("ArkRoundNumber"), r"回合([0-9]+)")
    funds = integer(frame.text("Screen.Funds"))
    return None if current_round is None or funds is None else (current_round, funds)


class EquipmentReadRecognition(CustomRecognition):
    def __init__(self, reader: Reader, expected_hud: tuple[int, int]):
        super().__init__()
        self.reader = reader
        self.expected_hud = expected_hud
        self.bare_slot = None
        self.centers = reader.slots["equipment"]["centersByView"]["shopExpanded"]

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        kind = json.loads(argv.custom_recognition_param)
        if kind == "bareSlot":
            if self.bare_slot is None or not empty_slots(argv.image, "rack", self.centers, [self.bare_slot]):
                return None
        frame = Frame(context, argv.image)
        hit = (0, 0, 1, 1)
        if kind == "name":
            identity = catalog_identity(self.reader, frame, "EquipmentRead.Name", "item")
            return self.AnalyzeResult(hit, {"status": "occupied", **identity})
        if hud_status(frame) != self.expected_hud or frame.hit("Equip.DragHint"):
            return None
        if kind in {"bare", "bareSlot"}:
            if not frame.hit("Shop.Expanded") or frame.hit("Shop.DismissibleDetails"):
                return None
            if kind == "bare":
                return self.AnalyzeResult(hit, {"empty": empty_slots(argv.image, "rack", self.centers)})
            return self.AnalyzeResult(hit, empty_slot_row(self.bare_slot))
        if kind == "before":
            return None if frame.hit("Shop.DismissibleDetails") else hit
        if kind == "empty":
            return self.AnalyzeResult(hit, {"status": "empty", "name": None, "id": None,
                                            "baseId": None, "candidateIds": []})
        if kind == "restored":
            result = completed_data(argv.task_detail.nodes, "EquipmentRead.Held", "EquipmentRead.Empty")
            if result is not None:
                return self.AnalyzeResult(hit, result)
        return None


def read_equipment_slots(tasker: Tasker, reader: Reader, indices: list[int] | None = None, *,
                         skip_bare: bool = False, expanded_hud: tuple[int, int] | None = None) -> dict:
    """Lift and cancel at the requested screen slots, then restore the original shop view."""
    rack = reader.slots["equipment"]
    centers = rack["centersByView"]["shopExpanded"]
    selected = list(range(len(centers))) if indices is None else indices
    if not selected or any(type(slot) is not int or not 0 <= slot < len(centers) for slot in selected):
        raise ValueError("Expected valid zero-based equipment slots")
    if len(set(selected)) != len(selected):
        raise ValueError("Equipment slots must be unique")

    observations = []
    view = None
    try:
        if expanded_hud is None:
            view = set_shop_open(tasker, True)
            expanded_hud = (view["after"]["round"], view["after"]["funds"])
        current_round, funds = expanded_hud
        recognition = EquipmentReadRecognition(reader, (current_round, funds))
        dx, dy = rack["liftOffset"]
        with task_recognition(tasker, "ArkEquipmentRead", recognition):
            check_slot = skip_bare
            if skip_bare and len(selected) > 1:
                job = run_task(tasker, "EquipmentRead.ScanBare")
                scan = completed_data(job.nodes, "EquipmentRead.BareSlots")
                if job.succeeded and scan is not None:
                    check_slot = False
                    bare = set(selected).intersection(scan["empty"])
                    observations.extend(empty_slot_row(slot) for slot in bare)
                    selected = [slot for slot in selected if slot not in bare]
            def inspect_slot(screen_tasks, slot):
                recognition.bare_slot = slot if check_slot else None
                x, y = centers[slot]
                job = run_task(screen_tasks, "EquipmentRead.ScanSlot", {
                    "EquipmentRead.Pick": {"target": [x, y]},
                    "EquipmentRead.Lift": {"target": [x + dx, y + dy]},
                })
                result = completed_data(job.nodes, "EquipmentRead.BareSlot", "EquipmentRead.Restored")
                if not job.succeeded or result is None:
                    raise RuntimeError(f"Equipment slot {slot} or return from the drag could not be verified")
                observations.append({"screenSlot": slot, **result})
            run_sequence(tasker, [partial(inspect_slot, slot=slot) for slot in selected], name="EquipmentRead.InspectSequence")
    finally:
        if view is not None and view["clicked"]:
            set_shop_open(tasker, False)
    observations.sort(key=lambda row: row["screenSlot"])
    return {"round": current_round, "funds": funds, "slots": observations}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--item-slot", type=int, action="append", dest="indices")
    add_session_args(parser, catalog=CATALOG)
    args = parser.parse_args()
    try:
        screen_session = session(args.adb, args.address, args.ocr_resource,
                                 input_methods=MaaAdbInputMethodEnum.Maatouch, catalog=args.catalog)
        tasker, reader = screen_session.tasker, screen_session.reader
        print(json.dumps(read_equipment_slots(tasker, reader, args.indices),
                         ensure_ascii=False))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
