"""The end-of-prep layout and the loss forecast, with AlphaArk's placement network. Every backend uses them."""
from functools import lru_cache

from ..config import settings
from ..engine import check_files, enemy_scale, engine_for, engine_view, mode_of
from .alpha_assets import PLACEMENT, read_weight
from .alpha_nets import PlacementNet


@lru_cache(maxsize=1)
def placement():
    from arkguardrl_core.live import Placement
    net = PlacementNet(read_weight(settings("paths").models / "alpha-ark" / PLACEMENT))
    return Placement(net.vocabulary, net.decode)


def prepare():
    """Stop before the match when something it needs later is missing."""
    check_files()
    placement()


def evaluate(state, actions=()):
    return engine_for(mode_of(state)).evaluate(engine_view(state), placement(), actions, enemyScale=enemy_scale(state))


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
