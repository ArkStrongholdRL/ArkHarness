"""Offline MaaFW routing checks. Run with python -m test.live_state_machine."""

from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from harness.catalog import NEWSIM_CATALOG, load
from harness.core.checkpoint import GameState, snapshot_holdings
from harness.core.actions import HAND, TEMP
from harness.live import Live
from harness.screen.capture import session
from harness.screen.live_bridge import dispatch
from harness.screen.session import run
from harness.core.execution import PrepCutoff, SceneBoundary
from .bounty_roi import Replay
from harness.core.track import Track


class Trace:
    def __init__(self, tasker):
        self.tasker = tasker
        self.calls = []

    def __getattr__(self, name):
        if not name.startswith("io_"):
            raise AttributeError(name)
        return lambda *args: self.calls.append(args[0] if name in {"io_phase_entry", "io_enter_briefing"} else name[3:])

    def check(self, entry, path, **facts):
        self.calls.clear()
        terminal = dispatch(self, entry, dict(acting=True, multi=False, jointOpening=False,
                                              noBand=False, phaseNode=None, **facts))
        if terminal != "Live.Yield" or self.calls != path.split():
            raise ValueError((entry, facts, terminal, self.calls))


def opening(tasker):
    trace = Trace(tasker)
    finish = "solo_roster opening_finish"
    squad = "squad Entry.LivePreparation " + finish
    choose = "solo_commander " + squad
    for saved, entrance, path in [
        (True, "Entry.SavedMatch", "recover"),
        (True, "Entry.NoSavedMatch", "begin Entry.EnterBriefing read_briefing encode_opening Briefing.Confirm " + choose),
        (False, "Entry.NoSavedMatch", "begin Entry.EnterBriefing read_briefing encode_opening Briefing.Confirm " + choose),
        (False, "Entry.SavedMatch", "stop"),
    ]:
        trace.calls.clear()
        facts = dict(start="resume", acting=True, screen="entrance", multi=False, hasCheckpoint=saved,
                     phaseNode=entrance, preview=0, group=0, jointOpening=False, noBand=False)
        dispatch(trace, "Live.Resume", facts)
        if trace.calls != ["Entry.ResumeEntrance", *path.split()]:
            raise ValueError((facts, trace.calls))
    for screen, entry in [("entrance", "Entry.EnterBriefing"), ("unknown", "Entry.LaunchSoloBriefing")]:
        trace.check("Live.Begin", f"begin {entry} read_briefing encode_opening Briefing.Confirm " + choose,
                    screen=screen, preview=0, group=0)
    for screen, route in [("entrance", ""), ("preparation", ""), ("unknown", "Entry.LaunchSoloEntrance "),
                          ("gameHome", "Entry.NavigateSoloEntrance ")]:
        def interrupt():
            trace.calls.append("interrupt")
            facts.update(start="new", screen="entrance")

        trace.calls.clear()
        trace.io_interrupt = interrupt
        facts = dict(start="restart", acting=True, multi=False, screen=screen, preview=0, group=0,
                     phaseNode=None, noBand=False, jointOpening=False)
        assert dispatch(trace, "Live.Restart", facts) == "Live.Yield"
        assert trace.calls == ("snapshot " + route + "interrupt snapshot begin Entry.EnterBriefing "
                               "read_briefing encode_opening Briefing.Confirm " + choose).split()
    for preview, group, action in [(0, 0, "Confirm"), (1, 1, "Confirm"),
                                    (0, 1, "PickRight"), (1, 0, "PickLeft")]:
        trace.check("Live.EncodeOpening", f"encode_opening Briefing.{action} " + choose,
                    group=group, preview=preview)
    for screen, path in [("briefing", "resume_briefing " + choose), ("strategySelection", choose),
                         ("squadSelection", squad), ("preparation", finish)]:
        trace.check("Live.Opening", path, screen=screen, opening=True)


def draft_routes(tasker):
    for multi, bounty, supply in [(False, "Bounty.Select", "Supply.Select"),
                                  (True, "Bounty.MultiSelect", "Supply.Submit")]:
        for entry, target in [("Live.Bounty", bounty), ("Draft.Supply", supply)]:
            calls = []
            port = SimpleNamespace(tasker=tasker, io_draft_encode=lambda kind: None,
                                   io_supply_encode=lambda: None, io_supply_submit=calls.append,
                                   io_draft_submit=lambda kind, node: calls.append(node))
            facts = dict(acting=True, multi=multi, screen="specialSelection")
            terminal = dispatch(port, entry, facts)
            if terminal != "Draft.Next" or calls != [target]:
                raise ValueError((entry, multi, terminal, calls))


def scene_routes(tasker):
    def shop(entry):
        port.calls.append(entry)
        facts["phaseNode"] = "Scene.LeftPreparation"

    for multi in (False, True):
        port = Trace(tasker)
        facts = dict(acting=True, multi=multi, previous="Draft.Next", phaseNode=None)

        def draft(entry):
            port.calls.append(entry)
            facts["phaseNode"] = "Scene.PendingMultiBounty" if multi else "Scene.PendingBounty"

        def wait(entry, override=None):
            port.calls.append(entry)
            facts["phaseNode"] = "Scene.Preparation"

        port.io_draft_phase, port.io_phase_entry, port.io_shop_entry = draft, wait, shop
        terminal = dispatch(port, "Draft.StartMultiPhase" if multi else "Draft.StartPhase", facts)
        expected = ["Draft.MultiPhase" if multi else "Draft.Phase", "Scene.AwaitPreparation", "Shop.EnterExpanded"]
        if terminal != "Live.Yield" or port.calls != expected:
            raise ValueError((terminal, port.calls))

    port = Trace(tasker)
    facts = dict(previous="Prep.BoardNext", command="buy", expanded=False)
    port.io_shop_entry = shop
    terminal = dispatch(port, "Prep.OpenForCommand", facts)
    if terminal != "Live.Yield" or port.calls != ["Shop.EnterExpanded"]:
        raise ValueError((terminal, port.calls))

    for pending, current in [(True, True), (True, False), (False, False)]:
        port = Trace(tasker)
        facts = dict(acting=True, collected=False, levelPreview=True, upgradePending=pending, upgradeCurrent=current)
        terminal = dispatch(port, "Prep.Read", facts)
        expected = ("Live.Yield", ["read", "upgrade"]) if pending and current else ("Prep.InvalidUpgrade", ["read", "stop"])
        if (terminal, port.calls) != expected:
            raise ValueError((terminal, port.calls))


def decision_route(tasker, controller):
    """The folded panel click must reach the device, not the data router."""
    live = Live.__new__(Live)
    live.tasker = tasker
    live.facts = dict(start="current", acting=True, multi=False, opening=False, jointOpening=False,
                      noMode=False, loop=False, previous=None, rewardKind=None, hasCheckpoint=False,
                      reconnecting=False, screen="decisionCollapsed")
    live.io_snapshot = lambda: None
    controller.clicks = []
    assert dispatch(live, "Live.Step", live.facts) == "Live.Yield"
    assert controller.clicks == [(1240, 360)], controller.clicks


def cutoff_routes(tasker):
    for cutoff in (SceneBoundary("changed"), PrepCutoff("expired")):
        live = Live.__new__(Live)
        live.tasker, live.mode, live.resume_doc = tasker, "observe", None
        live.a = SimpleNamespace(start="current", multi=False, loop=False, save_battle_layout=False)
        live.state = GameState(round=7, clock_round=8, prep_round=7, end_round=7)
        calls = []

        def snapshot():
            if not calls:
                raise cutoff
            assert live.facts["previous"] == "Live.Yield"
            live.facts.update(screen="matchEnded", opening=False, jointOpening=False, noMode=False,
                              reconnecting=False, counted=True)

        live.io_snapshot = snapshot
        live.io_battle = lambda: calls.append("battle")
        live.save = lambda: calls.append("save")
        live.log = lambda row: calls.append(row["decision"])
        assert live.run(1) == 0
        assert calls == ["save", "prep cutoff"] + ([] if isinstance(cutoff, SceneBoundary) else ["battle"])
        assert live.state.round == 8 and live.state.prep_round is live.state.end_round is None


def transition_route(tasker):
    """Route waits through the data controller and recognize changes on the device."""
    live = Live.__new__(Live)
    live.tasker, live.state, live.stop_event = tasker, GameState(round=9), Event()
    for route, acting, screen, observed, rnd, stopped, expired in [
        ("Live.Transient", True, "transition", "battle", 9, False, False),
        ("Live.Transient", False, "transition", "battle", 9, False, False),
        ("Live.Watch", False, "battle", "battle", 10, False, False),
        ("Live.Watch", False, "battle", "battle", 9, False, True),
        ("Live.Watch", False, "battle", "unknown", None, False, True),
        ("Prep.UnresolvedMulti", True, "preparation", "battle", 9, True, False),
    ]:
        live.facts = dict(screen=screen, acting=acting, multi=True)
        if stopped:
            live.stop_event.set()
        entries = []

        def shortened(device, entry):
            if device is not tasker:
                return run(device, entry)
            entries.append(entry)
            return run(device, entry, {entry: {"timeout": 100, "rate_limit": 20}})

        with patch("harness.screen.live_bridge.run", shortened), \
                patch("harness.screen.state.screen_snapshot", return_value=dict(screen=observed, round=rnd)) as read:
            try:
                terminal = dispatch(live, route, live.facts)
            except RuntimeError as error:
                assert expired and "Timed out waiting" in str(error), error
            else:
                assert not expired and terminal == "Live.Yield", terminal
            assert entries == ["Live.WaitTransition" if screen == "transition" else "Live.Wait"], entries
            assert read.called != stopped


def equipment(tasker):
    live = Live.__new__(Live)
    live.tasker = tasker
    live.gd = load(NEWSIM_CATALOG).for_mode("mode_single_20")
    live.reader, live.slots = SimpleNamespace(), {}
    live.observed = {"round": 9}
    live.save = lambda: None
    cases = {"4_01_e_a": "chess", "4_15_e_a": "item", "5_02_e_a": "chess", "5_06_e_a": "command",
             "5_04_e_a": None, "5_04_e_b": None, "6_02_e_a": None}
    for variant, reward in cases.items():
        live.track = Track(live.gd, legacy_equip_snapshot=False)
        live.state = GameState(game=1, round=9)
        carrier = live.track._new("chess", "chess_char_1_05_a")
        item = live.track._new("item", "chess_item_" + variant)
        live.track.hand[8], live.track.temp[0] = carrier, item
        with patch("harness.screen.equip.equip_to_hand", return_value={"before": {}}) as send:
            receipt = live.apply_equipment({"item": item.uid, "target": carrier.uid}, {}, 9)
        pending = live.state.pending_equipment_reward or {}
        if send.call_count != 1 or pending.get("kind") != reward:
            raise ValueError((variant, receipt, pending))
        if variant == "5_04_e_a" and receipt.get("promotionRound") != 10:
            raise ValueError(receipt)
        if variant == "5_04_e_b" and carrier.id != live.gd.golden_id_of("chess_char_1_05_a"):
            raise ValueError(carrier)
        if variant == "6_02_e_a" and live.state.deploy_cap_floor != 9:
            raise ValueError(receipt)


def preview_routes(tasker):
    for rnd, bounties, expected in [(1, [], False), (3, ["draft"], True), (15, [], True)]:
        live = Live.__new__(Live)
        live.tasker = tasker
        live.state = GameState(round=rnd)
        live.gd = SimpleNamespace(boss_round=15, hidden_round=16)
        live.track = SimpleNamespace(active_bounties=lambda current: bounties)
        live.facts = dict(previewed=False, acting=False, command="buy", expanded=True)
        calls = []
        live.io_preview_panel = lambda scroll: calls.append(scroll)
        live.io_preview_encode = lambda: calls.append("encode")
        live.io_plan = lambda: calls.append("plan")
        live.io_watch = live.io_decide = live.io_observe_only = lambda *args: None
        terminal = dispatch(live, "Prep.Preview", live.facts)
        if terminal != "Live.Yield" or calls != [expected, "encode", "plan"]:
            raise ValueError((rnd, calls, terminal))


def resume_holdings(tasker, *, interrupted=False):
    live = Live.__new__(Live)
    live.tasker, live.reader, live.facts = tasker, SimpleNamespace(), {}
    live.a = SimpleNamespace(start="resume")
    live.gd = load(NEWSIM_CATALOG).for_mode("mode_single_20")
    live.track = Track(live.gd, legacy_equip_snapshot=False)
    cid = "chess_char_1_05_a"
    live.track.board["11,6"] = live.track._new("chess", cid)
    live.track.hand[2] = live.track._new("chess", "chess_char_1_09_a")
    live.resume({"state": dict(round=10, prep_round=10, holdings_round=10),
                 "track": snapshot_holdings(live.track)})
    live.observed = {"match": {"round": 10, "stageId": "test"},
                     "self": {"deployCount": 1, "deployCap": 3, "funds": 4, "shop": {}}}
    live._shop_open = False
    live._collapsed = None
    live.log = live.board_calibration = lambda *_: None
    live.save = lambda: None
    live.facts.update(start="resume", acting=True, fullScan=False, mimic=False, rewardVisible=False,
                      equipmentReward=False, rewardPending=False)
    if interrupted:
        live.state.layout_before = dict(round=10, stageId="test", holdings=snapshot_holdings(live.track))
        live.state.layout_step = dict(round=10, stageId="test", uid=live.track.hand[2].uid,
                                      id=live.track.hand[2].id, source=None, target=[9, 8], handSlot=2)
        live.facts["layout"] = True
    hand = [dict(screenSlot=i, status="empty") for i in range(HAND)]
    hand[5].update(status="occupied", id=cid, candidateIds=[cid])
    board = [dict(row=9, col=3, facing="RIGHT", id="chess_char_1_09_a", candidateIds=[])]
    scan = dict(round=10, funds=4, hand=hand, board=board, remaining=2, totalMs=100,
                temp=[dict(screenSlot=i, status="empty") for i in range(TEMP)],
                boardSource="scan", facingSource="field", unreadTiles=[])
    def until_ledger(router, entry):
        return run(router, entry, {"Prep.State": {"next": ["Live.Yield"]}})

    with patch("harness.screen.holdings.scan_holdings", return_value=scan) as read, \
            patch("harness.screen.live_bridge.run", until_ledger):
        entry = "Prep.Layout" if interrupted else "Prep.Pending"
        assert dispatch(live, entry, live.facts) == "Live.Yield"
        assert live.state.layout_step is None and live.state.layout_before is None
        assert read.call_args.kwargs["areas"] == {"hand", "board", "temp"}
        assert live.track.hand[5].id == cid and live.track.hand[2] is None
        assert set(live.track.board) == {"9,3"}
        assert dispatch(live, "Prep.Pending", live.facts) == "Live.Yield"
        assert not live.facts["dirty"]
        read.assert_called_once()


def draft_rounds():
    live = Live.__new__(Live)
    live.state = GameState(round=8, holdings_round=8, preview_round=8)
    fresh = live.draft_round({}, "bounty")
    live.state.round = fresh
    resumed = live.draft_round({}, "bounty")
    explicit = live.draft_round({"round": 10}, "supply")
    if (fresh, resumed, explicit) != (9, 9, 10):
        raise ValueError((fresh, resumed, explicit))


if __name__ == "__main__":
    draft_rounds()
    controller = Replay(np.zeros((720, 1280, 3), dtype=np.uint8))
    controller.set_screenshot_use_raw_size(True)
    controller.post_connection().wait()
    screen = session(controller=controller, log_dir=Path("debug/live-state-machine").resolve())
    preview_routes(screen.tasker)
    resume_holdings(screen.tasker)
    resume_holdings(screen.tasker, interrupted=True)
    opening(screen.tasker)
    draft_routes(screen.tasker)
    scene_routes(screen.tasker)
    transition_route(screen.tasker)
    decision_route(screen.tasker, controller)
    cutoff_routes(screen.tasker)
    equipment(screen.tasker)
    print("Live routing passed, including 6 waits, 2 preparation cutoffs and a device-side decision click")
