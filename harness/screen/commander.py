"""Inspect or operate the opening commander page through MaaFramework."""

import argparse
import json
import re
from base64 import b64decode, b64encode
from collections.abc import Collection
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker
from PIL import Image, ImageDraw

from .capture import OCR_RESOURCE, add_session_args, session
from .native import MIN_NAME_SCORE, Frame, completed_data
from .recognition.names import match_name
from .session import run as run_task, task_recognition
from .read import CATALOG, ROOT, clean, index_names, read_json
from .device.hud import load_slots


ENTRIES = {
    "observe": ("Commander.Observe", "Commander.ReadPage"),
    "preview": ("Commander.Preview", "Commander.PreviewOpened"),
    "confirm": ("Commander.Confirm", "Commander.ConfirmExpected"),
}
PORTRAIT_RADIUS = 40
PORTRAIT_BADGE_SIZE = 30
# The grid click point and the portrait crop center can differ by about 30 px.
# Keep the tolerance below half the spacing of neighboring cards.
PORTRAIT_SEARCH = 40
GRID_PITCH = 140


def scroll_thumb(image, detail, thumb_x=(1219, 955)):
    x = thumb_x[1] if detail else thumb_x[0]
    strip = image[96:701, x - 1:x + 2]
    bright = (strip.min(axis=(1, 2)) > 115) & (np.ptp(strip, axis=(1, 2)) < 35)
    edges = np.flatnonzero(np.diff(np.r_[False, bright, False]))
    runs = [(int(lo) + 96, int(hi) + 96) for lo, hi in zip(edges[::2], edges[1::2]) if hi - lo >= 35]
    return (x, *runs[0]) if len(runs) == 1 else None


def visible_grid_rows(image, columns):
    # The card borders repeat every 140 px even when the heading scrolls out of the viewport.
    strips = np.stack([image[:, x - 44:x + 45] for x in columns])
    border = ((strips.min(axis=3) > 36) & (np.ptp(strips, axis=3) < 14)).mean(axis=(0, 2))

    def score(y):
        return (border[y - 64:y - 59].max() + border[y + 59:y + 64].max()
                - 0.4 * (border[y - 53:y - 48].mean() + border[y + 48:y + 53].mean()))

    phases = [(np.mean([score(y) for y in range(156, 645) if y % GRID_PITCH == phase]), phase)
              for phase in range(GRID_PITCH)]
    confidence, phase = max(phases)
    return [y for y in range(136, 669) if y % GRID_PITCH == phase] if confidence >= 1.0 else []


class CommanderRecognition(CustomRecognition):
    def __init__(self, layouts: dict, slot: tuple[int, int] | None = None, *,
                 templates: dict[str, str] | None = None, capture_portrait: bool = False,
                 names: Collection[str] = (), multiplayer: bool = False):
        super().__init__()
        self.layouts = layouts
        self.slot = slot
        self.templates = templates or {}
        self.ordered = tuple(self.templates)
        self.capture_portrait = capture_portrait
        self.names = names
        self.multiplayer = multiplayer

    def grid(self, frame: Frame, has_confirm: bool) -> dict | None:
        detail = frame.hit("Commander.GridWithDetail")
        plain = frame.hit("Commander.GridPlain")
        if plain != detail:
            return self.layouts["gridWithDetail" if detail else "gridPlain"]
        for detail in (has_confirm, not has_confirm):
            if self.thumb(frame.image, detail):
                layout = self.layouts["gridWithDetail" if detail else "gridPlain"]
                rows = visible_grid_rows(frame.image, layout["columns"])
                if rows:
                    return {"columns": layout["columns"], "rows": rows}
        return None

    def portrait(self) -> dict:
        return self.layouts.get("portrait") or {"radius": PORTRAIT_RADIUS, "search": PORTRAIT_SEARCH,
                                                "badge": PORTRAIT_BADGE_SIZE, "thumbX": [1219, 955]}

    def thumb(self, image, detail):
        return scroll_thumb(image, detail, self.portrait()["thumbX"])

    def template_centers(self, frame: Frame, has_confirm: bool) -> dict:
        columns = self.layouts["gridWithDetail" if has_confirm else "gridPlain"]["columns"]
        search = self.portrait()["search"]
        padding = self.portrait()["radius"] + search
        left = columns[0] - padding
        right = min(1280, columns[-1] + padding)
        roi = [left, 94, right - left, 626]
        matched = {}
        for name, template in self.templates.items():
            result = frame.node("Commander.Portrait", template=template, roi=roi)
            hits = set()
            for match in result.filtered_results if result is not None else ():
                x, y, w, h = match.box
                center = x + w // 2, y + h // 2
                if any(abs(cx - center[0]) <= search for cx in columns):
                    cx, cy = center
                    bottom = min(720, cy + 73)
                    top = cy + 26
                    if self.multiplayer and top < bottom and frame.hit(
                            "Commander.Taken", roi=[max(0, cx - 59), top, 118, bottom - top]):
                        continue
                    hits.add(center)
            if len(hits) == 1:
                matched[name] = hits.pop()
        return matched

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        if kind == "thumb":
            thumb = self.thumb(argv.image, False) or self.thumb(argv.image, True)
            if not thumb or thumb[2] >= 687:
                return None
            x, top, bottom = thumb
            return (x, (top + bottom) // 2, 1, 1)
        has_confirm = frame.hit("Commander.ConfirmText")
        if kind == "card":
            hits = self.template_centers(frame, has_confirm)
            selected = next((key for key in self.ordered if key in hits), None)
            if not selected:
                return None
            x, y = hits[selected]
            return self.AnalyzeResult((x, y, 1, 1), {"commander": selected, "center": [x, y]})
        observed = clean(frame.text("Commander.SelectedName", min_score=MIN_NAME_SCORE)) if has_confirm else ""
        name = match_name(observed, self.names) if self.names else observed
        if kind == "current":
            if name != observed or name not in self.ordered:
                return None
            if self.multiplayer and name != self.ordered[0]:
                return None
            return self.AnalyzeResult((0, 0, 1, 1), {"commander": name})
        if kind == "snapshot":
            result = {"snapshot": {"screen": "strategySelection", "commander": name or None,
                                   "canConfirm": bool(has_confirm and name)}}
            if name and name == observed:
                result["exactName"] = name
            if self.templates:
                result["templateCenters"] = self.template_centers(frame, has_confirm)
            elif grid := self.grid(frame, has_confirm):
                result["visibleRows"] = len(grid["rows"])
            result["scrollThumb"] = self.thumb(argv.image, has_confirm) or self.thumb(argv.image, not has_confirm)
            return self.AnalyzeResult((0, 0, 1, 1), result)
        if self.slot is None:
            return None
        row, col = self.slot
        if kind == "slot":
            grid = self.grid(frame, has_confirm)
            if grid is None or not (1 <= row <= len(grid["rows"]) and 1 <= col <= len(grid["columns"])):
                return None
            x, y = grid["columns"][col - 1], grid["rows"][row - 1]
            picked = {}
            if self.capture_portrait:
                radius = PORTRAIT_RADIUS
                portrait = argv.image[y - radius:y + radius, x - radius:x + radius, ::-1]
                with BytesIO() as png:
                    Image.fromarray(portrait).save(png, format="PNG")
                    picked["portrait"] = b64encode(png.getvalue()).decode("ascii")
            return self.AnalyzeResult((x, y, 1, 1), picked)
        return None


def run(tasker: Tasker, action: str, layouts: dict, slot: tuple[int, int] | None = None,
        expected_name: str | None = None, *, names: Collection[str] = ()) -> dict:
    if action == "confirm" and not expected_name:
        raise ValueError("confirm requires the exact displayed commander name")
    if action == "preview" and slot is None:
        raise ValueError("preview requires a visible row and column")
    result = run_pipeline(tasker, action, CommanderRecognition(layouts, slot, names=names), expected_name)
    return result if action == "confirm" else result["snapshot"]


def run_pipeline(tasker: Tasker, action: str, recognition: CommanderRecognition,
                 expected_name: str | None = None, *, quick_probe: bool = False) -> dict:
    entry, terminal = ENTRIES[action]
    override = {}
    if expected_name:
        override = {"Commander.ExpectedName": {"expected": "^" + re.escape(expected_name) + "$"}}
    if quick_probe:
        override["Commander.Preview"] = {"timeout": 1000}
        override["Commander.ClickSlot"] = {"pre_delay": 0, "timeout": 1200}
    with task_recognition(tasker, "ArkCommander", recognition):
        job = run_task(tasker, entry, override)
    nodes = job.nodes

    if not job.finished(terminal):
        if any(node.name == "Commander.ConfirmExpected" and node.action is not None for node in nodes):
            raise RuntimeError("Commander confirmation input failed")
        if any(node.name == "Commander.ClickSlot" and node.action is not None for node in nodes):
            raise RuntimeError("Slot was clicked once; the requested preview was not verified")
        raise RuntimeError("Commander page, slot, or expected name did not match; no input was sent")
    if action == "confirm":
        return {"commander": expected_name, "submitted": True}
    result = completed_data(nodes, terminal)
    if result is None:
        raise RuntimeError("Commander page was not read")
    if action == "preview":
        picked = completed_data(nodes, "Commander.ClickSlot")
        if picked is not None and "portrait" in picked:
            result["portrait"] = picked["portrait"]
    return result


def save_portrait(path: Path, portrait: str | None) -> bool:
    if portrait is None:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as directory:
            temp_path = Path(directory) / path.name
            temp_path.write_bytes(b64decode(portrait))
            temp_path.replace(path)
    except OSError:
        return False
    return True


def portrait_template(name: str) -> str:
    return f"commander/{sha256(name.encode()).hexdigest()}.png"


def available_portraits(names):
    return {name for name in names if (OCR_RESOURCE / "image" / portrait_template(name)).is_file()}


def load_masked_templates(tasker: Tasker, image_dir: Path, names: tuple[str, ...],
                          radius: int = PORTRAIT_RADIUS, badge: int = PORTRAIT_BADGE_SIZE) -> dict[str, str]:
    cache = image_dir / "commander-masked"
    templates = {}
    for name in names:
        source = image_dir / portrait_template(name)
        if not source.is_file():
            continue
        target = cache / f"commander-mask{badge}-r{radius}-{source.name}"
        if not target.is_file() or source.stat().st_mtime_ns > target.stat().st_mtime_ns:
            with Image.open(source) as original:
                size = 2 * radius
                if original.size != (2 * PORTRAIT_RADIUS, 2 * PORTRAIT_RADIUS):
                    continue
                masked = original.convert("RGB").resize((size, size), Image.Resampling.LANCZOS)
            ImageDraw.Draw(masked).rectangle((size - badge, 0, size - 1, badge - 1), fill=(0, 255, 0))
            cache.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=cache) as directory:
                pending = Path(directory) / target.name
                masked.save(pending)
                pending.replace(target)
        templates[name] = target.relative_to(image_dir).as_posix()
    if templates and not tasker.resource.post_image(image_dir).wait().succeeded:
        raise RuntimeError(f"Could not load masked commander templates from {image_dir}")
    return templates


def select(tasker: Tasker, layouts: dict, name: str, *,
           resource_path: Path = OCR_RESOURCE, fallback_names: tuple[str, ...] = (),
           catalog: Path = CATALOG, multiplayer: bool = False) -> dict:
    if not name:
        raise ValueError("select requires the exact displayed commander name")

    ordered = tuple(dict.fromkeys((name, *fallback_names)))
    portrait = layouts.get("portrait") or {}
    templates = load_masked_templates(tasker, resource_path / "image", ordered,
                                      portrait.get("radius", PORTRAIT_RADIUS), portrait.get("badge", PORTRAIT_BADGE_SIZE))
    names = index_names(read_json(catalog / "bands.json"))
    probe = CommanderRecognition(layouts, templates=templates, names=names, multiplayer=multiplayer)
    probe.ordered = ordered
    override = {"Commander.GridEntry": {"all_of": ["Multi.StrategyTurn"]}} if multiplayer else {}
    with task_recognition(tasker, "ArkCommander", probe):
        job = run_task(tasker, "Commander.Pick", override)
    choice = completed_data(job.nodes, "Commander.PickCurrent", "Commander.PickCard")
    if not job.finished("Commander.Submit") or not choice:
        raise RuntimeError(f"Cannot select commander {name} at {job.last}")
    scanned = []
    if "center" in choice:
        page = 1 + sum(node.name.startswith("Commander.Page") for node in job.nodes)
        scanned.append({"page": page, "center": choice["center"], "name": choice["commander"]})
    return {"commander": choice["commander"], "submitted": True, "scanned": scanned,
            "matchedBy": "template" if scanned else "currentPreview", "requested": name}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("observe", "preview", "confirm", "select"))
    parser.add_argument("--slot", nargs=2, type=int, metavar=("ROW", "COLUMN"))
    parser.add_argument("--name", help="Exact displayed commander name for select or confirm")
    add_session_args(parser)
    args = parser.parse_args()
    slot = tuple(args.slot) if args.slot else None
    if slot and any(value not in range(1, 5) for value in slot):
        parser.error("--slot uses visible rows and columns 1 through 4")
    if args.action == "preview" and slot is None:
        parser.error("preview requires --slot ROW COLUMN")
    name = clean(args.name) if args.name else None
    if args.action in {"select", "confirm"} and not name:
        parser.error(f"{args.action} requires --name")
    try:
        slots = load_slots()
        tasker = session(args.adb, args.address, args.ocr_resource).tasker
        layouts = slots["commander"]
        if args.action == "select":
            result = select(tasker, layouts, name, resource_path=args.ocr_resource)
        else:
            result = run(tasker, args.action, layouts, slot, name)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
