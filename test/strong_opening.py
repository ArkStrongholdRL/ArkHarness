"""Offline opening observations and deterministic inference. Run with python -m test.strong_opening."""

from types import SimpleNamespace
from unittest.mock import patch

from harness.catalog import NEWSIM_CATALOG, load
from harness.core.checkpoint import GameState
from harness.config import settings
from harness.decision import resolve_policy
from harness.live import Live
from harness.strong import WEIGHT, StrongBackend, StrongPolicy, opening_view


def main():
    gd = load(NEWSIM_CATALOG).for_mode("mode_single_20")
    own = opening_view(gd)
    shop = own["shop"]
    if own["hand"] != [None] * 10 or own["temp"] != [None] * 5 or own["funds"] != 0:
        raise ValueError(own)
    fields = ("level", "maxLevel", "upgradePrice", "refreshPrice", "freeRefreshes")
    if tuple(shop[key] for key in fields) != (1, 6, 5, 1, 0):
        raise ValueError(shop)

    models = settings("paths").models
    policy = StrongPolicy(resolve_policy(models / WEIGHT, models))
    live = Live.__new__(Live)
    live.a = SimpleNamespace(seed=0)
    live.rules = live.rng = None
    live.gd = gd
    live.backend = StrongBackend(policy)
    live.backend.configure(gd)
    live.reader = SimpleNamespace()
    live.state = GameState()
    live.facts = {}
    live.primary_poll = None
    live.game_checkpoints = lambda: []
    live.save = lambda: None

    # Recorded game00. Preview group 0, then exercise both explicit change and confirmation.
    groups = [["siracusaShip", "lethaniaShip", "kjeragShip", "iberiaShip", "egirShip"],
              ["ursusShip", "sargonShip", "kazimierzShip", "yanShip", "victoriaShip"]]
    addon = ["arcaneShip", "docShip", "miraShip", "skillfulShip", "swiftShip", "visiShip"]
    live._briefing = dict(modeId=gd.mode_id, groups=groups, previewSelected=0, bossId="boss_2",
                          disabledBonds=groups[1], disabledAddonBonds=addon)
    for action, picked in [({"t": "g.infoReady"}, 0), ({"t": "g.bondGroup", "idx": 1}, 1)]:
        with patch.object(policy, "opening", side_effect=[action, {"bandId": "band_bonus"}]) as calls:
            live.io_encode_opening()
        info, draft = (call.args[0]["match"] for call in calls.call_args_list)
        if info["bondChoice"]["picked"] is not None or info["disabledBonds"] != sorted(addon):
            raise ValueError(info)
        if draft["bondChoice"]["picked"] != picked or draft["disabledBonds"] != sorted(addon + groups[1 - picked]):
            raise ValueError(draft)

    with patch.object(policy.net, "act_single", wraps=policy.net.act_single) as net:
        live.io_encode_opening()
        flags = [float(c.args[0].cont_feats[policy.boss_idx, 3]) for c in net.call_args_list]
        if flags != [1, 1] or live.state.pending_opening["band"] != "band_bonus":
            raise ValueError((flags, live.state.pending_opening))
        state, phase, actions = calls.call_args_list[1].args
        for override in (dict(modeId="mode_single_19"), dict(hiddenRound=0), dict(hasHiddenBossPool=False)):
            policy.opening({**state, "config": {**state["config"], **override}}, phase, actions)
            if float(net.call_args.args[0].cont_feats[policy.boss_idx, 3]) != 0:
                raise ValueError(override)
    print("Strong opening checks passed")


if __name__ == "__main__":
    main()
