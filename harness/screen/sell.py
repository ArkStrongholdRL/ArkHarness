"""Sell a named operator from a calibrated board tile through MaaFramework."""

import json

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..core.execution import SaleNotSent
from .deploy import tile_point
from .native import MIN_NAME_SCORE, Frame, completed_data
from .session import run as run_task, task_recognition
from .read import clean, detail_name, integer, screen_integer, single_operator_matches


class SellRecognition(CustomRecognition):
    def __init__(self, layout: dict, name: str, base_price: int | None = None, *,
                 expected_round: int | None = None, inspect: bool = False, reader=None):
        super().__init__()
        self.reader = reader
        self.layout = layout
        self.name = name
        self.base_price = base_price
        self.inspect = inspect
        self.expected_round = expected_round
        self.reason = "The original preparation board was not recognized"
        self.identity_matched = False

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        if json.loads(argv.custom_recognition_param) != "quote" or not frame.hit("Rest.Text"):
            return None
        # Board.OpenSellDetails opened this panel; otherwise it was already open on the board.
        opened = any(node.name == "Board.OpenSellDetails" and node.completed for node in argv.task_detail.nodes)
        if not opened and (not frame.in_preparation() or frame.hit("Shop.Expanded")):
            return None
        # Round and balance only fill the receipt; neither one gates the sale.
        current_round = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
        state = {"round": self.expected_round if current_round is None else current_round,
                 "funds": screen_integer(frame, "Screen.Funds")}
        return self.quote(frame, state)

    def quote(self, frame: Frame, state: dict) -> CustomRecognition.AnalyzeResult | None:
        if not frame.hit("Withdraw.Icon"):
            self.reason = "Board operator details were not recognized"
            return None
        names = [detail_name(row.text) for row in frame.rows("Board.CarriedName")
                 if len(self.name) > 1 or row.score >= MIN_NAME_SCORE]
        matched = (single_operator_matches(frame, self.name, names, self.reader)
                   if len(self.name) == 1 else self.name in names)
        if not matched:
            self.reason = f"Expected {self.name} in board details, read {names}"
            return None
        self.identity_matched = True
        buttons = frame.rows("Board.SellButtonText", roi=self.layout["boardDetailsButtonROI"])
        if len(buttons) != 1:
            self.reason = "The sale button in board details was not uniquely verified"
            return None
        button = buttons[0].box
        if not self.inspect and self.base_price is not None:
            return self.AnalyzeResult(tuple(button), {"before": state, "price": self.base_price, "estimated": True})
        dx, dy, width, height = self.layout["priceROIFromButton"]
        price = integer(frame.text("Board.SellButtonPrice", roi=[button[0] + dx, button[1] + dy, width, height]),
                        r"[+＋]?([0-9]+)")
        if price is None and self.inspect:
            self.reason = "The sale price next to the button was unreadable"
            return None
        return self.AnalyzeResult(tuple(button), {"before": state, "price": price})


def sell_board(tasker: Tasker, slots: dict, board: dict, name: str, row: int, col: int, *,
               inspect: bool = False, base_price: int | None = None,
               expected_round: int | None = None, reader=None) -> dict:
    name = clean(name)
    if not name:
        raise ValueError("An exact displayed operator name is required")
    stage = board["stageId"]
    source = tile_point(board, row, col, view_name="normal")
    recognition = SellRecognition(slots["sale"], name, base_price, expected_round=expected_round,
                                  inspect=inspect, reader=reader)
    with task_recognition(tasker, "ArkSell", recognition):
        entry = "Board.InspectSale" if inspect else "Board.Sell"
        override = {"Board.OpenSellDetails": {"target": list(source)}}
        if inspect:
            override["Board.OpenSellDetails"]["next"] = ["Board.ReadSaleQuote"]
        job = run_task(tasker, entry, override)
    target = {"stageId": stage, "name": name, "row": row, "col": col}
    terminal = "Board.ReadSaleQuote" if inspect else "Board.ClickSell"
    result = completed_data(job.nodes, terminal)
    if job.finished(terminal) and result is not None:
        if not inspect:
            funds = result["before"]["funds"]
            price = result["price"]
            remaining = funds + price if funds is not None and price is not None else None
            result["after"] = {**result["before"], "funds": remaining}
            result["estimated"] = True
        return {**target, **result}
    if "Board.ClickSell" in job.names:
        raise RuntimeError(f"Sale input did not complete: {recognition.reason}")
    # An empty tile opens no panel at all. Rebuild the roster before another decision.
    unresolved = "Board.OpenSellDetails" in job.names and not recognition.identity_matched
    raise SaleNotSent(f"No sale click was sent at ({row}, {col}) for {name}: {recognition.reason}",
                      stale_area="board" if unresolved else None)
