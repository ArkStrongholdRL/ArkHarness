"""Exercise MaaFW data routes with a disconnected offline controller."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from harness.catalog import NEWSIM_CATALOG, load
from harness.screen.capture import session
from harness.screen.holdings import scan_holdings
from harness.screen.board.layout import execute_model_move
from harness.screen.native import OfflineController
from harness.core.track import Piece, Track


def offline():
    controller = OfflineController(np.zeros((720, 1280, 3), dtype=np.uint8))
    controller.set_screenshot_use_raw_size(True)
    controller.post_connection().wait()
    return session(controller=controller, log_dir=Path("debug/execution-routes").resolve()).tasker


def holdings(tasker):
    calls = []
    hud = dict(round=1, funds=3, stageId="map", remaining=5)
    def view(tasker, opened):
        calls.append("open" if opened else "close")
        return dict(after=dict(hud, expanded=opened), clicked=True)

    def read(name, **fields):
        def run(*args, **kwargs):
            calls.append(name)
            return dict(hud, **fields)
        return run

    with patch.multiple("harness.screen.holdings", set_shop_open=view, read_hand=read("hand", slots=[]),
                        read_board_tiles=read("board", pieces=[], facingSource="track", unreadTiles=[]),
                        read_equipment_slots=read("rack", slots=[])):
        for areas, expanded, wanted in [({"hand", "board", "temp"}, True, "close board hand open rack"),
                                        ({"temp"}, True, "rack"), ({"hand"}, False, "hand"),
                                        ({"board"}, None, "close board open")]:
            calls.clear()
            start = None if expanded is None else dict(hud, expanded=expanded)
            scan_holdings(tasker, None, dict(stageId="map"), areas=areas, shop_view=start)
            if calls != wanted.split():
                raise ValueError((areas, calls))
        calls.clear()
        with patch("harness.screen.holdings.recognizer"), \
             patch("harness.screen.holdings.bench_matches", return_value=[]) as bench:
            scan_holdings(tasker, None, dict(stageId="map"), areas={"hand"}, shop_view=dict(hud, expanded=True),
                          shop_frame=np.zeros((1, 1, 3)), deployed=3, deploy_cap=8)
            bench.assert_called_once()
            assert calls == ["close", "hand", "open"], calls
        calls.clear()
        with patch("harness.screen.holdings.read_hand", side_effect=RuntimeError("lost entry")):
            try:
                scan_holdings(tasker, None, dict(stageId="map"), areas={"hand"})
            except RuntimeError as error:
                if str(error) != "lost entry" or calls != ["close"]:
                    raise
            else:
                raise ValueError("Failed read continued")


def movement(tasker):
    track = Track(load(NEWSIM_CATALOG).for_mode("mode_single_20"))
    track.hand[8] = Piece(10, "chess", "chess_char_1_10_a")
    track.board["9,5"] = Piece(2, "chess", "chess_char_1_06_a")
    reader = SimpleNamespace(stages={}, slots={})
    def send(uid, to):
        return execute_model_move(tasker, reader, {}, track, dict(uid=uid, to=to, dir="RIGHT"), 2)
    with (patch("harness.screen.board.layout.deploy", return_value={"drag": True}) as deploy,
          patch("harness.screen.board.layout.withdraw_board", return_value={}) as withdraw,
          patch("harness.screen.deploy.tile_point", return_value=(0, 0)),
          patch("harness.screen.deploy.place_operator", return_value={}) as shift):
        send(2, dict(area="hand", idx=8))
        if track.hand[8].uid != 2 or track.board["9,5"].uid != 10 or deploy.call_count != 1:
            raise ValueError("Board-to-hand swap lost the source")
        send(10, dict(area="board", row=10, col=5))
        send(10, dict(area="hand", idx=9))
        send(2, dict(area="board", row=9, col=5))
        if (shift.call_count, withdraw.call_count, deploy.call_count) != (1, 1, 2):
            raise ValueError("Wrong movement route")


def slot_routes(tasker):
    from harness.screen.hand import read_hand
    from harness.screen.equipment_read import read_equipment_slots
    from harness.core.errors import HoldingsFundsChanged

    centers = [(100, 100), (200, 100)]
    reader = SimpleNamespace(slots={"hand": {"centersByView": {"normal": centers}},
                                    "equipment": {"centersByView": {"shopExpanded": centers}, "liftOffset": (0, -10)}})
    hud = dict(round=1, funds=3, stageId="map", remaining=5)
    job = SimpleNamespace(succeeded=True, nodes=(), finished=lambda *names: False)
    with (patch("harness.screen.hand.run_task", return_value=job) as run,
          patch("harness.screen.hand.completed_data", return_value=dict(hud=hud, empty=[0, 1]))):
        result = read_hand(tasker, reader, skip_bare=True)
        if len(result["slots"]) != 2 or run.call_count != 1:
            raise ValueError(result)
    with (patch("harness.screen.equipment_read.run_task", return_value=job) as run,
          patch("harness.screen.equipment_read.completed_data", return_value=dict(empty=[0, 1])),
          patch("harness.screen.equipment_read.set_shop_open", return_value=dict(after=hud, clicked=True)) as view):
        result = read_equipment_slots(tasker, reader, skip_bare=True)
        if len(result["slots"]) != 2 or run.call_count != 1 or [c.args[1] for c in view.call_args_list] != [True, False]:
            raise ValueError(result)
        job.succeeded = False
        try:
            read_equipment_slots(tasker, reader, skip_bare=True)
        except RuntimeError as error:
            if "entry unavailable" not in str(error) or view.call_count != 3 or run.call_count != 2:
                raise
        else:
            raise ValueError("Missing rack entry continued into per-slot reads")
        job.succeeded = True
        job.finished = lambda *names: "EquipmentRead.FundsChanged" in names
        try:
            read_equipment_slots(tasker, reader, skip_bare=True, expanded_hud=(1, 3))
        except HoldingsFundsChanged:
            assert run.call_count == 3 and view.call_count == 3
        else:
            raise ValueError("Rack scan accepted stale funds")


if __name__ == "__main__":
    tasker = offline()
    holdings(tasker)
    movement(tasker)
    slot_routes(tasker)
    print("Holdings and movement routes passed")
