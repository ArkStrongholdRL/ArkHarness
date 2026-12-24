"""Rule strategy for adapters without an opening head."""
from ..core.opening import opening_view

TRAINING_COMMANDERS = ("band_jesica", "band_takecare", "band_bonus")


def rule_commander(gd, game, seed):
    # Live matches do not expose the simulator seed. Use a reproducible match sequence.
    ids = TRAINING_COMMANDERS
    offset = abs(seed + game) % len(ids)
    allowed = set(gd.band_ids())
    ordered = [band for band in ids[offset:] + ids[:offset] if band in allowed] or sorted(allowed)
    options = {gd.band(band)["name"]: band for band in ordered}
    return ordered[0], options, {"source": "training-band-rule", "allowed": ordered,
                                 "rotation": offset, "forced": ordered[0], "pairs": []}
