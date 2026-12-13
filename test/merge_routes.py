"""Check source bounds and continuation through the installed MaaFW graph."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

from harness.core.errors import Stop
from harness.live import Live
from harness.screen.live_bridge import dispatch
from .execution_routes import offline


def main():
    live = Live.__new__(Live)
    live.tasker = offline()
    live.save = live.log = Mock()
    live.facts = dict(upper=False, confirm=False, command="g.ready", merges=True, screen="preparation")
    live.observed = {"match": {"stageId": "map"}}
    pair = {"id": "elite", "sources": {"10,7": "UP", "9,7": "DOWN"}}
    single = {"id": "other", "sources": {"8,7": "LEFT"}}
    live.state = SimpleNamespace(round=3, pending_board_merges=[single, pair])
    live.board_calibration = lambda stage: {}
    live.gd = SimpleNamespace(tier_of=lambda cid: 2)
    board = {"10,7": SimpleNamespace(uid=3, id="elite"), "8,7": SimpleNamespace(id="other")}

    def move(uid, tile, direction):
        if (uid, tile, direction) != (3, (9, 7), "DOWN"):
            raise ValueError((uid, tile, direction))
        board["9,7"] = board.pop("10,7")

    live.track = SimpleNamespace(board=board, move=move)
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
    print("Single, paired and ambiguous merge routes passed")


if __name__ == "__main__":
    main()
