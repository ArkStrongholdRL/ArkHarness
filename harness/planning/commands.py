"""When to spend a no-target command in place of an economy action."""

from ..core.actions import HAND


def click_choice(gd, st, state, choice):
    own, rnd = st["self"], st["match"]["round"]
    band, shop = own.get("bandId"), own["shop"]
    if (not band or band != state.band_id or rnd != state.round or state.click_blocked_round == rnd
            or state.dirty_areas or state.pending_purchase or state.projected_trade or state.reconnecting
            or state.pending_equipment_reward or state.pending_mimic_recruit or state.shop_level_uncertain
            or shop.get("rewardOffer") or shop.get("rewardPending") or shop.get("rewardPhase") is not False
            or shop.get("levelPreview") or (own.get("command") or {}).get("swapped")):
        return None
    # The HUD supplies readiness, including cooldowns and spending-based
    # unlocks. Allow space for the largest grant when the tier is unknown.
    skills = [s for s in gd.band(band)["skills"] if s["type"] == "ACTIVE"]
    if not skills or any(s.get("targetType") != "NO_TARGET" for s in skills):
        return None
    skill = skills[-1]
    uses = state.click_uses if state.click_round == rnd else 0
    if skill["availType"] == "ALL_LIMIT":
        uses = state.click_uses
    # For repeatable commands the price resets on use. Limit those to
    # one planned purchase per round instead of immediately buying again.
    if uses >= (skill["availCount"] or 1):
        return None

    cost = skill["cost"]
    for buff in skill["buffs"]:
        if buff["key"] == "skill_cost_round_grow_reset_on_use":
            since = state.click_round or 1
            cost = max(0, cost - (rnd - since) * buff["bb"]["delta"])
        elif buff["key"] == "skill_cost_reduce_on_buy_bond":
            cost = max(0, cost - state.command_discount)
    if type(own.get("funds")) is not int or own["funds"] < cost:
        return None

    slots = [s for s in shop.get("slots") or () if s and not s.get("sold") and s.get("id")]
    cards = [s for s in slots if s["kind"] == "chess"]
    free = HAND - sum(map(bool, own["hand"][:HAND]))
    refresh = choice["kind"] == "refresh" and shop.get("refreshPrice") == 1
    if band == "band_price":
        use = any(s["kind"] == "item" and (s.get("price") or 0) > 0 for s in slots)
    elif band == "band_fund":
        use = True
    elif band == "band_support":
        use = refresh
    elif band == "band_high":
        use = refresh and bool(own["board"]) and own["funds"] > cost
    elif band == "band_equipment":
        use = refresh and any(s["kind"] == "item" for s in slots)
    elif band == "band_rich":
        use = bool(cards) and free >= min(len(cards), skill["buffs"][0]["bb"]["count"])
    elif band == "band_closeout":
        use = (bool(cards) and free >= len(cards)
               and cost <= sum(s.get("price") or 0 for s in cards))
    elif band in ("band_kazimier", "band_ursus"):
        use = free > 0 and cost <= 2
    else:
        return None
    if use:
        return dict(name="clickCommand", bandId=band, cost=cost)
    return None
