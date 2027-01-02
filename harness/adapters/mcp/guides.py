"""Match local guide stages to the MCP player's tracked roster."""

from functools import lru_cache

from tools.guide_rag.guide_mcp import local_index
from tools.guide_rag.guide_rag import stage_index


def recommendations(st, gd):
    me, match = st["self"], st["match"]
    chess, bonds = gd.raw["chess"], gd.raw["bonds"]

    def names(area):
        return frozenset(
            name
            for piece in me.get(area) or []
            if piece and piece.get("kind") == "chess"
            if (name := chess.get(piece.get("id"), {}).get("name"))
        )

    board = names("board")
    bench = (names("hand") | names("temp")) - board
    disabled = frozenset(bonds[key]["name"] for key in match["unavailableBonds"] if key in bonds)
    core = (
        frozenset(
            bond["name"]
            for entry in me.get("bonds") or []
            if entry and entry.get("active")
            if (bond := bonds.get(entry.get("bondId"))) and bond.get("isCore")
        )
        - disabled
    )
    band = me.get("bandId")
    if not (board or bench or core or band):
        return []
    return rank(local_index(), match["round"], band, board, bench, core, disabled)


@lru_cache(maxsize=32)
def rank(index, rnd, band, board, bench, core, disabled):
    """Recompute on roster/round changes, reuse results across shop refreshes."""
    candidates = []
    for doc in index.docs:
        if doc["kind"] != "guide" or not doc["stages"]:
            continue
        stages = doc["stages"]
        stage = stages[stage_index(stages, rnd)]
        overview = stages[0] if not any(stages[0]["r"]) else stage
        route = set(overview["season"]) | set(stage["season"])
        if disabled.intersection(route | set(stage["regular"]) | set(overview["regular"])):
            continue
        operators = {op["name"] for op in stage["ops"] if op.get("name")}
        deployed, held = board & operators, bench & operators
        shared = core & route
        commander = bool(band) and any(c["id"] == band for c in doc["commander"])
        if not operators or not (shared or deployed or held or commander):
            continue
        start, end = stage["r"]
        in_stage = (start or 0) <= rnd <= (end or 0)
        # Favour active core bonds and deployed operators over unplayed cards.
        coverage = len(deployed | held) / len(operators)
        score = 5 * len(shared) + 3 * len(deployed) + len(held) + 2 * commander + 2 * in_stage + 3 * coverage
        candidates.append(
            (
                score,
                doc["likes"],
                {
                    "guideId": doc["id"],
                    "title": doc["title"][:80],
                    "rounds": stage["r"] if any(stage["r"]) else None,
                    "commanderMatch": commander,
                    "matchedBonds": sorted(shared),
                    "deployed": sorted(deployed),
                    "inHand": sorted(held),
                    "missing": sorted(operators - board - bench),
                },
            )
        )
    candidates.sort(key=lambda item: item[:2], reverse=True)
    return [entry for _, _, entry in candidates[:2]]


def opening_recommendations(state, gd, options):
    """Compare groups separately, without presenting candidate bonds as already active."""
    match = state["match"]
    groups = match["bondChoice"]["groups"]
    picked = match["bondChoice"]["picked"]
    choices = options if picked is None else [{"group": picked, "unavailableBonds": match["unavailableBonds"]}]
    suggestions = []
    for option in choices:
        group = option["group"]
        disabled = frozenset(gd.bond(k)["name"] for k in option["unavailableBonds"] if gd.bond(k))
        available = frozenset(gd.bond(k)["name"] for k in groups[group] if gd.bond(k)) - disabled
        hits = rank(local_index(), 1, state["self"].get("bandId"), frozenset(), frozenset(), available, disabled)
        for hit in hits[:1 if picked is None else 2]:
            suggestions.append(dict(group=group, guideId=hit["guideId"], title=hit["title"],
                                    routeBonds=hit["matchedBonds"], commanderMatch=hit["commanderMatch"]))
    return suggestions
