"""Read or execute a named hand-slot sale through MaaFramework."""

import json

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..core.execution import SaleNotSent, SaleOpenFailed
from .hand import EXPANDED_BENCH_LEFT_DX
from .native import CHECK_NUMBER_BELOW, MIN_NAME_SCORE, Frame, completed_data
from .session import run as run_task, task_recognition
from .read import clean, detail_name, full_operator_name, integer, screen_integer, single_operator_matches


class HandSaleRecognition(CustomRecognition):
    def __init__(self, source: tuple[int, int], name: str, base_price: int | None, *,
                 expected_round: int | None = None, inspect: bool = False, reader=None,
                 expanded_source: tuple[int, int] | None = None):
        super().__init__()
        self.reader = reader
        self.source = (*source, 1, 1)
        self.expanded_source = (*(expanded_source or source), 1, 1)
        self.name = name
        self.base_price = base_price
        self.inspect = inspect
        self.expected_round = expected_round
        self.reason = "No eligible preparation view was recognized"
        self.identity_mismatch = False

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        if kind == "reopen":
            # Only a tap that left no trace is sent again.
            if frame.hit("Screen.OperatorDetailsVisible") or frame.rows("HandSale.Button"):
                return None
            kind = "open"
        if kind == "open":
            self.reason = "Hand details did not open"
            # The node anchors the view; round and balance only fill the receipt. With the shop open the bench
            # sits higher, and tapping an operator there folds the shop by itself.
            state = self.balance(frame)
            if state["round"] is None:
                state["round"] = self.expected_round
            state["expanded"] = frame.hit("Shop.Expanded")
            target = self.expanded_source if state["expanded"] else self.source
            if state["expanded"] and frame.hit("Screen.BossLeft"):
                target = (target[0] + EXPANDED_BENCH_LEFT_DX, *target[1:])
            return self.AnalyzeResult(target, state)
        if not frame.hit("Rest.Text"):
            return None
        if not frame.in_preparation() or frame.hit("Shop.Expanded"):
            return None
        buttons = frame.rows("HandSale.Button")
        if kind == "dismiss":
            if not buttons and not frame.hit("Screen.OperatorDetails"):
                return None
            # The sale button can appear before the nameplate. Leave the
            # entry open for HandSale.Click until the name is legible.
            if not self.inspect and not any(row.score >= MIN_NAME_SCORE and detail_name(row.text)
                                            for row in frame.rows("Board.CarriedName")):
                return None
            button = self.sell_button(frame, buttons) if self.inspect else None
            return self.AnalyzeResult((0, 0, 1, 1), {"price": self.quote(frame, button) if button else None})
        if kind != "sell" or self.inspect:
            return None
        button = self.sell_button(frame, buttons)
        if button is None:
            return None
        x, y, width, height = button
        price = self.base_price if self.base_price is not None else self.quote(frame, button)
        return self.AnalyzeResult((x + width // 2, y + height // 2, 1, 1), {"price": price})

    @staticmethod
    def balance(frame: Frame) -> dict:
        current_round = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
        if current_round is None and frame.hit("Screen.PrepHud"):
            # Operator art can obscure the label while the round digits remain visible.
            current_round = integer(frame.text("Round.Number", roi=[479, 23, 35, 20],
                                               expected="^[0-9]+$", replace=[], min_score=0.90))
        return {"round": current_round, "funds": screen_integer(frame, "Screen.Funds")}

    def sell_button(self, frame: Frame, buttons: list) -> tuple | None:
        if not buttons:
            # The detector can split the label into two overlapping glyphs.
            # Require a single adjacent pair and confirm its union as one word.
            parts = sorted((row for row in frame.rows("HandSale.Button", fallback_unfiltered=True)
                            if row.text in {"出", "售"} and row.score >= 0.95), key=lambda row: row.box[0])
            if [row.text for row in parts] == ["出", "售"]:
                x, y, w, h = parts[0].box
                right, top, width, height = parts[1].box
                if abs(right - x - w) <= w / 2 and abs(top - y) <= min(h, height) / 3:
                    roi = [x - 2, min(y, top) - 2, right + width - x + 4, max(y + h, top + height) - min(y, top) + 4]
                    buttons = [row for row in frame.rows("HandSale.Button", roi=roi, only_rec=True)
                               if row.score >= 0.95 and row.text == "出售"]
        if not buttons:
            # OCR can drop a glyph. The existing color-gated sale template
            # also locates the label. Still require the operator name below.
            visible = frame.node("HandSale.Visible")
            if visible is not None and visible.hit and visible.box is not None:
                buttons = [visible]
        if len(buttons) != 1:
            self.reason = f"Expected one hand sale button, found {len(buttons)}"
            return None
        names = [detail_name(row.text) for row in frame.rows("Board.CarriedName")
                 if len(self.name) > 1 or row.score >= MIN_NAME_SCORE]
        # A clipped detection or stray punctuation is only a reason to re-read.
        # Keep the full line width so a longer name cannot pass as a prefix.
        if len(self.name) > 1 and len(names) == 1 and names[0] != self.name:
            detected = names[0]
            if (len(detected) == 1 and self.name.startswith(detected)) or detected.rstrip("。.,，") == self.name:
                names = [full_operator_name(frame)]
            elif detected.startswith(self.name):
                # A teammate's badge can show through the translucent nameplate.
                # Require an exact full-width read after removing the dimmer text.
                line = frame.text("Board.CarriedName", only_rec=True, min_score=0.95, color_filter="OCR.DimName")
                if detail_name(line) == self.name:
                    names = [self.name]
        matched = (single_operator_matches(frame, self.name, names, self.reader)
                   if len(self.name) == 1 else self.name in names)
        if not matched:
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
                          expected=r"^[+＋]?\s*[0-9]+[.]?$")
        if len(rows) != 1:
            return None
        text = rows[0].text.strip()
        if text.startswith(("+", "＋")) and text.endswith(".") and rows[0].score >= CHECK_NUMBER_BELOW:
            text = text[:-1]
        return integer(text, r"[+＋]?([0-9]+)")


def sell_hand(tasker: Tasker, slots: dict, hand_slot: int, name: str, *,
              inspect: bool = False, base_price: int | None = None,
              expected_round: int | None = None, reader=None) -> dict:
    """Sell a named operator and estimate proceeds from the catalog."""
    centers = slots["hand"]["centersByView"]["normal"]
    name = clean(name)
    if not name or type(hand_slot) is not int or not 0 <= hand_slot < len(centers):
        raise ValueError("An exact displayed name and valid zero-based hand slot are required")
    recognition = HandSaleRecognition(tuple(centers[hand_slot]), name, base_price,
                                      expected_round=expected_round, inspect=inspect, reader=reader,
                                      expanded_source=tuple(slots["hand"]["centersByView"].get("shopExpanded", centers)[hand_slot]))
    with task_recognition(tasker, "ArkHandSale", recognition):
        override = {"HandSale.Open": {"next": ["HandSale.Dismiss", "HandSale.CloseBond"]},
                    "HandSale.Reopen": {"next": ["HandSale.Dismiss"]}} if inspect else None
        job = run_task(tasker, "HandSale.Run", override)
    nodes = job.nodes
    terminal = "HandSale.Dismiss" if inspect else "HandSale.Click"
    result = completed_data(nodes, terminal)
    before = completed_data(nodes, "HandSale.Open")
    if job.finished(terminal) and before is not None and result is not None and (not inspect or result["price"] is not None):
        price = result["price"]
        expanded = before.pop("expanded", False)  # the game returns to the view the sale started from
        after = before.copy()
        if not inspect:
            after["funds"] = None
        return {"handSlot": hand_slot, "name": name, "price": price, "estimated": not inspect,
                "expanded": expanded, "before": before, "after": after}
    # A click with no target box fails before any input is sent.
    if any(node.name == "HandSale.Click" and node.action is not None
           and (node.action.success or any(node.action.box)) for node in nodes):
        raise RuntimeError(f"Sale input did not complete for hand slot {hand_slot} ({name})")
    if ("HandSale.Click" not in job.names and not inspect and any(
            node.name == "HandSale.Open" and node.action is not None and not node.action.success
            for node in nodes)):
        raise SaleOpenFailed(f"Controller failed to open hand slot {hand_slot} ({name}) before sale",
                             stale_area="hand")
    # An empty slot opens no details. Do not plan another sale against the same hand.
    unopened = before is not None and not {"HandSale.Click", "HandSale.Dismiss"}.intersection(job.names)
    raise SaleNotSent(f"No sale click was sent for hand slot {hand_slot} ({name}): {recognition.reason}",
                      stale_area="hand" if unopened or recognition.identity_mismatch else None)
