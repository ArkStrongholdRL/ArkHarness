"""The in-process ArkGuardRL-Core engine: previews, forecasts, layouts and the squad's records."""
import hashlib
import json
from functools import lru_cache

from .adapters.alpha_assets import DIGESTS, PLACEMENT, alpha_source
from .catalog import GAME_DATA
from .config import ROOT, settings
from .core.errors import Stop

SOLO = "mode_single_20"
SOURCE = alpha_source(ROOT)
# Enemy HP, move speed, attack and attack speed bonus in rounds 1 to 15 of solo regulation 20, measured in live matches.
ENEMY_SCALE = (
    (1.2, 1.0, 1.1, 10), (1.44, 1.0, 1.21, 15), (1.44, 1.3, 1.21, 15), (1.73, 1.3, 1.33, 15), (2.25, 1.3, 1.33, 15),
    (2.7, 1.3, 1.46, 15), (3.23, 1.3, 1.61, 15), (3.88, 1.3, 1.77, 15), (4.85, 1.3, 1.77, 15), (6.31, 1.3, 1.77, 15),
    (7.57, 1.3, 1.95, 25), (9.84, 1.3, 1.95, 25), (10.23, 1.3, 1.95, 30), (12.28, 1.3, 2.14, 30), (15.96, 1.3, 2.14, 30),
)


def check_files():
    """Stop before the match when something the engine loads later is missing."""
    try:
        import arkguardrl_core.live  # noqa: F401
    except ImportError as error:
        raise Stop(f"ArkGuardRL-Core is unavailable ({error}). Run uv sync --locked") from error
    if not (SOURCE / "data/simdata_v3_1_1_diy_p1.json").is_file():
        raise Stop(f"AlphaArk data missing or outdated in {SOURCE}. Move that folder away, then run python tools/install_alpha_ark.py")
    if not (GAME_DATA / "chess.json").is_file():
        raise Stop("Game data missing. Run git submodule update --init assets/static")
    check_weight(placement())


def check_weight(path):
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != DIGESTS[path.name]:
        raise Stop(f"Missing or invalid AlphaArk weight: {path}")


def placement():
    return settings("paths").models / "alpha-ark" / PLACEMENT


def mode_of(state):
    return (state.get("config") or {}).get("modeId") or SOLO


def enemy_scale(state):
    rnd = state["match"]["round"]
    return ENEMY_SCALE[rnd - 1] if mode_of(state) == SOLO and 1 <= rnd <= len(ENEMY_SCALE) else None


# The data of every mode loaded stays in memory (about 100 MB), so ask only for the mode being played.
@lru_cache(maxsize=1)
def engine_for(mode):
    from arkguardrl_core.live import LiveEngine
    return LiveEngine(SOURCE, GAME_DATA, generator=placement(), mode=mode)


def engine_view(state):
    """A shop slot the core cannot take goes in as an empty one.

    It rejects a slot without an id (sold, locked or unread), and a missing price turns the net's output non-finite.
    """
    shop = state["self"].get("shop") or {}
    if not shop.get("slots"):
        return state
    slots = [slot if slot and slot.get("id") and slot.get("price") is not None else None for slot in shop["slots"]]
    return {**state, "self": {**state["self"], "shop": {**shop, "slots": slots}}}


def evaluate(state, actions=()):
    return engine_for(mode_of(state)).evaluate(engine_view(state), actions, enemyScale=enemy_scale(state))


def layout(state, *, fill=False):
    """The board to leave the prep with, as the end turn takes it: {board, ops, adapterLayout}."""
    result = engine_for(mode_of(state)).layout(engine_view(state), fill=fill)
    own = state["self"]
    pieces = {p["uid"]: p for p in (*own["board"], *own["hand"]) if p}
    board = []
    for uid, tile, direction in result.pop("plan"):
        row, col = map(int, tile.split(","))
        board.append(dict(pieces[uid], row=row, col=col, dir=direction))
    for key, owner, tile, direction in result.pop("summons", ()):
        row, col = map(int, tile.split(","))
        board.append(dict(kind="token", id=key, ownerUid=owner, row=row, col=col, dir=direction))
    ops = [dict(op="equip", item=item, target=target) for item, target in result.pop("equips", ())]
    return dict(board=board, ops=ops, adapterLayout=dict(source="alpha-ark", **result))


def squad(names, mode):
    """The self-picked operators in their policy slots, as AlphaArk trained them: (records, picks)."""
    if not names:
        return {}, {}
    pool = {row["name"]: row for row in json.loads((SOURCE / "data/pool/diy_pool.json").read_bytes())["pool"]}
    picks = {f"chess_char_5_diy{i}_a": dict(charId=row["charId"], skillIndex=row["skill"] - 1, uniEquipId=row["module"])
             for i, row in enumerate((pool[name] for name in names), 1)}
    return engine_for(mode).squad(picks), picks
