"""Verify hand-slot occupants through the MaaFramework preparation pipeline."""

import argparse
import json
from functools import partial
from pathlib import Path

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from .capture import add_session_args, session
from .native import Frame, completed_data
from .session import run as run_task, run_sequence, task_recognition
from .read import CATALOG, Reader, chess_identity, screen_integer
from .slot_scan import empty_slot_row, empty_slots


class HandRecognition(CustomRecognition):
    def __init__(self, reader: Reader):
        super().__init__()
        self.reader = reader
        self.center = None
        self.anchor = None
        self.bare_slot = None
        self.centers = reader.slots["hand"]["centersByView"]["normal"]

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        kind = json.loads(argv.custom_recognition_param)
        if kind == "bareSlot":
            if self.bare_slot is None or not empty_slots(argv.image, "hand", self.centers, [self.bare_slot]):
                return None
        frame = Frame(context, argv.image)
        if frame.scene() != "preparation" or not frame.hit("ArkRestText") or frame.hit("Shop.Expanded"):
            return None
        board_details = frame.hit("Withdraw.Icon")
        hand_details = frame.hit("HandSale.Button") or frame.hit("Screen.OperatorDetails")
        token = None
        if not board_details and not hand_details and kind in {"read", "empty", "closed", "reset"}:
            candidate = chess_identity(self.reader, frame)
            if candidate.get("kind") == "token":
                token = candidate
        details = board_details or hand_details or token is not None
        hit = (0, 0, 1, 1)
        if kind == "reset":
            return hit if details else None
        if kind == "read":
            if board_details or (not hand_details and token is None):
                return None
            return self.AnalyzeResult(hit, {"status": "occupied", **(token or chess_identity(self.reader, frame))})
        if details:
            return None
        hud = {
            "round": screen_integer(frame, "ArkRoundNumber", r"回合([0-9]+)"),
            "funds": screen_integer(frame, "Screen.Funds"),
            "remaining": screen_integer(frame, "Screen.DeployCollapsed"),
            "stageId": self.reader.stage_hint or frame.stage_id(),
        }
        if None in hud.values() or (self.anchor is not None and self.anchor != hud):
            return None
        if kind == "bare":
            return self.AnalyzeResult(hit, {"hud": hud, "empty": empty_slots(argv.image, "hand", self.centers)})
        if kind == "bareSlot":
            return self.AnalyzeResult(hit, {"hud": hud, "row": empty_slot_row(self.bare_slot)})
        if kind == "pick":
            return self.AnalyzeResult((*self.center, 1, 1), hud)
        if completed_data(argv.task_detail.nodes, "Hand.Pick") != hud:
            return None
        if kind == "empty":
            return self.AnalyzeResult(hit, {"status": "empty", "name": None, "id": None,
                                            "baseId": None, "candidateIds": []})
        if kind == "closed":
            result = completed_data(argv.task_detail.nodes, "Hand.ReadDetails")
            if result is not None:
                return self.AnalyzeResult(hit, result)
        return None


def read_hand(tasker: Tasker, reader: Reader, indices: list[int] | None = None, *,
              skip_bare: bool = False, known_summons: tuple[int, ...] = ()) -> dict:
    """Return hand slots from one preparation round and restore its anchor.

    skip_bare: clear slots are recognized on one settled, collapsed-shop frame, including an entirely empty bench.
    """
    centers = reader.slots["hand"]["centersByView"]["normal"]
    capacity = len(centers)
    selected = list(range(capacity)) if indices is None else indices
    bare = []
    if not selected or any(type(slot) is not int or not 0 <= slot < capacity for slot in selected):
        raise ValueError("Expected valid zero-based screen hand slots")
    if len(set(selected)) != len(selected):
        raise ValueError("Hand slots must be unique")

    anchor = None
    observations = []
    recognition = HandRecognition(reader)
    check_slot = skip_bare
    with task_recognition(tasker, "ArkHand", recognition):
        if skip_bare and len(selected) > 1:
            job = run_task(tasker, "Hand.ScanBare")
            scan = completed_data(job.nodes, "Hand.BareSlots")
            if job.succeeded and scan is not None:
                check_slot = False
                anchor = scan["hud"]
                clear = set(scan["empty"]).difference(known_summons)
                bare = [slot for slot in selected if slot in clear]
                selected = [slot for slot in selected if slot not in bare]
        def inspect_slot(screen_tasks, position, slot):
            nonlocal anchor
            recognition.center, recognition.anchor = centers[slot], anchor
            recognition.bare_slot = slot if check_slot and slot not in known_summons else None
            job = run_task(screen_tasks, "Hand.InspectNext" if position else "Hand.Inspect")
            nodes = job.nodes
            if job.finished("Hand.BareSlot") and (clear := completed_data(nodes, "Hand.BareSlot")):
                anchor = clear["hud"]
                observations.append(clear["row"])
                return
            result = completed_data(nodes, "Hand.Empty", "Hand.Closed")
            anchor = completed_data(nodes, "Hand.Pick")
            if not job.succeeded or result is None or anchor is None:
                raise RuntimeError(f"Hand slot {slot} or return to preparation could not be verified")
            observations.append({"screenSlot": slot, **result})
        run_sequence(tasker, [partial(inspect_slot, position=position, slot=slot)
                              for position, slot in enumerate(selected)], name="Hand.InspectSequence")
    observations.extend(empty_slot_row(slot) for slot in bare)
    observations.sort(key=lambda row: row["screenSlot"])
    return {**anchor, "slots": observations}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hand-slot", type=int, action="append", dest="indices")
    add_session_args(parser, catalog=CATALOG)
    args = parser.parse_args()
    try:
        screen_session = session(args.adb, args.address, args.ocr_resource, catalog=args.catalog)
        tasker, reader = screen_session.tasker, screen_session.reader
        result = read_hand(tasker, reader, args.indices)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
