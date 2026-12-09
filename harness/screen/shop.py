"""Operate the expanded shop through guarded MaaFramework pipelines."""

import argparse
import json
import logging
from pathlib import Path

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..execution import ShopLevelNotSent
from .capture import add_session_args, session
from .native import Frame, completed_data
from .session import run as run_task, task_recognition
from .read import (
    CATALOG, ROOT, Reader, ScreenRecognition, expanded_shop_level, read_json, screen_integer,
    screen_recognition, shop_frozen,
    shop_confirm_box, shop_refresh_price, shop_reward_choices, shop_reward_phase, shop_upgrade_center, shop_upgrade_price,
)


CONTROLS = {"refresh": "Shop.RefreshText", "level": "Shop.LevelText", "freeze": "Shop.FreezeText"}
BUY_CLICKS = ("Shop.BuySlot", "Shop.ConfirmBuy")
CONTROL_CLICKS = ("Shop.ClickControl", "Shop.ConfirmLevel", "Shop.ClickRefresh")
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

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        try:
            state = self.read_shop_update(frame, self.previous, self.mode, allow_reward=True)
        except (OSError, RuntimeError, ValueError) as error:
            return self.AnalyzeResult((0, 0, 1, 1), {"error": str(error)})
        if state is None:
            return None
        shop = state["self"]["shop"]
        phase = bool(shop.get("rewardPending"))
        cards = shop["slots"]
        choices = shop_reward_choices(cards, min_cards=1, kind=self.kind, reward_phase=phase)
        if not choices:
            paid = sum(bool(card and card.get("id") and (card.get("price") or 0) > 0) for card in cards)
            if phase or paid < 2:
                return None
        return self.AnalyzeResult((0, 0, 1, 1), {"state": state})


def wait_shop_reward(tasker: Tasker, reader: Reader, previous: dict, mode: dict, kind: str) -> dict | None:
    recognition = ShopRewardObservation(reader, previous, mode, kind)
    with task_recognition(tasker, "ArkReadScreen", recognition):
        job = run_task(tasker, "Shop.WaitRewardOffer")
    result = completed_data(job.nodes, "Shop.RewardObservation")
    return (result or {}).get("state") if job.finished("Shop.RewardObservation") else None


def shop_status(frame: Frame, known_level: int | None = None) -> tuple[int, int, int] | None:
    if not frame.hit("ArkRestText") or not frame.hit("Shop.Expanded"):
        return None
    current_round = screen_integer(frame, "ArkRoundNumber", r"回合([0-9]+)")
    level = known_level if known_level is not None else expanded_shop_level(frame)
    funds = screen_integer(frame, "Screen.Funds")
    if current_round is None or level is None or funds is None:
        return None
    return current_round, level, funds


class ShopViewRecognition(CustomRecognition):
    def __init__(self, expanded: bool):
        super().__init__()
        self.expanded = expanded

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        if kind == "preparation":
            return (0, 0, 1, 1) if frame.scene() == "preparation" else None
        if kind not in {"switch", "verify"}:
            return None
        expanded = self.expanded if kind == "verify" else not self.expanded
        label = "Shop.CollapseText" if expanded else "Shop.ExpandText"
        buttons = frame.rows(label)
        if len(buttons) != 1 or (not expanded and frame.hit("Shop.Expanded")):
            return None
        if not frame.hit("ArkRestText") or frame.scene() != "preparation" or frame.hit("Shop.DismissibleDetails"):
            return None
        current_round = screen_integer(frame, "ArkRoundNumber", r"回合([0-9]+)")
        funds = screen_integer(frame, "Screen.Funds")
        if current_round is None or funds is None:
            return None
        state = {"round": current_round, "funds": funds, "expanded": expanded}
        if kind == "switch":
            return self.AnalyzeResult(tuple(buttons[0].box), {"before": state})
        switch = completed_data(argv.task_detail.nodes, "Shop.SwitchView")
        before = switch["before"] if switch is not None else state
        if (current_round, funds) != (before["round"], before["funds"]):
            return None
        return receipt({"before": before, "after": state, "clicked": switch is not None})


def set_shop_open(tasker: Tasker, expanded: bool) -> dict:
    """Set the shop view while preserving round and funds."""
    if type(expanded) is not bool:
        raise ValueError("The desired expanded state must be a boolean")
    recognition = ShopViewRecognition(expanded)
    with task_recognition(tasker, "ArkShopView", recognition):
        job = run_task(tasker, "Shop.SetView")
    result = completed_data(job.nodes, "Shop.ViewVerified")
    if not job.succeeded or result is None:
        raise RuntimeError("The requested shop view could not be verified")
    return result["receipt"]


class BuyRecognition(CustomRecognition):
    def __init__(self, reader: Reader, slot: int, expected_id: str | None = None,
                 expected_price: int | None = None, expected_round: int | None = None, *,
                 merge: bool = False, reward_kind: str | None = None):
        super().__init__()
        self.merge = merge  # the purchase completes a three-copy merge: the card slot may not show the sold marker
        self.reader = reader
        self.slot = slot
        self.expected_id = expected_id
        self.expected_price = expected_price
        self.expected_round = expected_round
        self.reward_kind = reward_kind

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        status = shop_status(frame, self.reader.shop_level_hint)
        if status is None:
            return None
        if frame.hit("Shop.ConfirmLevelText"):
            return reject("A shop upgrade is awaiting confirmation")
        kind = json.loads(argv.custom_recognition_param)
        if self.expected_round is not None and status[0] != self.expected_round:
            return reject(f"Expected preparation round {self.expected_round}, read {status[0]}")
        if kind in {"target", "quote"}:
            return self.target(frame, *status, quote=kind == "quote")
        purchase = completed_data(argv.task_detail.nodes, *BUY_CLICKS)
        if kind == "confirm":
            return self.confirm(frame, *status, purchase)
        return self.verify(frame, *status, purchase) if kind == "verify" and purchase is not None else None

    def target(self, frame: Frame, current_round: int, level: int, funds: int, *,
               pending: bool = False, quote: bool = False,
               card: dict | None = None) -> CustomRecognition.AnalyzeResult | None:
        mode = self.reader.read_mode(frame)
        positions = self.reader.shop_positions(mode, level)
        position = next((row for row in positions if row["engineIndex"] == self.slot), None)
        if position is None:
            return reject(f"Engine slot {self.slot} has no calibrated position for this shop")
        if pending:
            box = shop_confirm_box(frame, position)
            if box is None:
                return None
        else:
            if shop_confirm_box(frame, position) is not None:
                return reject(f"Engine slot {self.slot} already has an unrelated purchase confirmation")
            x, y = position["center"]
            box = (x, y, 1, 1)
        catalog_price = False
        if card is None:
            paid_mode = mode if self.reward_kind is None and shop_reward_phase(frame) is False else None
            card = self.reader.read_shop_slot(frame, position, reward_kind=self.reward_kind, paid_mode=paid_mode)
            if card and card["id"] and paid_mode:
                catalog_price = self.reader.fixed_shop_price(card["kind"], card["id"], paid_mode) is not None
        if pending and card is None:
            price = screen_integer(frame, "Screen.ShopCardPrice", roi=position["priceROI"])
            card = {"kind": position["kind"], "id": None, "price": price, "sold": False}
        if not card or card["sold"] or card["price"] is None:
            return reject(f"An available card and price were not verified in engine slot {self.slot}")
        if self.expected_id is not None and card["id"] != self.expected_id:
            return reject(f"Engine slot {self.slot} has {card['id']}, expected {self.expected_id}")
        if self.expected_price is not None and card["price"] != self.expected_price:
            return reject(f"Engine slot {self.slot} costs {card['price']}, expected {self.expected_price}")
        if not quote and funds < card["price"]:
            return reject(f"Engine slot {self.slot} costs {card['price']}; only {funds} funds were read")
        purchase = {
            "slot": self.slot, "screenSlot": position["screenIndex"], "round": current_round,
            "shopLevel": level, "kind": card["kind"], "id": card["id"],
            "price": card["price"], "fundsBefore": funds,
        }
        if quote:
            return receipt({**purchase, "affordable": funds >= card["price"]})
        return self.AnalyzeResult(box, {"purchase": purchase, "position": position, "catalogPrice": catalog_price})

    def confirm(self, frame: Frame, current_round: int, level: int, funds: int,
                prior: dict | None) -> CustomRecognition.AnalyzeResult | None:
        if prior is None:
            if self.expected_id is None and (self.expected_price is not None or self.expected_round is not None):
                return None
            if self.expected_id is not None and shop_reward_phase(frame) is True:
                return None
            return self.target(frame, current_round, level, funds, pending=True)
        purchase = prior["purchase"]
        if (current_round, level, funds) != (purchase["round"], purchase["shopLevel"], purchase["fundsBefore"]):
            return reject(f"Confirmation read round={current_round}, shop level={level}, funds={funds}; "
                          f"expected {purchase['round']}, {purchase['shopLevel']}, {purchase['fundsBefore']}")
        position = prior["position"]
        confirmation = shop_confirm_box(frame, position)
        if (confirmation is not None and self.expected_price is not None and self.reward_kind is None
                and not prior.get("catalogPrice")):
            price = screen_integer(frame, "Screen.ShopCardPrice", roi=position["priceROI"])
            if price != self.expected_price:
                return reject(f"The confirmation price was {price}, expected {self.expected_price}")
        return self.AnalyzeResult(confirmation, prior) if confirmation is not None else None

    def verify(self, frame: Frame, current_round: int, level: int, funds: int,
               prior: dict) -> CustomRecognition.AnalyzeResult | None:
        purchase, position = prior["purchase"], prior["position"]
        if current_round != purchase["round"] or level != purchase["shopLevel"]:
            return reject("The original preparation round and shop level were not recovered")
        sold = frame.hit("Screen.ShopSold", roi=position["soldROI"])
        if self.merge or not sold:
            if shop_reward_phase(frame) is True:
                return receipt({**purchase, "fundsAfter": funds, "sold": sold, "rewardOpened": True})
            if self.merge or purchase["price"] == 0:
                positions = self.reader.shop_positions(self.reader.read_mode(frame), level)
                if shop_reward_choices(self.reader.read_shop_slots(frame, positions)):
                    return receipt({**purchase, "fundsAfter": funds, "sold": sold, "rewardOpened": True})
        if not sold:
            if purchase["price"] > 0 and funds < purchase["fundsBefore"]:
                return receipt({**purchase, "fundsAfter": funds, "sold": False, "soldMarkerMissing": True, "merge": self.merge})
            replacement = self.reader.read_shop_slot(frame, position)
            if (purchase["id"] and replacement and replacement["id"] and replacement["id"] != purchase["id"]
                    and replacement["price"] is not None and replacement["price"] > 0):
                return receipt({**purchase, "fundsAfter": funds, "sold": False, "rewardClaimed": True})
            return reject(f"Post-click check read funds={funds}, sold=False and no verified reward offer")
        return receipt({**purchase, "fundsAfter": funds, "sold": True})


class RewardRecognition(BuyRecognition):
    def target(self, frame: Frame, current_round: int, level: int, funds: int, *,
               pending: bool = False, quote: bool = False) -> CustomRecognition.AnalyzeResult | None:
        positions = self.reader.shop_positions(self.reader.read_mode(frame), level)
        reward_phase = shop_reward_phase(frame) is True
        slots = self.reader.read_shop_slots(frame, positions, reward_kind=self.reward_kind, reward_phase=reward_phase)
        choices = shop_reward_choices(slots, min_cards=1, kind=self.reward_kind or "chess", reward_phase=reward_phase)
        offer = {str(index): card["id"] for index, card in choices}
        if offer.get(str(self.slot)) != self.expected_id:
            return reject("The requested free reward was not visible")
        result = super().target(frame, current_round, level, funds, pending=pending, quote=quote, card=slots[self.slot])
        if result is not None:
            result.detail["offer"] = offer
            result.detail["rewardPhase"] = reward_phase
        return result

    def confirm(self, frame: Frame, current_round: int, level: int, funds: int,
                prior: dict | None) -> CustomRecognition.AnalyzeResult | None:
        if prior is None:
            return self.target(frame, current_round, level, funds, pending=True)
        return super().confirm(frame, current_round, level, funds, prior)

    def verify(self, frame: Frame, current_round: int, level: int, funds: int,
               prior: dict) -> CustomRecognition.AnalyzeResult | None:
        purchase = prior["purchase"]
        if (current_round, level, funds) != (
            purchase["round"], purchase["shopLevel"], purchase["fundsBefore"],
        ):
            return None
        if shop_confirm_box(frame, prior["position"]):
            return reject("The free reward still awaits confirmation")
        phase = shop_reward_phase(frame)
        if phase is False and prior["rewardPhase"]:
            return receipt({**purchase, "fundsAfter": funds, "rewardClaimed": True})
        positions = self.reader.shop_positions(self.reader.read_mode(frame), level)
        slots = self.reader.read_shop_slots(frame, positions, reward_kind=self.reward_kind, reward_phase=phase is True)
        paid_shop = (phase is not True
                     and sum(bool(card and card["id"] and (card["price"] or 0) > 0) for card in slots) >= 2)
        choices = shop_reward_choices(slots, min_cards=1, kind=self.reward_kind or "chess", reward_phase=phase is True)
        offer = prior["offer"]
        replaced = sum(str(index) in offer and card["id"] != offer[str(index)] for index, card in choices)
        if not paid_shop and replaced < 2:
            return reject("The shop did not return to paid offers or show a new set of free rewards")
        return receipt({**purchase, "fundsAfter": funds, "rewardClaimed": True})


def pick_reward(tasker: Tasker, reader: Reader, slot: int, *, expected_id: str, expected_round: int,
                kind: str = "chess") -> dict:
    return run_purchase(tasker, reader, slot, entry="Shop.Buy", expected_id=expected_id, expected_price=0,
                        expected_round=expected_round, reward=True, reward_kind=kind)


def quote_slot(tasker: Tasker, reader: Reader, slot: int) -> dict:
    """Read the current offer without clicking the card."""
    return run_purchase(tasker, reader, slot, entry="Shop.Quote")


def buy_slot(tasker: Tasker, reader: Reader, slot: int, *, expected_id: str | None = None,
             expected_price: int | None = None, expected_round: int | None = None, merge: bool = False) -> dict:
    if expected_id is not None and (not isinstance(expected_id, str) or not expected_id.strip()):
        raise ValueError("An expected card ID must be a nonempty string")
    if expected_price is not None and (type(expected_price) is not int or expected_price < 0):
        raise ValueError("An expected price must be a nonnegative integer")
    if expected_round is not None and (type(expected_round) is not int or expected_round < 1):
        raise ValueError("An expected round must be a positive integer")
    return run_purchase(tasker, reader, slot, entry="Shop.Buy", expected_id=expected_id,
                        expected_price=expected_price, expected_round=expected_round, merge=merge)


def run_purchase(tasker: Tasker, reader: Reader, slot: int, *, entry: str,
                 expected_id: str | None = None, expected_price: int | None = None,
                 expected_round: int | None = None, reward: bool = False, merge: bool = False,
                 reward_kind: str | None = None) -> dict:
    if type(slot) is not int or not 0 <= slot < reader.slots["shop"]["capacity"]:
        raise ValueError("Slot must be a zero-based engine shop index")
    recognizer = RewardRecognition if reward else BuyRecognition
    recognition = recognizer(reader, slot, expected_id, expected_price, expected_round,
                             merge=merge, reward_kind=reward_kind)
    with task_recognition(tasker, "ArkShopBuy", recognition):
        job = run_task(tasker, entry)
    nodes = job.nodes
    terminal = "Shop.Quoted" if entry == "Shop.Quote" else "Shop.BuyVerified"
    result = completed_data(nodes, terminal)
    if job.succeeded and result is not None:
        return result["receipt"]
    if entry == "Shop.Quote":
        raise RuntimeError(f"No shop quote was verified for engine slot {slot}")
    if any(node.name in BUY_CLICKS and node.action is not None for node in nodes):
        previous = completed_data(nodes, *BUY_CLICKS)
        expected = ""
        if previous is not None:
            purchase = previous["purchase"]
            balance = purchase["fundsBefore"] - purchase["price"]
            expected = f" (round {purchase['round']}, shop level {purchase['shopLevel']}, expected funds {balance})"
        raise RuntimeError(f"Purchase attempted once; verification failed for engine slot {slot}{expected}")
    raise RuntimeError(f"No purchase was sent: The card, price or shop was not verified for engine slot {slot}")


class ShopControlRecognition(CustomRecognition):
    def __init__(self, reader: Reader, action: str, frozen: bool | None, previous_observation=None):
        super().__init__()
        self.reader = reader
        self.action = action
        self.frozen = frozen
        self.previous_observation = previous_observation
        self.reader_capture = screen_recognition(reader) if previous_observation is not None else None

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        kind = json.loads(argv.custom_recognition_param)
        if ((kind == "already" and self.action != "freeze")
                or (kind == "confirm_level" and self.action != "level")):
            return None
        frame = Frame(context, argv.image)
        if kind == "confirm_level" and not frame.hit("Shop.ConfirmLevelText"):
            return None
        known_level = self.reader.shop_level_hint if self.action != "level" or kind == "target" else None
        status = shop_status(frame, known_level)
        if status is None:
            return None
        if self.action != "level" and frame.hit("Shop.ConfirmLevelText"):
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
        prior = completed_data(argv.task_detail.nodes, *CONTROL_CLICKS)
        if kind == "verify":
            return self.verify(frame, state, prior) if prior is not None else None
        if kind == "confirm_level":
            return self.confirm_level(frame, state, prior)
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
            price = shop_upgrade_price(frame) if self.action == "level" else shop_refresh_price(frame)
            if price is None or price > state["funds"]:
                return reject(f"The {self.action} price was unreadable or exceeded the available funds")
        return self.AnalyzeResult(tuple(labels[0].box), {"before": state, "price": price})

    def confirm_level(self, frame: Frame, state: dict, prior: dict | None) -> CustomRecognition.AnalyzeResult | None:
        labels = frame.rows("Shop.ConfirmLevelText")
        if len(labels) != 1:
            return None
        price = shop_upgrade_price(frame)
        if price is None or price > state["funds"]:
            return reject("The upgrade preview level, price or balance was not verified")
        if prior is None:
            previous = self.reader.shop_level_hint
            if previous is None:
                center = shop_upgrade_center(frame)
                displayed = state["level"]
                if center is None or displayed < 2 and center < 340:
                    return reject("The previous shop level could not be recovered from the upgrade preview")
                # Level I still occupies the rightmost upgrade position until confirmation.
                previous = 1 if center >= 340 else displayed - 1
            prior = {"before": {**state, "level": previous}, "price": price}
        before = prior["before"]
        if ((state["round"], state["funds"], price) != (before["round"], before["funds"], prior["price"])
                or state["level"] not in (before["level"], before["level"] + 1)):
            return reject("The upgrade preview did not match the original level and price")
        return self.AnalyzeResult(tuple(labels[0].box), prior)

    def verify(self, frame: Frame, state: dict, prior: dict) -> CustomRecognition.AnalyzeResult | None:
        before, price = prior["before"], prior["price"]
        if self.action == "level" and frame.hit("Shop.ConfirmLevelText"):
            return reject("The shop is still showing an upgrade preview")
        expected_level = before["level"] + (self.action == "level")
        if (state["round"], state["level"]) != (before["round"], expected_level):
            return None
        if self.action == "freeze" and state["frozen"] != self.frozen:
            return reject("The freeze button did not show the requested state")
        if self.action == "refresh" and price > 0 and state["funds"] >= before["funds"]:
            return None
        result = {"receipt": {"action": self.action, "before": before, "after": state, "clicked": True}}
        if self.reader_capture is not None:
            try:
                snapshot = self.reader_capture.read_shop_update(
                    frame, *self.previous_observation, hud=(state["round"], state["funds"]),
                    verified_level=state["level"])
                if snapshot is not None:
                    slots = snapshot["self"]["shop"]["slots"]
                    if (any(card is not None for card in slots)
                            and (self.action != "refresh" or not any(card and card["sold"] for card in slots))):
                        result["observation"] = self.reader_capture.observation(frame, snapshot)
            except (OSError, RuntimeError, ValueError):
                LOG.debug("Could not build the next observation from the shop receipt frame", exc_info=True)
        return self.AnalyzeResult((0, 0, 1, 1), result)


def change_shop(tasker: Tasker, reader: Reader, action: str, *, frozen: bool | None = None,
                previous_observation: tuple[dict, dict] | None = None) -> dict:
    if action not in CONTROLS or (action == "freeze" and type(frozen) is not bool):
        raise ValueError("Specify a shop action and an explicit desired freeze state for freeze")
    recognition = ShopControlRecognition(reader, action, frozen, previous_observation)
    entry = "Shop.Refresh" if action == "refresh" else "Shop.Change"
    with task_recognition(tasker, "ArkShopControl", recognition):
        job = run_task(tasker, entry)
    nodes = job.nodes
    result = completed_data(nodes, "Shop.AlreadySet", "Shop.ControlVerified")
    if job.succeeded and result is not None:
        info = result["receipt"]
        if observed := result.get("observation"):
            if portraits := observed.get("portraits"):
                reader.save_shop_portraits(portraits)
            info = {**info, "shopObservation": observed["state"]}
        return info
    if any(node.name in CONTROL_CLICKS and node.action is not None for node in nodes):
        previous = completed_data(nodes, *CONTROL_CLICKS)
        if previous is not None:
            before, price = previous["before"], previous["price"]
            raise RuntimeError(f"Shop {action} outcome is unverified after a click from {before} with price {price}")
        raise RuntimeError(f"Shop {action} outcome is unverified: The click did not complete")
    error = ShopLevelNotSent if action == "level" else RuntimeError
    raise error(f"No {action} click was sent: The shop state, button or price was not verified")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("open", "close", "quote", "buy", *CONTROLS))
    parser.add_argument("--slot", type=int, help="Zero-based engine shop index for quote or buy")
    parser.add_argument("--expected-id")
    parser.add_argument("--expected-price", type=int)
    parser.add_argument("--expected-round", type=int)
    parser.add_argument("--state", choices=("on", "off"), help="Desired state for freeze")
    add_session_args(parser, catalog=CATALOG)
    args = parser.parse_args()
    if (args.action in {"buy", "quote"}) != (args.slot is not None):
        parser.error("--slot is required for buy or quote")
    if args.action != "buy" and any(value is not None for value in
                                     (args.expected_id, args.expected_price, args.expected_round)):
        parser.error("Expected ID, price and round are only available with buy")
    if (args.action == "freeze") != (args.state is not None):
        parser.error("--state on|off is required for freeze")
    try:
        screen_session = session(args.adb, args.address, args.ocr_resource, catalog=args.catalog)
        tasker, reader = screen_session.tasker, screen_session.reader
        if args.action == "buy":
            result = buy_slot(tasker, reader, args.slot, expected_id=args.expected_id,
                              expected_price=args.expected_price, expected_round=args.expected_round)
        elif args.action == "quote":
            result = quote_slot(tasker, reader, args.slot)
        elif args.action in {"open", "close"}:
            result = set_shop_open(tasker, args.action == "open")
        else:
            frozen = None if args.state is None else args.state == "on"
            result = change_shop(tasker, reader, args.action, frozen=frozen)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
