"""Opening observations and the explicit rule strategy for adapters without a draft head."""
from ..core.actions import HAND, TEMP
from ..core.shop_derive import refresh_price, upgrade_price

NEWSIM_TRAINING_COMMANDERS = ("band_jesica", "band_takecare", "band_bonus")
NEWSIM_COMMANDER_SOURCE = "newsim-training-band-rule"


def opening_view(gd):
    """PlayerState before startRound(1), including every unoccupied slot."""
    economy = gd.raw["config"]["economy"]
    return {
        "hand": [None] * HAND, "temp": [None] * TEMP, "board": [], "bonds": [],
        "funds": 0, "deployCount": 0, "deployCap": economy["deployCap"], "stashCount": 0,
        "shop": {"level": 1, "maxLevel": gd.mode["maxShopLevel"], "slots": [],
                 "upgradePrice": upgrade_price(gd, 1, 1, 1), "refreshPrice": refresh_price(gd),
                 "freeRefreshes": 0, "frozen": False},
    }


def rule_commander(gd, state, game, rules, seed, rng, newsim):
    if newsim:
        # Live matches do not expose the simulator seed. Use a reproducible match sequence.
        ids = NEWSIM_TRAINING_COMMANDERS
        offset = abs(seed + game) % len(ids)
        allowed = set(gd.band_ids())
        ordered = [band for band in ids[offset:] + ids[:offset] if band in allowed] or sorted(allowed)
        options = {gd.band(band)["name"]: band for band in ordered}
        return ordered[0], options, {"source": NEWSIM_COMMANDER_SOURCE, "allowed": ordered,
                                     "rotation": offset, "forced": ordered[0], "pairs": []}
    weights = rules.band_weights(state)
    band = weights.get("forced") or rules.band_pick(weights, rng)
    scores = dict(weights["pairs"])
    passive = {}
    for key in sorted(gd.band_ids(), key=lambda key: scores.get(key, 1), reverse=True):
        info = gd.band(key)
        skills = info.get("skills") or []
        if scores.get(key, 1) > 0 and skills and all(skill.get("type") == "PASSIVE" for skill in skills):
            passive[info["name"]] = key
    return band, passive, weights
