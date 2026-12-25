"""Inspect items in equipment slots through MaaFramework without using them."""

import importlib.util
import json
from functools import lru_cache, partial

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from .live_bridge import dispatch
from .native import Frame, completed_data
from .read import ROOT, Reader, catalog_identity, screen_integer
from .session import run as run_task, run_sequence, task_recognition
from .shop import set_shop_open
from .recognition.slot_scan import empty_slot_row, empty_slots


@lru_cache(maxsize=1)
def equipment_recognizer():
    folder = ROOT / "integrations" / "field-recognition"
    source, weights, meta = (folder / name for name in ("equip_infer.py", "item_model.onnx", "item_meta.json"))
    if not all(path.is_file() for path in (source, weights, meta)):
        return None
    spec = importlib.util.spec_from_file_location("equip_infer", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.EquipmentRecognizer(str(weights), str(meta))


ICON_CONFIDENCE = 0.9
GRADE_CONFIDENCE = 0.8


def gold_light(image, center) -> bool:
    """A golden copy lights the space above its icon. Warm terrain alone cannot prove a promotion."""
    x, y = center
    blue, green, red = image[y - 49:y - 27, x - 27:x + 27].astype("int16").transpose(2, 0, 1)
    warm = (red > 160) & (red > green) & (green > 1.22 * blue) & (red - blue > 45)
    return warm.mean() >= 0.05


def rack_shift(frame: Frame) -> int:
    return -229 if frame.hit("Screen.BossRight") else 41 if frame.hit("Screen.BossLeft") else 0


def scan_rack(image, centers) -> tuple[list[int], dict[int, set[str]], dict[int, bool]]:
    """Clearly empty slots; for confident icons the item IDs that wear them, and whether the copy is golden."""
    model = equipment_recognizer()
    if model is None:
        return empty_slots(image, "rack", centers), {}, {}
    rows = model.recognize(image[:, :, ::-1], centers=centers)
    # Partially covered ID badges have scored up to 0.986 empty on PC.
    empty = [row["slot"] for row in rows if not row["occupied"] and row["p_empty"] >= 0.995]
    icons = {row["slot"]: {item["id"] for item in row["candidates"]} for row in rows
             if row["occupied"] and row["confidence"] >= ICON_CONFIDENCE}
    # Without item_gold.onnx the recognizer reports no confidence, and no slot gets an answer.
    gold = {}
    for row in rows:
        slot = row["slot"]
        if slot not in icons or row.get("gold_confidence") is None:
            continue
        if not gold_light(image, centers[slot]):
            gold[slot] = False
        elif row["gold_confidence"] >= GRADE_CONFIDENCE:
            gold[slot] = row["gold"]
    return empty, icons, gold


def ledger_items(expected: list, icons: dict[int, set[str]], selected: list[int]) -> dict[int, str]:
    """Slots whose icon agrees with an item the ledger already holds in a selected slot.

    Reserve observed copies before using the ledger to resolve ambiguous icons.
    """
    held = {slot: expected[slot] for slot in selected if slot < len(expected) and expected[slot]}
    found = {slot: next(iter(icons[slot])) for slot in selected if len(icons.get(slot, ())) == 1}
    spare = list(held.values())
    for item in found.values():
        if item in spare:
            spare.remove(item)
    for slot, item in held.items():
        if slot not in found and item in spare and item in icons.get(slot, ()):
            found[slot] = item
            spare.remove(item)
    for slot in selected:
        matches = set(spare).intersection(icons.get(slot, ()))
        if slot not in found and len(matches) == 1:
            item = matches.pop()
            spare.remove(item)
            found[slot] = item
    return found


def rack_identities(reader: Reader, scan: dict, selected: list[int]) -> dict[int, str]:
    """Resolve the observed grade before matching either a stationary or a moved item."""
    normal = reader.shop_catalog["item"]
    icons = {int(slot): set(ids) for slot, ids in scan.get("icons", {}).items()}
    for slot, golden in scan.get("gold", {}).items():
        slot = int(slot)
        # A gift can consume another copy or refill from overflow outside the visible row.
        # Its observed grade is independent of what the previous inventory could explain.
        if len(icons[slot]) > 1:
            icons[slot] = {key for key in icons[slot] if (key not in normal) == golden}
    return ledger_items(getattr(reader, "ledger_rack", None) or [], icons, selected)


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
        self.sample = None
        self.centers = reader.slots["equipment"]["centersByView"]["shopExpanded"]

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        kind = json.loads(argv.custom_recognition_param)
        dx = 0
        if isinstance(kind, dict):
            kind, dx = kind["kind"], kind.get("dx", 0)
        frame = Frame(context, argv.image)
        hit = (0, 0, 1, 1)
        if kind == "name":
            identity = catalog_identity(self.reader, frame, "EquipmentRead.Name", "item")
            return self.AnalyzeResult(hit, {"status": "occupied", **identity})
        if hud_status(frame) != self.expected_hud or frame.hit("Equip.DragHint"):
            return None
        if kind == "bare":
            if not frame.hit("Shop.Expanded") or frame.hit("Shop.DismissibleDetails"):
                return None
            centers = [[x + dx, y] for x, y in self.centers]
            empty, icons, gold = scan_rack(argv.image, centers)
            if samples := getattr(self.reader, "rack_samples", None):
                self.sample = samples.capture(frame, *self.expected_hud, "scan")
            return self.AnalyzeResult(hit, {"empty": empty, "overflow": not empty and frame.hit("EquipmentRead.Overflow"),
                                            "icons": {str(slot): sorted(ids) for slot, ids in icons.items()},
                                            "gold": {str(slot): value for slot, value in gold.items()}})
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
        self.overflow = None
        self.facts = dict(expanded=hud is not None, restore=False, skipBare=skip_bare, slots=True)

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
        scan = completed_data(job.nodes, "EquipmentRead.BareSlots", "EquipmentRead.BareSlotsRight",
                              "EquipmentRead.BareSlotsLeft")
        if not job.succeeded or scan is None:
            raise RuntimeError("Equipment rack entry unavailable")
        bare = set(self.selected).intersection(scan["empty"])
        self.overflow = scan["overflow"]
        self.sample = recognition.sample
        self.observations.extend(dict(empty_slot_row(slot), source="rack_occupancy") for slot in bare)
        # An empty source can still explain an icon at a different slot.
        known = rack_identities(self.reader, scan, self.selected)
        self.selected = [slot for slot in self.selected if slot not in bare]
        for slot, item in known.items():
            if row := self.item_row(slot, item):
                self.observations.append(row)
                self.selected.remove(slot)
        self.facts.update(slots=bool(self.selected))

    def item_row(self, slot: int, item: str) -> dict | None:
        for name, entries in self.reader.shop_names.items():
            for kind, key, data in entries:
                if kind == "item" and key == item:
                    return {"screenSlot": slot, "status": "occupied", "name": name, "id": item,
                            "baseId": data.get("baseId") or item, "candidateIds": [item], "source": "ledger_icon"}
        return None

    def io_slots(self):
        rack = self.reader.slots["equipment"]
        centers = rack["centersByView"]["shopExpanded"]
        dx, dy = rack["liftOffset"]
        recognition = EquipmentReadRecognition(self.reader, self.hud)

        def inspect_slot(screen_tasks, slot):
            x, y = centers[slot]
            job = run_task(screen_tasks, "EquipmentRead.ScanSlot", {
                "EquipmentRead.Pick": {"target": [x, y]},
                "EquipmentRead.Lift": {"target": [x + dx, y + dy]},
                "EquipmentRead.PickRight": {"target": [x, y]},
                "EquipmentRead.LiftRight": {"target": [x + dx, y + dy]},
                "EquipmentRead.PickLeft": {"target": [x, y]},
                "EquipmentRead.LiftLeft": {"target": [x + dx, y + dy]},
            })
            result = completed_data(job.nodes, "EquipmentRead.Held", "EquipmentRead.Empty")
            if not job.finished("EquipmentRead.Release") or result is None:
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
    return {"round": current_round, "funds": funds, "slots": observations, "overflow": request.overflow}
