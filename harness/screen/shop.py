"""Operate the expanded shop through guarded MaaFramework pipelines."""

import argparse
import json
import logging

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..core.execution import ShopLevelNotSent
from .capture import add_session_args, session
from .native import Frame, completed_data
from .session import run as run_task, task_recognition
from .read import (
    CATALOG, Reader, ScreenRecognition, expanded_shop_level, screen_integer,
    shop_frozen,
    shop_confirm_box, shop_reward_choices, shop_reward_phase, shop_upgrade_index, upgrade_index,
)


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
            state = self.read_shop_update(frame, self.previous, self.mode, allow_reward=True)
        except (OSError, RuntimeError, ValueError) as error:
            return self.AnalyzeResult((0, 0, 1, 1), {"error": str(error)})
        if state is None:
            return None
        shop = state["self"]["shop"]
        phase = bool(shop.get("rewardPending"))
        cards = shop["slots"]
        choices = shop_reward_choices(cards, min_cards=1, kind=self.kind, reward_phase=phase)
        self.last_offer = self.observation(frame, state, mode=self.mode, collect=bool(choices))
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


def shop_status(frame: Frame, known_level: int | None = None) -> tuple[int, int, int] | None:
    if not frame.hit("Rest.Text") or not frame.hit("Shop.Expanded"):
        return None
    current_round = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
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
        if kind not in {"switch", "already"}:
            return None
        expanded = self.expanded if kind == "already" else not self.expanded
        label = "Shop.CollapseText" if expanded else "Shop.ExpandText"
        buttons = frame.rows(label)
        if len(buttons) != 1 or (not expanded and frame.hit("Shop.Expanded")):
            return None
        if not frame.hit("Rest.Text") or frame.scene() != "preparation" or frame.hit("Shop.DismissibleDetails"):
            return None
        current_round = screen_integer(frame, "Round.Number", r"回合([0-9]+)")
        funds = screen_integer(frame, "Screen.Funds")
        if current_round is None or funds is None:
            return None
        state = {"round": current_round, "funds": funds, "expanded": expanded}
        if kind == "switch":
            return self.AnalyzeResult(tuple(buttons[0].box), {"before": state})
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
                 reward_kind: str | None = None):
        super().__init__()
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
        kind = json.loads(argv.custom_recognition_param)
        status = shop_status(frame, self.reader.shop_level_hint)
        if status is None:
            return None
        if frame.hit("Shop.ConfirmLevelText"):
            return reject("A shop upgrade is awaiting confirmation")
        if self.expected_round is not None and status[0] != self.expected_round:
            return reject(f"Expected preparation round {self.expected_round}, read {status[0]}")
        if kind in {"target", "quote"}:
            return self.target(frame, *status, quote=kind == "quote")
        if kind == "confirm":
            return self.confirm(frame, *status)
        return None

    def target(self, frame: Frame, current_round: int, level: int, funds: int, *,
               pending: bool = False, quote: bool = False) -> CustomRecognition.AnalyzeResult | None:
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
        phase = shop_reward_phase(frame)
        if not quote and phase is not None and phase != (self.reward_kind is not None):
            return reject("The selected action does not match the current shop phase")
        paid_mode = mode if self.reward_kind is None and phase is False else None
        card = self.reader.read_shop_slot(frame, position, reward_kind=self.reward_kind,
                                         reward_phase=phase is True,
                                         paid_mode=paid_mode)
        if self.reward_kind and card and card["kind"] != self.reward_kind:
            return reject("The selected reward has a different kind")
        if pending and card is None and phase is not True and self.expected_id is None:
            price = screen_integer(frame, "Screen.ShopCardPrice", roi=position["priceROI"])
            card = {"kind": None, "id": None, "price": price, "sold": False}
        if not card or card["sold"] or card["price"] is None:
            return reject(f"An available card and price were not verified in engine slot {self.slot}")
        if self.expected_id is not None and card["id"] != self.expected_id:
            return reject(f"Engine slot {self.slot} has {card['id']}, expected {self.expected_id}")
        if self.expected_price is not None and card["price"] != self.expected_price:
            return reject(f"Engine slot {self.slot} costs {card['price']}, expected {self.expected_price}")
        purchase = {
            "slot": self.slot, "screenSlot": position["screenIndex"], "round": current_round,
            "shopLevel": level, "kind": card["kind"], "id": card["id"],
            "price": card["price"], "fundsBefore": funds,
        }
        if quote:
            return receipt({**purchase, "affordable": funds >= card["price"]})
        if pending:
            purchase["pendingConfirmation"] = True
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
                             reward_kind=reward_kind)
    with task_recognition(tasker, "ArkShopBuy", recognition):
        job = run_task(tasker, entry)
    nodes = job.nodes
    if entry == "Shop.Quote":
        result = completed_data(nodes, "Shop.Quoted")
        if job.finished("Shop.Quoted") and result is not None:
            return result["receipt"]
        raise RuntimeError(f"No shop quote was read for engine slot {slot}")
    if job.finished("Shop.Submitted") and (prior := completed_data(nodes, *BUY_CLICKS)):
        purchase = prior["purchase"]
        result = {**purchase, "fundsAfter": purchase["fundsBefore"] - purchase["price"]}
        if reward:
            return {**result, "rewardClaimed": True}
        return {**result, "sold": True, "merge": merge}
    raise RuntimeError(f"Shop purchase did not complete for engine slot {slot}")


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
        labels = frame.rows("Shop.ConfirmLevelText")
        if len(labels) != 1:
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
        return self.AnalyzeResult(tuple(labels[0].box), prior)

def submit_shop_control(tasker: Tasker, action: str, state: dict) -> dict:
    """Translate a decision from the expanded shop observation into a Pipeline task."""
    own = state["self"]
    shop = own["shop"]
    level = shop["level"]
    before = {"round": state["match"]["round"], "level": level, "funds": own["funds"]}
    if action == "level":
        entry = f"Shop.RequestUpgrade.{upgrade_index(level)}"
        price = shop.get("upgradePrice")
    else:
        entry = "Shop.RequestRefresh"
        price = shop.get("refreshPrice")
    if not run_task(tasker, entry).finished("Shop.Submitted"):
        raise RuntimeError(f"Shop {action} input did not complete")
    after = {**before, "level": level + (action == "level"),
             "funds": before["funds"] - price if price is not None else None}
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
        after = {**before, "funds": before["funds"] - price, "level": before["level"] + (action == "level")}
        if action == "freeze":
            after["frozen"] = frozen
        return {"action": action, "before": before, "after": after, "clicked": True}
    if any(node.name in CONTROL_CLICKS and node.action is not None for node in nodes):
        raise RuntimeError(f"Shop {action} click did not complete")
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
