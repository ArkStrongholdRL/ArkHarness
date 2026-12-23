"""Offline solo briefing and calibration checks using only repository resources."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from harness.adapters.mcp import McpDecisionBackend
from harness.core.errors import Stop
from harness.live import Live
from harness.screen.deploy import read_board, tile_point
from harness.screen.navigation import briefing
from harness.screen.read import Reader

M01 = "act3autochess_m01"
LOW = {"modeId": "mode_single_1", "stages": [M01], "inactiveBondIds": ["i", "j", "raidShip"]}
HIGH = {"modeId": "mode_single_20", "stages": ["act3autochess_m02", "act3autochess_m03"]}


class LowDifficulty(TestCase):
    def setUp(self):
        self.reader = Reader.__new__(Reader)
        self.reader.mode_records = {mode["modeId"]: mode for mode in (LOW, HIGH)}
        self.reader.core_bonds = {key: [(key, {})] for key in "abcdefghij"}
        self.reader.bosses = {}
        self.frame = Mock(text_rois=None)
        nodes = json.loads(Path("assets/resource/pipeline/MATCH_INFO.json").read_text(encoding="utf8"))
        self.frame.attach.side_effect = lambda name: nodes[name]["attach"]
        self.frame.hit.side_effect = lambda name, roi: roi[0] < 445

    def panel(self, mode, left, right, title="确认本局信息"):
        rows = [SimpleNamespace(text=title, score=1, box=(0, 0, 20, 20))]
        for x, keys in ((80, left), (510, right)):
            rows.extend(SimpleNamespace(text=key, score=1, box=(x + i * 65, 310, 30, 25))
                        for i, key in enumerate(keys))
        self.frame.rows.return_value = rows
        match = {}
        self.reader.read_panels(self.frame, match, set(), mode)
        return match

    def test_solo_groups(self):
        for mode, left, right in ((LOW, "abcd", "efgh"), (HIGH, "abcde", "fghij")):
            groups = [list(left), list(right)]
            result = self.panel(mode, left, right)
            self.assertEqual(result["bondChoice"]["groups"], groups)
            self.assertEqual(result["disabledBonds"], list(right))
            with patch.object(briefing, "run_briefing") as run:
                briefing.choose_bond_group(None, self.reader, 1, expected_groups=groups)
                run.assert_called_once()
            self.assertEqual(self.panel(mode, left, right, "附加盟约")["disabledBonds"], list(right))

    def test_missing_duplicate_or_inactive(self):
        for mode, left, right in ((HIGH, "abcd", "efgh"), (LOW, "abcd", "efgi"),
                                  (LOW, "abcd", "efgg"), (LOW, "abc", "defgh")):
            self.assertNotIn("bondChoice", self.panel(mode, left, right))

    def test_addon_grid_reuses_first_page_mode(self):
        recognition = briefing.BriefingRecognition(self.reader, None, None)
        state = {"config": LOW, "match": dict(self.panel(LOW, "abcd", "efgh"), bossId=None)}
        args = SimpleNamespace(image=np.zeros((720, 1280, 3), np.uint8), custom_recognition_param='"solo"')
        with patch.object(briefing, "Frame") as frame, patch.object(self.reader, "read", return_value=state):
            self.assertIsNotNone(recognition.analyze(None, args))
            args.custom_recognition_param = json.dumps({"addons": ["raidShip", "visiShip"]})
            with patch.object(briefing, "read_addon_grid") as grid:
                recognition.analyze(None, args)
                grid.assert_called_once_with(frame.return_value, ["visiShip"])

    def test_only_single_stage_is_inferred(self):
        self.frame.stage_id.return_value = None
        self.assertEqual(self.reader.resolve_stage(self.frame, LOW), M01)
        self.frame.stage_id.assert_not_called()
        self.assertIsNone(self.reader.resolve_stage(self.frame, HIGH))
        self.assertIsNone(self.reader.resolve_stage(self.frame, {"stages": [M01, "act3autochess_m02"]}))

    def test_adapter_limits_and_stage_hint(self):
        live = Live.__new__(Live)
        live.backend = McpDecisionBackend()
        live.gd = SimpleNamespace(mode_id=LOW["modeId"], mode=LOW)
        live.reader, live.state = self.reader, SimpleNamespace()
        live.use_mode(LOW["modeId"])
        self.assertEqual(live.reader.stage_hint, M01)
        self.assertEqual(live.state.stage_id, M01)
        live.backend = SimpleNamespace(capabilities=SimpleNamespace(regulation=(20, 20)))
        self.assertTrue(live.supports_mode("mode_single_20"))
        self.assertTrue(live.supports_mode("mode_multi_normal"))
        for mode in ("mode_single_1", "mode_single_0", "mode_single_21", None):
            with self.assertRaises(Stop):
                live.use_mode(mode)

    def test_mode_is_read_once_per_match(self):
        live = Live.__new__(Live)
        live.reader = self.reader
        live.tasker = None
        live.gd = SimpleNamespace(mode_id=HIGH["modeId"], mode=HIGH)
        live.state = SimpleNamespace()
        live.use_mode(HIGH["modeId"])
        self.assertIs(self.reader.read_mode(self.frame), HIGH)
        self.frame.text.assert_not_called()

        self.reader.modes = {"规程等级1": [(LOW["modeId"], LOW)]}
        self.frame.text.return_value = "规程等级1"
        with patch.object(briefing, "inspect_solo_briefing",
                          side_effect=lambda _, reader: reader.read_mode(self.frame)):
            live.io_read_briefing()
        self.assertIs(live._briefing, LOW)
        self.frame.text.assert_called_once_with("Screen.Mode")

    def test_calibrated_tiles(self):
        tiles = json.loads(Path("bridge/normal-calibrations.json").read_text(encoding="utf-8"))[M01]
        self.assertEqual(len(tiles), 28)
        for suffix in ("", ".bossLeft", ".bossRight"):
            board = read_board(Path(f"assets/calib/board.m01{suffix}.json"))
            self.assertEqual(board["stageId"], M01)
            for view in ("normal", "drag"):
                for row, col in tiles:
                    x, y = tile_point(board, row, col, view_name=view)
                    self.assertTrue(0 <= x < 1280 and 0 <= y < 720)
