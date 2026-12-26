"""Persist the intent to mutate the device and reconcile interrupted receipts."""

from collections.abc import Callable, Iterator
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypedDict

from .errors import CardNotConfirmed
from .actions import ACT, action_name

if TYPE_CHECKING:
    from .checkpoint import GameState


INCOME_DOLL_EFFECTS = {
    "gain_coin_when_round_start", "use_equip_gain_coin_when_next_round_start", "use_equip_next_gold",
}
PROJECTION_NEXT_ROUND = "equip_round_start_upgrade_char"
PROJECTION_IMMEDIATE = "use_equip_upgrade_char"
PROJECTIONS = {PROJECTION_NEXT_ROUND, PROJECTION_IMMEDIATE}
MIMIC_RECRUIT = "use_equip_reward_same_tier"
EQUIPMENT_REWARDS = {
    "use_equip_spe_goods_first_bond": "chess",
    "use_equip_spe_goods_equip": "item",
    "equip_tier_recr_gift": "chess",
    "equip_destory_skill_pool": "command",
}
EQUIPMENT_MUTATIONS = {
    "use_equip_bond_layer": (),
    "use_equip_take_shop": ("hand", "board", "temp"),
    "equip_destory_first_bond_char": ("hand", "board", "temp"),
    MIMIC_RECRUIT: (),
    "equip_use_main_bond": (),
    "equip_use_deploy": (),
}


@dataclass(frozen=True)
class EquipmentExecution:
    effect: str | None
    reward: str | None
    dirty: tuple[str, ...]
    gain_range: tuple[int, int | None] | None
    consumes: bool
    attaches: bool

    @property
    def supported(self):
        # Random recruitment invalidates all holdings, but still uses the normal consume route.
        return self.consumes or self.effect in PROJECTIONS or self.attaches

    def income_doll(self, track, item_id, rnd):
        if self.effect in INCOME_DOLL_EFFECTS:
            return dict(id=item_id, copies=len(track._item_locs(item_id)), round=rnd,
                        recurring=self.effect == "gain_coin_when_round_start",
                        amount=track.gd.item(item_id)["params"]["count"])


def equipment_execution(item: dict) -> EquipmentExecution:
    effect = next((buff.get("key") for buff in item.get("buffs") or []), None)
    params = item.get("params") or {}
    reward = EQUIPMENT_REWARDS.get(effect)
    gain_range = None
    if effect == "equip_destory_gain_random_coin":
        gain_range = (params["min"], params["max"])
    elif effect == "equip_destory_gain_coin":
        gain_range = (max(params.get("value", 0), 0), None)
    consumes = bool(reward or gain_range or effect in INCOME_DOLL_EFFECTS
                    or effect in EQUIPMENT_MUTATIONS or effect == PROJECTION_IMMEDIATE)
    attaches = (item.get("itemType") == "EQUIP" and not consumes
                and not (item.get("kind") or "").startswith("consume_on_equip"))
    return EquipmentExecution(effect, reward, EQUIPMENT_MUTATIONS.get(effect, ()), gain_range, consumes, attaches)


def mimic_recruitment(gd, owned_ids, carrier_id: str, hand_slot: int) -> dict | None:
    """Plan a known duplicate or a random recruit confined to one free hand slot."""
    base = gd.base_id_of(carrier_id)
    copies = Counter(gd.base_id_of(cid) for cid in owned_ids if not gd.is_golden(cid))
    if copies[base] >= 2:
        if hand_slot >= 0 or copies[base] + 1 >= gd.merge_count(base) > 1:
            return {"id": base}
        return None
    tier = gd.tier_of(carrier_id)
    if hand_slot < 0 or not tier:
        return None
    if any(gd.tier_of(cid) == tier and count + 1 >= gd.merge_count(cid) > 1
           for cid, count in copies.items()):
        return None
    return {"tier": tier, "handSlot": hand_slot}


class PendingAction(TypedDict):
    action: str
    round: int | None
    areas: list[str]


class EquipmentDragCancelled(RuntimeError):
    """A pickup was cancelled before attempting any drop."""


class EquipmentDragUncleared(RuntimeError):
    """The executor could not verify that equipment dragging ended."""


class SaleNotSent(RuntimeError):
    """Sale preflight stopped before a sale click."""

    def __init__(self, message: str, *, stale_area: str | None = None):
        super().__init__(message)
        self.stale_area = stale_area


class SaleOpenFailed(SaleNotSent):
    """Controller failed to open details before reaching the sale button."""


class ShopLevelNotSent(RuntimeError):
    """Upgrade verification failed before either upgrade click was sent."""


def mask_unverified_prep_actions(mask, own: dict) -> list[dict]:
    """Restrict the policy to preparation targets the live executor can identify.

    Returns the legal actions it removed, each with its reason, for the decision log.
    """
    masked: list[dict] = []

    def hide(index: int, reason: str) -> None:
        if mask[index]:
            mask[index] = 0
            masked.append({"action": action_name(index), "reason": reason})

    slots = own["shop"].get("slots") or []
    for index in range(ACT["SELL"] - ACT["BUY"]):
        offer = slots[index] if index < len(slots) else None
        if not offer or not offer.get("id"):
            hide(ACT["BUY"] + index, "card unread")
        elif type(offer.get("price")) is not int:
            hide(ACT["BUY"] + index, "price unread")
    return masked


def recover_action(state: "GameState") -> PendingAction | None:
    """Transfer an unfinished receipt to the normal holdings recovery path."""
    action = state.pending_action
    if action is not None:
        state.dirty_areas = sorted(set(state.dirty_areas).union(action["areas"]))
        if "temp" in action["areas"]:
            state.dirty_rack_slots = None
        if action["action"] == "level":
            state.shop_level_uncertain = True
            state.pending_upgrade_round = action["round"]
        elif action["action"] == "clickCommand":
            # The input may have landed before the receipt was saved. Keep
            # the same-round lock and restart pricing from the possible use.
            state.active_command_round = action["round"]
            state.record_click(action["round"])
        state.pending_action = None
    return action


class PrepCutoff(Exception):
    """The next input has not been sent. Completed receipts remain valid."""


class SceneBoundary(PrepCutoff):
    """A device task reached a different phase before starting the command."""


@contextmanager
def device_action(state: "GameState", save: Callable[[], None], action: str,
                  areas: tuple[str, ...] = (), *, doll: dict | None = None,
                  command_merge: dict | None = None) -> Iterator[PendingAction]:
    """Save before input and after the receipt and its bookkeeping are applied."""
    if state.pending_action is not None:
        raise RuntimeError("An earlier device action still needs recovery")
    state.check_prep_time(action)
    if command_merge:
        state.pending_command_merge = command_merge
    if doll:
        if state.pending_doll:
            raise RuntimeError("An earlier doll still needs recovery")
        state.pending_doll = doll
    intent: PendingAction = {"action": action, "round": state.round, "areas": list(areas)}
    state.pending_action = intent
    save()
    try:
        yield intent
    except PrepCutoff:
        if command_merge:
            state.pending_command_merge = None
        if doll:
            state.pending_doll = None
        # A layout batch can reach the deadline between committed steps.
        state.layout_before = None
        state.layout_step = None
        state.pending_action = None
        save()
        raise
    except (ShopLevelNotSent, CardNotConfirmed):
        state.pending_action = None
        save()
        raise
    except SaleNotSent as error:
        state.pending_action = None
        if error.stale_area is not None:
            state.dirty_areas = sorted(set(state.dirty_areas) | {error.stale_area})
        save()
        raise
    except Exception as error:
        if doll and isinstance(error, EquipmentDragCancelled):
            state.pending_doll = None
        recover_action(state)
        save()
        raise
    else:
        state.pending_action = None
        save()
