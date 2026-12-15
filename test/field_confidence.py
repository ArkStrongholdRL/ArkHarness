"""Offline checks for field diagnostics and selective detail inspection."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

import numpy as np

from harness.runtime.end_turn import LiveEndTurnMixin
from harness.screen.board.field import field_differences, field_observation
from tools.launcher_log import describe


class FieldConfidence(TestCase):
    def setUp(self):
        self.board = [dict(row=9, col=9, kind="chess", id="杰克", dir="LEFT")]
        self.row = dict(row=9, col=9, occupied=True, p_empty=0.01, operator="杰克",
                        confidence=0.8, dir="LEFT", dir_confidence=0.8)

    def check(self, **overrides):
        _, unsure, diffs = field_differences(self.board, [{**self.row, **overrides}], str)
        return unsure, [d["kind"] for d in diffs]

    def test_boundaries(self):
        self.assertEqual(self.check(), ([], []))
        self.assertEqual(self.check(operator="烈夏"), ([], ["name"]))
        self.assertEqual(self.check(dir="UP"), ([], ["dir"]))
        for score in (0.5, 0.5722, 0.7999):
            self.assertEqual(self.check(confidence=score, operator="烈夏", dir="UP"), ([(9, 9)], []))
            self.assertEqual(self.check(dir="UP", dir_confidence=score), ([(9, 9)], []))
        self.assertEqual(self.check(operator=None, confidence=0.4), ([(9, 9)], []))
        self.assertEqual(self.check(occupied=False, p_empty=0.79), ([(9, 9)], []))
        self.assertEqual(self.check(occupied=False, p_empty=0.8), ([], ["missing"]))
        self.assertEqual(self.check(p_empty=0.3), ([(9, 9)], []))

    def test_only_uncertain_identity_needs_detail(self):
        model = Mock()
        model.recognize.return_value = [self.row, dict(self.row, col=8, confidence=0.5722)]
        reader = SimpleNamespace(shop_names={"杰克": [("chess", "jack", {})]})
        markers, pieces = field_observation(
            model, reader, np.zeros((1, 1, 3)), "stage", {(9, 9): (), (9, 8): ()},
            None, {}, 2, {"direction": 0.8, "identity": 0.8})
        self.assertEqual(set(markers) - pieces.keys(), {(9, 8)})

    def test_m03_changed_positions(self):
        model = Mock()
        model.is_validated.return_value = False
        model.recognize.return_value = [
            dict(self.row, row=9, col=9, p_empty=0.0001, confidence=0.93),
            dict(self.row, row=12, col=7, p_empty=0.36, operator=None, confidence=0.06),
        ]
        layout = {(10, 5): ("杰克", "UP"), (12, 5): ("赫拉格", "UP")}
        reader = SimpleNamespace(tokens={}, shop_names={"杰克": [("chess", "jack", {})]})
        params = dict(occupancy=0.8, direction=0.8, identity=0.8)
        for known in (layout, None):
            result = field_observation(model, reader, np.zeros((1, 1, 3)), "act3autochess_m03",
                                       {(9, 9): (), (12, 7): ()}, known,
                                       {(10, 5): "jack", (12, 5): "hellagur"}, 1, params)
            if model.recognize.call_args.kwargs["cells"] is not None or result != ({(9, 9): ("LEFT",)}, {}):
                raise ValueError(result)

    def test_debug_files_only_for_confident_conflict(self):
        live = Mock()
        live.state = SimpleNamespace(stage_id="m03", game=22)
        live._shop_open = False
        live.track.to_screen.return_value = {"self": {"board": self.board}}
        live.name = str
        model = Mock(stages={"m03": {}})
        model._stage.return_value = "m03"
        with (TemporaryDirectory() as folder, patch("harness.screen.board.field.recognizer", return_value=model),
              patch("harness.screen.capture.capture", return_value=np.zeros((4, 4, 3), dtype=np.uint8))):
            live.game_dir.return_value = Path(folder)
            model.recognize.return_value = [dict(self.row, col=8, confidence=0.5722)]
            result = LiveEndTurnMixin.field_check(live, 7)
            self.assertEqual(result["diffs"], 0)
            self.assertEqual(list(Path(folder).iterdir()), [])
            model.recognize.return_value = [dict(self.row, operator="烈夏")]
            self.assertEqual(LiveEndTurnMixin.field_check(live, 7)["diffs"], 1)
            self.assertEqual({f.suffix for f in Path(folder).iterdir()}, {".json", ".png"})

    def test_layout_updates_view_before_field_check(self):
        live = Mock()
        live.state = SimpleNamespace(stage_id="m03", game=22)
        live.gd = SimpleNamespace(boss_round=13, hidden_round=15)
        live._shop_open = True
        live.track.to_screen.return_value = {"self": {"board": self.board}}
        live.name = str
        model = Mock(stages={"m03": {}})
        model._stage.return_value = "m03"
        model.recognize.return_value = [self.row]
        with (patch("harness.runtime.end_turn.device_action"),
              patch("harness.runtime.end_turn.snapshot_holdings"),
              patch("harness.screen.board.layout.execute_layout") as layout,
              patch("harness.screen.board.field.recognizer", return_value=model),
              patch("harness.screen.capture.capture", return_value=np.zeros((4, 4, 3), dtype=np.uint8)) as capture):
            for actions in ([], [{"op": "move"}]):
                layout.return_value = {"actions": actions}
                LiveEndTurnMixin.execute_end_layout(live, {"match": {"round": 12}}, {"stageId": "m03"},
                                                    [], {}, {}, {})
                result = LiveEndTurnMixin.field_check(live, 12)
                message = describe({"decision": "starting battle", "fieldCheck": result})
                if not actions:
                    self.assertEqual(result, {"skipped": "shop open"})
                    self.assertIn("商店展开", message)
                    capture.assert_not_called()
                else:
                    self.assertEqual(result["diffs"], 0)
                    self.assertIn("棋盘检查 1 格", message)
                    capture.assert_called_once()
                    model.recognize.assert_called_once()
            self.assertEqual(LiveEndTurnMixin.field_check(live, 13), {"skipped": "boss round"})


if __name__ == "__main__":
    main()
