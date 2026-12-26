"""Commander actions that the live pipeline can submit."""

from ..core.actions import HAND

CLICK_BANDS = ("band_support", "band_closeout", "band_ursus")
DRAG_BANDS = ("band_gain", "band_mess", "band_yan2")


def click_offer(gd, own, state):
    """Reserve enough hand space and compute the cost. The HUD supplies actual readiness."""
    band, shop, rnd = state.band_id, own["shop"], state.round
    if (state.shop_level_uncertain or shop.get("rewardOffer") or shop.get("rewardPending")
            or shop.get("rewardPhase") is not False or shop.get("levelPreview")
            or (own.get("command") or {}).get("swapped")):
        return None
    skill = next((s for s in gd.band(band)["skills"]
                  if s["type"] == "ACTIVE" and s.get("targetType") == "NO_TARGET"), None)
    if not skill or (state.click_round == rnd and state.click_uses >= (skill["availCount"] or 1)):
        return None
    free = HAND - sum(map(bool, own["hand"][:HAND]))
    cards = sum(1 for s in shop.get("slots") or () if s and not s.get("sold") and s.get("kind") == "chess")
    if free < {"band_closeout": max(cards, 1), "band_ursus": 1}.get(band, 0):
        return None
    cost = skill["cost"]
    for buff in skill["buffs"]:
        if buff["key"] == "skill_cost_round_grow_reset_on_use":
            cost = max(0, cost - (rnd - (state.click_round or 1)) * buff["bb"]["delta"])
        elif buff["key"] == "skill_cost_reduce_on_buy_bond":
            cost = max(0, cost - state.command_discount)
    if type(own.get("funds")) is int and own["funds"] >= cost:
        return {"bandId": band, "currentCost": cost}
    return None
