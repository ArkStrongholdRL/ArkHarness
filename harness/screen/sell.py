"""Sell a named operator from a calibrated board tile through MaaFramework."""

import json

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..core.execution import SaleNotSent
from .board.field import deployment_count, field_rows, recognizer
from .deploy import expanded_tile_point, tile_point
from .native import MIN_NAME_SCORE, Frame, completed_data
from .session import run as run_task, task_recognition
from .read import clean, detail_name, integer, screen_integer, single_operator_matches


# The shop-open and shop-folded ways into a board operator's details.
OPEN_DETAILS = ("Board.OpenSellDetails", "Board.OpenSellDetailsExpanded")


class SellRecognition(CustomRecognition):
    def __init__(self, layout: dict, name: str, base_price: int | None = None, *,
                 expected_round: int | None = None, inspect: bool = False, reader=None, target=None):
        super().__init__()
        self.target = target  # (stage, field, tile, {view: point}) of the board operator being opened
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
        param = json.loads(argv.custom_recognition_param)
        if isinstance(param, dict) and param.get("kind") == "occupiedTarget":
            return self.occupied_target(frame, argv.image, param)
        if param != "quote" or not frame.hit("Rest.Text"):
            return None
        # Board.OpenSellDetails opened this panel; otherwise it was already open on the board.
        opened = any(node.name in OPEN_DETAILS and node.completed for node in argv.task_detail.nodes)
        if not opened and (not frame.in_preparation() or frame.hit("Shop.Expanded")):
            return None
        # Round and balance only fill the receipt; neither one gates the sale.
        current_round = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
        state = {"round": self.expected_round if current_round is None else current_round,
                 "funds": screen_integer(frame, "Screen.Funds")}
        return self.quote(frame, state)

    def occupied_target(self, frame: Frame, image, param: dict) -> tuple | None:
        """The operator still stands on the tile, so the tap that opens their details may be sent again."""
        if self.target is None or frame.hit("Screen.OperatorDetailsVisible") or (model := recognizer()) is None:
            return None
        stage, field, tile, points = self.target
        view = "shopExpanded" if frame.hit("Shop.Expanded") else "normal"
        if (point := points.get(view)) is None:
            return None
        rows = field_rows(model, image, stage, {tile: point}, param, view=view, field=field,
                          all_points=True, include_empty=True)
        if deployment_count(rows, {tile}, 1, occupancy=param["occupancy"]) != 1:
            return None
        return (*point, 1, 1)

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
    opened = expanded_tile_point(board, row, col)
    points = {"normal": source, **({"shopExpanded": opened} if opened else {})}
    recognition = SellRecognition(slots["sale"], name, base_price, expected_round=expected_round,
                                  inspect=inspect, reader=reader,
                                  target=(stage, board.get("deployField", "normal"), (row, col), points))
    with task_recognition(tasker, "ArkSell", recognition):
        entry = "Board.InspectSale" if inspect else "Board.Sell"
        override = {"Board.OpenSellDetails": {"target": list(source)}}
        if opened:
            override["Board.OpenSellDetailsExpanded"] = {"enabled": True, "target": list(opened)}
        if inspect:
            for node in override.values():
                node["next"] = ["Board.ReadSaleQuote", "[JumpBack]Scene.ReopenSaleDetails"]
        job = run_task(tasker, entry, override)
    target = {"stageId": stage, "name": name, "row": row, "col": col}
    terminal = "Board.ReadSaleQuote" if inspect else "Board.ClickSell"
    result = completed_data(job.nodes, terminal)
    if job.finished(terminal) and result is not None:
        if not inspect:
            result["after"] = {**result["before"], "funds": None}
            result["estimated"] = True
        return {**target, **result, "expanded": "Board.OpenSellDetailsExpanded" in job.names}
    if "Board.ClickSell" in job.names:
        raise RuntimeError(f"Sale input did not complete: {recognition.reason}")
    # An empty tile opens no panel at all. Rebuild the roster before another decision.
    unresolved = any(node in job.names for node in OPEN_DETAILS) and not recognition.identity_matched
    raise SaleNotSent(f"No sale click was sent at ({row}, {col}) for {name}: {recognition.reason}",
                      stale_area="board" if unresolved else None)
