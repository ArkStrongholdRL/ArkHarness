"""Commander actions that the live pipeline can submit."""

from ..core.actions import HAND

GRANT_BANDS = ("band_rich", "band_closeout", "band_kazimier", "band_ursus")
CLICK_BANDS = ("band_price", "band_fund", "band_support", "band_high", "band_equipment", *GRANT_BANDS)
DRAG_BANDS = ("band_gain", "band_mess", "band_yan2")


def click_offer(gd, own, state):
    """Reserve enough hand space and compute the cost. The HUD supplies actual readiness."""
    band, shop, rnd = state.band_id, own["shop"], state.round
    if (state.active_command_round == rnd or state.click_skipped_round == rnd or state.shop_level_uncertain
            or shop.get("rewardOffer") or shop.get("rewardPending")
            or shop.get("rewardPhase") is not False or shop.get("levelPreview")
            or (own.get("command") or {}).get("swapped")):
        return None
    skill = next((s for s in gd.band(band)["skills"]
                  if s["type"] == "ACTIVE" and s.get("targetType") == "NO_TARGET"), None)
    if not skill:
        return None
    limit = skill["availCount"]
    if skill["availType"] == "ROUND_RESET":
        if state.click_round == rnd and state.click_uses >= limit:
            return None
    elif skill["availType"] == "COOLDOWN":
        # At least one round. The HUD determines when the random cooldown ends.
        if state.click_round == rnd:
            return None
    elif skill["availType"] == "ALL_LIMIT":
        if state.click_total >= limit:
            return None
    elif skill["availType"] != "DEFAULT" or limit != 0:
        return None
    free = own["hand"][:HAND].count(None)
    if band in ("band_closeout", "band_rich"):
        # Unread slots can still grant operators. A partial row cannot
        # establish capacity unless all physical slots are represented.
        slots = shop.get("slots") or ()
        layout = gd.mode.get("shopSlots", {}).get(str(shop.get("level")))
        if not layout or len(slots) != sum(layout.values()):
            return None
        cards = sum(1 for s in slots if not s or (not s.get("sold") and s.get("kind") != "item"))
        if band == "band_rich":
            # The HUD doesn't distinguish tiers. Reserve the largest possible grant.
            maximum = max(buff["bb"]["count"] for tier in gd.band(band)["skills"]
                          for buff in tier["buffs"] if buff["key"] == "skill_take_shop_char")
            cards = min(cards, maximum)
        if not cards or free < cards:
            return None
    if band in ("band_kazimier", "band_ursus") and not free:
        return None
    cost = skill["cost"]
    for buff in skill["buffs"]:
        if buff["key"] == "skill_cost_round_grow_reset_on_use":
            cost = max(0, cost - (rnd - (state.click_round or 1)) * buff["bb"]["delta"])
        elif buff["key"] == "skill_cost_reduce_on_buy_bond":
            current = (own.get("command") or {}).get("currentCost")
            if current is None and state.session:
                current = state.session.command_cost(skill["effectId"])
            # During a takeover without command history, reserve the full cost.
            if current is not None:
                cost = current
    if type(own.get("funds")) is int and own["funds"] >= cost:
        return {"bandId": band, "currentCost": cost}
    return None
