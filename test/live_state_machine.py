"""Offline MaaFW routing checks. Run with python -m test.live_state_machine."""

from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from harness.adapters.mcp import McpDecisionBackend
from harness.catalog import NEWSIM_CATALOG, load
from harness.core.checkpoint import GameState, snapshot_holdings
from harness.core.actions import HAND, TEMP
from harness.core.errors import HoldingsFundsChanged, Stop
from harness.live import Live
from harness.screen.capture import session
from harness.screen.flow import execute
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
        entries = {"io_phase_entry", "io_enter_briefing", "io_fixed_squad", "io_draft_candidates"}
        return lambda *args: self.calls.append(args[0] if name in entries else name[3:])

    def check(self, entry, path, **facts):
        self.calls.clear()
        terminal = dispatch(self, entry, dict(multi=False, jointOpening=False,
                                              noBand=False, phaseNode=None, soloDraft=False,
                                              squadKnown=True, squadGroups=True) | facts)
        if terminal != "Live.Yield" or self.calls != path.split():
            raise ValueError((entry, facts, terminal, self.calls))


def opening(tasker):
    trace = Trace(tasker)
    finish = "solo_roster opening_finish"
    squad = "squad Entry.LiveSquad Entry.LivePreparation " + finish
    choose = "solo_commander " + squad
    for saved, entrance, path in [
        (True, "Entry.SavedMatch", "recover"),
        (True, "Entry.NoSavedMatch", "begin Entry.EnterBriefing read_briefing encode_opening Briefing.Confirm " + choose),
        (False, "Entry.NoSavedMatch", "begin Entry.EnterBriefing read_briefing encode_opening Briefing.Confirm " + choose),
        (False, "Entry.SavedMatch", "stop"),
    ]:
        trace.calls.clear()
        facts = dict(start="resume", screen="entrance", multi=False, hasCheckpoint=saved,
                     phaseNode=entrance, preview=0, group=0, jointOpening=False, noBand=False, soloDraft=False)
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
        facts = dict(start="restart", multi=False, screen=screen, preview=0, group=0,
                     phaseNode=None, noBand=False, jointOpening=False, soloDraft=False)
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
    trace.check("Opening.Squad", squad, soloDraft=True, squadKnown=False)
    trace.check("Opening.Squad", squad, soloDraft=True, squadGroups=False)
    trace.check("Opening.Squad", "squad Entry.DraftSquad draft_submit_squad Entry.LivePreparation " + finish,
                soloDraft=True, phaseNode="Entry.DraftCandidates")
    trace.check("Opening.Squad", "squad Entry.DraftSquad " + finish, soloDraft=True, phaseNode="Screen.PrepHud")
    trace.check("Opening.Squad", "squad Entry.LiveSquad opening_finish", soloDraft=True,
                jointOpening=True, noMode=False, phaseNode="Screen.PrepHud")


def attach(tasker):
    solo, joint = "mode_single_20", "mode_multi_abyss"
    catalog = load(NEWSIM_CATALOG)
    for multi, mode, rnd, accepted in [
        (True, joint, 1, True), (True, joint, 9, True), (False, solo, 1, True), (False, solo, 14, True),
        (True, solo, 6, False), (False, joint, 6, False), (True, joint, 99, False), (False, None, 1, False),
        (False, solo, 10, False),
    ]:
        live = Live.__new__(Live)
        live.tasker, live.state = tasker, GameState()
        live.reader = SimpleNamespace(mode_records=catalog.raw["config"]["modes"], bind_stand_ins=Mock())
        live.gd = catalog.for_mode(mode or solo)
        live.a = SimpleNamespace(start="attach")
        live.facts = dict(start="attach", multi=multi, previous=None, rewardKind=None, loop=False)
        live._prep_timer = live.primary_poll = None
        live._observation = dict(round=rnd, prepSeconds=18)
        live.observe = Mock(return_value="preparation")
        live.game_checkpoints = Mock(return_value=[(4, None)])
        live.events, live.log, live.save = Mock(), Mock(), Mock()
        live.command_band = Mock(return_value="band_amiya")
        info = {"bossId": "boss", "disabledBonds": ["solo"]}
        if multi:
            info["bondRoster"] = {"bossId": "boss", "incompleteBonds": ["joint"]}
        live.flow = Mock(return_value={"inspection": {"match": info}})
        stage = live.gd.mode["stages"][0]
        if rnd == 9:
            live.a.attach_stage = stage.split("_")[-1]
        elif rnd == 10:
            live.a.attach_stage = "m01"  # Outside the regulation 20 map pool.
        observed = {"config": {"modeId": mode}, "match": {"round": rnd, "stageId": None if rnd == 9 else stage},
                    "self": {"shop": {"level": 4, "slots": [{}]}, "deployCount": 0}}
        with patch("harness.screen.read.read_screen", return_value=observed) as read:
            try:
                terminal = dispatch(live, "Live.Step", live.facts)
            except Stop as error:
                assert not accepted and ("Cannot attach" in str(error) or "地图未识别" in str(error)), error
                assert live.state.mode_id is live.state.round is None
                live.flow.assert_not_called()
                live.save.assert_not_called()
                assert not live._can_checkpoint()
            else:
                assert accepted and terminal == "Live.Yield"
                live.flow.assert_called_once_with("inspect-info", inspection_reader=live.reader, expected_round=rnd)
                assert live.facts["start"] == "current" and live.state.game == 5
                assert (live.state.round, live.state.stage_id, live.state.boss_id) == (rnd, stage, "boss")
                assert live.state.incomplete_bonds == (["joint"] if multi else ["solo"])
                assert live.state.shop_level == 4 and live.state.shop_level_round is None
                assert live.state.band_id == "band_amiya" and live.state.mode_id == mode
                assert live.state.command_price_unknown and live.state.prep_round is None
                previous, reads, _ = live.holdings_plan(observed)
                assert previous is None and set(reads) == {"hand", "temp", "board"}
                assert live.save.called
                if multi:
                    assert live.state.clock_round == rnd
                    assert live.state._deadline <= live._snapshot_at + 18
            read.assert_called_once_with(tasker, live.reader, entry="Screen.ReadRoster")
    trace = Trace(tasker)
    trace.check("Reward.Visible", "dirty watch", rewardVisible=True, untracked=True, holdingsApplied=False, multi=True)
    for screen in ("battle", "settlement", "readyWaiting", "tacticSelection", "specialSelection"):
        trace.check("Live.Takeover", "watch", start="attach", screen=screen, noMode=True)
    for screen in ("entrance", "privateRoom", "gameHome"):
        trace.calls.clear()
        facts = dict(start="attach", screen=screen, noMode=True)
        assert dispatch(trace, "Live.Takeover", facts) == "Attach.Unsupported" and trace.calls == ["stop"]


def layout_routes(tasker):
    """Use the real data router with scripted device receipts."""
    slots = {"buttons": {}, "commander": {}}
    calls = []

    def navigate(device, nav, timeout_ms, *, entry=None):
        if nav.action == "before":
            calls.append("before")
            nav.snapshot = {"screen": "entrance", "round": None}
            return
        calls.append(entry or nav.action)
        node, screen = next(receipts)
        if node is None:
            raise RuntimeError("opening interrupted")
        nav.steps = [node]
        nav.snapshot = {"screen": screen, "round": nav.expected_round}

    briefing = ("Entry.BriefingCheckpoint", "briefing")
    squad = ("Entry.SquadCheckpoint", "squadSelection")
    commander = ("Entry.CommanderRequired", "strategySelection")
    ready = ("Entry.Layout", "preparation")
    fresh = ("Interrupt.NewEntrance", "entrance")
    cases = [
        ({}, [ready], ["before", "Entry.EnterLayout"]),
        (dict(stop_at="briefing", launch=True), [briefing], ["Entry.LaunchSoloBriefing"]),
        (dict(stop_at="squadSelection"), [squad], ["before", "Entry.EnterSquad"]),
        (dict(stop_at="squadSelection"), [commander, squad],
         ["before", "Entry.EnterSquad", "commander", "Entry.AfterCommanderSquad"]),
        (dict(bond_group=0, stop_at="squadSelection"), [briefing, squad],
         ["before", "Entry.EnterBriefing", "group", "commander", "Entry.AfterCommanderSquad"]),
        (dict(confirm_interrupt=True, launch=True, stop_at="briefing"), [fresh, briefing],
         ["before", "interrupt-match", "Entry.EnterBriefing"]),
        (dict(confirm_interrupt=True), [fresh, commander, ready],
         ["before", "interrupt-match", "Entry.EnterLayout", "commander", "Entry.AfterCommander"]),
    ]
    with patch("harness.screen.flow.run_navigation", navigate), patch("harness.screen.flow.Reader"), \
            patch("harness.screen.flow.choose_bond_group", side_effect=lambda *a, **kw:
                  calls.append("group") or {"bondChoice": {"picked": a[2]}, "steps": ["Briefing.Confirm"]}), \
            patch("harness.screen.flow.select_commander", side_effect=lambda *a, **kw:
                  calls.append("commander") or {"commander": a[1]}):
        for options, outcomes, expected in cases:
            calls.clear()
            receipts = iter(outcomes)
            action = "restart-match" if options.get("confirm_interrupt") else "enter-layout"
            result = execute(tasker, slots, action, Path("."), None, 300, commander="test", **options)
            assert calls == expected and result["after"]["screen"] == outcomes[-1][1], (calls, result)
            if action == "restart-match":
                assert result["interruption"]["after"] == result["opening"]["before"]
                assert result["after"]["round"] == 1
            if "group" in expected:
                assert result["bondChoice"]["picked"] == 0
                assert result["steps"] == [briefing[0], "Briefing.Confirm", squad[0]]
        for options in [dict(commander="test"), dict(confirm_interrupt=True),
                        dict(confirm_interrupt=True, stop_at="briefing", bond_group=0)]:
            calls.clear()
            try:
                execute(tasker, slots, "restart-match", Path("."), None, 300, **options)
            except ValueError:
                assert not calls
            else:
                raise AssertionError(options)
        receipts = iter([fresh, (None, None)])
        try:
            execute(tasker, slots, "restart-match", Path("."), None, 300, confirm_interrupt=True, commander="test")
        except RuntimeError as error:
            assert "enter-layout" in str(error) and calls == ["before", "interrupt-match", "Entry.EnterLayout"]
        else:
            raise AssertionError("Missing opening failure after restart")


def draft_routes(tasker):
    for multi, bounty, supply in [(False, "Bounty.Select", "Supply.Select"),
                                  (True, "Bounty.MultiSelect", "Supply.Submit")]:
        for entry, target in [("Live.Bounty", bounty), ("Draft.Supply", supply)]:
            calls = []
            port = SimpleNamespace(tasker=tasker, io_draft_encode=lambda kind: None,
                                   io_supply_encode=lambda: None, io_supply_submit=calls.append,
                                   io_draft_submit=lambda kind, node: calls.append(node))
            facts = dict(multi=multi, screen="specialSelection")
            terminal = dispatch(port, entry, facts)
            if terminal != "Draft.Next" or calls != [target]:
                raise ValueError((entry, multi, terminal, calls))


def scene_routes(tasker):
    def shop(entry):
        port.calls.append(entry)
        facts["phaseNode"] = "Scene.LeftPreparation"

    for multi in (False, True):
        port = Trace(tasker)
        facts = dict(multi=multi, previous="Draft.Next", phaseNode=None)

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

    # A board move and a lazy holdings scan both leave the shop folded; either way a shop command opens it.
    for node, previous in (("Prep.OpenForCommand", "Prep.BoardNext"), ("Prep.OpenCollapsed", "Prep.ShopNext")):
        port = Trace(tasker)
        facts = dict(previous=previous, command="buy", expanded=False)
        port.io_shop_entry = shop
        terminal = dispatch(port, node, facts)
        if terminal != "Live.Yield" or port.calls != ["Shop.EnterExpanded"]:
            raise ValueError((node, terminal, port.calls))

    for pending, current in [(True, True), (True, False), (False, False)]:
        port = Trace(tasker)
        facts = dict(collected=False, levelPreview=True, upgradePending=pending, upgradeCurrent=current)
        terminal = dispatch(port, "Prep.Read", facts)
        expected = ("Live.Yield", ["read", "upgrade"]) if pending and current else ("Prep.InvalidUpgrade", ["read", "stop"])
        if (terminal, port.calls) != expected:
            raise ValueError((terminal, port.calls))


def decision_route(tasker, controller):
    """The folded panel click must reach the device, not the data router."""
    live = Live.__new__(Live)
    live.tasker = tasker
    live.facts = dict(start="current", multi=False, opening=False, jointOpening=False,
                      noMode=False, loop=False, previous=None, rewardKind=None, hasCheckpoint=False,
                      reconnecting=False, screen="decisionCollapsed")
    live.io_snapshot = lambda: None
    controller.clicks = []
    assert dispatch(live, "Live.Step", live.facts) == "Live.Yield"
    assert controller.clicks == [(1240, 360)], controller.clicks


def finite_batch(tasker):
    """A counted result opens one more match and stops at the requested limit."""
    live = Live.__new__(Live)
    live.tasker = tasker
    live.a = SimpleNamespace(loop=False)
    live.state = GameState(round=15)
    live._games, live._completed = 2, 0
    live._observation = {"result": {"outcome": "completed"}}
    live.facts = dict(start="current", loop=False, multi=False, screen="matchEnded", counted=False)
    live.screenshot, live.log, live.publish = Mock(), Mock(), Mock()
    live.io_phase_entry = lambda entry: live.facts.update(phaseNode=entry)
    assert dispatch(live, "Live.End", live.facts) == "Live.Yield"
    assert live._completed == 1 and live.facts["loop"]
    live.io_begin()
    assert not live.facts["loop"]
    assert dispatch(live, "Live.End", live.facts) == "Live.Done"
    assert live._completed == 2 and not live.facts["loop"]


def interrupted_scan(tasker):
    """Each new action can invalidate a scan, but the same action cannot loop."""
    live = Live.__new__(Live)
    live.tasker, live.mode, live.resume_doc = tasker, "auto", None
    live.a = SimpleNamespace(start="current", multi=False, loop=False)
    live.state = GameState(round=7, prep_round=7, dirty_areas=["hand"])
    live.reader = SimpleNamespace(preparation_frame=(object(), object()))
    live._paid_shop = object()
    live.save, live.stop_frame, live.report_incident = Mock(), Mock(), Mock()
    decisions = []
    live.log = lambda row: decisions.append(row["decision"])

    def snapshot():
        if decisions:
            assert live.facts["previous"] is None and live._paid_shop is None
            assert live.reader.preparation_frame == (None, None)
            assert live.state.dirty_areas == ["hand"]
            if len(decisions) == 1:
                live.state.actions += 1  # A second consumable in this round.
        live.facts.update(screen="preparation", previous="Prep.RefreshNext")
        raise HoldingsFundsChanged("balance changed")

    live.io_snapshot = snapshot
    assert live.run(1) == 2
    assert decisions == ["discard holdings scan", "discard holdings scan", "stop"]


def cutoff_routes(tasker):
    for cutoff in (SceneBoundary("changed"), PrepCutoff("expired")):
        live = Live.__new__(Live)
        live.tasker, live.mode, live.resume_doc = tasker, "auto", None
        live.a = SimpleNamespace(start="current", multi=False, loop=False, save_battle_layout=False)
        live.state = GameState(round=7, clock_round=8, prep_round=7, end_round=7)
        calls = []

        def snapshot():
            if not calls:
                raise cutoff
            assert live.facts["previous"] == "Live.Yield"
            live.facts.update(screen="matchEnded", opening=False, jointOpening=False, noMode=False,
                              reconnecting=False, counted=False)

        live.io_snapshot = snapshot
        live.io_battle = lambda: calls.append("battle")
        live.io_result = lambda: live.facts.update(limit=True, counted=True)  # The one requested match is over.
        live.io_phase_entry = lambda entry: live.facts.update(phaseNode=entry)  # Leaving the result is not routed here.
        live.save = lambda: calls.append("save")
        live.log = lambda row: calls.append(row["decision"])
        assert live.run(1) == 0
        assert calls == ["save", "prep cutoff"] + ([] if isinstance(cutoff, SceneBoundary) else ["battle"])
        assert live.state.round == 8 and live.state.prep_round is live.state.end_round is None


def transition_route(tasker):
    """Route waits through the data controller and recognize changes on the device."""
    from harness.screen.state import screen_snapshot

    # The rest header can precede the controls after reconnect. A positive
    # cancel button still identifies an actual team wait.
    frame = SimpleNamespace(scene=lambda: None, first_hit=lambda _: None,
                            text=lambda _: "回合9", hit=lambda key: key == "Rest.Text")
    assert screen_snapshot(frame)["screen"] == "transition"
    frame.hit = lambda key: key in {"Rest.Text", "Battle.MultiReadyWaiting"}
    assert screen_snapshot(frame)["screen"] == "readyWaiting"
    live = Live.__new__(Live)
    live.tasker, live.state, live.stop_event = tasker, GameState(round=9), Event()
    for route, screen, observed, rnd, stopped, expired in [
        ("Live.Transient", "transition", "battle", 9, False, False),
        ("Live.Transient", "transition", "preparation", 9, False, False),
        ("Prep.UnresolvedMulti", "preparation", "preparation", 10, False, False),
        ("Prep.UnresolvedMulti", "preparation", "preparation", 9, False, True),
        ("Prep.UnresolvedMulti", "preparation", "unknown", None, False, True),
        ("Prep.UnresolvedMulti", "preparation", "battle", 9, True, False),
    ]:
        live.facts = dict(screen=screen, multi=True)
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
    random_recruits = ("2_06_e_a", "2_06_e_b", "2_02_e_a", "2_02_e_b")
    cases.update(dict.fromkeys(random_recruits))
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
        if variant in random_recruits:
            assert receipt["consumed"] and receipt["replan"]
            assert live.track.temp[0] is None and not carrier.items
            assert set(live.state.dirty_areas) == {"hand", "board", "temp"}
            assert live.state.pending_action is None and not pending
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
        live.facts = dict(previewed=False, command="g.ready", confirm=False, expanded=True)
        calls = []
        live.io_preview_panel = lambda scroll: calls.append(scroll)
        live.io_preview_encode = lambda: calls.append("encode")
        live.io_plan = lambda: calls.append("plan")
        live.io_ready = live.io_battle = live.io_decide = lambda *args: None
        terminal = dispatch(live, "Prep.Preview", live.facts)
        if terminal != "Live.Yield" or calls != [expected, "encode", "plan"]:
            raise ValueError((rnd, calls, terminal))


def resume_holdings(tasker, *, interrupted=False, agent=False):
    live = Live.__new__(Live)
    live.tasker, live.reader, live.facts = tasker, SimpleNamespace(bind_stand_ins=Mock()), {}
    live.a = SimpleNamespace(start="resume")
    live.backend = McpDecisionBackend() if agent else Mock()
    live.gd = load(NEWSIM_CATALOG).for_mode("mode_single_20")
    live.track = Track(live.gd, legacy_equip_snapshot=False)
    cid = "chess_char_1_05_a"
    live.track.board["11,6"] = live.track._new("chess", cid)
    live.track.hand[2] = live.track._new("chess", "chess_char_1_09_a")
    live.resume({"state": dict(round=10, prep_round=10, holdings_round=10, end_round=10),
                 "track": snapshot_holdings(live.track)})
    live.observed = {"match": {"round": 10, "stageId": "test"},
                     "self": {"deployCount": 1, "deployCap": 3, "funds": 4, "shop": {}}}
    live._shop_open = False
    live._collapsed = None
    live.log = live.board_calibration = lambda *_: None
    live.save = lambda: None
    live.facts.update(start="resume", fullScan=False, mimic=False, rewardVisible=False,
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
        assert live.facts["ending"] is (not agent)
        assert live.state.layout_step is None and live.state.layout_before is None
        assert read.call_args.kwargs["areas"] == {"hand", "board", "temp"}
        assert live.track.hand[5].id == cid and live.track.hand[2] is None
        assert set(live.track.board) == {"9,3"}
        assert dispatch(live, "Prep.Pending", live.facts) == "Live.Yield"
        assert not live.facts["dirty"]
        read.assert_called_once()


def carry_preparation(tasker):
    """A settled round keeps its identities. A contradictory observation reopens only the affected area."""
    live = Live.__new__(Live)
    live.tasker, live.reader, live.facts = tasker, SimpleNamespace(), {}
    live.a = SimpleNamespace(start="current")
    live.gd = load(NEWSIM_CATALOG).for_mode("mode_single_20")
    live.track = Track(live.gd, legacy_equip_snapshot=False)
    live.state = GameState(round=2, holdings_round=1, stage_id="test", mode_id="mode_single_20", band_id="band_bonus")
    live._shop_open = True
    piece = live.track._new("chess", "chess_char_1_05_a", dir="RIGHT")
    live.track.board["11,6"] = piece
    board = dict(stageId="test")
    obs = {"match": dict(round=2, stageId="test"), "self": dict(
        deployCount=1, deployCap=8, funds=4, shop=dict(slots=[{}], rewardPhase=False))}
    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    live.reader.preparation_frame = obs, image
    with patch("harness.screen.holdings.scan_holdings", side_effect=AssertionError("unexpected scan")), \
            patch("harness.screen.hand.bench_rows", return_value=[]), \
            patch("harness.screen.vision.rack_conflicts", return_value=[]):
        result = live.refresh_holdings(obs, board)
    assert not result["reads"] and live.state.holdings_round == 2
    assert live.track.board["11,6"] is piece and live.reader.preparation_frame == (None, None)

    obs["match"]["round"] = live.state.round = 3
    live.reader.preparation_frame = obs, image
    live.reader.field_frame = (("test", "shopExpanded", "normal"), image,
                               [dict(row=11, col=6, occupied=False, p_empty=.999)])
    with patch("harness.screen.holdings.scan_holdings", side_effect=HoldingsFundsChanged("balance changed")) as scan, \
            patch("harness.screen.hand.bench_rows", return_value=[]), \
            patch("harness.screen.vision.rack_conflicts", return_value=[]):
        try:
            live.refresh_holdings(obs, board)
        except HoldingsFundsChanged:
            pass
        else:
            raise AssertionError("missed conflicting deployment")
    assert scan.call_args.kwargs["areas"] == {"board"}
    assert live.state.holdings_round == 2 and live.track.board["11,6"] is piece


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
    carry_preparation(screen.tasker)
    preview_routes(screen.tasker)
    resume_holdings(screen.tasker)
    resume_holdings(screen.tasker, interrupted=True)
    resume_holdings(screen.tasker, interrupted=True, agent=True)
    opening(screen.tasker)
    attach(screen.tasker)
    layout_routes(screen.tasker)
    draft_routes(screen.tasker)
    scene_routes(screen.tasker)
    transition_route(screen.tasker)
    decision_route(screen.tasker, controller)
    finite_batch(screen.tasker)
    interrupted_scan(screen.tasker)
    cutoff_routes(screen.tasker)
    equipment(screen.tasker)
    print("Live routing passed, including 6 waits, 2 preparation cutoffs and a device-side decision click")
