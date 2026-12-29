"""Core formation and loss forecasts shared by decision backends."""
from functools import cache

from ..config import settings
from ..engine import check_files, enemy_scale, engine_for, engine_view, mode_of
from .alpha_assets import FORMATION


@cache
def placement(factory=None):
    if factory is not None:
        return factory()
    from arkguardrl_core.live import Formation
    return Formation(settings("paths").models / "alpha-ark" / FORMATION)


def prepare(factory=None):
    check_files()
    placement(factory)


def evaluate(state, actions=(), *, factory=None):
    engine = engine_for(mode_of(state))
    return engine.evaluate(engine_view(state), placement(factory), actions, enemyScale=enemy_scale(state))


def layout(state, *, fill=False, factory=None, seconds=0):
    """Only the default end-turn planner spends time comparing candidate formations."""
    options = {}
    if factory is None and seconds > 0:
        options.update(rehearse=(16, 6), seconds=seconds, enemyScale=enemy_scale(state))
    planner = placement(factory)
    result = engine_for(mode_of(state)).layout(engine_view(state), planner, fill=fill, **options)
    if "source" in result:
        result["candidateSource"] = result.pop("source")
    result["source"] = "formation-v2" if factory is None else type(planner).__name__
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
    return dict(board=board, ops=ops, adapterLayout=result)
