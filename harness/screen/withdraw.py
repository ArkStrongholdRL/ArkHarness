"""Return a named board operator to an expected hand slot through MaaFramework."""

import json

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from .deploy import tile_point
from .native import Frame
from .session import run as run_task, task_recognition
from .read import clean


class WithdrawNotSent(RuntimeError):
    """The withdrawal click never ran."""


class WithdrawRecognition(CustomRecognition):
    def __init__(self, source: tuple[int, int], name: str):
        super().__init__()
        self.source = source
        self.name = name
        self.reason = "The preparation board was not verified"

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        if kind == "withdraw":
            return self.button(frame)
        if kind == "pick":
            return (*self.source, 1, 1)
        return None

    def button(self, frame: Frame) -> tuple | None:
        observed = clean(frame.text("Board.CarriedName"))
        if observed != self.name:
            self.reason = f"Expected board operator {self.name}, read {observed or 'no name'}"
            return None
        result = frame.node("Withdraw.Icon")
        if result is None or len(result.filtered_results) != 1:
            self.reason = "The selected operator's withdraw icon was not uniquely verified"
            return None
        return tuple(result.filtered_results[0].box)


def withdraw_board(tasker: Tasker, slots: dict, board: dict, name: str, row: int, col: int,
                   hand_slot: int, *, board_open: bool = False) -> dict:
    name = clean(name)
    hand_centers = slots["hand"]["centersByView"]["normal"]
    if not name or type(hand_slot) is not int or not 0 <= hand_slot < len(hand_centers):
        raise ValueError("An exact displayed name and a valid expected hand slot are required")
    stage = board["stageId"]
    source = tile_point(board, row, col, view_name="normal")
    recognition = WithdrawRecognition(source, name)
    with task_recognition(tasker, "ArkWithdraw", recognition):
        if board_open:
            job = run_task(tasker, "Withdraw.BoardKnown", {"Withdraw.PickKnown": {"target": list(source)}})
        else:
            job = run_task(tasker, "Withdraw.Board")
    if not job.finished("Withdraw.Click"):
        if not any(node.name == "Withdraw.Click" and node.action is not None for node in job.nodes):
            raise WithdrawNotSent(f"Withdraw was not sent: {recognition.reason}")
        raise RuntimeError(f"Withdraw input did not complete: {recognition.reason}")
    return {"stageId": stage, "name": name, "row": row, "col": col, "handSlot": hand_slot, "submitted": True}
