"""Exercise MaaFW data routes with a disconnected offline controller."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from harness.catalog import NEWSIM_CATALOG, load
from harness.screen.capture import session
from harness.screen.holdings import scan_holdings
from harness.screen.layout import execute_model_move
from harness.screen.native import OfflineController
from harness.track import Piece, Track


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
        for areas, expanded, wanted in [({"hand", "board", "temp"}, True, "close hand board open rack"),
                                        ({"temp"}, True, "rack"), ({"hand"}, False, "hand"),
                                        ({"board"}, None, "close board open")]:
            calls.clear()
            start = None if expanded is None else dict(hud, expanded=expanded)
            scan_holdings(tasker, None, dict(stageId="map"), areas=areas, known_layout={}, shop_view=start)
            if calls != wanted.split():
                raise ValueError((areas, calls))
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
    with (patch("harness.screen.layout.deploy", return_value={"drag": True}) as deploy,
          patch("harness.screen.layout.withdraw_board", return_value={}) as withdraw,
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


if __name__ == "__main__":
    tasker = offline()
    holdings(tasker)
    movement(tasker)
    print("Holdings and movement routes passed")
