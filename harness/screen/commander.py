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
from .names import match_name
from .session import run as run_task, task_recognition
from .read import CATALOG, ROOT, clean, index_names, read_json


ENTRIES = {
    "observe": ("Commander.Observe", "Commander.ReadPage"),
    "preview": ("Commander.Preview", "Commander.PreviewOpened"),
    "confirm": ("Commander.Confirm", "Lifecycle.Squad"),
    "confirmKnown": ("Commander.Confirm", "Lifecycle.Squad"),
    "selectTemplate": ("Commander.Preview", "Lifecycle.Squad"),
    "scroll": ("Commander.Scroll", "Commander.ReadPage"),
}
PORTRAIT_RADIUS = 40
PORTRAIT_BADGE_SIZE = 30
PORTRAIT_SEARCH = 20
GRID_PITCH = 140
MAX_GRID_PAGES = 9


def scroll_thumb(image, detail):
    x = 955 if detail else 1219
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
                 names: Collection[str] = (), skip_slot_name: bool = False):
        super().__init__()
        self.layouts = layouts
        self.slot = slot
        self.templates = templates or {}
        self.capture_portrait = capture_portrait
        self.names = names
        self.skip_slot_name = skip_slot_name

    def grid(self, frame: Frame, has_confirm: bool) -> dict | None:
        detail = frame.hit("Commander.GridWithDetail")
        plain = frame.hit("Commander.GridPlain")
        if plain != detail:
            return self.layouts["gridWithDetail" if detail else "gridPlain"]
        for detail in (has_confirm, not has_confirm):
            if scroll_thumb(frame.image, detail):
                layout = self.layouts["gridWithDetail" if detail else "gridPlain"]
                rows = visible_grid_rows(frame.image, layout["columns"])
                if rows:
                    return {"columns": layout["columns"], "rows": rows}
        return None

    def match_portraits(self, frame: Frame, grid: dict) -> dict:
        columns, rows = grid["columns"], grid["rows"]
        padding = PORTRAIT_RADIUS + PORTRAIT_SEARCH
        left, top = max(0, columns[0] - padding), max(0, rows[0] - padding)
        height, width = frame.image.shape[:2]
        roi = [left, top, min(width, columns[-1] + padding) - left, min(height, rows[-1] + padding) - top]
        matched = {}
        for name, template in self.templates.items():
            result = frame.node("Commander.Portrait", template=template, roi=roi)
            slots = set()
            for match in result.filtered_results if result is not None else ():
                x, y, w, h = match.box
                col = next((i for i, cx in enumerate(columns, 1) if abs(cx - x - w / 2) <= PORTRAIT_SEARCH), None)
                row = next((i for i, cy in enumerate(rows, 1) if abs(cy - y - h / 2) <= PORTRAIT_SEARCH), None)
                if row is not None and col is not None:
                    slots.add((row, col))
            if len(slots) == 1:
                matched[name] = slots.pop()
        return matched

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        has_confirm = frame.hit("Commander.ConfirmText")
        read_name = has_confirm and not (kind == "slot" and self.skip_slot_name)
        observed = clean(frame.text("Commander.SelectedName", min_score=MIN_NAME_SCORE)) if read_name else ""
        name = match_name(observed, self.names) if self.names else observed
        if kind == "snapshot":
            result = {"snapshot": {"screen": "strategySelection", "commander": name or None,
                                   "canConfirm": bool(has_confirm and name)}}
            if name and name == observed:
                result["exactName"] = name
            if grid := self.grid(frame, has_confirm):
                result["visibleRows"] = len(grid["rows"])
                if self.templates:
                    result["matchedSlots"] = self.match_portraits(frame, grid)
            result["scrollThumb"] = scroll_thumb(argv.image, has_confirm) or scroll_thumb(argv.image, not has_confirm)
            return self.AnalyzeResult((0, 0, 1, 1), result)
        if self.slot is None:
            return None
        row, col = self.slot
        if kind == "slot":
            grid = self.grid(frame, has_confirm)
            if grid is None or not (1 <= row <= len(grid["rows"]) and 1 <= col <= len(grid["columns"])):
                return None
            x, y = grid["columns"][col - 1], grid["rows"][row - 1]
            picked = {"previousName": name}
            if self.capture_portrait:
                radius = PORTRAIT_RADIUS
                portrait = argv.image[y - radius:y + radius, x - radius:x + radius, ::-1]
                with BytesIO() as png:
                    Image.fromarray(portrait).save(png, format="PNG")
                    picked["portrait"] = b64encode(png.getvalue()).decode("ascii")
            return self.AnalyzeResult((x, y, 1, 1), picked)
        if kind == "selection" and name:
            picked = completed_data(argv.task_detail.nodes, "Commander.ClickSlot")
            if picked is None:
                return None
            if name != picked["previousName"]:
                return (0, 0, 1, 1)
            layout = self.grid(frame, True)
            if not layout or row > len(layout["rows"]):
                return None
            x, y = layout["columns"][col - 1], layout["rows"][row - 1]
            if frame.hit("Commander.SelectedBadge", roi=[x - 45, y - 81, 90, 25]):
                return (0, 0, 1, 1)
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
                 expected_name: str | None = None, *, swipe: dict | None = None, quick_probe: bool = False) -> dict:
    entry, terminal = ENTRIES[action]
    override = {}
    if expected_name:
        override = {"Commander.ExpectedName": {"expected": "^" + re.escape(expected_name) + "$"}}
    if swipe is not None:
        override["Commander.SwipeList"] = swipe
    if quick_probe:
        override["Commander.Preview"] = {"timeout": 1000}
        override["Commander.ClickSlot"] = {"pre_delay": 0, "timeout": 1200}
    if action in {"confirmKnown", "selectTemplate"}:
        override["Commander.ConfirmExpected"] = {"all_of": ["Lifecycle.Strategy", "Commander.ConfirmText"]}
    if action == "selectTemplate":
        override["Commander.Preview"] = {"timeout": 6500}
        override["Commander.ClickSlot"] = {"next": ["Commander.ConfirmExpected"], "pre_delay": 0}
    with task_recognition(tasker, "ArkCommander", recognition):
        job = run_task(tasker, entry, override)
    nodes = job.nodes

    if not job.finished(terminal):
        if any(node.name == "Commander.ConfirmExpected" and node.action is not None for node in nodes):
            raise RuntimeError("Confirm was attempted once; the squad page was not verified")
        if any(node.name == "Commander.ClickSlot" and node.action is not None for node in nodes):
            raise RuntimeError("Slot was clicked once; the requested preview was not verified")
        if any(node.name == "Commander.SwipeList" and node.action is not None for node in nodes):
            raise RuntimeError("Commander list was scrolled; the selection page was not read")
        raise RuntimeError("Commander page, slot, or expected name did not match; no input was sent")
    if action in {"confirm", "confirmKnown", "selectTemplate"}:
        return {"commander": expected_name, "after": "squadSelection"}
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


def load_masked_templates(tasker: Tasker, image_dir: Path, names: tuple[str, ...]) -> dict[str, str]:
    cache = image_dir / "commander-masked"
    templates = {}
    for name in names:
        source = image_dir / portrait_template(name)
        if not source.is_file():
            continue
        target = cache / f"commander-mask{PORTRAIT_BADGE_SIZE}-{source.name}"
        if not target.is_file() or source.stat().st_mtime_ns > target.stat().st_mtime_ns:
            with Image.open(source) as original:
                size = 2 * PORTRAIT_RADIUS
                if original.size != (size, size):
                    continue
                masked = original.convert("RGB")
            ImageDraw.Draw(masked).rectangle(
                (size - PORTRAIT_BADGE_SIZE, 0, size - 1, PORTRAIT_BADGE_SIZE - 1), fill=(0, 255, 0))
            cache.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=cache) as directory:
                pending = Path(directory) / target.name
                masked.save(pending)
                pending.replace(target)
        templates[name] = target.name
    if templates and not tasker.resource.post_image(cache).wait().succeeded:
        raise RuntimeError(f"Could not load masked commander templates from {cache}")
    return templates


def scroll_page(tasker, recognition, observed, *, to_top=False):
    thumb = observed.get("scrollThumb")
    if not thumb:
        return observed
    x, top, bottom = thumb
    center = (top + bottom) // 2
    # Move by less than the thumb height so neighboring pages overlap.
    destination = 100 if to_top else min(698, center + (bottom - top) * 2 // 3)
    after = run_pipeline(tasker, "scroll", recognition, swipe={"begin": [x, center], "end": [x, destination]})
    if (new_thumb := after.get("scrollThumb")) and new_thumb[1] != top:
        return after
    # Some list skins display a scrollbar that does not handle touch.
    column = x - 160
    start, end = (218, 625) if to_top else (552, 350)
    return run_pipeline(tasker, "scroll", recognition,
                        swipe={"begin": [column, start], "end": [column, end], "duration": 620})


def select(tasker: Tasker, layouts: dict, name: str, *,
           resource_path: Path = OCR_RESOURCE, fallback_names: tuple[str, ...] = (), catalog: Path = CATALOG) -> dict:
    if not name:
        raise ValueError("select requires the exact displayed commander name")

    image_dir = resource_path / "image"
    ordered = tuple(dict.fromkeys((name, *fallback_names)))
    cached = load_masked_templates(tasker, image_dir, ordered)
    names = index_names(read_json(catalog / "bands.json"))
    probe = CommanderRecognition(layouts, templates=cached, names=names)
    observed = run_pipeline(tasker, "observe", probe)
    scanned = []
    captured = []
    current = observed.get("exactName")
    if current in ordered:
        return {**run_pipeline(tasker, "confirmKnown", probe, current), "scanned": scanned,
                "matchedBy": "currentPreview", "requested": name}
    for _ in range(MAX_GRID_PAGES):
        thumb = observed.get("scrollThumb")
        if not thumb or thumb[1] <= 125:
            break
        observed = scroll_page(tasker, probe, observed, to_top=True)
        if not observed.get("scrollThumb") or observed["scrollThumb"][1] >= thumb[1]:
            break

    seen_pages = set()
    for page in range(1, MAX_GRID_PAGES + 1):
        thumb = observed.get("scrollThumb")
        position = thumb[1] if thumb else None
        if position in seen_pages:
            break
        seen_pages.add(position)
        matched = observed.get("matchedSlots", {})
        for choice in ordered:
            if choice not in matched:
                continue
            slot = tuple(matched[choice])
            scanned.append({"page": page, "row": slot[0], "column": slot[1],
                            "name": choice})
            match = CommanderRecognition(layouts, slot, skip_slot_name=True)
            result = run_pipeline(tasker, "selectTemplate", match, choice)
            return {**result, "scanned": scanned, "matchedBy": "template", "requested": name}

        rows = observed.get("visibleRows", len(layouts["gridWithDetail"]["rows"]))
        for row in range(1, rows + 1):
            for column in range(1, len(layouts["gridWithDetail"]["columns"]) + 1):
                recognition = CommanderRecognition(layouts, (row, column), capture_portrait=True, names=names)
                try:
                    detail = run_pipeline(tasker, "preview", recognition, quick_probe=True)
                except RuntimeError:
                    continue
                actual = detail["snapshot"]["commander"]
                scanned.append({"page": page, "row": row, "column": column, "name": actual})
                if exact := detail.get("exactName"):
                    path = image_dir / portrait_template(exact)
                    if not path.is_file() and save_portrait(path, detail.get("portrait")):
                        captured.append(exact)
                if exact in ordered:
                    result = run_pipeline(tasker, "confirmKnown", recognition, actual)
                    return {**result, "scanned": scanned, "matchedBy": "grid", "requested": name,
                            "templatesCached": captured}
        observed = run_pipeline(tasker, "observe", probe)
        thumb = observed.get("scrollThumb")
        if not thumb or thumb[2] >= 687:
            break
        observed = scroll_page(tasker, probe, observed)
        if not observed.get("scrollThumb") or observed["scrollThumb"][1] <= thumb[1]:
            break
    raise RuntimeError(f"None of the requested commanders were found: {', '.join(ordered)}")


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
        slots = read_json(ROOT / "calib/slots.json")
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
