"""Check source bounds and continuation through the installed MaaFW graph."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

from harness.core.checkpoint import snapshot_holdings
from harness.core.errors import Stop
from harness.core.track import Piece, Track
from harness.live import Live
from harness.screen.live_bridge import dispatch
from .execution_routes import offline


def main():
    live = Live.__new__(Live)
    live.tasker = offline()
    live._shop_open = True
    live.io_shop_entry = lambda entry: live.facts.update(phaseNode="Scene.RackVisible")
    live.save = live.log = Mock()
    live.facts = dict(upper=False, confirm=False, command="g.ready", merges=True, screen="preparation")
    live.observed = {"match": {"stageId": "map"}, "self": {"deployCount": 2}}
    pair = {"id": "elite", "sources": {"10,7": "UP", "9,7": "DOWN"}}
    single = {"id": "other", "sources": {"8,7": "LEFT"}}
    live.state = SimpleNamespace(round=3, pending_board_merges=[single, pair])
    live.board_calibration = lambda stage: {}
    live.gd = SimpleNamespace(raw={}, tier_of=lambda cid: 2)
    board = {"10,7": SimpleNamespace(uid=3, id="elite"), "8,7": SimpleNamespace(id="other")}

    def move(uid, tile, direction):
        if (uid, tile, direction) != (3, (9, 7), "DOWN"):
            raise ValueError((uid, tile, direction))
        board["9,7"] = board.pop("10,7")

    live.track = SimpleNamespace(board=board, move=move, deployed_chess_count=lambda: len(board))
    live.io_ledger = lambda: live.facts.update(ending=False, started=True, boardDirty=False, deployDelta=False,
                                               noBand=False, noLp=False, dirty=False, acting=False)
    live.io_watch = live.io_lp = live.io_decide = live.io_observe_only = Mock()
    with patch("harness.screen.deploy.resolve_drag_source", return_value=(9, 7)) as resolve:
        first = dispatch(live, "Prep.Merge", live.facts)
        if first != "Merge.Next" or resolve.called:
            raise ValueError(first)
        live.facts.update(previous=first)
        last = dispatch(live, "Live.Step", live.facts)
        if last != "Live.Yield" or live.state.pending_board_merges or "9,7" not in board:
            raise ValueError((last, board))
        if resolve.call_count != 1 or resolve.call_args.args[2] != ((10, 7), (9, 7)):
            raise ValueError(resolve.call_args)
        live.facts.update(merges=True)
        live.state.pending_board_merges = [dict(pair, sources={**pair["sources"], "8,7": "UP"})]
        try:
            dispatch(live, "Prep.Merge", live.facts)
        except Stop as error:
            if "one or two" not in str(error) or resolve.call_count != 1:
                raise
        else:
            raise ValueError("Unexpected third candidate accepted")
    live.track = Track(live.gd)
    live.track.board = {"10,7": Piece(1, "chess", "base", dir="UP"),
                        "9,7": Piece(2, "chess", "base", dir="DOWN")}
    live.track._uid = 2
    before = snapshot_holdings(live.track)
    saved = dict(pair, before=before)
    live.track.board = {"10,7": Piece(3, "chess", "elite")}
    live.track._uid = 3
    predicted = snapshot_holdings(live.track)
    with patch("harness.screen.deploy.resolve_drag_source", return_value=None):
        for count, queue in [(1, [saved]), (None, [saved]), (2, [pair]), (2, [saved, single])]:
            live.observed["self"]["deployCount"] = count
            live.state.pending_board_merges = queue.copy()
            try:
                dispatch(live, "Prep.Merge", live.facts)
            except Stop as error:
                if "Both merge tiles" not in str(error):
                    raise
            else:
                raise ValueError("Ambiguous pair accepted without matching deployment data")
            if snapshot_holdings(live.track) != predicted or live.state.pending_board_merges != queue:
                raise ValueError("Ambiguous pair mutated the ledger")
        live.state.pending_board_merges = [saved]
        last = dispatch(live, "Prep.Merge", live.facts)
        if last != "Live.Yield" or live.state.pending_board_merges or snapshot_holdings(live.track) != before:
            raise ValueError((last, live.track.board))
    print("Single, paired, unmerged and ambiguous merge routes passed")


if __name__ == "__main__":
    main()
