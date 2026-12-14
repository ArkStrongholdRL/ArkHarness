"""Device-independent solo briefing, opening options and draft constraints."""
from itertools import combinations

from .actions import HAND, TEMP
from .bond_derive import merge_disabled_bonds
from .errors import Stop
from .shop_derive import refresh_price, upgrade_price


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


def solo_view(gd, briefing):
    groups = (briefing.get("bondChoice") or {}).get("groups") or briefing.get("groups")
    if not groups or len(groups) != 2:
        raise Stop(f"briefing groups not read: {briefing}")
    config = {"modeId": gd.mode_id, "difficulty": gd.difficulty, "lastRound": gd.last_round,
              "bossRound": gd.boss_round, "hiddenRound": gd.hidden_round,
              "hasHiddenBossPool": any(w > 0 for w in (gd.mode.get("hiddenBossWeights") or {}).values())}
    disabled = merge_disabled_bonds(briefing.get("disabledBonds"), briefing["disabledAddonBonds"])
    match = {"round": 0, "disabledBonds": disabled, "bossId": briefing.get("bossId"),
             "bondChoice": {"groups": groups, "picked": None}}
    return {"config": config, "match": match, "self": opening_view(gd)}


def group_options(match, target=None):
    groups = match["bondChoice"]["groups"]
    # The unhighlighted group is disabled only in the preview.
    fixed = set(match.get("disabledBonds") or ()).difference(*groups)
    options = []
    for i in (0, 1):
        disabled = fixed.union(groups[1 - i])
        if target not in disabled:
            options.append(dict(name="bondGroup", group=i, disabledBonds=sorted(disabled)))
    if not options:
        raise Stop(f"Target bond {target} is disabled in this briefing")
    return sorted(fixed), options


def commander_options(gd, portraits):
    # The live executor cannot activate commander skills.
    options = []
    for key in gd.band_ids():
        band = gd.band(key)
        skills = band.get("skills") or []
        if (gd.band_allowed(key) and band["name"] in portraits and skills
                and all(skill.get("type") == "PASSIVE" for skill in skills)):
            options.append(dict(name="commander", bandId=key))
    if not options:
        raise Stop("No supported solo commander portraits are available")
    return options


def squad_options(names):
    # Choose the complete set before sending any input. The empty set keeps the current squad.
    return [dict(name="squad", picks=list(picks)) for n in range(3) for picks in combinations(names, n)]


def select_option(backend, phase, state, options):
    if len(options) == 1:
        return options[0]
    index = backend.choose_opening(phase, state, options)
    if type(index) is not int or not 0 <= index < len(options):
        raise Stop(f"Invalid {phase} choice: {index!r}")
    return options[index]
