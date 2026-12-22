"""Offline tests for deployment samples and bench calibration."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from harness.catalog import NEWSIM_CATALOG, load
from harness.core.checkpoint import GameState
from harness.core.track import Track
from harness.live import Live
from harness.screen.board.layout import Motion
from harness.screen.recognition.slot_scan import PATCHES


class HandSamples(unittest.TestCase):
    def test_calibration(self):
        root = Path(__file__).resolve().parents[2] / "assets/calib"
        hand = json.loads((root / "hand.json").read_bytes())
        slots = json.loads((root / "slots.json").read_bytes())
        self.assertEqual(hand["imageSize"], slots["imageSize"])
        self.assertEqual(hand["centersByView"], slots["hand"]["centersByView"])
        self.assertEqual(hand["normal"]["emptyCheckOffsetXYXY"], list(PATCHES["hand"]))
        rois = hand["normal"]["suggestedSpriteRois"]
        self.assertEqual(len(rois), hand["capacity"])
        for (cx, cy), (x, y, w, h) in zip(hand["centersByView"]["normal"], rois, strict=True):
            self.assertTrue(0 <= x < cx < x + w <= 1280 and 0 <= y < cy < y + h <= 720)

    def test_placement(self):
        live = Live.__new__(Live)
        live.a = SimpleNamespace(save_battle_layout=True)
        live.state = GameState(game=10, round=10)
        live.gd = load(NEWSIM_CATALOG).for_mode("mode_single_20")
        live.track = Track(live.gd)
        operator = live.track._new("chess", "chess_char_3_23_a")
        live.track.board["9,5"] = operator
        live.track.temp[4] = live.track._new("item", "chess_item_4_03_e_a")
        live.track.temp.append(live.track._new("item", "chess_item_4_08_e_a"))
        self.assertIsNone(live.equipment_labels()[3])
        live.track.temp.pop()
        operator.items.append(live.track._new("item", "chess_item_4_03_e_b"))
        live.track.hand[2] = live.track._new("token", "sample", owner=123, count=2)
        rows = []
        live.log = rows.append
        live.controller = None
        receipt = dict(stageId="act3autochess_m03", handSlot=9)
        motion = Motion(None, SimpleNamespace(slots={}), {}, live.track, operator.uid,
                        dict(area="hand", idx=9), None, 10)
        with tempfile.TemporaryDirectory() as folder, patch("harness.screen.capture.capture") as capture:
            live.log_dir = Path(folder)
            capture.return_value = np.zeros((720, 1280, 3), dtype=np.uint8)
            with patch("harness.screen.board.layout.withdraw_board", return_value=receipt), \
                    patch("harness.screen.board.layout.dispatch", side_effect=lambda *args: motion.io_withdraw()):
                motion.send(live.log_placement)
            image = live.game_dir() / rows[-1]["screenshot"]
            self.assertTrue(image.is_file())
            sample = json.loads(image.with_suffix(".json").read_bytes())
            self.assertEqual(sample["placement"]["op"], "bench")
            self.assertEqual(sample["board"], [])
            self.assertEqual(sample["hand"], rows[-1]["battleLayout"]["hand"])
            self.assertEqual(sample["equipment"], rows[-1]["battleLayout"]["equipment"])
            self.assertEqual(sample["equipment"], [None, None, None, None, dict(
                screenSlot=4, kind="item", id="chess_item_4_03_e_a", name="伪装服", tier=4, isGolden=False)])
            self.assertNotIn("equipment", sample["hand"][9])
            self.assertEqual(len(sample["hand"]), 10)
            self.assertIsNone(sample["hand"][0])
            self.assertEqual(sample["hand"][2]["count"], 2)
            self.assertEqual(sample["hand"][9]["name"], "风丸")
            self.assertFalse(sample["handUncertain"])
            live.state.dirty_areas = ["hand"]
            live.log_placement(dict(stageId="act3autochess_m12"))
            self.assertTrue(rows[-1]["battleLayout"]["handUncertain"])
            live.log_placement(dict(stageId="act3autochess_m02"))
            image = live.game_dir() / rows[-1]["screenshot"]
            self.assertTrue(image.is_file())
            sample = json.loads(image.with_suffix(".json").read_bytes())
            self.assertEqual(sample["stageId"], "act3autochess_m02")
            self.assertEqual(sample["equipment"], live.equipment_labels())
            live.a.save_battle_layout = False
            live.log_placement(receipt)
            self.assertEqual(len(rows), 3)
            self.assertEqual(capture.call_count, 3)
