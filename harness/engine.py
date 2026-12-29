"""The in-process ArkGuardRL-Core engine: previews, rules and the squad's records."""
import json
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from threading import local

from .adapters.alpha_assets import alpha_source
from .catalog import GAME_DATA
from .config import ROOT
from .core.errors import Stop

SOLO = "mode_single_20"
SOURCE = alpha_source(ROOT)


def check_files():
    """Stop before the match when something the engine loads later is missing."""
    try:
        from arkguardrl_core.live import LiveEngine, VERSION
        if not hasattr(LiveEngine, "session"):
            raise Stop("ArkGuardRL-Core with LiveEngine.session is required")
    except ImportError as error:
        raise Stop(f"ArkGuardRL-Core is unavailable ({error}). Run uv sync --locked") from error
    if VERSION != "act3autochess@V3_1_2":
        raise Stop(f"Expected Core live data V3_1_2, got {VERSION}")
    if not (SOURCE / "data/simdata_v3_1_2_diy_p1.json").is_file():
        raise Stop(f"AlphaArk data missing or outdated in {SOURCE}. Run git submodule update --init assets/static")
    if not (GAME_DATA / "chess.json").is_file() or not (GAME_DATA / "config.json").is_file():
        raise Stop("Game data missing. Run git submodule update --init assets/static")
    from .catalog import load
    if (load().raw["config"]["version"]["id"] != VERSION
            or json.loads((GAME_DATA / "config.json").read_bytes())["version"]["id"] != VERSION):
        raise Stop("Harness catalog and Core game data must both use V3_1_2")


def mode_of(state):
    return (state.get("config") or {}).get("modeId") or SOLO


# The data of every mode loaded stays in memory (about 100 MB), so ask only for the mode being played.
@lru_cache(maxsize=1)
def engine_for(mode):
    from arkguardrl_core.live import LiveEngine
    return LiveEngine(SOURCE, GAME_DATA, mode)


_native = local()


class MatchSession:
    """Keep Core's unsendable Game on one thread across MaaFW callbacks and checkpoint saves."""

    def __init__(self, create, *args, **options):
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="live-core")

        def open_match():
            _native.match = create(*args, **options)
            return _native.match.view()

        self._view = self._worker.submit(open_match).result()

    def view(self):
        return self._view

    def save(self):
        return self._worker.submit(lambda: _native.match.save()).result()

    def invest_repeat(self, layers):
        return self._worker.submit(lambda: _native.match.invest_repeat(layers)).result()

    def command_cost(self, effect):
        command = self.view().get("command")
        if command and command["effectId"] == effect and command.get("currentCost") is not None:
            return int(command["currentCost"])
        return None

    def _update(self, method, *args, **kwargs):
        def apply():
            match = _native.match
            counter = "seq" if method == "issue" else "frame"
            result = getattr(match, method)(self._view[counter] + 1, *args, **kwargs)
            self._view = match.view()
            return result

        return self._worker.submit(apply).result()

    def observe(self, delta, **cells):
        return self._update("observe", delta, **cells)

    def sync_layout(self, **rows):
        return self._update("sync_layout", **rows)

    def issue(self, action):
        return self._update("issue", action)


def engine_view(state):
    """A shop slot the core cannot take goes in as an empty one.

    It rejects a slot without an id (sold, locked or unread), and a missing price turns the net's output non-finite.
    """
    shop = state["self"].get("shop") or {}
    if not shop.get("slots"):
        return state
    slots = [slot if slot and slot.get("id") and slot.get("price") is not None else None for slot in shop["slots"]]
    return {**state, "self": {**state["self"], "shop": {**shop, "slots": slots}}}


def squad(names, mode):
    """The self-picked operators in their policy slots, as AlphaArk trained them: (records, picks)."""
    if not names:
        return {}, {}
    pool = {row["name"]: row for row in json.loads((SOURCE / "data/pool/diy_pool.json").read_bytes())["pool"]}
    picks = {f"chess_char_5_diy{i}_a": dict(charId=row["charId"], skillIndex=row["skill"] - 1, uniEquipId=row["module"])
             for i, row in enumerate((pool[name] for name in names), 1)}
    return engine_for(mode).squad(picks), picks
