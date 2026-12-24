"""Inspect items in equipment slots through MaaFramework without using them."""

import importlib.util
import json
from functools import lru_cache, partial

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..core.errors import HoldingsFundsChanged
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


def empty_rack_slots(image, centers):
    """Only skip clear empty slots. Never infer an equipment ID from an icon."""
    model = equipment_recognizer()
    if model is None:
        return empty_slots(image, "rack", centers)
    rows = model.recognize(image[:, :, ::-1], centers=centers)
    # Partially covered ID badges have scored up to 0.986 empty on PC.
    return [row["slot"] for row in rows if not row["occupied"] and row["p_empty"] >= 0.995]


def hud_status(frame: Frame) -> tuple[int, int] | None:
    """Round and funds on the expanded preparation HUD. The rack does not depend on the shop level (whose heading OCR is unstable)."""
    if not frame.hit("Rest.Text"):
        return None
    if not frame.hit("Shop.RefreshLabel") and len(frame.rows("Shop.RefreshText")) != 1:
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
        dx, occupancy = 0, True
        if isinstance(kind, dict):
            # The Pipeline branch states the camera shift and whether the occupancy model may skip slots.
            kind, dx, occupancy = kind["kind"], kind.get("dx", 0), kind.get("occupancy", True)
        if kind == "bareSlot" and self.bare_slot is None:
            return None
        frame = Frame(context, argv.image)
        hit = (0, 0, 1, 1)
        if kind == "name":
            identity = catalog_identity(self.reader, frame, "EquipmentRead.Name", "item")
            return self.AnalyzeResult(hit, {"status": "occupied", **identity})
        hud = hud_status(frame)
        if kind == "fundsChanged":
            if (hud and hud[0] == self.expected_hud[0] and hud[1] != self.expected_hud[1]
                    and not frame.hit("Equip.DragHint") and not frame.hit("Shop.DismissibleDetails")):
                return hit
            return None
        if hud != self.expected_hud or frame.hit("Equip.DragHint"):
            return None
        if kind in {"bare", "bareSlot"}:
            if not frame.hit("Shop.Expanded") or frame.hit("Shop.DismissibleDetails"):
                return None
            empty = empty_rack_slots(argv.image, [[x + dx, y] for x, y in self.centers]) if occupancy else []
            if kind == "bare":
                if samples := getattr(self.reader, "rack_samples", None):
                    self.sample = samples.capture(frame, *self.expected_hud, "scan")
                return self.AnalyzeResult(hit, {"empty": empty})
            if self.bare_slot not in empty:
                return None
            return self.AnalyzeResult(hit, dict(empty_slot_row(self.bare_slot), source="rack_occupancy"))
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
        if job.finished("EquipmentRead.FundsChanged"):
            raise HoldingsFundsChanged("Funds changed during equipment scan")
        scan = completed_data(job.nodes, "EquipmentRead.BareSlots", "EquipmentRead.BareSlotsRight",
                              "EquipmentRead.BareSlotsLeft")
        if not job.succeeded or scan is None:
            raise RuntimeError("Equipment rack entry unavailable")
        bare = set(self.selected).intersection(scan["empty"])
        self.sample = recognition.sample
        self.observations.extend(dict(empty_slot_row(slot), source="rack_occupancy") for slot in bare)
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
                "EquipmentRead.PickRight": {"target": [x, y]},
                "EquipmentRead.LiftRight": {"target": [x + dx, y + dy]},
                "EquipmentRead.PickLeft": {"target": [x, y]},
                "EquipmentRead.LiftLeft": {"target": [x + dx, y + dy]},
            })
            if job.finished("EquipmentRead.FundsChanged"):
                raise HoldingsFundsChanged("Funds changed during equipment scan")
            result = completed_data(job.nodes, "EquipmentRead.BareSlot", "EquipmentRead.BareSlotRight",
                                    "EquipmentRead.BareSlotLeft", "EquipmentRead.Held", "EquipmentRead.Empty")
            if not job.finished("EquipmentRead.BareSlot", "EquipmentRead.BareSlotRight",
                                                 "EquipmentRead.BareSlotLeft", "EquipmentRead.Release") or result is None:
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
