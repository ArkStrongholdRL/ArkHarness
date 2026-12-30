"""The end-of-prep layout and the loss forecast, with AlphaArk's placement network. Every backend uses them."""
import json
from functools import lru_cache

from ..config import settings
from ..engine import SOURCE, check_files, engine_for, engine_view, mode_of
from .alpha_assets import DIGESTS, PLACEMENT
from .networks import PlacementNet, read_weight


@lru_cache(maxsize=1)
def placement_net():
    net = PlacementNet(read_weight(settings("paths").models / "alpha-ark" / PLACEMENT, DIGESTS[PLACEMENT]))
    # The pinned v0.2.0 export predates V3_1_2. Its placement tables are identical
    # across these two releases. Keep the learned index order and reject any other table.
    tab = net.vocabulary
    if PLACEMENT == "placement-v0.2.0.genrs" and tab["version"] == "act3autochess@V3_1_1":
        read_weight(SOURCE / "engine/tables_v3_1_2.json",
                    "036d2e2ea17a72a6e736a7f4c5fb995cdf5d7d3d569fb053c0174c588ac5abcf")
        tab["version"] = "act3autochess@V3_1_2"
    return net


@lru_cache(maxsize=2)
def placement(fixed=False):
    from arkguardrl_core.live import Placement

    # evaluate normally runs Placement again. Keep the exact candidate under comparison.
    def current(inputs):
        return inputs["cur_t"].tolist(), inputs["cur_d"].tolist()

    net = placement_net()
    return Placement(json.dumps(net.vocabulary), current if fixed else net.decode)


def prepare():
    """Stop before the match when something it needs later is missing."""
    check_files()
    placement()


def evaluate(state, actions=(), *, fixed=False):
    planner = placement(fixed=True) if fixed else placement()
    return engine_for(mode_of(state)).evaluate(engine_view(state), planner, actions)


def layout(state, *, fill=False):
    """The board to leave the prep with, as the end turn takes it: {board, ops, adapterLayout}."""
    result = engine_for(mode_of(state)).layout(engine_view(state), placement(), fill=fill)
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
