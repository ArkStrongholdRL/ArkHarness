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
from .live_bridge import dispatch
from .native import Frame, completed_data
from .read import CATALOG, Reader, catalog_identity, screen_integer
from .session import run as run_task, run_sequence, task_recognition
from .shop import set_shop_open
from .recognition.slot_scan import empty_slot_row, empty_slots


def hud_status(frame: Frame) -> tuple[int, int] | None:
    """Round and funds on the expanded preparation HUD. The rack does not depend on the shop level (whose heading OCR is unstable)."""
    if not frame.hit("Rest.Text") or len(frame.rows("Shop.RefreshText")) != 1:
        return None
    current_round = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
    funds = screen_integer(frame, "Screen.Funds")
    return None if current_round is None or funds is None else (current_round, funds)


class EquipmentReadRecognition(CustomRecognition):
    def __init__(self, reader: Reader, expected_hud: tuple[int, int]):
        super().__init__()
        self.reader = reader
        self.expected_hud = expected_hud
        self.bare_slot = None
        self.sample = None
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
                if samples := getattr(self.reader, "rack_samples", None):
                    self.sample = samples.capture(frame, *self.expected_hud, "scan")
                return self.AnalyzeResult(hit, {"empty": empty_slots(argv.image, "rack", self.centers)})
            return self.AnalyzeResult(hit, empty_slot_row(self.bare_slot))
        if kind == "before":
            if frame.hit("Shop.DismissibleDetails"):
                return None
            if self.sample is None and (samples := getattr(self.reader, "rack_samples", None)):
                self.sample = samples.capture(frame, *self.expected_hud, "scan")
            return hit
        if kind == "empty":
            return self.AnalyzeResult(hit, {"status": "empty", "name": None, "id": None,
                                            "baseId": None, "candidateIds": []})
        return None


class RackRead:
    def __init__(self, tasker, reader, selected, skip_bare, hud):
        self.tasker, self.reader, self.selected, self.hud = tasker, reader, selected, hud
        self.observations = []
        self.sample = None
        self.facts = dict(expanded=hud is not None, restore=False, skipBare=skip_bare,
                          multiple=len(selected) > 1, slots=True)

    def io_expand(self):
        view = set_shop_open(self.tasker, True)
        self.hud = view["after"]["round"], view["after"]["funds"]
        self.facts.update(restore=view["clicked"])

    def io_restore(self):
        set_shop_open(self.tasker, False)

    def io_bare(self):
        recognition = EquipmentReadRecognition(self.reader, self.hud)
        with task_recognition(self.tasker, "ArkEquipmentRead", recognition):
            job = run_task(self.tasker, "EquipmentRead.ScanBare")
        scan = completed_data(job.nodes, "EquipmentRead.BareSlots")
        if not job.succeeded or scan is None:
            raise RuntimeError("Equipment rack entry unavailable")
        bare = set(self.selected).intersection(scan["empty"])
        self.sample = recognition.sample
        self.observations.extend(empty_slot_row(slot) for slot in bare)
        self.selected = [slot for slot in self.selected if slot not in bare]
        self.facts.update(slots=bool(self.selected))

    def io_slots(self, check_slot):
        rack = self.reader.slots["equipment"]
        centers = rack["centersByView"]["shopExpanded"]
        dx, dy = rack["liftOffset"]
        recognition = EquipmentReadRecognition(self.reader, self.hud)

        def inspect_slot(screen_tasks, slot):
            recognition.bare_slot = slot if check_slot else None
            x, y = centers[slot]
            job = run_task(screen_tasks, "EquipmentRead.ScanSlot", {
                "EquipmentRead.Pick": {"target": [x, y]},
                "EquipmentRead.Lift": {"target": [x + dx, y + dy]},
            })
            result = completed_data(job.nodes, "EquipmentRead.BareSlot", "EquipmentRead.Held", "EquipmentRead.Empty")
            if not job.finished("EquipmentRead.BareSlot", "EquipmentRead.Release") or result is None:
                raise RuntimeError(f"Equipment slot {slot} could not be read")
            self.observations.append({"screenSlot": slot, **result})

        with task_recognition(self.tasker, "ArkEquipmentRead", recognition):
            run_sequence(self.tasker, [partial(inspect_slot, slot=slot) for slot in self.selected],
                         name="EquipmentRead.InspectSequence")
        if self.sample is None:
            self.sample = recognition.sample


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

    request = RackRead(tasker, reader, selected, skip_bare, expanded_hud)
    dispatch(request, "Rack.Start", request.facts)
    current_round, funds = request.hud
    observations = sorted(request.observations, key=lambda row: row["screenSlot"])
    if samples := getattr(reader, "rack_samples", None):
        samples.save(request.sample, observations)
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
