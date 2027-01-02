"""Verify hand-slot occupants through the MaaFramework preparation pipeline."""

import json
from functools import partial

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..planning.layout import MONSTR_PROSTHESIS
from .live_bridge import dispatch
from .native import Frame, completed_data
from .session import run as run_task, run_sequence, task_recognition
from .read import DetailReads, Reader, chess_identity, screen_integer
from .recognition.slot_scan import empty_slot_row, empty_slots
from .board.field import (CAMERA_VIEWS, FIELD_CONFIDENCE, ReviewHints, confident_identity, field_identity, recognizer,
                          reviewed_identity, template_review, token_identity)


def report_bench(reader, rows, view="normal"):
    """Hook: publish the occupied slots of a bench read to subscribers. Nothing is decided from it."""
    if report := getattr(reader, "report_recognition", None):
        centers = reader.slots["hand"]["centersByView"]
        report("recognition", source="hand", view=view,
               cells=[dict(row, points={name: centers[name][row["slot"]] for name in CAMERA_VIEWS if name in centers})
                      for row in rows if row["occupied"]])


EXPANDED_BENCH_LEFT_DX = 41


def expanded_bench_dx(field):
    """The left boss camera shifts the expanded bench right by half a tile."""
    return EXPANDED_BENCH_LEFT_DX if field == "bossLeft" else 0


def expanded_hand_center(slots, index, field):
    centers = slots["hand"]["centersByView"].get("shopExpanded")
    if not centers or centers[index] is None:
        return None
    x, y = centers[index]
    return x + expanded_bench_dx(field), y


def bench_rows(reader, image, view, *, field="normal"):
    """Share the immutable shop frame between roster checks and slot reads."""
    cached = getattr(reader, "bench_frame", None)
    # The expanded left-boss bench moves right by the same half tile as
    # the equipment rack. Align the model input without changing the HUD.
    dx = expanded_bench_dx(field) if view == "shopExpanded" else 0
    if view == "shopExpanded" and cached is not None and cached[0] is image and cached[2] == dx:
        return cached[1]
    model = recognizer()
    if model is None:
        return []
    reader.bench_image = image
    aligned = image
    if dx:
        aligned = image.copy()
        aligned[:, :-dx] = image[:, dx:]
        aligned[:, -dx:] = 0
    rows = model.recognize_bench(aligned[:, :, ::-1], include_empty=True, view=view)
    report_bench(reader, rows, view)
    if view == "shopExpanded":
        reader.bench_frame = image, rows, dx
    return rows


def bench_matches(reader, image, *, view="normal", reviewed=None, variants=None, field="normal"):
    """Read all visible slots, including new cards and newly empty slots."""
    matches = []
    rows = bench_rows(reader, image, view, field=field)
    if not rows:
        return matches
    centers = None
    if view == "normal" and isinstance(reviewed, ReviewHints):
        centers = reader.slots["hand"]["centersByView"][view]
    for row in rows:
        slot = row["slot"]
        if row["p_empty"] >= FIELD_CONFIDENCE:
            matches.append(empty_slot_row(slot))
        elif confident_identity(row):
            read = token_identity if row.get("summon") else field_identity
            if identity := read(reader, row, f"hand:{slot}"):
                matches.append(dict(screenSlot=slot, status="occupied", source="bench", **identity))
            elif identity := template_review(reader, row, reviewed, f"hand:{slot}", image, view,
                                             centers[slot] if centers else None):
                matches.append(dict(screenSlot=slot, status="occupied", **identity))
        elif identity := reviewed_identity(reader, row, reviewed, f"hand:{slot}", image, view,
                                           centers[slot] if centers else None):
            matches.append(dict(screenSlot=slot, status="occupied", **identity))
        elif variants is not None and 1 - row["p_empty"] >= FIELD_CONFIDENCE and row.get("top"):
            # Keep an uncertain top prediction separate until the detail panel supplies the name.
            hint = field_identity(reader, dict(row, operator=row["top"][0][0]), f"hand:{slot}")
            if hint:
                variants.append(dict(screenSlot=slot, **hint))
    return matches


def hand_centers(reader, view):
    if view == "normal":
        return reader.slots["hand"]["centersByView"]["normal"]
    count = len(reader.slots["hand"]["centersByView"]["normal"])
    return [expanded_hand_center(reader.slots, i, "normal") for i in range(count)]


def bare_hand(reader, image, hud, *, reviewed=None, view="normal"):
    variants = []
    bench = bench_matches(reader, image, view=view, reviewed=reviewed, variants=variants)
    # The colour check for bare slots is calibrated on the folded view only; the model also reports empty slots.
    empty = empty_slots(image, "hand", hand_centers(reader, view)) if view == "normal" else []
    return {"hud": hud, "empty": empty, "bench": bench, "variants": variants}


def resolve_hand_details(result, hint):
    if (hint and result.get("status") == "occupied" and not result.get("id")
            and result.get("name") == hint["name"] and hint["id"] in result.get("candidateIds", ())):
        return {**result, "id": hint["id"], "source": "details+bench"}
    return result


class HandRecognition(CustomRecognition):
    def __init__(self, reader: Reader, view: str = "normal"):
        super().__init__()
        self.view = view  # the camera the slot centres belong to
        self.reader = reader
        self.reviewed = None
        self.center = None
        self.vacant_candidate = None
        self.hint = None
        self.anchor = None
        self.details = DetailReads()

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        kind = json.loads(argv.custom_recognition_param)
        if kind == "needsNormalView":
            return (0, 0, 1, 1) if self.view == "normal" else None
        frame = Frame(context, argv.image)
        if kind == "vacant" and (self.vacant_candidate is None or not self.anchor):
            return None
        if kind == "summon":
            # The prosthesis has no detail panel and a different scale on the bench.
            x, y = self.center
            if not frame.hit("Hand.MonstrProsthesis", roi=[x - 36, y - 43, 72, 73]):
                # The folded-view template can miss the smaller sprite in the open shop.
                # Confirm the same target on this frame, never a nearby slot or a different summon.
                if self.view != "shopExpanded":
                    return None
                centers = hand_centers(self.reader, self.view)
                if not any(centers[row["slot"]] == self.center and row.get("summon_id") == MONSTR_PROSTHESIS
                           and row["confidence"] >= 0.97 and row["p_empty"] <= 0.01
                           for row in bench_rows(self.reader, argv.image, self.view)):
                    return None
        if frame.scene() != "preparation" or not frame.hit("Rest.Text"):
            return None
        expanded = self.view == "shopExpanded"
        # Opening details folds the shop by itself, and closing them brings it back.
        shop_open = frame.hit("Shop.Expanded")
        if shop_open and (not expanded or kind in {"read", "token"}):
            return None
        if expanded and not shop_open and kind not in {"read", "token", "repick"}:
            return None
        board_details = frame.hit("Withdraw.Icon")
        hand_details = frame.hit("HandSale.Button") or frame.hit("Screen.OperatorDetails")
        token = None
        if not board_details and not hand_details and kind in {"read", "token", "repick"}:
            candidate = chess_identity(self.reader, frame, token_panel=True)
            if candidate.get("kind") == "token":
                token = candidate
        details = board_details or hand_details or token is not None
        hit = (0, 0, 1, 1)
        if kind == "token":
            return hit if token is not None else None
        if kind == "read":
            if board_details or (not hand_details and token is None):
                return None
            result = {"status": "occupied", **(token or chess_identity(self.reader, frame))}
            exact = bool(resolve_hand_details(result, self.hint).get("id"))
            result = self.details.settle(tuple(self.center), result, exact)
            return self.AnalyzeResult(hit, result) if result else None
        if details:
            return None
        if kind == "repick":
            # A detail tap can be swallowed while the bench is animating.
            # Only reopen an occupied slot on the original, unobstructed board.
            if (not self.anchor or frame.hit("Scene.Obstruction")
                    or screen_integer(frame, "Round.Number", r"回合([0-9]+)") != self.anchor["round"]):
                return None
            if shop_open != expanded:
                return None
            centers = hand_centers(self.reader, self.view)
            for row in bench_rows(self.reader, argv.image, self.view):
                if centers[row["slot"]] == self.center and 1 - row["p_empty"] >= FIELD_CONFIDENCE:
                    return (*self.center, 1, 1)
            return None
        hud = {
            "round": screen_integer(frame, "Round.Number", r"回合([0-9]+)"),
            "funds": screen_integer(frame, "Screen.Funds"),
            "stageId": self.reader.stage_hint or frame.stage_id(),
        }
        if self.anchor is not None:
            hud["remaining"] = self.anchor["remaining"]
        else:
            deployment = {}
            self.reader.read_deployment(frame, deployment, hud["stageId"], shop_open, hud["round"])
            if deployment.get("deployCount") is None:
                return None
            hud["remaining"] = deployment["deployCap"] - deployment["deployCount"]
        if None in hud.values() or (self.anchor is not None and self.anchor != hud):
            return None
        if kind == "vacant":
            # A projected summon may no longer exist. Require agreement with
            # the bare scan on the same HUD before skipping its detail tap.
            if not frame.hit("Scene.Obstruction") and any(
                    row["slot"] == self.vacant_candidate and row["p_empty"] >= FIELD_CONFIDENCE
                    for row in bench_rows(self.reader, argv.image, self.view)):
                return self.AnalyzeResult(hit, hud)
            return None
        if kind == "bare":
            return self.AnalyzeResult(hit, bare_hand(self.reader, argv.image, hud, reviewed=self.reviewed, view=self.view))
        if kind == "summon":
            return self.AnalyzeResult(hit, hud)
        if kind == "pick":
            # Nested Maa tasks expose the parent history, not this slot's pick.
            self.anchor = hud
            return self.AnalyzeResult((*self.center, 1, 1), hud)
        return None


class HandSlotUnread(RuntimeError):
    pass


class HandRead:
    def __init__(self, tasker, reader, selected, skip_bare, summons, bare=None, view="normal"):
        self.tasker, self.selected, self.summons = tasker, selected, summons
        self.recognition = HandRecognition(reader, view)
        self.facts = dict(skipBare=skip_bare, slots=True, fieldHand=bare is not None)
        self.anchor = None
        self.observations = []
        self.variants = {}
        self.vacant_summons = set()
        self.bare = bare

    def io_bare(self):
        job = run_task(self.tasker, "Hand.ScanBare")
        scan = completed_data(job.nodes, "Hand.BareSlots")
        if not job.succeeded or scan is None:
            raise HandSlotUnread("Hand row entry unavailable")
        self.consume_hand(scan)

    def io_field_hand(self):
        self.consume_hand(self.bare)

    def consume_hand(self, scan):
        self.anchor = scan["hud"]
        self.variants = {row["screenSlot"]: row for row in scan.get("variants", ())}
        clear = set(scan["empty"]).difference(self.summons)
        known = {slot: empty_slot_row(slot) for slot in clear}
        for row in scan.get("bench", ()):
            slot = row["screenSlot"]
            if slot not in self.summons or row.get("kind") == "token":
                known[slot] = row
            elif row["status"] == "empty":
                self.vacant_summons.add(slot)
        self.observations.extend(known[slot] for slot in self.selected if slot in known)
        self.selected = [slot for slot in self.selected if slot not in known]
        self.facts.update(slots=bool(self.selected))

    def io_slots(self):
        recognition = self.recognition
        centers = hand_centers(recognition.reader, recognition.view)

        def inspect_slot(screen_tasks, slot):
            recognition.center, recognition.anchor = centers[slot], self.anchor
            recognition.vacant_candidate = slot if slot in self.vacant_summons else None
            recognition.hint = self.variants.get(slot)
            job = run_task(screen_tasks, "Hand.Inspect")
            nodes = job.nodes
            self.anchor = completed_data(nodes, "Hand.Pick", "Hand.ReadSummon", "Hand.VacantSummon")
            if job.last == "Hand.VacantSummon":
                result = empty_slot_row(slot)
            elif job.last == "Hand.ReadSummon":
                token = MONSTR_PROSTHESIS
                result = dict(status="occupied", kind="token", name="重构体", id=token, baseId=token, candidateIds=[token])
            else:
                result = completed_data(nodes, "Hand.ReadDetails")
            if not job.succeeded or result is None or self.anchor is None:
                raise HandSlotUnread(f"Hand slot {slot} could not be read")
            result = resolve_hand_details(result, self.variants.get(slot))
            source = "bench" if job.last in ("Hand.ReadSummon", "Hand.VacantSummon") else "details"
            self.observations.append({"screenSlot": slot, "source": source, **result})

        run_sequence(self.tasker, [partial(inspect_slot, slot=slot) for slot in self.selected],
                     name="Hand.InspectSequence")


def read_hand(tasker: Tasker, reader: Reader, indices: list[int] | None = None, *,
              skip_bare: bool = False, known_summons: tuple[int, ...] = (),
              bare: dict | None = None, reviewed: ReviewHints | dict[str, str] | None = None,
              view: str = "normal") -> dict:
    """Return hand slots from one preparation round and restore its anchor.

    skip_bare: clear slots are recognized on one settled frame, including an entirely empty bench.
    """
    centers = reader.slots["hand"]["centersByView"]["normal"]
    capacity = len(centers)
    selected = list(range(capacity)) if indices is None else indices
    if not selected or any(type(slot) is not int or not 0 <= slot < capacity for slot in selected):
        raise ValueError("Expected valid zero-based screen hand slots")
    if len(set(selected)) != len(selected):
        raise ValueError("Hand slots must be unique")

    request = HandRead(tasker, reader, selected, skip_bare, known_summons, bare, view)
    request.recognition.reviewed = reviewed
    with task_recognition(tasker, "ArkHand", request.recognition):
        dispatch(request, "Bench.Read", request.facts)
    return {**request.anchor, "slots": sorted(request.observations, key=lambda row: row["screenSlot"])}
