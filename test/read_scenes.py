"""Offline MaaFW preparation and nested holdings scene transitions."""
from pathlib import Path
from types import SimpleNamespace

from harness.catalog import NEWSIM_DATA_DIR
from harness.config import settings
from harness.core.execution import SceneBoundary
from harness.screen.board_read import inspect_board_positions
from harness.screen.capture import session
from harness.screen.deploy import deployment_tiles, read_board
from harness.screen.hand import read_hand
from harness.screen.holdings import scan_holdings
from harness.screen.read import read_screen
from .action_scenes import Scripted, frame


def main():
    board = frame("samples/boss-right/normal.png")
    shop = frame("samples/boss-right/shopExpanded.png")
    enemy = frame("samples/debug-captures/session/failed-enemy-preview.png")
    info = frame("samples/debug-captures/session/multi-match-info.png")
    battle = frame("samples/_logs/on_error/2026.12.13-16.47.58.883_BattleRead.Pick.png")
    pad = Scripted(board)
    pad.set_screenshot_use_raw_size(True)
    pad.post_connection().wait()
    screen = session(controller=pad, catalog=settings("paths").newsim_engine / NEWSIM_DATA_DIR,
                     log_dir=Path("debug/read-scenes").resolve())
    tasker, reader = screen.tasker, screen.reader
    stub = SimpleNamespace(portrait_rois=None, read=lambda _: {"sample": True})
    for entry, images in (("ReadScreen", (battle,)), ("Screen.ReadRoster", (board,)),
                          ("Screen.ReadPreparation", (enemy, board, shop)),
                          ("Screen.ReadPreparation", (info, shop))):
        pad.load(*images)
        result = read_screen(tasker, stub, entry=entry)
        if result != {"sample": True} or len(pad.clicks) != len(images) - 1:
            raise ValueError((entry, result, pad.clicks))

    geometry = read_board(Path("calib/board.m02.bossRight.json"))
    reader.stage_hint = geometry["stageId"]
    tiles = sorted(deployment_tiles(reader.stages[reader.stage_hint], geometry["deployField"]))[:2]
    view = dict(round=15, funds=11, expanded=False)
    for label, images, command in [
        ("prep", (battle,), lambda: read_screen(tasker, stub, entry="Screen.ReadPreparation")),
        ("roster", (battle,), lambda: read_screen(tasker, stub, entry="Screen.ReadRoster")),
        ("hand", (board, battle), lambda: read_hand(tasker, reader, [0, 1])),
        ("holdings", (battle,), lambda: scan_holdings(tasker, reader, geometry,
                                                     shop_view=view, keep_shop_open=True)),
        ("mid-hand", (board, battle), lambda: scan_holdings(tasker, reader, geometry,
                                                           shop_view=view, keep_shop_open=True,
                                                           known_summons=(0, 1))),
        ("board", (battle,), lambda: scan_holdings(tasker, reader, geometry, areas={"board"},
                                                  shop_view=view, keep_shop_open=True)),
        ("details", (board, battle), lambda: inspect_board_positions(
            tasker, reader, geometry, tiles, (15, 11, 0))),
    ]:
        pad.load(*images)
        try:
            command()
        except SceneBoundary:
            if len(pad.clicks) == len(images) - 1:
                continue
        raise ValueError((label, pad.clicks))
    print("Preparation and holdings scene replay passed")


if __name__ == "__main__":
    main()
