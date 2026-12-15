"""Read or execute a named hand-slot sale through MaaFramework."""

import argparse
import json
from pathlib import Path

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..core.execution import SaleNotSent
from .capture import add_session_args, session
from .native import CHECK_NUMBER_BELOW, Frame, completed_data
from .session import run as run_task, task_recognition
from .read import clean, integer, screen_integer
from .device.hud import load_slots


class HandSaleRecognition(CustomRecognition):
    def __init__(self, source: tuple[int, int], name: str, expected_price: int | None, *,
                 expected_round: int | None = None):
        super().__init__()
        self.source = (*source, 1, 1)
        self.name = name
        self.expected_price = expected_price
        self.expected_round = expected_round
        self.reason = "The collapsed preparation screen was not verified"
        self.identity_mismatch = False

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        if kind == "open":
            state = self.balance(frame)
            if state is None:
                self.reason = "The preparation round or balance was unreadable"
                return None
            if self.expected_round is not None and state["round"] != self.expected_round:
                self.reason = f"Expected round {self.expected_round}, read {state['round']}"
                return None
            return self.AnalyzeResult(self.source, state)
        if not frame.hit("Rest.Text"):
            return None
        if frame.scene() != "preparation" or frame.hit("Shop.Expanded"):
            return None
        buttons = frame.rows("HandSale.Button")
        details = bool(buttons) or frame.hit("Screen.OperatorDetails")
        if kind in {"sell", "dismiss"}:
            button = self.sell_button(frame, buttons)
            if kind == "sell":
                if button is None:
                    return None
                x, y, width, height = button
                target = (x + width // 2, y + height // 2, 1, 1)
            quote = self.quote(frame, button) if button is not None else None
            if kind == "sell":
                if quote is None:
                    self.reason = f"无法读出{self.name}的出售价格，未点击出售"
                    return None
                if self.expected_price is not None and self.expected_price != quote:
                    self.reason = f"Expected sale price {self.expected_price}, read {quote}"
                    return None
                return self.AnalyzeResult(target, {"price": quote})
            return self.AnalyzeResult((0, 0, 1, 1), {"price": quote}) if details else None
        return None

    @staticmethod
    def balance(frame: Frame) -> dict | None:
        current_round = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
        if current_round is None and frame.hit("Screen.PrepHud"):
            # Operator art can obscure the label while the round digits remain visible.
            current_round = integer(frame.text("Round.Number", roi=[479, 23, 35, 20],
                                               expected="^[0-9]+$", replace=[], min_score=0.90))
        funds = screen_integer(frame, "Screen.Funds")
        return None if current_round is None or funds is None else {"round": current_round, "funds": funds}

    def sell_button(self, frame: Frame, buttons: list) -> tuple | None:
        if len(buttons) != 1:
            self.reason = f"Expected one hand sale button, found {len(buttons)}"
            return None
        names = [clean(row.text) for row in frame.rows("Board.CarriedName")]
        if self.name not in names:
            self.identity_mismatch |= any(names)
            self.reason = f"Expected {self.name} in hand details, read {names}"
            return None
        return tuple(buttons[0].box)

    @staticmethod
    def quote(frame: Frame, button: tuple) -> int | None:
        x, y = button[:2]
        left, top, width, height = x + 55, y - 58, 58, 34
        # HandSale.Button filters to 出售, but its cached OCR often also has
        # the full quote. The smaller price crop can lose the thin digit in +1.
        prices = set()
        for row in frame.node("HandSale.Button").all_results:
            bx, by, bw, bh = row.box
            if (row.score >= 0.90 and left <= bx + bw // 2 < left + width
                    and top <= by + bh // 2 < top + height):
                price = integer(row.text, r"[+＋]([0-9]+)")
                if price is not None:
                    prices.add(price)
        if prices:
            return next(iter(prices)) if len(prices) == 1 else None
        # The hand price crop can include a stray dot after the digit (e.g. "+1.").
        rows = frame.rows("Board.SellButtonPrice", roi=[left, top, width, height],
                          expected=r"^[+＋]\s*[0-9]+[.]?$")
        if len(rows) != 1:
            return None
        text = rows[0].text.strip()
        if text.endswith(".") and rows[0].score >= CHECK_NUMBER_BELOW:
            text = text[:-1]
        return integer(text, r"[+＋]([0-9]+)")


def sell_hand(tasker: Tasker, slots: dict, hand_slot: int, name: str, *,
              inspect: bool = False, expected_price: int | None = None,
              expected_round: int | None = None, by_balance: bool = False) -> dict:
    """Sell a named operator and derive the receipt from the pre-click quote."""
    centers = slots["hand"]["centersByView"]["normal"]
    name = clean(name)
    if not name or type(hand_slot) is not int or not 0 <= hand_slot < len(centers):
        raise ValueError("An exact displayed name and valid zero-based hand slot are required")
    if (expected_price is not None or not (inspect or by_balance)) and (
            type(expected_price) is not int or expected_price < 0):
        raise ValueError("A sale requires a nonnegative expected price")
    recognition = HandSaleRecognition(tuple(centers[hand_slot]), name, expected_price,
                                      expected_round=expected_round)
    with task_recognition(tasker, "ArkHandSale", recognition):
        override = {"HandSale.Open": {"next": ["HandSale.Dismiss"]}} if inspect else None
        job = run_task(tasker, "HandSale.Run", override)
    nodes = job.nodes
    terminal = "HandSale.Dismiss" if inspect else "HandSale.Click"
    result = completed_data(nodes, terminal)
    before = completed_data(nodes, "HandSale.Open")
    if job.finished(terminal) and before is not None and result is not None and result["price"] is not None:
        price = result["price"]
        after = {**before, "funds": before["funds"] + (0 if inspect else price)}
        return {"handSlot": hand_slot, "name": name, "price": price, "before": before, "after": after}
    if any(node.name == "HandSale.Click" and node.action is not None for node in nodes):
        raise RuntimeError(f"Sale input did not complete for hand slot {hand_slot} ({name})")
    raise SaleNotSent(f"No sale click was sent for hand slot {hand_slot} ({name}): {recognition.reason}",
                      stale_area="hand" if recognition.identity_mismatch else None)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hand-slot", type=int, required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--inspect", action="store_true")
    parser.add_argument("--expected-price", type=int)
    add_session_args(parser)
    args = parser.parse_args()
    try:
        tasker = session(args.adb, args.address, args.ocr_resource).tasker
        result = sell_hand(tasker, load_slots(), args.hand_slot, args.name,
                           inspect=args.inspect, expected_price=args.expected_price)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
