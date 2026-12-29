"""Commander actions that the live pipeline can submit."""

from ..core.actions import HAND

GRANT_BANDS = ("band_rich", "band_closeout", "band_kazimier", "band_ursus")
CLICK_BANDS = ("band_price", "band_fund", "band_support", "band_high", "band_equipment", *GRANT_BANDS)
DRAG_BANDS = ("band_gain", "band_mess", "band_yan2")


def click_offer(gd, own, state, command):
    """Check the physical space needed to send the command offered by Core."""
    band, shop, rnd = state.band_id, own["shop"], state.round
    if (state.active_command_round == rnd or state.click_skipped_round == rnd or state.shop_level_uncertain
            or shop.get("rewardOffer") or shop.get("rewardPending")
            or shop.get("rewardPhase") is not False or shop.get("levelPreview")
            or (own.get("command") or {}).get("swapped")):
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
    return {"bandId": band, "currentCost": int(command["currentCost"])}
