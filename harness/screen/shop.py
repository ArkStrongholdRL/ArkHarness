"""Operate the expanded shop through guarded MaaFramework pipelines."""

import json
import logging

import numpy as np
from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..config import settings
from ..core.execution import ShopLevelNotSent
from .native import Frame, completed_data
from .recognition.shop_memory import PaidShop
from .vision import recognize
from .session import run as run_task, task_recognition
from .read import (Reader, ScreenRecognition, expanded_shop_level, screen_integer, shop_card_price, shop_frozen,
                   shop_confirm_box, shop_reward_choices, shop_reward_phase, shop_upgrade_index, shop_upgrade_pending,
                   upgrade_index)


CONTROLS = {"refresh": "Shop.RefreshText", "level": "Shop.LevelText", "freeze": "Shop.FreezeText"}
BUY_CLICKS = ("Shop.BuySlot", "Scene.ConfirmPurchase")
CONTROL_CLICKS = ("Shop.ClickControl", "Scene.ConfirmUpgrade", "Shop.ClickRefresh", "Shop.ClickFreeze")
LOG = logging.getLogger(__name__)


def reject(reason: str) -> None:
    LOG.debug("Shop recognition: %s", reason)


def receipt(result: dict) -> CustomRecognition.AnalyzeResult:
    return CustomRecognition.AnalyzeResult((0, 0, 1, 1), {"receipt": result})


class ShopRewardObservation(ScreenRecognition):
    def __init__(self, reader: Reader, previous: dict, mode: dict, kind: str):
        super().__init__(reader)
        self.previous = previous
        self.mode = mode
        self.kind = kind
        self.last_offer = None

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        try:
            observation = recognize(self.reader, frame, shop_update=(self.previous, self.mode), reward=True)
            state = observation.state
        except (OSError, RuntimeError, ValueError) as error:
            return self.AnalyzeResult((0, 0, 1, 1), {"error": str(error)})
        if state is None:
            return None
        shop = state["self"]["shop"]
        phase = bool(shop.get("rewardPending"))
        cards = shop["slots"]
        choices = shop_reward_choices(cards, min_cards=1, kind=self.kind, reward_phase=phase)
        self.last_offer = self.observation(frame, observation)
        if not choices:
            return None
        return self.AnalyzeResult((0, 0, 1, 1), self.last_offer)


def wait_shop_reward(tasker: Tasker, reader: Reader, previous: dict, mode: dict, kind: str) -> dict | None:
    recognition = ShopRewardObservation(reader, previous, mode, kind)
    with task_recognition(tasker, "ArkReadScreen", recognition):
        job = run_task(tasker, "Shop.WaitRewardOffer")
    result = completed_data(job.nodes, "Shop.RewardObservation")
    finished = job.finished("Shop.RewardObservation") and bool(result)
    recognition.publish(result or recognition.last_offer, missing_reward=not finished)
    return result.get("state") if finished else None


def shop_status(frame: Frame, known_level: int | None = None) -> tuple[int | None, int, int | None] | None:
    """Return (round, level, funds). The level gates the shop. A known balance also bounds paid purchases."""
    if not frame.hit("Rest.Text") or not frame.hit("Shop.Expanded"):
        return None
    level = known_level if known_level is not None else expanded_shop_level(frame)
    if level is None:
        return None
    return (screen_integer(frame, "Round.Number", r"回合([0-9]+)"), level,
            screen_integer(frame, "Screen.Funds"))


class ShopViewRecognition(CustomRecognition):
    def __init__(self, expanded: bool):
        super().__init__()
        self.expanded = expanded

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        if kind not in {"switch", "already"}:
            return None
        expanded = self.expanded if kind == "already" else not self.expanded
        # The toggle occupies the same position in both views. A clear
        # opposite label rules out this branch without an OCR pass.
        if frame.hit("Shop.ExpandLabel" if expanded else "Shop.CollapseLabel"):
            return None
        label = "Shop.Collapse" if expanded else "Shop.Expand"
        match = frame.node(label + "Label")
        if match and match.hit:
            box = match.box
        else:
            buttons = frame.rows(label + "Text")
            if len(buttons) != 1:
                return None
            box = buttons[0].box
        if not expanded and frame.hit("Shop.Expanded"):
            return None
        if not frame.hit("Rest.Text") or not frame.in_preparation() or frame.hit("Shop.DismissibleDetails"):
            return None
        current_round = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
        funds = screen_integer(frame, "Screen.Funds")
        if current_round is None or funds is None:
            return None
        state = {"round": current_round, "funds": funds, "expanded": expanded}
        if kind == "switch":
            return self.AnalyzeResult(tuple(box), {"before": state})
        return receipt({"before": state, "after": state, "clicked": False})


def set_shop_open(tasker: Tasker, expanded: bool) -> dict:
    """Set the shop view while preserving round and funds."""
    if type(expanded) is not bool:
        raise ValueError("The desired expanded state must be a boolean")
    recognition = ShopViewRecognition(expanded)
    with task_recognition(tasker, "ArkShopView", recognition):
        job = run_task(tasker, "Shop.SetView")
    if job.finished("Shop.SwitchView") and (switch := completed_data(job.nodes, "Shop.SwitchView")):
        before = switch["before"]
        return {"before": before, "after": {**before, "expanded": expanded}, "clicked": True}
    result = completed_data(job.nodes, "Shop.ViewAlreadySet")
    if not job.succeeded or result is None:
        raise RuntimeError("Shop view entry button was not recognized")
    return result["receipt"]


class BuyRecognition(CustomRecognition):
    def __init__(self, reader: Reader, slot: int, expected_id: str | None = None,
                 expected_price: int | None = None, expected_round: int | None = None, *,
                 reward_kind: str | None = None, paid_shop: PaidShop | None = None):
        super().__init__()
        self.reader = reader
        self.slot = slot
        self.expected_id = expected_id
        self.expected_price = expected_price
        self.expected_round = expected_round
        self.reward_kind = reward_kind
        self.paid_shop = paid_shop
        self._offer_probe = None

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        # OfferTaken and ReopenPurchase can inspect the same pixels in one next list.
        # Reuse only per-node observations, never a click decision or a MaaFW context.
        probe, self._offer_probe = self._offer_probe, None
        if kind == "target" and probe is not None and np.array_equal(probe[0], argv.image):
            frame.results.update(probe[1])
        status = shop_status(frame, self.reader.shop_level_hint)
        if status is None:
            return None
        if shop_upgrade_pending(frame):
            return reject("A shop upgrade is awaiting confirmation")
        if status[0] is None:
            status = (self.expected_round, *status[1:])
        if kind == "target":
            return self.target(frame, *status)
        if kind == "sold":
            return self.target(frame, *status, sold=True)
        if kind == "confirm":
            return self.confirm(frame, *status)
        if kind == "taken":
            result = self.taken(frame, status[1])
            if result is None:
                self._offer_probe = argv.image.copy(), frame.results
            return result
        return None

    def taken(self, frame: Frame, level: int) -> CustomRecognition.AnalyzeResult | None:
        """The clicked offer left the shop without a visible confirmation."""
        mode = self.reader.read_mode(frame)
        position = next((row for row in self.reader.shop_positions(mode, level)
                         if row["engineIndex"] == self.slot), None)
        if position is None or shop_confirm_box(frame, position) is not None:
            return None
        phase = shop_reward_phase(frame)
        if self.reward_kind is None:
            roi = position.get("soldROI")
            taken = phase is False and roi and frame.confirm_shop_sold(roi)
        elif phase:
            # The next reward group replaced this one. An unreadable card proves nothing.
            card = self.reader.read_shop_slot(frame, position, reward_kind=self.reward_kind, reward_phase=True)
            taken = card and card["id"] and card["id"] != self.expected_id
        else:
            taken = phase is False
        return self.AnalyzeResult((0, 0, 1, 1), {"slot": self.slot}) if taken else None

    def target(self, frame: Frame, current_round: int, level: int, funds: int, *,
               pending: bool = False, sold: bool = False) -> CustomRecognition.AnalyzeResult | None:
        mode = self.reader.read_mode(frame)
        positions = self.reader.shop_positions(mode, level, image=frame.image)
        if positions is None:
            return None
        position = next((row for row in positions if row["engineIndex"] == self.slot), None)
        if position is None:
            return reject(f"Engine slot {self.slot} has no calibrated position for this shop")
        if sold:
            roi = position.get("soldROI")
            if roi and frame.confirm_shop_sold(roi):
                return self.AnalyzeResult(tuple(roi), {"slot": self.slot, "fundsBefore": funds})
            return None
        if pending:
            box = shop_confirm_box(frame, position)
            if box is None:
                return None
        else:
            if shop_confirm_box(frame, position) is not None:
                return reject(f"Engine slot {self.slot} already has an unrelated purchase confirmation")
            x, y = position["center"]
            box = (x, y, 1, 1)
        phase = shop_reward_phase(frame)
        if phase is not None and phase != (self.reward_kind is not None):
            return reject("The selected action does not match the current shop phase")
        paid_mode = mode if self.reward_kind is None and phase is False else None
        card = self.reader.read_shop_slot(frame, position, reward_kind=self.reward_kind,
                                         reward_phase=phase is True,
                                         paid_mode=paid_mode, positions=positions)
        if self.reward_kind and card and card["kind"] != self.reward_kind:
            return reject("The selected reward has a different kind")
        if pending and card is None and phase is not True and self.expected_id is None:
            price = shop_card_price(frame, position["priceROI"])
            card = {"kind": None, "id": None, "price": price, "sold": False}
        if not card or card["sold"] or card["price"] is None:
            return reject(f"An available card and price were not verified in engine slot {self.slot}")
        if self.expected_id is not None and card["id"] != self.expected_id:
            return reject(f"Engine slot {self.slot} has {card['id']}, expected {self.expected_id}")
        if self.expected_price is not None and card["price"] != self.expected_price:
            return reject(f"Engine slot {self.slot} costs {card['price']}, expected {self.expected_price}")
        if self.reward_kind is None and funds is not None and card["price"] > funds:
            return reject(f"Engine slot {self.slot} costs {card['price']}, only {funds} available")
        purchase = {
            "slot": self.slot, "screenSlot": position["screenIndex"], "round": current_round,
            "shopLevel": level, "kind": card["kind"], "id": card["id"],
            "price": card["price"], "fundsBefore": funds,
        }
        if pending:
            purchase["pendingConfirmation"] = True
        elif self.paid_shop is not None:
            # Reuse the target frame. An unstable reroll can leave a stale
            # neighbour even when the card being bought is correct.
            known = self.paid_shop.project(self.reader, frame, mode, current_round, level, positions)
            if phase is not False or any(i != self.slot and i not in known for i in range(len(positions))):
                purchase["shopChanged"] = True
        return self.AnalyzeResult(box, {"purchase": purchase, "position": position})

    def confirm(self, frame: Frame, current_round: int, level: int, funds: int):
        if self.expected_id is None and (self.expected_price is not None or self.expected_round is not None):
            return None
        if self.expected_id is not None and shop_reward_phase(frame) is True:
            return None
        return self.target(frame, current_round, level, funds, pending=True)


class RewardRecognition(BuyRecognition):
    def confirm(self, frame: Frame, current_round: int, level: int, funds: int):
        return self.target(frame, current_round, level, funds, pending=True)


def pick_reward(tasker: Tasker, reader: Reader, slot: int, *, expected_id: str, expected_round: int,
                kind: str = "chess") -> dict:
    return run_purchase(tasker, reader, slot, expected_id=expected_id, expected_price=0,
                        expected_round=expected_round, reward=True, reward_kind=kind)


def buy_slot(tasker: Tasker, reader: Reader, slot: int, *, expected_id: str | None = None,
             expected_price: int | None = None, expected_round: int | None = None,
             paid_shop: PaidShop | None = None) -> dict:
    if expected_id is not None and (not isinstance(expected_id, str) or not expected_id.strip()):
        raise ValueError("An expected card ID must be a nonempty string")
    if expected_price is not None and (type(expected_price) is not int or expected_price < 0):
        raise ValueError("An expected price must be a nonnegative integer")
    if expected_round is not None and (type(expected_round) is not int or expected_round < 1):
        raise ValueError("An expected round must be a positive integer")
    return run_purchase(tasker, reader, slot, expected_id=expected_id,
                        expected_price=expected_price, expected_round=expected_round, paid_shop=paid_shop)


def run_purchase(tasker: Tasker, reader: Reader, slot: int, *,
                 expected_id: str | None = None, expected_price: int | None = None,
                 expected_round: int | None = None, reward: bool = False,
                 reward_kind: str | None = None, paid_shop: PaidShop | None = None) -> dict:
    if type(slot) is not int or not 0 <= slot < reader.slots["shop"]["capacity"]:
        raise ValueError("Slot must be a zero-based engine shop index")
    recognizer = RewardRecognition if reward else BuyRecognition
    recognition = recognizer(reader, slot, expected_id, expected_price, expected_round,
                             reward_kind=reward_kind, paid_shop=paid_shop)
    override = {
        "Shop.SlotSold": {"enabled": not reward and expected_id is not None},
        "Shop.RewardAfterPurchase": {"enabled": not reward and (expected_price or 0) > 0},
        "Scene.ReopenPurchase": {"enabled": expected_id is not None and expected_price is not None},
    }
    if paid_shop is not None and not reward and settings("device").controller == "avd":
        # Keep the preview reopening guard and both positive recognition gates.
        override["Shop.BuySlot"] = {"post_delay": 400}
        # The next action can still see the old balance at 180 ms on AVD.
        override["Shop.BuyPopup"] = {"post_delay": 310}
    with task_recognition(tasker, "ArkShopBuy", recognition):
        job = run_task(tasker, "Shop.Buy", override)
    if job.finished("Shop.SlotSold") and (sold := completed_data(job.nodes, "Shop.SlotSold")):
        return {**sold, "submitted": False, "reason": "sold"}
    if job.finished("Shop.Submitted") and (prior := completed_data(job.nodes, *BUY_CLICKS)):
        purchase = prior["purchase"]
        return {**purchase, "submitted": True}
    if "Observe.UnexpectedScreen" in job.names and not set(BUY_CLICKS) & set(job.names):
        # The expected card never appeared and nothing was clicked: the offers were stale. Read the shop again.
        return {"slot": slot, "submitted": False, "reason": "mismatch"}
    if job.finished("Shop.PurchaseRefused"):
        return {"slot": slot, "submitted": False, "reason": "full"}
    if any(node.name == "Shop.BuySlot" and node.action is not None and not node.action.success
           for node in job.nodes):
        raise RuntimeError(f"Controller failed to open purchase preview for engine slot {slot}; no confirmation sent")
    if "Shop.ConfirmationUnavailable" in job.names:
        raise RuntimeError(f"Purchase confirmation did not open for engine slot {slot}; no confirmation sent")
    raise RuntimeError(f"Shop purchase did not complete for engine slot {slot} (last node: {job.last})")


class ShopControlRecognition(CustomRecognition):
    def __init__(self, reader: Reader, action: str, frozen: bool | None):
        super().__init__()
        self.reader = reader
        self.action = action
        self.frozen = frozen

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        kind = json.loads(argv.custom_recognition_param)
        frame = Frame(context, argv.image)
        if kind == "confirm_level" and not frame.hit("Shop.ConfirmLevelText"):
            return None
        known_level = self.reader.shop_level_hint if self.action != "level" or kind == "target" else None
        status = shop_status(frame, known_level)
        if status is None:
            return None
        if self.action != "level" and shop_upgrade_pending(frame):
            return reject("A shop upgrade is awaiting confirmation")
        current_round, level, funds = status
        state = {"round": current_round, "level": level, "funds": funds}
        if self.action == "freeze":
            state["frozen"] = shop_frozen(frame)
        if kind == "already":
            if state["frozen"] == self.frozen:
                return receipt({"action": self.action, "before": state, "after": state, "clicked": False})
            return None
        if kind == "target":
            return self.target(frame, state)
        if kind == "confirm_level":
            return self.confirm_level(frame, state)
        return None

    def target(self, frame: Frame, state: dict) -> CustomRecognition.AnalyzeResult | None:
        labels = frame.rows(CONTROLS[self.action])
        if len(labels) != 1:
            return reject(f"The {self.action} button was not verified")
        price = 0
        if self.action == "freeze":
            if state["frozen"] is None or state["frozen"] == self.frozen:
                return None
        else:
            price = self.reader.control_price(frame, self.action, state["level"], state["round"])
            if price is None:
                return reject(f"The {self.action} price was unreadable")
        return self.AnalyzeResult(tuple(labels[0].box), {"before": state, "price": price})

    def confirm_level(self, frame: Frame, state: dict) -> CustomRecognition.AnalyzeResult | None:
        label = frame.node("Shop.ConfirmLevelText")
        if not label or not label.hit or len(label.filtered_results) != 1:
            return None
        previous = self.reader.shop_level_hint
        if previous is None:
            index = shop_upgrade_index(frame)
            displayed = state["level"]
            if index is None or displayed < 2 and index != 2:
                return reject("The previous shop level could not be recovered from the upgrade preview")
            # Level I still occupies the rightmost upgrade position until confirmation.
            previous = 1 if index == 2 else displayed - 1
        price = self.reader.control_price(frame, "level", previous, state["round"])
        if price is None:
            return reject("The upgrade preview price was unreadable")
        prior = {"before": {**state, "level": previous}, "price": price}
        return self.AnalyzeResult(tuple(label.box), prior)

def _control_after(before: dict, action: str, price: int | None) -> dict:
    funds = before["funds"]
    after = {**before, "funds": funds - price if funds is not None and price is not None else None}
    if action == "level":
        after["level"] += 1
    return after


def submit_shop_control(tasker: Tasker, action: str, state: dict, *, projected_trade: bool = False) -> dict:
    """Translate a decision from the expanded shop observation into a Pipeline task."""
    own = state["self"]
    shop = own["shop"]
    level = shop["level"]
    before = {"round": state["match"]["round"], "level": level, "funds": own["funds"]}
    if action == "level":
        if level is None:
            raise ShopLevelNotSent("Cannot locate the upgrade card without a shop level")
        entry = f"Shop.RequestUpgrade.{upgrade_index(level)}"
        price = shop.get("upgradePrice")
    else:
        entry = "Shop.RequestRefresh"
        price = shop.get("refreshPrice")
    # An immediate paid refresh after a projected trade can expose the
    # intermediate balance before the replacement offers appear on AVD.
    override = None
    if action == "refresh" and projected_trade and price and settings("device").controller == "avd":
        override = {"Shop.RefreshKnown": {"post_delay": 650}}
    job = run_task(tasker, entry, override)
    if action == "refresh" and job.last == "Shop.RewardInstead":
        return {"action": action, "before": before, "clicked": False, "reason": "reward"}
    if not job.finished("Shop.Submitted"):
        raise RuntimeError(f"Shop {action} input did not complete")
    after = _control_after(before, action, price)
    return {"action": action, "before": before, "after": after, "clicked": True}


def change_shop(tasker: Tasker, reader: Reader, action: str, *, frozen: bool | None = None,
                entry: str | None = None) -> dict:
    if action not in CONTROLS or (action == "freeze" and type(frozen) is not bool):
        raise ValueError("Specify a shop action and an explicit desired freeze state for freeze")
    recognition = ShopControlRecognition(reader, action, frozen)
    entry = entry or {"refresh": "Shop.Refresh", "level": "Shop.Level", "freeze": "Shop.Freeze"}[action]
    with task_recognition(tasker, "ArkShopControl", recognition):
        job = run_task(tasker, entry)
    nodes = job.nodes
    if job.finished("Shop.AlreadySet") and (result := completed_data(nodes, "Shop.AlreadySet")):
        return result["receipt"]
    if job.finished("Shop.Submitted") and (
            prior := completed_data(nodes, *CONTROL_CLICKS)):
        before, price = prior["before"], prior["price"]
        after = _control_after(before, action, price)
        if action == "freeze":
            after["frozen"] = frozen
        return {"action": action, "before": before, "after": after, "clicked": True}
    if any(node.name in CONTROL_CLICKS and node.action is not None for node in nodes):
        raise RuntimeError(f"Shop {action} click did not complete")
    error = ShopLevelNotSent if action == "level" else RuntimeError
    raise error(f"No {action} click was sent: The shop state, button or price was not verified")
