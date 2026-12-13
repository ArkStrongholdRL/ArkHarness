"""Offline MaaFW routing checks. Run with python -m test.live_state_machine."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from harness.catalog import NEWSIM_CATALOG, load
from harness.core.checkpoint import GameState
from harness.live import Live
from harness.screen.capture import session
from harness.screen.live_bridge import dispatch
from harness.screen.native import OfflineController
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
    squad = "Entry.LiveSquad Entry.LivePreparation " + finish
    choose = "solo_commander " + squad
    for screen, entry in [("entrance", "Entry.EnterBriefing"), ("unknown", "Entry.LaunchSoloBriefing")]:
        trace.check("Live.Begin", f"begin {entry} read_briefing encode_opening Briefing.Confirm " + choose,
                    screen=screen, preview=0, group=0)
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
        live.io_watch = live.io_decide = live.io_observe_only = lambda: None
        terminal = dispatch(live, "Prep.Preview", live.facts)
        if terminal != "Live.Yield" or calls != [expected, "encode", "plan"]:
            raise ValueError((rnd, calls, terminal))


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
    controller = OfflineController(np.zeros((720, 1280, 3), dtype=np.uint8))
    controller.set_screenshot_use_raw_size(True)
    controller.post_connection().wait()
    screen = session(controller=controller, log_dir=Path("debug/live-state-machine").resolve())
    preview_routes(screen.tasker)
    opening(screen.tasker)
    draft_routes(screen.tasker)
    equipment(screen.tasker)
    print("Passed 4 opening choices, 4 resume screens, 4 draft routes and 7 equipment cases")
