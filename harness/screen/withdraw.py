"""Return a named board operator to an expected hand slot through MaaFramework."""

import argparse
import json
from pathlib import Path

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from .capture import add_session_args, session
from .deploy import read_board, tile_point
from .native import Frame
from .session import run as run_task, task_recognition
from .read import ROOT, clean, read_json


class WithdrawNotSent(RuntimeError):
    """The withdrawal click never ran."""


class WithdrawRecognition(CustomRecognition):
    def __init__(self, stage: str, source: tuple[int, int], name: str,
                 expected_round: int | None, stage_confirmed: bool):
        super().__init__()
        self.stage = stage
        self.source = source
        self.name = name
        self.expected_round = expected_round
        self.stage_confirmed = stage_confirmed
        self.reason = "The preparation board was not verified"

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        if kind == "withdraw":
            return self.button(frame)
        allowed_scenes = {"preparation"} if kind == "pick" else {"preparation", "operatorDetails"}
        if frame.scene() not in allowed_scenes or not frame.hit("Rest.ActiveText") or frame.hit("Shop.Expanded"):
            return None
        if kind == "reset":
            details_open = frame.hit("Screen.OperatorDetails") or frame.hit("Withdraw.Icon")
            return (0, 0, 1, 1) if details_open else None
        if kind == "pick":
            if frame.hit("Screen.OperatorDetails") or (not self.stage_confirmed and frame.stage_id() != self.stage):
                self.reason = "The requested source tile is not verified on this map"
                return None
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
                   hand_slot: int, *, expected_round: int | None = None, stage_confirmed: bool = False,
                   summon: bool = False, board_open: bool = False) -> dict:
    name = clean(name)
    hand_centers = slots["hand"]["centersByView"]["normal"]
    if not name or type(hand_slot) is not int or not 0 <= hand_slot < len(hand_centers):
        raise ValueError("An exact displayed name and a valid expected hand slot are required")
    stage = board["stageId"]
    source = tile_point(board, row, col, view_name="normal")
    recognition = WithdrawRecognition(stage, source, name, expected_round, stage_confirmed)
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True)
    parser.add_argument("--row", required=True, type=int)
    parser.add_argument("--col", required=True, type=int)
    parser.add_argument("--hand-slot", required=True, type=int, help="Expected zero-based hand slot after withdrawing")
    parser.add_argument("--board", type=Path, default=ROOT / "calib/board.json")
    add_session_args(parser)
    args = parser.parse_args()
    try:
        tasker = session(args.adb, args.address, args.ocr_resource).tasker
        result = withdraw_board(tasker, read_json(ROOT / "calib/slots.json"), read_board(args.board),
                                args.name, args.row, args.col, args.hand_slot)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
