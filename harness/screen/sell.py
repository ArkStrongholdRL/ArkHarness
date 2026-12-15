"""Sell a named operator from a calibrated board tile through MaaFramework."""

import json

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..core.execution import SaleNotSent
from .deploy import tile_point
from .native import Frame, completed_data
from .session import run as run_task, task_recognition
from .read import clean, integer, screen_integer


class SellRecognition(CustomRecognition):
    def __init__(self, stage: str, source: tuple[int, int], layout: dict, name: str,
                 expected_price: int | None = None, *, expected_round: int | None = None):
        super().__init__()
        self.stage = stage
        self.source = source
        self.layout = layout
        self.name = name
        self.expected_price = expected_price
        self.expected_round = expected_round
        self.reason = "The original preparation board was not recognized"
        self.identity_mismatch = False

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        return self.preparation(frame, kind, argv.task_detail.nodes)

    def preparation(self, frame: Frame, kind: str, nodes) -> CustomRecognition.AnalyzeResult | tuple | None:
        if not frame.hit("Rest.Text"):
            return None
        picked = completed_data(nodes, "Board.OpenSellDetails")
        if kind == "quote" and picked is not None:
            return self.quote(frame, picked["before"])
        if kind == "quote" and (frame.scene() != "preparation" or frame.hit("Shop.Expanded")):
            return None
        # Round and balance only fill the receipt; neither one gates the sale.
        current_round = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
        state = {"round": self.expected_round if current_round is None else current_round,
                 "funds": screen_integer(frame, "Screen.Funds")}
        if kind == "quote":
            return self.quote(frame, state)
        if kind == "pick":
            return self.AnalyzeResult((*self.source, 1, 1), {"before": state})
        return None

    def quote(self, frame: Frame, state: dict) -> CustomRecognition.AnalyzeResult | None:
        if not frame.hit("Withdraw.Icon"):
            self.reason = "Board operator details were not recognized"
            return None
        names = [clean(row.text) for row in frame.rows("Board.CarriedName")]
        if self.name not in names:
            self.identity_mismatch |= any(names)
            self.reason = f"Expected {self.name} in board details, read {names}"
            return None
        buttons = frame.rows("Board.SellButtonText", roi=self.layout["boardDetailsButtonROI"])
        if len(buttons) != 1:
            self.reason = "The sale button in board details was not uniquely verified"
            return None
        button = buttons[0].box
        dx, dy, width, height = self.layout["priceROIFromButton"]
        price = integer(frame.text("Board.SellButtonPrice", roi=[button[0] + dx, button[1] + dy, width, height]),
                        r"[+＋]([0-9]+)")
        if price is None:
            self.reason = "The sale price next to the button was unreadable"
            return None
        if self.expected_price is not None and price != self.expected_price:
            self.reason = f"The displayed sale price was {price}, expected {self.expected_price}"
            return None
        return self.AnalyzeResult(tuple(button), {"before": state, "price": price})


def sell_board(tasker: Tasker, slots: dict, board: dict, name: str, row: int, col: int, *,
               inspect: bool = False, expected_price: int | None = None,
               expected_round: int | None = None) -> dict:
    name = clean(name)
    if not name:
        raise ValueError("An exact displayed operator name is required")
    stage = board["stageId"]
    source = tile_point(board, row, col, view_name="normal")
    recognition = SellRecognition(stage, source, slots["sale"], name, expected_price,
                                  expected_round=expected_round)
    with task_recognition(tasker, "ArkSell", recognition):
        entry = "Board.InspectSale" if inspect else "Board.Sell"
        override = {"Board.OpenSellDetails": {"next": ["Board.ReadSaleQuote"]}} if inspect else {}
        job = run_task(tasker, entry, override)
    target = {"stageId": stage, "name": name, "row": row, "col": col}
    terminal = "Board.ReadSaleQuote" if inspect else "Board.ClickSell"
    result = completed_data(job.nodes, terminal)
    if job.finished(terminal) and result is not None:
        if not inspect:
            funds = result["before"]["funds"]
            result["after"] = {**result["before"], "funds": funds + result["price"] if type(funds) is int else None}
        return {**target, **result}
    if "Board.ClickSell" in job.names:
        raise RuntimeError(f"Sale input did not complete: {recognition.reason}")
    raise SaleNotSent(f"No sale click was sent at ({row}, {col}) for {name}: {recognition.reason}",
                      stale_area="board" if recognition.identity_mismatch else None)
