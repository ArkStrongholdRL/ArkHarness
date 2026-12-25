"""Resolve an equipment dialog by its exact heading and a named option."""

import json
import re

from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..native import Frame, completed_data
from ..read import clean, integer
from ..session import run as run_task, task_recognition

REPLACEMENT_COLUMNS = (
    ([824, 301, 142, 42], [748, 545, 240, 71]),
    ([1100, 301, 139, 42], [1015, 545, 240, 71]),
)


class EquipmentChoice(CustomRecognition):
    def __init__(self, headings: tuple[str, ...], options: dict[str, str], expected_round: int,
                 *, replace_on: str | None = None):
        super().__init__()
        self.heading_pattern = "^(?:" + "|".join(map(re.escape, headings)) + ")$"
        self.options = options
        self.round = expected_round
        self.replace_on = replace_on

    def analyze(self, context, argv):
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        rnd = integer(frame.text("Round.Number"), r"回合([0-9]+)")
        if self.replace_on is not None:
            return self.replacement(frame, kind, rnd, argv)
        if kind == "submitted":
            return (0, 0, 1, 1)
        heading = frame.rows("Bounty.NameLeft", roi=[100, 18, 1080, 220], expected=self.heading_pattern)
        selection = completed_data(argv.task_detail.nodes, "EquipChoice.Pick") if kind != "pick" else None
        if len(heading) != 1 or rnd not in (None, self.round):
            return None
        body = frame.rows("Bounty.NameLeft", roi=[104, 170, 1072, 405])
        if kind == "commands":
            rows = []
            for row in body:
                title = clean(row.text).strip("【】[]")
                if title in self.options and row.score >= 0.9:
                    rows.append((row.box[0], title, self.options[title]))
            if len(rows) not in (2, 3) or len({row[2] for row in rows}) != len(rows):
                return None
            return self.AnalyzeResult((0, 0, 1, 1), {"cards": [
                {"title": title, "effectId": key} for _, title, key in sorted(rows)]})
        if kind == "pick":
            for title, item_id in self.options.items():
                matches = [row for row in body if clean(row.text).strip("【】[]") == title and row.score >= 0.9]
                if len(matches) == 1:
                    box = tuple(matches[0].box)
                    return self.AnalyzeResult(box, {"id": item_id, "box": box})
            return None
        if kind == "confirm" and selection is not None:
            x, _, w, _ = selection["box"]
            labels = [row for row in body if clean(row.text) in {"确认替换", "确认更换", "确认选择"}
                      or clean(row.text) == "确认" and abs(row.box[0] + row.box[2] / 2 - (x + w / 2)) < 125]
            if len(labels) == 1:
                return tuple(labels[0].box)
        return None

    def replacement(self, frame, kind, rnd, argv):
        if not frame.hit("Rest.Text"):
            return None
        opened = frame.hit("EquipChoice.ReplaceTitle")
        if kind == "notOpened":
            # Asked only after the wait expired. A dialog that is open but could not be answered still stops.
            return (0, 0, 1, 1) if not opened and frame.hit("Scene.RackVisible") else None
        if kind == "submitted":
            # A dialog still open after the first click waits for the second button. Nothing was replaced yet.
            return None if opened else (0, 0, 1, 1)
        if not opened or rnd != self.round:
            return None
        if kind == "confirm":
            selection = completed_data(argv.task_detail.nodes, "EquipChoice.Pick")
            if selection is not None:
                buttons = frame.rows("EquipChoice.ReplaceConfirm", roi=selection["buttonROI"])
                if len(buttons) == 1:
                    return tuple(buttons[0].box)
            return None
        if kind != "pick" or clean(frame.text("EquipChoice.ReplaceCarrier", min_score=0.70)) != self.replace_on:
            return None
        matches = []
        for name_roi, button_roi in REPLACEMENT_COLUMNS:
            name = clean(frame.text("EquipChoice.ReplaceItem", roi=name_roi, min_score=0.90))
            if name in self.options:
                matches.append((self.options[name], button_roi))
        if len(matches) != 1:
            return None
        item_id, button_roi = matches[0]
        buttons = frame.rows("EquipChoice.ReplaceButton", roi=button_roi)
        if len(buttons) == 1:
            return self.AnalyzeResult(tuple(buttons[0].box), {"id": item_id, "buttonROI": button_roi})
        return None


COMMAND_HEADINGS = ("更换指令", "选择指令", "指令选择")


def command_options(tasker, catalog, rnd):
    from ..command import command_choice_names
    recognition = EquipmentChoice(COMMAND_HEADINGS, command_choice_names(catalog), rnd)
    with task_recognition(tasker, "ArkEquipChoice", recognition):
        job = run_task(tasker, "EquipChoice.ReadCommands")
    if not job.finished("EquipChoice.Commands"):
        raise RuntimeError("Command options unreadable")
    return completed_data(job.nodes, "EquipChoice.Commands")["cards"]


def choose_equipment_dialog(tasker: Tasker, headings: tuple[str, ...], options: dict[str, str],
                            expected_round: int, *, replace_on: str | None = None,
                            entry: str = "EquipChoice.Start") -> dict | None:
    """The submitted choice. None when no dialog opened, which alone does not say what the drop did."""
    recognition = EquipmentChoice(headings, options, expected_round, replace_on=replace_on)
    with task_recognition(tasker, "ArkEquipChoice", recognition):
        job = run_task(tasker, entry)
    selection = completed_data(job.nodes, "EquipChoice.Pick")
    if job.finished("Scene.LeftPreparation") and (selection or replace_on):
        # The round ended first, so nothing shows whether the drop or the first click went through.
        # A command that was never picked still stops below.
        return {"id": selection and selection["id"], "round": expected_round, "confirmed": False}
    if job.finished("EquipChoice.CommandOpened"):
        return {"id": None, "round": expected_round}
    if job.finished("EquipChoice.NotOpened"):
        return None
    if not job.finished("EquipChoice.Confirm", "EquipChoice.Submitted") or selection is None:
        raise RuntimeError(f"Equipment choice input did not complete for {' / '.join(headings)}")
    return {"id": selection["id"], "round": expected_round}
