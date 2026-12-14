"""Rule strategy for adapters without an opening head."""
from ..core.opening import opening_view

NEWSIM_TRAINING_COMMANDERS = ("band_jesica", "band_takecare", "band_bonus")
NEWSIM_COMMANDER_SOURCE = "newsim-training-band-rule"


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
