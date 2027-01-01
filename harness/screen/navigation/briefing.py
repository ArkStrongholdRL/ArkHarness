"""Inspect and confirm one of the two briefing bond groups through MaaFramework."""

import json
import logging

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ...core.modes import MODE_BY_LABEL
from ..recognition.names import match_name
from ..native import MIN_NAME_SCORE, Frame, completed_data
from ..session import run as run_task, task_recognition
from ..read import Reader, clean


GROUP_REGIONS = ([22, 130, 423, 447], [445, 130, 444, 447])
# The briefing layout is fixed: page title, enemy leader name, core bond names. Reading just these beats a full-screen OCR.
BRIEFING_TEXT_ROIS = ([400, 10, 320, 50], [915, 295, 345, 140], [15, 240, 875, 235])
LOG = logging.getLogger(__name__)


def read_roster_panel(frame: Frame, reader: Reader) -> dict:
    roster = read_multi_bonds(frame, reader, overlay=True, mode_id=reader.mode_id_hint)
    if roster is None:
        raise RuntimeError("The cooperative bond roster was incomplete or unreadable")
    return {"match": {"bossId": roster["bossId"], "bondRoster": roster}}


def read_multi_bonds(frame: Frame, reader: Reader, *, overlay: bool = False, mode_id: str | None = None) -> dict | None:
    """Read the cooperative roster grid, whose gray emblems mark incomplete lineups."""
    grid = frame.attach("Briefing.MultiRoster")
    offset = grid["overlayDy"] if overlay else 0
    first, pitch = grid["column"]
    width, height = grid["label"]
    ex, ey, ew, eh = grid["emblem"]
    bx, by, bw, bh = grid["badge"]
    mode = getattr(reader, "mode_records", {}).get(mode_id) or {}
    static_inactive = set(mode.get("inactiveBondIds") or [])
    full, incomplete, static = [], [], []
    for row_index, (label_y, icon_y, count) in enumerate(grid["rows"]):
        labels = {}
        strip = [first - width // 2, label_y + offset, round(count * pitch), height]
        for row in frame.rows("Briefing.MultiBondRow", roi=strip):
            left, _, w, _ = row.box
            column = round((left + w / 2 - first) / pitch)
            if 0 <= column < count and w <= width and row.score >= MIN_NAME_SCORE:
                labels[column] = clean(row.text)
        for column in range(count):
            x = round(first + pitch * column)
            label = labels.get(column, "")
            matches = [bond_id for bond_id, bond in reader.bonds.get(label, ())
                       if bool(bond.get("isCore")) == (row_index == 0) and bond_id not in full + incomplete + static]
            if not matches:
                label = clean(frame.text("Briefing.MultiBondName", roi=[x - width // 2, label_y + offset, width, height]))
                key = match_name(label, reader.bonds)
                matches = [bond_id for bond_id, bond in reader.bonds.get(key, ())
                           if bool(bond.get("isCore")) == (row_index == 0)]
            if len(matches) != 1:
                return None
            roi = [x + ex, icon_y + offset + ey, ew, eh]
            if matches[0] in static_inactive:
                static.append(matches[0])
            elif frame.hit("Screen.EnabledBond", roi=roi):
                full.append(matches[0])
            elif frame.hit("Briefing.MultiIncompleteBadge", roi=[x + bx, icon_y + offset + by, bw, bh]):
                incomplete.append(matches[0])
            else:
                return None
    if len(set(full + incomplete + static)) != 26:
        return None
    x, y, w, h = grid["leader"]
    leader = clean(frame.text("Briefing.MultiLeader", roi=[x, y + offset, w, h]))
    leaders = [key for key, data in reader.bosses.get(match_name(leader, reader.bosses), ())
               if not data.get("hidden")]
    return {"completeBonds": full, "incompleteBonds": incomplete, "staticInactiveBonds": static,
            "bossId": leaders[0] if len(leaders) == 1 else None}


def read_addon_grid(frame: Frame, ids: list[str]) -> dict | None:
    grid = frame.attach("Briefing.AddonGrid")
    (first, pitch), (half, size) = grid["column"], grid["emblem"]
    bx, by, bw, bh = grid["badge"]
    enabled, disabled, cells = [], [], set()
    for key in ids:
        label = frame.node("Briefing.Addon." + key)
        if not label or not label.hit:
            LOG.debug("Missing briefing label %s", key)
            return None
        left, top, width, height = label.best_result.box
        x, y = left + width // 2, top + height // 2 + grid["emblemDy"]
        cell = (round((x - first) / pitch), y // grid["rowHeight"])
        if cell in cells:
            return None
        cells.add(cell)
        if frame.hit("Screen.EnabledBond", roi=[x - half, y - half + 4, size, size]):
            enabled.append(key)
        elif frame.hit("Briefing.MultiIncompleteBadge", roi=[x + bx, y + by, bw, bh]):
            disabled.append(key)
        else:
            LOG.warning("Unknown briefing emblem %s at %s", key, (x, y))
            return None
    return {"enabledAddonBonds": sorted(enabled), "disabledAddonBonds": sorted(disabled)}


class BriefingRecognition(CustomRecognition):
    def __init__(self, reader: Reader, group: int | None, expected_groups: list[list[str]] | None):
        super().__init__()
        self.reader = reader
        self.group = group
        self.expected_groups = expected_groups
        self.multi_read_error = None
        self.mode_id = None
        self.last_thumb_y = None

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        if isinstance(kind, dict):
            # The first page already supplied the mode before the grid scrolled.
            mode = self.reader.mode_records.get(self.mode_id or self.reader.mode_id_hint, {})
            inactive = set(mode.get("inactiveBondIds") or ())
            grid = read_addon_grid(frame, [key for key in kind["addons"] if key not in inactive])
            return self.AnalyzeResult((0, 0, 1, 1), grid) if grid else None
        if not frame.hit("Lifecycle.Briefing"):
            return None
        if kind == "scrollToAddons":
            thumb = frame.node("Briefing.ScrollThumb")
            if not thumb or not thumb.hit:
                return None
            x, y, width, height = thumb.best_result.box
            # Thumb travel in thumb heights equals the number of viewports scrolled.
            # Past the addon rows the list shows operator portraits instead.
            offset = y - frame.roi("Briefing.ScrollThumb")[1]
            if height <= 0 or offset < 0.8 * height:
                return None
            if self.last_thumb_y is not None and y >= self.last_thumb_y - 3:
                return None
            self.last_thumb_y = y
            return (x, y, width, height)
        if kind == "roster":
            label = clean(frame.text("Briefing.MultiMode"))
            mode = MODE_BY_LABEL.get(label)
            if mode is None:
                self.multi_read_error = f"Joint briefing difficulty was not recognized: {label!r}"
                return None
            roster = read_multi_bonds(frame, self.reader, mode_id=mode)
            if roster is None:
                self.multi_read_error = "Joint briefing bond roster could not be read"
                return None
            self.multi_read_error = None
            return self.AnalyzeResult((0, 0, 1, 1), {**roster, "modeId": mode})
        frame.text_rois = BRIEFING_TEXT_ROIS
        observed = self.reader.read(frame)
        state = observed["match"]
        choice = state["bondChoice"]
        if choice is None:
            return None
        groups = choice["groups"]
        self.mode_id = observed["config"]["modeId"]
        disabled = set(state["disabledBonds"] or [])
        selected = next((idx for idx in range(2) if set(groups[1 - idx]) == disabled), None)
        expected_groups = self.expected_groups
        if expected_groups is not None and any(set(read) != set(expected)
                for read, expected in zip(groups, expected_groups, strict=True)):
            LOG.debug("The displayed bond groups differ from the expected groups")
            return None
        if kind == "switch":
            if selected is None or selected == self.group:
                return None
            # Verified on device: the unselected group has no text button; tapping inside its panel selects it.
            x, y, width, height = GROUP_REGIONS[self.group]
            hit = (x + width // 2 - 20, y + height // 2 - 20, 40, 40)
        elif kind == "read" or (kind == "current" and selected == self.group):
            hit = (0, 0, 1, 1)
        else:
            return None
        detail = {"groups": groups, "previewSelected": selected,
                  "disabledBonds": state["disabledBonds"], "bossId": state["bossId"],
                  "modeId": observed["config"]["modeId"]}
        return self.AnalyzeResult(hit, detail)


def inspect_solo_briefing(tasker: Tasker, reader: Reader) -> dict:
    with task_recognition(tasker, "ArkBriefing", BriefingRecognition(reader, None, None)):
        job = run_task(tasker, "Briefing.InspectSolo")
    core = completed_data(job.nodes, "Briefing.ReadSolo")
    addons = completed_data(job.nodes, "Briefing.AddonGrid")
    if not job.finished("Briefing.AddonGrid") or not core or not addons:
        raise RuntimeError("Incomplete solo briefing observation")
    return {**core, **addons}


def inspect_briefing(tasker: Tasker, reader: Reader) -> dict:
    return run_briefing(tasker, reader, group=None, expected_groups=None)


def confirm_multi_briefing(tasker: Tasker, reader: Reader) -> dict:
    recognition = BriefingRecognition(reader, None, None)
    with task_recognition(tasker, "ArkBriefing", recognition):
        job = run_task(tasker, "Briefing.MultiReady")
    result = completed_data(job.nodes, "Briefing.MultiConfirm")
    if result is None:
        raise RuntimeError(recognition.multi_read_error or "Joint briefing ready button was not recognized")
    if not job.finished("Briefing.MultiConfirm"):
        raise RuntimeError("Joint briefing submission failed")
    return result


def choose_bond_group(tasker: Tasker, reader: Reader, group: int, *,
                      expected_groups: list[list[str]] | None = None) -> dict:
    """Submit the group by screen index. Commander selection owns the next screen."""
    if type(group) is not int or group not in (0, 1):
        raise ValueError("Bond group must be 0 for left or 1 for right")
    if expected_groups is not None and (len(expected_groups) != 2 or any(
        len(row) not in (4, 5) or len(row) != len(expected_groups[0])
        or any(not isinstance(key, str) or not key for key in row) or len(set(row)) != len(row)
        for row in expected_groups
    )):
        raise ValueError("Expected two equal groups of four or five distinct bond IDs")
    return run_briefing(tasker, reader, group=group, expected_groups=expected_groups)


def run_briefing(tasker: Tasker, reader: Reader, *, group: int | None,
                 expected_groups: list[list[str]] | None) -> dict:
    recognition = BriefingRecognition(reader, group, expected_groups)
    entry = "Briefing.Inspect" if group is None else "Briefing.Select"
    with task_recognition(tasker, "ArkBriefing", recognition):
        job = run_task(tasker, entry)
    nodes = job.nodes
    steps = [node.name for node in nodes]
    result = completed_data(nodes, "Briefing.ReadGroups", "Briefing.MultiRead", "Briefing.Current", "Briefing.Switch")
    if job.finished("Briefing.ReadGroups", "Briefing.MultiRead") and result is not None:
        return result
    if job.finished("Briefing.Confirm") and result is not None:
        return {**result, "bondChoice": {"groups": result["groups"], "picked": group},
                "after": "strategySelection", "steps": steps}
    if any(node.name == "Briefing.Switch" and node.action is not None for node in nodes):
        raise RuntimeError("Group preview switch was attempted; briefing was not confirmed")
    raise RuntimeError("No briefing input was sent: The bond groups or briefing controls could not be verified")
