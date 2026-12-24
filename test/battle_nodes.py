"""Run production battle routing with deterministic recognition inputs, without OCR or a device."""
import argparse
import json
from time import perf_counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from maa.custom_recognition import CustomRecognition
from maa.resource import Resource
from maa.tasker import Tasker
from PIL import Image

from harness.screen.native import OfflineController, recognition_data
from harness.screen.flow import ERRORS, NavigationRecognition
from harness.screen.session import RunResult
from tools.check_pipeline import check_structure


class Replay(OfflineController):
    following = iter(())

    def touch_down(self, contact, x, y, pressure):
        self.clicks.append((x, y))
        return True

    def touch_up(self, contact):
        self.visible = next(self.following, {"Supply.Screen"})
        return True

    def touch_move(self, contact, x, y, pressure):
        return True


class Signals(CustomRecognition):
    def analyze(self, context, argv):
        name = json.loads(argv.custom_recognition_param)
        if name == "Observe.Snapshot":
            return self.AnalyzeResult((0, 0, 1, 1), {"snapshot": {"screen": "fixture"}})
        if name in self.controller.visible:
            if name == "Command.View":
                return (1155, 235, 1, 1)
            if name in ("Entry.StartButton", "Recovery.ResumeButton") and "transition" in self.controller.visible:
                self.controller.visible = next(self.controller.following)
            return (10, 10, 4, 4)


def preview_cases(tasker, controller):
    ready = {"Panel.EnemyPreviewButton", "Rest.Active"}
    panel = {"Panel.CloseEnemyPreview", "Panel.ScrollEnemyPreview", "Panel.CloseEnemyPreviewScrolled"}
    open_panel = "Panel.OpenEnemyPreview"
    stop = "Observe.UnexpectedScreen"
    for scroll in (False, True):
        entry = "Panel.WaitEnemyPreviewForScroll" if scroll else "Panel.WaitEnemyPreview"
        target = ["Panel.ScrollEnemyPreview", "Panel.CloseEnemyPreviewScrolled"] if scroll else ["Panel.CloseEnemyPreview"]
        cases = [
            ([panel | ready, panel], target),
            ([ready, panel, panel], [open_panel, *target]),
            ([ready, ready, ready, panel, panel], [open_panel] * 3 + target),
            ([ready, ready, set()], [open_panel, open_panel, stop]),
            ([ready, ready | {"Live.StopRequested"}], [open_panel, "Live.StopRequested"]),
            ([ready | {"Supply.Screen"}], ["Scene.ActionBoundary"]),
            ([ready | {"Screen.OperatorDetailsVisible"}], ["Panel.PreviewBlocked"]),
            ([ready - {"Rest.Active"}], [stop]),
            ([set()], [stop]),
        ]
        for frames, expected in cases:
            controller.visible, controller.following, controller.clicks = frames[0], iter(frames[1:]), []
            job = tasker.post_task(entry).wait()
            names = [step.name for step in job.get().nodes if step.name]
            assert names == [entry, *expected], (entry, frames, names)
            assert len(controller.clicks) == sum(name in panel or name == open_panel for name in expected), names
    print("18 enemy preview cases passed")


def navigation_cases(tasker, controller):
    full = {"Rest.Text", "EquipChoice.ReplaceTitle", "Scene.EquipmentCloseIcon"}
    obstruction = {"Screen.MatchInfoPanel", "Screen.MatchInfoCross"}
    bond = {"Screen.BondPanel", "Screen.BondUnderline"}
    board = {"Board.Begin"}
    rack = {"EquipmentRead.Visible"}
    navigate = "Scene.Navigate"
    choice = "Scene.ShopChoice"
    stop = "Observe.UnexpectedScreen"
    cases = [
        ("Observe.Before", [set()], ["Observe.Snapshot"], 0),
        ("Shop.SetView", [full, {"Shop.ViewAlreadySet"}],
         ["Scene.CloseEquipmentFull", "Shop.ViewAlreadySet"], 1),
        ("Shop.SetView", [{"Rest.Text", "Screen.OperatorDetailsVisible"}, {"Shop.SwitchView"}],
         ["Scene.CloseOperator", "Shop.SwitchView"], 2),
        ("Shop.SetView", [{"Screen.OperatorDetailsVisible"}], [stop], 0),
        ("Shop.SetView", [{"Rest.Text", "Screen.OperatorDetailsVisible", "Supply.Screen"}],
         ["Scene.ActionBoundary"], 0),
        ("Shop.EnterExpanded", [full | {"Shop.ExpandText", "Screen.PrepHud"}, {"Shop.Expanded", "Screen.PrepHud"}],
         [navigate, "Scene.CloseEquipmentFull", "Scene.PrepAccess", "Shop.ExpandedAccess", "Scene.RackVisible"], 1),
        ("Shop.SetView", [full - {"Scene.EquipmentCloseIcon"}], [stop], 0),
        ("Shop.SetView", [full - {"EquipChoice.ReplaceTitle"}], [stop], 0),
        ("Shop.SetView", [full | {"Supply.Screen"}], ["Scene.ActionBoundary"], 0),
        ("Board.Deploy", [board], [navigate, "Scene.BoardAccess", "Board.Begin"], 0),
        ("Board.Deploy", [obstruction, board],
         [navigate, "Scene.CloseMatchInfo", "Scene.BoardAccess", "Board.Begin"], 1),
        ("EquipmentRead.ScanSlot", [bond, rack],
         [navigate, "Scene.CloseBond", "Scene.RackAccess", "EquipmentRead.Visible"], 1),
        ("BoardRead.Scan", [{"Shop.Expanded", "Screen.PrepHud"}, {"BoardRead.Anchor"}],
         [navigate, "Scene.BoardAccess", "Scene.FoldShop", "BoardRead.Anchor"], 1),
        ("BoardRead.Scan", [{"Shop.Expanded", "Screen.PrepHud"}, bond, {"BoardRead.Anchor"}],
         [navigate, "Scene.BoardAccess", "Scene.FoldShop", "Scene.CloseBond", "BoardRead.Anchor"], 2),
        ("EquipmentRead.ScanSlot", [{"Shop.ExpandText", "Screen.PrepHud"}, bond, rack],
         [navigate, "Scene.RackAccess", "Scene.OpenRack", "Scene.CloseBond", "EquipmentRead.Visible"], 2),
        ("Shop.Refresh", [{"Shop.ExpandText", "Screen.PrepHud"}, {"Shop.ClickRefresh"}],
         [navigate, "Scene.RackAccess", "Scene.OpenRack", "Shop.ClickRefresh", "Shop.Submitted"], 2),
        ("Screen.ReadRoster", [{"Screen.OperatorDetailsVisible", "Rest.Text", "Withdraw.Icon"},
                               {"Screen.RosterObservation"}],
         [navigate, "Scene.CloseOperator", "Scene.PrepAccess", "Screen.RosterObservation"], 1),
        ("Panel.ClosePanel", [{"Command.View", "Command.Title", "Rest.Text"}], ["Command.ClosePanel"], 1),
        ("Panel.ClosePanel", [{"Rest.ReturnedRest"}], ["Rest.ReturnedRest"], 0),
        ("Panel.ClosePanel", [{"Board.FacingCancelIcon"}], ["Panel.CancelFacing"], 1),
        ("Panel.ClosePanel", [{"Command.View", "Rest.Text"}], [stop], 0),
        ("Panel.InspectMatchInfo", [obstruction, {"Panel.OpenMatchInfo"}, {"Panel.CloseMatchInfo"}],
         [navigate, "Scene.CloseMatchInfo", "Scene.PrepAccess", "Panel.WaitMatchInfo",
          "Panel.OpenMatchInfo", "Panel.CloseMatchInfo"], 3),
        ("Board.InspectSale", [{"Board.ReadSaleQuote"}], ["Board.ReadSaleQuote"], 0),
        ("Battle.ReadyBattle", [{"Battle.ReadyPrompt", "Battle.RememberRound"}, {"Scene.LeftPreparation"}],
         ["Battle.ResumeReady", "Battle.ReadySubmitted"], 1),
        ("Board.Deploy", [{"Supply.Screen", *obstruction}], [navigate, "Scene.ActionBoundary"], 0),
        ("Board.Deploy", [set()], [navigate, "Scene.BoardAccess", stop], 0),
        ("Shop.Buy", [obstruction, {"Scene.ConfirmPurchase"}],
         [choice, "Scene.CloseMatchInfo", "Scene.ConfirmPurchase", "Shop.Submitted"], 2),
        ("Shop.Level", [{"Scene.ConfirmUpgrade", "Shop.ClickControl"}],
         [choice, "Scene.ConfirmUpgrade", "Shop.Submitted"], 1),
        ("Shop.Freeze", [{"Scene.ConfirmPurchase", "Scene.ConfirmUpgrade"}], [choice, stop], 0),
        ("Shop.Buy", [{"Scene.ConfirmUpgrade"}], [choice, stop], 0),
    ]
    for entry, frames, expected, clicks in cases:
        controller.visible, controller.following, controller.clicks = frames[0], iter(frames[1:]), []
        job = tasker.post_task(entry).wait()
        names = [step.name for step in job.get().nodes if step.name]
        assert names == [entry, *expected], (entry, names)
        assert len(controller.clicks) == clicks, (entry, controller.clicks)
        if "Command.ClosePanel" in names:
            assert controller.clicks == [(1155, 235)], controller.clicks
        if "Scene.CloseEquipmentFull" in names:
            assert controller.clicks == [(1231, 189)], controller.clicks
        if "Scene.CloseOperator" in names:
            assert controller.clicks[0] == (1030, 70), controller.clicks
    print(f"{len(cases)} shared navigation cases passed")


def title_cases(tasker, controller):
    overrides = {
        "Replay.Title": {"next": ["Lifecycle.Title", "Replay.Miss"]},
        "Lifecycle.Title": {"next": ["Entry.ResumeEntrance"]},
        "Scene.EventAccess": {"recognition": "Custom", "custom_recognition": "Signals",
                              "custom_recognition_param": "arrived", "next": []},
        "Entry.Login": {"timeout": 300},
        "Entry.HomeRoute": {"enabled": False},
    }
    for template, target in ((None, None), ("wake", (640, 511)), ("start", (640, 680))):
        controller.visible, controller.clicks = set(), []
        controller.following = iter([{"arrived"}])
        controller.image.fill(0)
        if template:
            with Image.open(f"assets/resource/image/entry/{template}.png") as image:
                x, y = target[0] - image.width // 2, target[1] - image.height // 2
                controller.image[y:y+image.height, x:x+image.width] = np.asarray(image.convert("RGB"))[:, :, ::-1]
        job = tasker.post_task("Replay.Title", overrides).wait()
        assert job.succeeded and controller.clicks == ([target] if target else []), (template, controller.clicks)
    # Reuse the START frame above until a simulated transition. Keep the PC
    # press and hit budget, shortening only the animation delay for replay.
    pc = json.loads(Path("assets/resource_pc/pipeline/ENTRY.json").read_text(encoding="utf-8"))["Entry.StartScreen"]
    overrides["Entry.StartScreen"] = {**pc, "post_delay": 0}
    for accepted in (1, 2, 3, None):
        controller.visible, controller.clicks = set(), []
        controller.following = iter([set()] * (accepted - 1) + [{"arrived"}] if accepted else [])
        job = tasker.post_task("Replay.Title", overrides).wait()
        steps = job.get().nodes
        expected = "Scene.EventAccess" if accepted else "Observe.UnexpectedScreen"
        assert steps[-1].name == expected, [node.name for node in steps]
        assert controller.clicks == [(640, 680)] * (accepted or 3), controller.clicks
        assert all(node.action.action == "LongPress" for node in steps if node.name == "Entry.StartScreen")
    print("3 title template and 4 PC start cases passed")


def entrance_cases(tasker, controller, navigation):
    solo, multi = "Lifecycle.Entrance", "Lifecycle.MultiEntrance"
    saved, fresh = "Entry.SavedMatch", "Entry.NoSavedMatch"
    cases = [
        ("Entry.LaunchSoloEntrance", {solo}, solo),
        ("Entry.LaunchMultiEntrance", {multi}, multi),
        ("Entry.LaunchSoloBriefing", {solo, saved, "Entry.ClickNewSolo"}, saved),
        ("Entry.ResumeEntrance", {solo, saved, fresh}, saved),
        ("Entry.ResumeEntrance", {solo, fresh}, fresh),
        ("Entry.ResumeEntrance", {multi, "Entry.ResumeMulti"}, "Entry.ResumeMulti"),
        ("Entry.EnterBriefing", {"Lifecycle.Briefing"}, "Entry.BriefingCheckpoint"),
        ("Entry.EnterBriefing", {"Lifecycle.Strategy"}, "Entry.BriefingPassed"),
        ("Entry.EnterBriefing", {"Lifecycle.Squad"}, "Entry.BriefingPassed"),
        ("Entry.EnterBriefing", {"Screen.PrepHud", "Rest.ReturnedRest"}, "Entry.BriefingPassed"),
        ("Entry.EnterSquad", {"Lifecycle.Squad"}, "Entry.SquadCheckpoint"),
        ("Entry.EnterSquad", {"Screen.PrepHud", "Rest.ReturnedRest"}, "Entry.SquadPassed"),
        ("Entry.EnterLayout", {"Screen.PrepHud", "Rest.Text"}, "Entry.Layout"),
        ("Entry.OpenEvent", {solo}, "Entry.EventEntrance"),
        ("Entry.ResumeEntrance", set(), "Observe.UnexpectedScreen"),
    ]
    overrides = {"Entry.StartGame": {"action": "DoNothing", "post_delay": 0, "timeout": 300},
                 "Entry.Navigate": {"timeout": 200}, "Observe.UnexpectedScreen": {"recognition": "DirectHit"}}
    for name in (solo, multi, saved, fresh, "Entry.ResumeMulti", "Entry.ClickNewSolo", "Entry.ClickSolo",
                 "Entry.ClickStart", "Entry.ClickBriefingReady", "Entry.SwitchToSolo", "Lifecycle.Squad",
                 "Lifecycle.Difficulty", "Lifecycle.Briefing", "Lifecycle.Strategy", "Rest.ReturnedRest",
                 "Entry.OpenRequestedEvent", "Entry.OpenTerminal", "Entry.DailySupply", "Entry.Announcement",
                 "Entry.Calendar", "Entry.ProtocolCard"):
        overrides[name] = dict(recognition="Custom", custom_recognition="Signals", custom_recognition_param=name)
    for entry, visible, expected in cases:
        controller.visible, controller.clicks = visible, []
        controller.image.fill(0)
        with patch("harness.screen.flow.screen_snapshot", return_value={"screen": "preparation", "round": 9}):
            job = tasker.post_task(entry, overrides).wait()
        names = [step.name for step in job.get().nodes]
        assert names.count("Entry.Navigate") == 1 and names[-1] == expected and not controller.clicks, names
    print(f"{len(cases)} entrance cases passed")

    # Run the real snapshot recognizers. Reconnection accepts the current match
    # even if it advanced while disconnected. Opening owns its own round constraint.
    exits = [
        ("Entry.Layout", None, "preparation", 8, True),
        ("Entry.Layout", None, "preparation", None, False),
        ("Entry.Layout", 1, "preparation", 1, True),
        ("Entry.Layout", 1, "preparation", 2, False),
        ("Entry.Layout", 9, "matchInfo", 9, False),
        ("Recovery.Returned", 9, "battle", 10, True),
        ("Recovery.Returned", 9, "equipmentSelection", None, True),
        ("Recovery.Returned", 9, "unknown", None, False),
    ]
    controller.visible = {"Rest.Text"}
    for target, expected_round, screen, rnd, accepted in exits:
        navigation.expected_round = expected_round
        snapshot = {"screen": screen, "round": rnd}
        with patch("harness.screen.flow.screen_snapshot", return_value=snapshot):
            job = tasker.post_task("Replay.Probe", {"Replay.Probe": {"next": [target, "Replay.Miss"]}}).wait()
        result = RunResult(job.succeeded, tuple(job.get().nodes))
        navigation.collect_results(result.nodes)
        assert result.finished(target if accepted else "Replay.Miss"), (snapshot, result.names)
        assert navigation.snapshot == (snapshot if accepted else None), result.names
    print(f"{len(exits)} opening and recovery snapshot cases passed")


def recovery_cases(tasker, controller, nodes):
    # One visible signal per frame. An unchanged frame models an ignored tap.
    cases = [
        ("Entry.SoloLanding", ["Entry.SwitchToSolo", "Entry.SwitchToSolo", "Lifecycle.Entrance"]),
        ("Entry.MultiLanding", ["Entry.SwitchToMulti", "Lifecycle.MultiEntrance"]),
        ("Entry.ResumeLanding", ["Entry.SwitchToSolo", "Entry.SavedMatch"]),
        ("Recovery.Route", ["Entry.StartScreen", "Entry.WakeForEntrance", "Entry.Announcement",
                            "Entry.Calendar", "Entry.OpenTerminal", "Entry.OpenRequestedEvent", "Recovery.Returned"]),
        ("Result.Exit", ["Scene.ReturnFromResult", "Entry.Calendar", "Result.ReturnedHome"]),
        ("Scene.AwaitHome", ["Scene.ReturnFromResult", "Entry.Announcement", "Scene.Home"]),
        ("Interrupt.Leave", ["Interrupt.OpenLeave", "Interrupt.OpenLeave", "Interrupt.ConfirmLeave"]),
        ("Interrupt.WaitHome", ["Interrupt.ReturnHome", "Entry.SwitchToSolo", "Interrupt.NewEntrance"]),
        ("Multi.Open", ["Entry.SwitchToMulti", "Multi.OpenSearch", "Multi.StartSearch"]),
        ("Multi.RoomOpen", ["Scene.OpenAlliance", "Scene.OpenAlliance", "Lifecycle.PrivateRoom"]),
        ("Panel.WaitBondDetail", ["Panel.OpenBondDetail", "Panel.OpenBondDetail", "Panel.CloseBondDetail"]),
        ("Panel.WaitMatchInfo", ["Panel.OpenMatchInfo", "Panel.OpenMatchInfo", "Panel.CloseMatchInfo"]),
    ]
    for entry, path in cases:
        overrides = {entry: {"recognition": "DirectHit", "timeout": 350, "rate_limit": 20}}
        for ref in nodes[entry]["next"]:
            name = ref.removeprefix("[JumpBack]")
            overrides[name] = dict(recognition="Custom", custom_recognition="Signals",
                                   custom_recognition_param=name, pre_delay=0, post_delay=0)
        overrides[path[-1]].update(action="DoNothing", next=[])
        controller.visible, controller.following = {path[0]}, iter({step} for step in path[1:])
        controller.clicks = []
        job = tasker.post_task(entry, overrides).wait()
        names = [node.name for node in job.get().nodes if node.name]
        assert job.succeeded and names == [entry, *path], (entry, names)
        assert len(controller.clicks) == len(path) - 1, (entry, controller.clicks)
    print(f"{len(cases)} recovery cases passed")


def stalled_click_cases(tasker, controller):
    """A lifecycle tap that leaves the screen unchanged is repeated at most twice, then the task fails."""
    resume = {"Lifecycle.Entrance", "Recovery.ResumeButton"}
    start = {"Lifecycle.Difficulty", "Entry.StartButton"}
    overrides = {name: dict(recognition="Custom", custom_recognition="Signals", custom_recognition_param=name)
                 for name in resume | start | {"Recovery.Returned", "Entry.BriefingCheckpoint",
                                               "Entry.BriefingPassed"}}
    overrides["Recovery.Returned"].update(next=[])
    overrides["Entry.BriefingCheckpoint"].update(action="DoNothing", next=[], pre_delay=0, post_delay=0)
    overrides.update({
        "Recovery.Resume": {"timeout": 300, "rate_limit": 20, "post_delay": 0},
        "Recovery.ResumeStalled": {"post_delay": 0, "rate_limit": 20},
        "Recovery.ResumeAgain": {"post_delay": 0},
        "Entry.StartToBriefing": {"timeout": 300, "rate_limit": 20},
        "Entry.StartStalled": {"post_delay": 0, "rate_limit": 20},
        "Entry.ClickStartAgain": {"post_delay": 0},
        "Entry.StartTimedOut": {"pre_delay": 0, "post_delay": 0},
    })
    stalled, again = "Recovery.ResumeStalled", "Recovery.ResumeAgain"
    cases = [
        ("Recovery.Resume", [resume, {"Recovery.Returned"}], ["Recovery.Returned"], 1),
        ("Recovery.Resume", [resume, resume, {"Recovery.Returned"}], [stalled, again, "Recovery.Returned"], 2),
        ("Recovery.Resume", [resume] * 6, [stalled, again, stalled, again, "Recovery.TimedOut"], 3),
        ("Recovery.Resume", [resume, resume | {"transition"}, {"Recovery.Returned"}],
         [stalled, "Recovery.ResumeLeft", "Recovery.Returned"], 1),
        ("Recovery.Resume", [resume, {"Recovery.ResumeButton"}], ["Recovery.TimedOut"], 1),
        ("Entry.StartToBriefing", [start | {"transition"}, {"Entry.BriefingCheckpoint"}],
         ["Entry.StartStalled", "Entry.StartLeft", "Entry.BriefingCheckpoint"], 0),
        ("Entry.StartToBriefing", [start | {"Entry.BriefingCheckpoint"}], ["Entry.BriefingCheckpoint"], 0),
        ("Entry.StartToBriefing", [{"Lifecycle.Difficulty"}], ["Entry.StartTimedOut"], 0),
        ("Entry.StartToBriefing", [start, {"Entry.BriefingCheckpoint"}],
         ["Entry.StartStalled", "Entry.ClickStartAgain", "Entry.BriefingCheckpoint"], 1),
        ("Entry.StartToBriefing", [start] * 6,
         ["Entry.StartStalled", "Entry.ClickStartAgain"] * 2 + ["Entry.StartTimedOut"], 2),
        ("Entry.StartToBriefing", [set()], ["Entry.StartTimedOut"], 0),
    ]
    for entry, frames, expected, clicks in cases:
        controller.visible, controller.following, controller.clicks = frames[0], iter(frames[1:]), []
        job = tasker.post_task(entry, overrides).wait()
        result = RunResult(job.succeeded, tuple(node for node in job.get().nodes if node.name))
        assert result.names == [entry, *expected], (entry, result.names)
        assert len(controller.clicks) == clicks, (entry, controller.clicks)
        if expected[-1].endswith("TimedOut"):
            assert result.failure(ERRORS) == ERRORS[expected[-1]]
        else:
            assert result.finished(expected[-1]) and not result.failure(ERRORS)
    print(f"{len(cases)} stalled click cases passed")


def interrupt_cases(tasker, controller):
    entrance = {"Lifecycle.Entrance", "Interrupt.SavedRound", "Interrupt.AbandonText"}
    prompt = {"Lifecycle.AbandonConfirm", "Interrupt.ConfirmText"}
    overrides = json.loads(Path("assets/resource_pc/pipeline/INTERRUPT.json").read_text(encoding="utf-8"))
    overrides["Interrupt.ContinueToAbandon"] = {"timeout": 250}
    overrides["Interrupt.ConfirmAbandon"] = {"next": []}
    for name in entrance | prompt:
        overrides[name] = dict(recognition="Custom", custom_recognition="Signals", custom_recognition_param=name)
    for frames, taps, last in [
        ([prompt | entrance], 0, "Interrupt.ConfirmAbandon"),
        ([entrance, prompt], 1, "Interrupt.ConfirmAbandon"),
        ([entrance, entrance, prompt], 2, "Interrupt.ConfirmAbandon"),
        ([entrance, set()], 1, "Interrupt.AbandonPromptMissing"),
        ([entrance - {"Interrupt.SavedRound"}], 0, "Interrupt.AbandonPromptMissing"),
    ]:
        controller.visible, controller.following, controller.clicks = frames[0], iter(frames[1:]), []
        job = tasker.post_task("Interrupt.ContinueToAbandon", overrides).wait()
        names = [node.name for node in job.get().nodes]
        assert names[-1] == last and controller.clicks[:taps] == [(907, 659)] * taps, names
        assert len(controller.clicks) == taps + (last == "Interrupt.ConfirmAbandon"), controller.clicks
    print("5 interrupt cases passed")


def navigation_policy_cases(nodes):
    """Exercise the static checks on copies, before replacing real recognizers with signals."""
    local = {"time": 200, "target": [600, 610, 60, 30]}
    cases = [
        ("Entry.StartScreen", {"post_wait_freezes": local}, True),
        ("Entry.StartScreen", {"post_wait_freezes": {"time": 200, "target": [0, 0, 0, 0]}}, False),
        ("Entry.StartScreen", {"post_wait_freezes": {"time": 200, "target": [0, 0, 1280, 720]}}, False),
        ("Shop.BuySlot", {"post_wait_freezes": local}, False),
        ("Scene.ConfirmUpgrade", {"max_hit": 2}, False),
        ("Scene.Navigate", {"next": ["[Anchor]Scene.Access", "[JumpBack]Shop.BuySlot"]}, False),
        ("Interrupt.ContinueToAbandon", {"next": ["Interrupt.OpenAbandon", "[JumpBack]Interrupt.ConfirmAbandon"]}, False),
        ("Entry.StartStalled", {"max_hit": 3}, False),
        ("Entry.ClickStartAgain", {"all_of": ["Entry.StartButton"]}, False),
        ("Recovery.ResumeAgain", {"target": [1, 2]}, False),
        ("Recovery.Resume", {"on_error": []}, False),
        ("Shop.BuySlot", {"next": ["Entry.ClickStartAgain"]}, False),
        ("Scene.BoardAccess", {"timeout": 5000}, False),
        ("Entry.Navigate", {"timeout": 300}, False),
        ("Recovery.Resume", {"timeout": 5000}, False),
        ("Scene.CloseOperator", {"recognition": "DirectHit"}, False),
        ("Battle.Wave", {"next": ["Battle.RestAfterBattle"]}, False),
        ("Multi.Spectating", {"next": ["Scene.BattleExit"]}, False),
        ("Panel.CancelFacing", {"next": ["Rest.ReturnedRest"]}, False),
        ("Live.Decision", {"action": "Click"}, False),
        ("Live.Limit", {"next": []}, False),
        ("Layout.Commander", {"action": "Click"}, False),
        ("Layout.Route", {"next": []}, False),
    ]
    for name, change, valid in cases:
        errors = check_structure({**nodes, name: {**nodes[name], **change}})
        assert bool(errors) != valid, (name, change, errors)
    print(f"{len(cases)} navigation policy cases passed")


def battle_cases(tasker, controller):
    cases = json.loads(Path(__file__).with_name("battle_cases.json").read_text(encoding="utf-8"))
    for visible, expected, *snapshots in cases:
        controller.visible = set(visible)
        controller.clicks = []
        controller.image.fill(0)
        if "Multi.Spectating" in visible:
            controller.image[598:634, 482:797] = (200, 200, 0)
        snapshot = snapshots[0] if snapshots else {"screen": "fixture"}
        with patch("harness.screen.flow.screen_snapshot", return_value=snapshot):
            job = tasker.post_task("Battle.WaitBattle").wait()
        steps = job.get().nodes
        names = [step.name for step in steps if step.name]
        assert names == ["Battle.WaitBattle", *expected], (visible, names)
        assert len(controller.clicks) == expected.count("Scene.CloseMatchInfo"), controller.clicks
        if expected[-1].startswith("Scene."):
            assert job.succeeded and list(recognition_data(steps[-1].recognition)) == [{"snapshot": snapshot}], names
    print(f"{len(cases)} battle node cases passed")


def template_cases(tasker, controller):
    for sample in ("normal", "shopExpanded", "drag", "drag2"):
        with Image.open(f"samples/boss-right/{sample}.png") as image:
            controller.image = np.asarray(image.convert("RGB"))[:, :, ::-1].copy()
        job = tasker.post_task("Replay.Probe").wait()
        step = job.get().nodes[-1]
        assert job.succeeded and step.name == "Screen.BossRight", sample
        expected_xy = [737, 306] if sample == "shopExpanded" else [796, 390]
        assert list(step.recognition.best_result.box[:2]) == expected_xy, sample
    controller.image.fill(0)
    job = tasker.post_task("Replay.Probe").wait()
    assert job.succeeded and job.get().nodes[-1].name == "Replay.Miss"
    print("5 board template cases passed")


def main():
    groups = {
        "battle": battle_cases, "preview": preview_cases, "navigation": navigation_cases,
        "title": title_cases, "entrance": lambda tasker, controller: entrance_cases(tasker, controller, navigation),
        "recovery": lambda tasker, controller: recovery_cases(tasker, controller, nodes),
        "stalled": stalled_click_cases, "interrupt": interrupt_cases, "templates": template_cases,
    }
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", nargs="+", choices=groups, help="Run selected groups only (default: all)")
    selected = parser.parse_args().group or groups
    nodes = {}
    for path in Path("assets/resource/pipeline").glob("*.json"):
        nodes.update(json.loads(path.read_text(encoding="utf-8-sig")))
    navigation_policy_cases(nodes)
    leaves = {
        "Battle.ReadyPrompt", "Battle.RememberRound",
        "Live.StopRequested", "Battle.JointDefense", "Battle.InProgress", "Battle.LeaderActive",
        "Battle.MultiReadyWaiting", "Rest.Active", "Observe.Snapshot",
        "Bounty.Screen", "Supply.Screen", "Tactic.Screen", "Bounty.MultiTurn", "Result.EndPanel", "Result.HomeButton",
        "Recovery.Notice", "Screen.MatchInfoPanel", "Screen.MatchInfoCross", "Screen.EnemyPanel",
        "Screen.EnemyPreviewButton", "Rest.Text", "Withdraw.Icon", "HandSale.Button",
        "Panel.EnemyPreviewButton", "Scene.LeftPreparation",
        "Screen.OperatorDetailsVisible", "Screen.EnemyPanelIcon", "Board.FacingCancelIcon",
        "Board.SellText", "Shop.ConfirmLevelText", "Screen.PrepHud", "Shop.ClickRefresh",
        "Panel.CloseEnemyPreview", "Panel.ScrollEnemyPreview", "Panel.CloseEnemyPreviewScrolled",
    }
    leaves.update({"Screen.BondPanel", "Screen.BondUnderline", "Shop.ExpandText", "Shop.Expanded",
                   "Scene.ConfirmPurchase", "Scene.ConfirmUpgrade", "Shop.ClickControl", "Shop.BuySlot",
                   "Shop.AlreadySet", "Shop.ClickFreeze"})
    leaves.update({"Command.View", "Command.Title", "Rest.ReturnedRest", "Panel.CloseBondDetail"})
    leaves.update({"Panel.OpenMatchInfo", "Panel.CloseMatchInfo", "Shop.ViewAlreadySet", "Shop.SwitchView",
                   "Scene.EquipmentCloseIcon", "EquipChoice.ReplaceTitle"})
    for name in ("Board.Begin", "EquipmentRead.Visible",
                 "Board.ReadSaleQuote", "BoardRead.Anchor", "Screen.RosterObservation"):
        nodes[name] = {"post_delay": 0}
        leaves.add(name)
    for name in leaves:
        nodes[name].update(recognition="Custom", custom_recognition="Signals", custom_recognition_param=name)
    for name, node in nodes.items():
        # Replay advances on input, without client animations. Keep routing and timeout branches.
        node.update(pre_delay=0, post_delay=0)
        if name in ("Panel.ClosePanel", "Shop.SetView", "Scene.Navigate", "Scene.BoardAccess",
                    "Scene.RackAccess", "Scene.PrepAccess", "Scene.ShopChoice"):
            node.update(timeout=200, rate_limit=20)
        if name.startswith("Panel.") and "EnemyPreview" in name:
            node.update(timeout=200, rate_limit=20, duration=20)
        if node.get("on_error") == ["Battle.WaitExpired"]:
            node.update(timeout=200, rate_limit=20)

    controller = Replay(np.zeros((720, 1280, 3), dtype=np.uint8))
    controller.set_screenshot_use_raw_size(True)
    assert controller.post_connection().wait().succeeded
    resource = Resource()
    signals = Signals()
    signals.controller = controller
    resource.register_custom_recognition("Signals", signals)
    from harness.screen.session import _ShopTextCandidate
    shop_candidate = _ShopTextCandidate()
    resource.register_custom_recognition("ArkShopTextCandidate", shop_candidate)
    navigation = NavigationRecognition({}, "inspect-enemies", None, None, 9)
    navigation.started_round = 9
    resource.register_custom_recognition("ArkNavigation", navigation)
    nodes["Replay.Probe"] = {"next": ["Screen.BossRight", "Replay.Miss"], "post_delay": 0}
    nodes["Replay.Miss"] = {"post_delay": 0}
    assert resource.post_image(Path("assets/resource/image").resolve()).wait().succeeded
    with TemporaryDirectory() as folder:
        path = Path(folder) / "battle.json"
        path.write_text(json.dumps(nodes), encoding="utf-8")
        assert resource.post_pipeline(path).wait().succeeded
    tasker = Tasker()
    assert tasker.bind(resource, controller)
    for name, run_cases in groups.items():
        if name in selected:
            start = perf_counter()
            run_cases(tasker, controller)
            print(f"{name}  {perf_counter() - start:.2f}s", flush=True)


if __name__ == "__main__":
    main()
