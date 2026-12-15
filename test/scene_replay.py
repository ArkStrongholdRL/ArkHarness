"""Replay two stopped draft/shop frames through the device Pipeline without ADB."""
from argparse import ArgumentParser
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

from harness.catalog import NEWSIM_DATA_DIR
from harness.config import settings
from harness.core.checkpoint import GameState
from harness.core.errors import Stop
from harness.live import Live
from harness.screen.capture import session
from harness.screen.flow import wait_battle_result
from harness.screen.live_bridge import dispatch
from harness.screen.session import run
from .bounty_roi import Replay


def frame(path):
    return np.asarray(Image.open(path).convert("RGB"))[:, :, ::-1].copy()


class Scenes(Replay):
    def touch_up(self, contact):
        self.image = self.following
        return True


class ReplayLive(Live):
    def io_phase_entry(self, entry, override=None):
        super().io_phase_entry(entry, {**(override or {}), entry: {"timeout": 900}})


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("bounty", type=Path, help="Round 3, right card enemyeffect_19_3 selected")
    parser.add_argument("upgrade", type=Path, help="Round 10, IV to V, 11 funds, 10 cost")
    parser.add_argument("--enemy", type=Path)
    parser.add_argument("--info", type=Path)
    parser.add_argument("--battle", type=Path)
    parser.add_argument("--home", type=Path)
    args = parser.parse_args()
    shop = frame(args.upgrade)
    controller = Scenes(frame(args.bounty))
    controller.following = shop
    controller.clicks = []
    controller.set_screenshot_use_raw_size(True)
    controller.post_connection().wait()
    screen = session(controller=controller, catalog=settings("paths").newsim_engine / NEWSIM_DATA_DIR,
                     log_dir=Path("debug/scene-replay").resolve())
    live = ReplayLive.__new__(ReplayLive)
    live.tasker, live.reader, live.slots = screen.tasker, screen.reader, screen.reader.slots
    live.facts = dict(multi=False, acting=True, previous="Draft.Next", collected=False)
    live.state = GameState(round=3)
    live.save = lambda: None
    live.log = lambda row: None
    for slot, card in [(1, "enemyeffect_19_3"), (2, "wrong"), (2, "enemyeffect_19_3")]:
        live._draft_binding = ("Bounty.Select", "select-bounty", slot, card, 3)
        if slot != 2 or card == "wrong":
            try:
                live.io_draft_phase("Draft.Phase")
            except Stop:
                if not controller.clicks and live.facts["phaseNode"] == "Observe.UnexpectedScreen":
                    continue
            raise ValueError(("unbound input", controller.clicks))
        live.io_draft_phase("Draft.Phase")
        if live.facts["phaseNode"] != "Scene.PendingBounty" or len(controller.clicks) != 1:
            raise ValueError((live.facts, controller.clicks))
        x, y = controller.clicks[0]
        if not (857 <= x <= 1145 and 458 <= y <= 515):
            raise ValueError(controller.clicks)
    if not run(screen.tasker, "Scene.AwaitPreparation").finished("Scene.Preparation"):
        raise ValueError("missing preparation entrance")
    for path, node in [(args.info, "Scene.CloseMatchInfo"), (args.enemy, "Scene.CloseEnemyPreview"),
                       (args.battle, "Scene.LeftPreparation")]:
        if path is None:
            continue
        controller.image, controller.clicks = frame(path), []
        result = run(screen.tasker, "Shop.EnterExpanded")
        expected = [node] if path == args.battle else [node, "Scene.RackVisible"]
        if result.names[1:] != expected or len(controller.clicks) != len(expected) - 1:
            raise ValueError((result.names, controller.clicks))
        if path != args.battle:
            controller.image, controller.clicks = frame(path), []
            result = wait_battle_result(screen.tasker, screen.reader.slots["buttons"], 9, 3000, None)
            if result["after"]["screen"] != "preparation" or len(controller.clicks) != 1:
                raise ValueError((result, controller.clicks))
    if args.home:
        controller.image, controller.clicks = frame(args.home), []
        result = run(screen.tasker, "Scene.ExitResult")
        if not result.finished("Scene.Home") or controller.clicks:
            raise ValueError((result.names, controller.clicks))
    controller.image, controller.clicks = shop, []
    live.state = GameState(round=10, shop_level=4, shop_level_round=8)
    live._record_level({"before": {"round": 10, "level": 4}, "after": {"round": 10, "level": 5}})
    observed = live.read()
    if not observed["self"]["shop"].get("levelPreview") or live.state.shop_level != 4:
        raise ValueError("an upgrade preview changed the ledger")
    live.facts.update(levelPreview=True, upgradePending=True, upgradeCurrent=True)
    if dispatch(live, "Prep.Upgrade", live.facts) != "Live.Yield" or len(controller.clicks) != 1:
        raise ValueError(controller.clicks)
    if live.state.pending_upgrade_round is not None or live.state.shop_level != 4:
        raise ValueError("confirmation did not consume its intent")
    normal = {"match": {"round": 10}, "self": {"shop": {"level": 5, "slots": [{}]}}}
    with patch("harness.screen.read.read_screen", return_value=normal):
        live.read()
    if live.state.shop_level_uncertain or live.state.shop_level != 5 or live.state.shop_level_round != 10:
        raise ValueError("normal observation did not update the shop")
    print("Scene navigation, card binding and upgrade ledger passed")


if __name__ == "__main__":
    main()
