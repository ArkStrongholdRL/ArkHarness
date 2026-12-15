"""Verify hand-slot occupants through the MaaFramework preparation pipeline."""

import argparse
import json
from functools import partial
from pathlib import Path

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from .capture import add_session_args, session
from .live_bridge import dispatch
from .native import Frame, completed_data
from .session import run as run_task, run_sequence, task_recognition
from .read import CATALOG, Reader, chess_identity, clean, screen_integer
from .recognition.slot_scan import empty_slot_row, empty_slots
from .board.field import FIELD_CONFIDENCE, confident_operator, recognizer


def bench_matches(reader, image, saved):
    """Confirm the checkpoint on one RGB frame. The classifier alone cannot resolve variants."""
    if saved is None:
        return []
    model = recognizer()
    if not getattr(model, "hand", None) or not hasattr(model, "recognize_bench"):
        return []
    matches = []
    for row in model.recognize_bench(image[:, :, ::-1], include_empty=True):
        slot = row["slot"]
        if row["p_empty"] >= FIELD_CONFIDENCE and slot not in saved:
            matches.append(empty_slot_row(slot))
        elif confident_operator(row):
            name = clean(row["operator"])
            ids = [key for kind, key, _ in reader.shop_names.get(name, ()) if kind == "chess"]
            if saved.get(slot) in ids:
                matches.append(dict(screenSlot=slot, status="occupied", name=name, id=None,
                                    candidateIds=ids, confidence=row["confidence"], source="bench"))
    return matches


class HandRecognition(CustomRecognition):
    def __init__(self, reader: Reader):
        super().__init__()
        self.reader = reader
        self.center = None
        self.anchor = None
        self.bare_slot = None
        self.saved_hand = None
        self.centers = reader.slots["hand"]["centersByView"]["normal"]

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        kind = json.loads(argv.custom_recognition_param)
        if kind == "bareSlot":
            if self.bare_slot is None or not empty_slots(argv.image, "hand", self.centers, [self.bare_slot]):
                return None
        frame = Frame(context, argv.image)
        if frame.scene() != "preparation" or not frame.hit("Rest.Text") or frame.hit("Shop.Expanded"):
            return None
        board_details = frame.hit("Withdraw.Icon")
        hand_details = frame.hit("HandSale.Button") or frame.hit("Screen.OperatorDetails")
        token = None
        if not board_details and not hand_details and kind in {"read", "empty", "token"}:
            candidate = chess_identity(self.reader, frame)
            if candidate.get("kind") == "token":
                token = candidate
        details = board_details or hand_details or token is not None
        hit = (0, 0, 1, 1)
        if kind == "token":
            return hit if token is not None else None
        if kind == "read":
            if board_details or (not hand_details and token is None):
                return None
            return self.AnalyzeResult(hit, {"status": "occupied", **(token or chess_identity(self.reader, frame))})
        if details:
            return None
        if kind == "empty":
            return self.AnalyzeResult(hit, {"status": "empty", "name": None, "id": None,
                                            "baseId": None, "candidateIds": []})
        hud = {
            "round": screen_integer(frame, "Round.Number", r"回合([0-9]+)"),
            "funds": screen_integer(frame, "Screen.Funds"),
            "remaining": screen_integer(frame, "Screen.DeployCollapsed"),
            "stageId": self.reader.stage_hint or frame.stage_id(),
        }
        if None in hud.values() or (self.anchor is not None and self.anchor != hud):
            return None
        if kind == "bare":
            return self.AnalyzeResult(hit, {"hud": hud, "empty": empty_slots(argv.image, "hand", self.centers),
                                           "bench": bench_matches(self.reader, argv.image, self.saved_hand)})
        if kind == "bareSlot":
            return self.AnalyzeResult(hit, {"hud": hud, "row": empty_slot_row(self.bare_slot)})
        if kind == "pick":
            return self.AnalyzeResult((*self.center, 1, 1), hud)
        return None


class HandSlotUnread(RuntimeError):
    pass


class HandRead:
    def __init__(self, tasker, reader, selected, skip_bare, summons):
        self.tasker, self.selected, self.summons = tasker, selected, summons
        self.recognition = HandRecognition(reader)
        self.facts = dict(skipBare=skip_bare, multiple=len(selected) > 1, slots=True)
        self.anchor = None
        self.observations = []

    def io_bare(self):
        job = run_task(self.tasker, "Hand.ScanBare")
        scan = completed_data(job.nodes, "Hand.BareSlots")
        if not job.succeeded or scan is None:
            raise HandSlotUnread("Hand row entry unavailable")
        self.anchor = scan["hud"]
        clear = set(scan["empty"]).difference(self.summons)
        known = {slot: empty_slot_row(slot) for slot in clear}
        for row in scan.get("bench", ()):
            slot = row["screenSlot"]
            if slot not in self.summons:
                known[slot] = row
        self.observations.extend(known[slot] for slot in self.selected if slot in known)
        self.selected = [slot for slot in self.selected if slot not in known]
        self.facts.update(slots=bool(self.selected))

    def io_slots(self, check_slot):
        recognition = self.recognition
        centers = recognition.reader.slots["hand"]["centersByView"]["normal"]

        def inspect_slot(screen_tasks, slot):
            recognition.center, recognition.anchor = centers[slot], self.anchor
            recognition.bare_slot = slot if check_slot and slot not in self.summons else None
            job = run_task(screen_tasks, "Hand.Inspect")
            nodes = job.nodes
            if job.finished("Hand.BareSlot") and (clear := completed_data(nodes, "Hand.BareSlot")):
                self.anchor = clear["hud"]
                self.observations.append(clear["row"])
                return
            result = completed_data(nodes, "Hand.Empty", "Hand.ReadDetails")
            self.anchor = completed_data(nodes, "Hand.Pick")
            if not job.succeeded or result is None or self.anchor is None:
                raise HandSlotUnread(f"Hand slot {slot} could not be read")
            self.observations.append({"screenSlot": slot, **result})

        run_sequence(self.tasker, [partial(inspect_slot, slot=slot) for slot in self.selected],
                     name="Hand.InspectSequence")


def read_hand(tasker: Tasker, reader: Reader, indices: list[int] | None = None, *,
              skip_bare: bool = False, known_summons: tuple[int, ...] = (),
              saved_hand: dict[int, str] | None = None) -> dict:
    """Return hand slots from one preparation round and restore its anchor.

    skip_bare: clear slots are recognized on one settled, collapsed-shop frame, including an entirely empty bench.
    """
    centers = reader.slots["hand"]["centersByView"]["normal"]
    capacity = len(centers)
    selected = list(range(capacity)) if indices is None else indices
    if not selected or any(type(slot) is not int or not 0 <= slot < capacity for slot in selected):
        raise ValueError("Expected valid zero-based screen hand slots")
    if len(set(selected)) != len(selected):
        raise ValueError("Hand slots must be unique")

    request = HandRead(tasker, reader, selected, skip_bare, known_summons)
    request.recognition.saved_hand = saved_hand
    with task_recognition(tasker, "ArkHand", request.recognition):
        dispatch(request, "Bench.Read", request.facts)
    return {**request.anchor, "slots": sorted(request.observations, key=lambda row: row["screenSlot"])}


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
