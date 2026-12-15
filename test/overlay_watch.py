"""The overlay watch turns MaaFW node events into display events without touching the task."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

import numpy as np

from harness.plugins.overlay_watch import OverlayWatch

PARAMS = {"identity": .8, "direction": .8}


def watch(board=None):
    published = []
    item = OverlayWatch.__new__(OverlayWatch)
    centers = {"normal": [[139, 609], [238, 609]], "shopExpanded": [[187, 482], [269, 482]]}
    item.reader = SimpleNamespace(stages={"m05": {}}, slots={"hand": {"centersByView": centers}},
                                  report_recognition=lambda kind, **data: published.append((kind, data)))
    item.publish = lambda kind, **data: published.append((kind, data))
    item.board_of = lambda: board
    item.frames = Mock()
    return item, published


def context(image=None):
    node = {"recognition": {"param": {"custom_recognition_param": PARAMS}}}
    return SimpleNamespace(get_node_data=lambda name: node,
                           tasker=SimpleNamespace(controller=SimpleNamespace(cached_image=image),
                                                  get_recognition_detail=lambda reco_id: reco_id))


class OverlayWatchEvents(TestCase):
    def test_shop_buttons_publish_the_camera(self):
        item, published = watch()
        item.on_raw_notification(context(), "Node.Action.Succeeded", {"name": "Scene.OpenRack"})
        item.on_raw_notification(context(), "Node.Action.Succeeded", {"name": "Scene.FoldShop"})
        item.on_raw_notification(context(), "Node.Action.Starting", {"name": "Scene.OpenRack"})
        with patch("harness.plugins.overlay_watch.recognition_data",
                   side_effect=lambda detail: iter([{"before": {"expanded": detail}}])):
            item.on_raw_notification(context(), "Node.Action.Succeeded", {"name": "Shop.SwitchView", "reco_id": False})
        self.assertEqual([data["expanded"] for _, data in published], [True, False, True])

    def test_operator_panel_opens_and_closes(self):
        item, published = watch()
        for msg, name in [("Node.Action.Starting", "BoardRead.Pick"), ("Node.Action.Succeeded", "BoardRead.Pick"),
                          ("Node.Action.Succeeded", "BoardRead.ReadDetails"), ("Node.Action.Starting", "Withdraw.Pick"),
                          ("Node.Action.Succeeded", "Withdraw.Click"), ("Node.Action.Starting", "Scene.CloseOperator")]:
            item.on_raw_notification(context(), msg, {"name": name})
        self.assertEqual(published, [("inspect", {"open": True}), ("inspect", {"open": False}),
                                     ("inspect", {"open": True}), ("inspect", {"open": False})])

    def test_each_deployment_frame_is_queued_once(self):
        item, published = watch()
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        item.on_raw_notification(context(frame), "Node.Recognition.Succeeded", {"name": "Board.Begin"})
        item.on_raw_notification(context(frame), "Node.Recognition.Failed", {"name": "Board.Begin"})
        item.on_raw_notification(context(frame), "Node.Recognition.Succeeded", {"name": "Board.PickHand"})
        item.on_raw_notification(context(frame), "Node.Recognition.Succeeded", {"name": "Board.ChooseFacing"})
        queued = [call.args[0] for call in item.frames.put_nowait.call_args_list]
        self.assertTrue(all(image is frame for image, _ in queued))
        self.assertEqual([params for _, params in queued], [PARAMS, None],
                         "the frame after the drop updates only the hand")
        self.assertEqual(published, [("view", {"expanded": False})])

    def test_preview_reports_the_field_in_both_cameras(self):
        board = {"stageId": "m05", "views": {
            "normal": {"groundCenters": [[1, 2, 100, 200]], "heightCorrection": []},
            "shopExpanded": {"groundCenters": [[1, 2, 110, 150]], "heightCorrection": []}}}
        item, published = watch(board)
        row = dict(row=1, col=2, operator="A", confidence=.9, dir="LEFT", dir_confidence=.9, p_empty=0)
        model = Mock()
        model.recognize_bench.return_value = [dict(slot=0, occupied=False, p_empty=.9),
                                              dict(slot=1, occupied=True, p_empty=0, operator="B", confidence=.9)]
        with patch("harness.screen.board.field.recognizer", return_value=model), \
                patch("harness.screen.deploy.deployment_tiles", return_value={(1, 2)}), \
                patch("harness.screen.board.field.field_rows", return_value=[row]):
            item.read(np.zeros((721, 1280, 3), dtype=np.uint8), PARAMS)
        (_, hand), (_, data) = published
        self.assertEqual([(cell["slot"], cell["points"]) for cell in hand["cells"]],
                         [(1, {"normal": [238, 609], "shopExpanded": [269, 482]})])
        self.assertEqual((data["source"], data["view"]), ("field", "normal"))
        self.assertEqual(data["cells"][0]["points"], {"normal": (100, 200), "shopExpanded": (110, 150)})

    def test_field_waits_for_a_stage_and_hand_does_not(self):
        item, published = watch(None)
        model = Mock()
        model.recognize_bench.return_value = []
        with patch("harness.screen.board.field.recognizer", return_value=model):
            item.read(np.zeros((720, 1280, 3), dtype=np.uint8), PARAMS)
        self.assertEqual([data["source"] for _, data in published], ["hand"])


class PluginBoundary(TestCase):
    def test_core_never_imports_plugins(self):
        root = Path(__file__).resolve().parent.parent / "harness"
        offenders = []
        for package in ("core", "screen", "runtime", "adapters"):
            for path in (root / package).rglob("*.py"):
                for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                    names = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                             else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
                    if any("plugins" in name.split(".") for name in names):
                        offenders.append(path.relative_to(root).as_posix())
        self.assertEqual(offenders, [], "core exposes hooks; displays and collectors subscribe to them")

    def test_overlay_watch_is_mounted_through_the_hooks(self):
        from harness.plugins import attach
        sinks, events = [], Mock()
        hooks = SimpleNamespace(publish=Mock(), add_node_sink=sinks.append, reader=object(), board_on_screen=Mock())
        with patch("harness.plugins.recognition_overlay.RecognitionOverlay"), \
                patch("harness.plugins.settings", return_value=SimpleNamespace(enabled=False, controller="win32")), \
                patch("harness.plugins.overlay_watch.Thread"):
            attach(events, Path("."), False, recognition_overlay=True, hooks=hooks)
        self.assertEqual([type(sink).__name__ for sink in sinks], ["OverlayWatch"])
        self.assertIs(sinks[0].reader, hooks.reader)


if __name__ == "__main__":
    main()
