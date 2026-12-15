"""The overlay watch turns MaaFW node events into display events without touching the task."""
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

import numpy as np

from harness.screen.overlay_watch import OverlayWatch

PARAMS = {"identity": .8, "direction": .8}


def watch(board=None):
    published = []
    item = OverlayWatch.__new__(OverlayWatch)
    item.reader = SimpleNamespace(stages={"m05": {}}, report_recognition=lambda kind, **data: published.append((kind, data)))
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
        with patch("harness.screen.overlay_watch.recognition_data",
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
        item.frames.put_nowait.assert_called_once_with((frame, PARAMS))
        self.assertEqual(published, [("view", {"expanded": False})])

    def test_preview_reports_the_field_in_both_cameras(self):
        board = {"stageId": "m05", "views": {
            "normal": {"groundCenters": [[1, 2, 100, 200]], "heightCorrection": []},
            "shopExpanded": {"groundCenters": [[1, 2, 110, 150]], "heightCorrection": []}}}
        item, published = watch(board)
        row = dict(row=1, col=2, operator="A", confidence=.9, dir="LEFT", dir_confidence=.9, p_empty=0)
        with patch("harness.screen.board.field.recognizer", return_value=Mock()), \
                patch("harness.screen.deploy.deployment_tiles", return_value={(1, 2)}), \
                patch("harness.screen.board.field.field_rows", return_value=[row]):
            item.read(np.zeros((721, 1280, 3), dtype=np.uint8), PARAMS)
        (kind, data), = published
        self.assertEqual((kind, data["source"], data["view"]), ("recognition", "field", "normal"))
        self.assertEqual(data["cells"][0]["points"], {"normal": (100, 200), "shopExpanded": (110, 150)})

    def test_preview_waits_for_a_stage(self):
        item, published = watch(None)
        with patch("harness.screen.board.field.recognizer", return_value=Mock()):
            item.read(np.zeros((720, 1280, 3), dtype=np.uint8), PARAMS)
        self.assertEqual(published, [])


if __name__ == "__main__":
    main()
