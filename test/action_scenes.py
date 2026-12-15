"""Offline MaaFW entrance replay with local samples. No device connection."""
from argparse import ArgumentParser
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from harness.core.checkpoint import GameState
from harness.core.execution import SceneBoundary, device_action
from harness.screen.capture import session
from harness.screen.deploy import resolve_drag_source
from harness.screen.equip import EquipRecognition
from harness.screen.equipment_read import EquipmentReadRecognition
from harness.screen.flow import NavigationRecognition, execute, run_navigation
from harness.screen.hand_sale import HandSaleRecognition
from harness.screen.device.hud import load_slots
from harness.screen.live_bridge import dispatch
from harness.screen.native import completed_data
from harness.screen.sell import SellRecognition
from harness.screen.session import run, task_recognition
from .bounty_roi import Replay
from .scene_replay import frame


class Scripted(Replay):
    def touch_move(self, contact, x, y, pressure):
        return True

    def load(self, first, *following):
        self.image, self.following, self.clicks = first, iter(following), []

    def touch_up(self, contact):
        self.image = next(self.following, np.zeros_like(self.image))
        return True

    def key_down(self, keycode):
        self.clicks.append(("key", keycode))
        return True

    def key_up(self, keycode):
        return self.touch_up(0)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("board", type=Path)
    parser.add_argument("shop", type=Path)
    parser.add_argument("enemy", type=Path)
    parser.add_argument("--battle", type=Path)
    parser.add_argument("--info", type=Path)
    parser.add_argument("--bond", type=Path)
    parser.add_argument("--reward", type=Path)
    parser.add_argument("--details", type=Path)
    parser.add_argument("--picker", type=Path)
    parser.add_argument("--drag", type=Path)
    parser.add_argument("--sale", type=Path, help="Round 6 board before opening Lappland's --details frame")
    parser.add_argument("--rack-hud", nargs=2, type=int, metavar=("ROUND", "FUNDS"))
    args = parser.parse_args()
    board, shop, enemy = map(frame, (args.board, args.shop, args.enemy))
    pad = Scripted(board)
    pad.set_screenshot_use_raw_size(True)
    pad.post_connection().wait()
    screen = session(controller=pad, log_dir=Path("debug/action-scenes").resolve())
    tasker = screen.tasker
    if args.rack_hud:
        rnd = args.rack_hud[0]
        buttons = load_slots()["buttons"]
        if args.bond:
            pad.load(frame(args.bond), board)
            nav = NavigationRecognition(buttons, "ready-battle", None, None, rnd)
            run_navigation(tasker, nav, 4000)
            if "Scene.CloseBond" not in nav.steps or len(pad.clicks) != 2:
                raise ValueError((nav.steps, pad.clicks))
        # Emulate only the confirmation glyphs, keeping actual round OCR and controller input.
        prompt = board.copy()
        prompt[460:475, 950:965] = (37, 79, 147)
        marker = {"recognition": "ColorMatch", "roi": [950, 460, 15, 15], "method": 4,
                  "lower": [147, 79, 37], "upper": [147, 79, 37], "count": 200}
        waiting = prompt.copy()
        waiting[85:155, 1080:] = 0
        pad.load(waiting)
        nav = NavigationRecognition(buttons, "ready-battle", None, None, rnd)
        with task_recognition(tasker, "ArkNavigation", nav):
            try:
                run(tasker, "Battle.ReadyBattle", {"Battle.MultiReadyWaiting": {"all_of": ["Rest.Text", marker]}})
            except SceneBoundary:
                if pad.clicks:
                    raise ValueError(pad.clicks)
            else:
                raise ValueError("Team waiting did not yield to the main loop")
        for images in ((prompt,), (board, prompt)):
            pad.load(*images)
            nav = NavigationRecognition(buttons, "ready-battle", None, None, rnd)
            with task_recognition(tasker, "ArkNavigation", nav):
                job = run(tasker, "Battle.ReadyBattle", {"Battle.ReadyPrompt": {"all_of": [marker, marker]}})
            nav.collect_results(job.nodes)
            if (not job.finished("Battle.ReadySubmitted") or nav.started_round != rnd
                    or len(pad.clicks) != len(images) or not 950 <= pad.clicks[-1][0] < 965):
                raise ValueError((job.names, pad.clicks))
        for action, images in (("ready-battle", (enemy, board)), ("start-battle", (shop,))):
            pad.load(*images)
            nav = NavigationRecognition(buttons, action, None, None, rnd)
            run_navigation(tasker, nav, 4000)
            if nav.started_round != rnd or len(pad.clicks) != len(images) or nav.steps.count("Battle.ClickReady") != 1:
                raise ValueError((action, nav.steps, nav.started_round, pad.clicks))
        for scroll in (False, True):
            reader = SimpleNamespace(read=lambda _: {"enemyKinds": ["first"], "ambiguousEnemyNames": {}},
                                     read_enemy_kinds=lambda _: (["second"], {}))
            nav = NavigationRecognition(buttons, "inspect-enemies", None, reader, rnd)
            pad.load(board, enemy, enemy)
            run_navigation(tasker, nav, 4000, scroll_preview=scroll)
            if (len(pad.clicks) != 2 + int(scroll) or not nav.inspection or
                    nav.inspection["enemyKinds"] != (["first", "second"] if scroll else ["first"])):
                raise ValueError((nav.steps, pad.clicks, nav.inspection))
        if args.info:
            pad.load(enemy, board, frame(args.info))
            nav = NavigationRecognition(buttons, "inspect-info", None, None, rnd)
            run_navigation(tasker, nav, 4000)
            if len(pad.clicks) != 3:
                raise ValueError((nav.steps, pad.clicks))
        if args.battle:
            battle = frame(args.battle)
            for action, images in (("ready-battle", (battle,)), ("inspect-enemies", (board, battle)),
                                   ("inspect-info", (battle,)), ("inspect-bond", (battle,))):
                pad.load(*images)
                try:
                    execute(tasker, load_slots(), action, Path("."), None, 4000,
                            expected_round=rnd, inspection_reader=SimpleNamespace(stage_hint=None))
                except SceneBoundary:
                    if len(pad.clicks) == len(images) - 1:
                        continue
                raise ValueError((action, pad.clicks))
    # Two known tiles, with a scripted marker on one of them. No shop click until ledger persistence.
    calibration = {"views": {"normal": {"groundCenters": [(9, 4, 460, 320), (9, 6, 650, 320)],
                                         "heightCorrection": []}}}
    for x, expected in [(460, (9, 4)), (650, (9, 6))]:
        marked = board.copy()
        marked[200:360, 390:700] = 0
        marked[305:321, x-8:x+8] = (0, 153, 255)
        pad.load(shop, marked)
        tile = resolve_drag_source(tasker, calibration, ((9, 4), (9, 6)), 3, facings=("UP", "UP"))
        if tile != expected or len(pad.clicks) != 1:
            raise ValueError((tile, expected, pad.clicks))
    for entry, count in (("Shop.RequestRefresh", 1), ("Shop.RequestUpgrade.0", 2),
                         ("Shop.RequestUpgrade.1", 2), ("Shop.RequestUpgrade.2", 2)):
        pad.load(shop)
        job = run(tasker, entry)
        if not job.finished("Shop.Submitted") or len(pad.clicks) != count:
            raise ValueError((entry, job.names, pad.clicks))
    pad.load(enemy, board, shop)
    job = run(tasker, "Shop.RequestRefresh")
    if not job.finished("Shop.Submitted") or len(pad.clicks) != 3:
        raise ValueError((job.names, pad.clicks))
    if args.reward:
        reward = frame(args.reward)
        if reward.shape == (310, 1280, 3):
            # shop_audit stores only the bottom strip. Supply the preparation HUD.
            reward = np.vstack((shop[:410], reward))
        if reward.shape != shop.shape:
            raise ValueError(reward.shape)
        pad.load(reward)
        if not run(tasker, "Shop.FreezeDisabledColor").finished("Shop.FreezeDisabledColor"):
            raise ValueError("Expected the reward panel's disabled freeze control")
        for entry in ("Shop.RequestUpgrade.0", "Shop.RequestRefresh"):
            pad.load(reward)
            job = run(tasker, entry)
            if job.last != "Observe.UnexpectedScreen" or pad.clicks:
                raise ValueError((entry, job.names, pad.clicks))
    # End before the gesture. Keep the real source selection and panel actions.
    ready = {"Board.BeginKnown": {"next": []}}
    pad.load(enemy, shop, board)
    job = run(tasker, "Board.DeployKnown", ready)
    if not job.finished("Board.BeginKnown") or len(pad.clicks) != 2 or "Scene.FoldShop" not in job.names:
        raise ValueError((job.names, pad.clicks))
    for entry, node, key, reader, frames in [
        ("Board.Sell", "Board.OpenSellDetails", "ArkSell",
         SellRecognition("sample", (400, 300), {}, "sample", None, stage_confirmed=True), (shop, board)),
        ("HandSale.Run", "HandSale.Open", "ArkHandSale",
         HandSaleRecognition((300, 540), "sample", None), (board,)),
        ("Equip.Board", "Equip.Pick", "ArkEquip", EquipRecognition(None), (shop,)),
        ("Equip.Hand", "Equip.Pick", "ArkEquip", EquipRecognition(None), (board, shop)),
    ]:
        pad.load(*frames)
        with task_recognition(tasker, key, reader):
            job = run(tasker, entry, {node: {"action": "DoNothing", "next": []}})
        if not job.finished(node) or not completed_data(job.nodes, node) or len(pad.clicks) != len(frames) - 1:
            raise ValueError((entry, job.names, pad.clicks))
    if args.details:
        pad.load(frame(args.details), board)
        job = run(tasker, "Board.DeployKnown", ready)
        if not job.finished("Board.BeginKnown") or pad.clicks != [(1030, 70)]:
            raise ValueError((job.names, pad.clicks))
    if args.sale and args.details:
        for name, price, expected in [("拉普兰德", 1, "Board.ClickSell"), ("风丸", 1, "Scene.CloseOperator"),
                                      ("拉普兰德", 2, "Scene.CloseOperator")]:
            pad.load(frame(args.sale), frame(args.details))
            reader = SellRecognition("sample", (640, 430), load_slots()["sale"], name, price,
                                     expected_round=6, stage_confirmed=True)
            with task_recognition(tasker, "ArkSell", reader):
                job = run(tasker, "Board.Sell", {"Board.OpenSellDetails": {"timeout": 1000}})
            if job.last != expected or len(pad.clicks) != 2 or job.names.count("Board.ClickSell") != int(price == 1 and name == "拉普兰德"):
                raise ValueError((job.names, pad.clicks))
    if args.rack_hud:
        pad.load(board, shop)
        rack = EquipmentReadRecognition(SimpleNamespace(slots=load_slots()), tuple(args.rack_hud))
        with task_recognition(tasker, "ArkEquipmentRead", rack):
            job = run(tasker, "EquipmentRead.ScanBare")
        if not job.finished("EquipmentRead.BareSlots") or len(pad.clicks) != 1:
            raise ValueError((job.names, pad.clicks))
    if args.battle:
        state = GameState(round=9, layout_step={"uid": 7})
        for entry in ("Board.DeployKnown", "Withdraw.BoardKnown", "HandSale.Run", "Board.Sell", "Equip.Board",
                      "Shop.RequestRefresh", "Shop.RequestUpgrade.0", "Board.ResolveDragSource"):
            pad.load(frame(args.battle))
            try:
                with device_action(state, lambda: None, "layout"):
                    run(tasker, entry)
            except SceneBoundary:
                if not pad.clicks and not state.pending_action and not state.layout_step and not state.dirty_areas:
                    continue
            raise ValueError((entry, pad.clicks))
        if dispatch(screen, "Live.PrepCutoff", {"sceneChanged": True}) != "Live.Yield":
            raise ValueError("scene boundary did not yield")
    for blocked in [np.zeros_like(board)] + [frame(p) for p in (args.picker, args.drag) if p]:
        pad.load(blocked)
        job = run(tasker, "Board.DeployKnown", ready)
        if job.last != "Observe.UnexpectedScreen" or pad.clicks:
            raise ValueError((job.names, pad.clicks))
    print("Action entrance replay passed")


if __name__ == "__main__":
    main()
