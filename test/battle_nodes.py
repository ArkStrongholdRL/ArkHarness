"""Run production battle routing with deterministic recognition inputs, without OCR or a device."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from maa.custom_recognition import CustomRecognition
from maa.resource import Resource
from maa.tasker import Tasker
from PIL import Image

from harness.screen.native import OfflineController, recognition_data
from harness.screen.flow import NavigationRecognition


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
            return (10, 10, 4, 4)


def preview_cases(tasker, controller):
    ready = {"Panel.EnemyPreviewButton", "Rest.Active", "Round.Expected"}
    panel = {"Panel.CloseEnemyPreview", "Panel.ScrollEnemyPreview", "Panel.CloseEnemyPreviewScrolled"}
    recover = "Panel.ReopenEnemyPreview"
    stop = "Observe.UnexpectedScreen"
    for scroll in (False, True):
        entry = "Panel.OpenEnemyPreviewForScroll" if scroll else "Panel.OpenEnemyPreview"
        target = ["Panel.ScrollEnemyPreview", "Panel.CloseEnemyPreviewScrolled"] if scroll else ["Panel.CloseEnemyPreview"]
        cases = [
            ([panel | ready, panel], target),
            ([ready, panel, panel], [recover, *target]),
            ([ready, ready], [recover, stop]),
            ([ready | {"Supply.Screen"}], ["Scene.ActionBoundary"]),
            ([ready | {"Screen.OperatorDetailsVisible"}], [stop]),
            ([ready - {"Round.Expected"}], [stop]),
            ([set()], [stop]),
        ]
        for frames, expected in cases:
            controller.visible, controller.following, controller.clicks = ready, iter(frames), []
            job = tasker.post_task(entry).wait()
            names = [step.name for step in job.get().nodes if step.name]
            assert names == [entry, *expected], (entry, frames, names)
            assert len(controller.clicks) == 1 + sum(name.startswith("Panel.") for name in expected), names
    print("14 enemy preview cases passed")


def navigation_cases(tasker, controller):
    obstruction = {"Screen.MatchInfoPanel", "Screen.MatchInfoCross"}
    bond = {"Screen.BondPanel", "Screen.BondUnderline"}
    board = {"Board.DeployGuard"}
    rack = {"EquipmentRead.Visible"}
    navigate = "Scene.Navigate"
    choice = "Scene.ShopChoice"
    stop = "Observe.UnexpectedScreen"
    cases = [
        ("Board.Deploy", [board], [navigate, "Scene.BoardAccess", "Board.DeployGuard"], 0),
        ("Board.Deploy", [obstruction, board],
         [navigate, "Scene.CloseMatchInfo", "Scene.BoardAccess", "Board.DeployGuard"], 1),
        ("EquipmentRead.ScanSlot", [bond, rack],
         [navigate, "Scene.CloseBond", "Scene.RackAccess", "EquipmentRead.Visible"], 1),
        ("BoardRead.Scan", [{"Shop.Expanded", "Screen.PrepHud"}, {"BoardRead.Anchor"}],
         [navigate, "Scene.BoardAccess", "Scene.FoldShop", "BoardRead.Anchor"], 1),
        ("Shop.Refresh", [{"Shop.ExpandText", "Screen.PrepHud"}, {"Shop.ClickRefresh"}],
         [navigate, "Scene.RackAccess", "Scene.OpenRack", "Shop.ClickRefresh", "Shop.Submitted"], 2),
        ("Screen.ReadRoster", [{"Screen.OperatorDetailsVisible", "Rest.Text", "Withdraw.Icon"},
                               {"Screen.RosterObservation"}],
         [navigate, "Scene.CloseOperator", "Scene.PrepAccess", "Screen.RosterObservation"], 1),
        ("Panel.InspectMatchInfo", [obstruction, {"Panel.OpenMatchInfo"}],
         [navigate, "Scene.CloseMatchInfo", "Scene.PrepAccess", "Panel.OpenMatchInfo"], 1),
        ("Board.InspectSale", [{"Board.ReadSaleQuote"}], ["Board.ReadSaleQuote"], 0),
        ("Battle.ReadyBattle", [{"Battle.ResumeReady"}], ["Battle.ResumeReady"], 0),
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
    print(f"{len(cases)} shared navigation cases passed")


def title_cases(tasker, controller):
    overrides = {
        "Replay.Title": {"next": ["Lifecycle.Title", "Replay.Miss"]},
        "Lifecycle.Title": {"next": ["Entry.ResumeEntrance"]},
        "Entry.StartScreen": {"next": []},
        "Entry.WakeForEntrance": {"next": []},
    }
    for template, target in (("start", (640, 680)), ("wake", (640, 511)), (None, None)):
        controller.visible, controller.clicks = set(), []
        controller.image.fill(0)
        if template:
            with Image.open(f"resource/image/entry/{template}.png") as image:
                x, y = target[0] - image.width // 2, target[1] - image.height // 2
                controller.image[y:y+image.height, x:x+image.width] = np.asarray(image.convert("RGB"))[:, :, ::-1]
        job = tasker.post_task("Replay.Title", overrides).wait()
        assert job.succeeded and controller.clicks == ([target] if target else []), (template, controller.clicks)


def entrance_cases(tasker, controller):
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
        ("Entry.EnterSquad", {"Lifecycle.Squad"}, "Entry.SquadCheckpoint"),
        ("Entry.EnterLayout", {"Screen.PrepHud", "Rest.ReturnedRest"}, "Rest.ReturnedRest"),
        ("Entry.OpenEvent", {solo}, "Entry.EventEntrance"),
        ("Entry.ResumeEntrance", set(), "Observe.UnexpectedScreen"),
    ]
    overrides = {"Entry.StartGame": {"action": "DoNothing", "post_delay": 0, "timeout": 300},
                 "Entry.Navigate": {"timeout": 200}, "Observe.UnexpectedScreen": {"recognition": "DirectHit"}}
    for name in (solo, multi, saved, fresh, "Entry.ResumeMulti", "Entry.ClickNewSolo", "Entry.ClickSolo",
                 "Entry.ClickStart", "Entry.ClickBriefingReady", "Entry.SwitchToSoloBriefing", "Lifecycle.Squad",
                 "Lifecycle.Difficulty", "Lifecycle.Briefing", "Lifecycle.Strategy", "Rest.ReturnedRest",
                 "Entry.OpenRequestedEvent", "Entry.OpenTerminal", "Entry.DailySupply", "Entry.Announcement",
                 "Entry.Calendar", "Entry.ProtocolCard"):
        overrides[name] = dict(recognition="Custom", custom_recognition="Signals", custom_recognition_param=name)
    for entry, visible, expected in cases:
        controller.visible, controller.clicks = visible, []
        controller.image.fill(0)
        job = tasker.post_task(entry, overrides).wait()
        names = [step.name for step in job.get().nodes]
        assert names.count("Entry.Navigate") == 1 and names[-1] == expected and not controller.clicks, names
    print(f"{len(cases)} entrance cases passed")


def main():
    cases = json.loads(Path(__file__).with_name("battle_cases.json").read_text())
    nodes = {}
    for path in Path("resource/pipeline").glob("*.json"):
        nodes.update(json.loads(path.read_text(encoding="utf-8-sig")))
    leaves = {
        "Live.StopRequested", "Battle.JointDefense", "Battle.InProgress", "Battle.LeaderActive",
        "Battle.MultiReadyWaiting", "Rest.Active", "Battle.LaterRound", "Observe.Snapshot",
        "Bounty.Screen", "Supply.Screen", "Tactic.Screen", "Result.EndPanel", "Result.HomeButton",
        "Recovery.Notice", "Screen.MatchInfoPanel", "Screen.MatchInfoCross", "Screen.EnemyPanel",
        "Screen.EnemyPreviewButton", "Rest.Text", "Withdraw.Icon", "HandSale.Button",
        "Panel.EnemyPreviewButton", "Round.Expected", "Scene.LeftPreparation",
        "Screen.OperatorDetailsVisible", "Screen.EnemyPanelIcon", "Board.FacingCancelIcon",
        "Board.SellText", "Shop.ConfirmLevelText", "Screen.PrepHud", "Shop.ClickRefresh",
        "Panel.CloseEnemyPreview", "Panel.ScrollEnemyPreview", "Panel.CloseEnemyPreviewScrolled",
    }
    leaves.update({"Screen.BondPanel", "Screen.BondUnderline", "Shop.ExpandText", "Shop.Expanded",
                   "Scene.ConfirmPurchase", "Scene.ConfirmUpgrade", "Shop.ClickControl", "Shop.BuySlot",
                   "Shop.AlreadySet", "Shop.ClickFreeze"})
    for name in ("Board.DeployGuard", "EquipmentRead.Visible", "Panel.OpenMatchInfo",
                 "Board.ReadSaleQuote", "Battle.ResumeReady", "BoardRead.Anchor", "Screen.RosterObservation"):
        nodes[name] = {"post_delay": 0}
        leaves.add(name)
    for name in leaves:
        nodes[name].update(recognition="Custom", custom_recognition="Signals", custom_recognition_param=name)
    for name, node in nodes.items():
        if name in ("Scene.Navigate", "Scene.BoardAccess", "Scene.RackAccess", "Scene.PrepAccess", "Scene.ShopChoice"):
            node.update(timeout=200, rate_limit=20)
        if name.startswith("Panel.") and "EnemyPreview" in name:
            node.update(timeout=200, rate_limit=20, pre_delay=0, post_delay=0, duration=20)
        if node.get("on_error") == ["Battle.WaitExpired"]:
            node.update(timeout=200, rate_limit=20, pre_delay=0, post_delay=0)

    controller = Replay(np.zeros((720, 1280, 3), dtype=np.uint8))
    controller.set_screenshot_use_raw_size(True)
    assert controller.post_connection().wait().succeeded
    resource = Resource()
    signals = Signals()
    signals.controller = controller
    resource.register_custom_recognition("Signals", signals)
    resource.register_custom_recognition("ArkNavigation", NavigationRecognition({}, "inspect-enemies", None, None, 9))
    nodes["Replay.Probe"] = {"next": ["Screen.BossRight", "Replay.Miss"], "post_delay": 0}
    nodes["Replay.Miss"] = {"post_delay": 0}
    assert resource.post_image(Path("resource/image").resolve()).wait().succeeded
    with TemporaryDirectory() as folder:
        path = Path(folder) / "battle.json"
        path.write_text(json.dumps(nodes), encoding="utf-8")
        assert resource.post_pipeline(path).wait().succeeded
    tasker = Tasker()
    assert tasker.bind(resource, controller)
    for visible, expected in cases:
        controller.visible = set(visible)
        controller.clicks = []
        controller.image.fill(0)
        if "Multi.Spectating" in visible:
            controller.image[598:634, 482:797] = (200, 200, 0)
        job = tasker.post_task("Battle.WaitBattle").wait()
        steps = job.get().nodes
        names = [step.name for step in steps if step.name]
        assert names == ["Battle.WaitBattle", *expected], (visible, names)
        assert len(controller.clicks) == expected.count("Scene.CloseMatchInfo"), controller.clicks
        if expected[-1].startswith("Scene."):
            assert job.succeeded and list(recognition_data(steps[-1].recognition)) == [
                {"snapshot": {"screen": "fixture"}}
            ], names
    print(f"{len(cases)} battle node cases passed")
    preview_cases(tasker, controller)
    navigation_cases(tasker, controller)
    title_cases(tasker, controller)
    entrance_cases(tasker, controller)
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
    print("8 template cases passed")


if __name__ == "__main__":
    main()
