"""Offline tests for the observe-mode training sample plugin."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

import numpy as np
from PIL import Image

from harness.core.events import Events
from harness.observe import FIELD_PARAMS, FacingReview, Observer
from harness.plugins.recognition_overlay import labels, wheel_hit
from harness.plugins.observe_samples import UnsureSamples


class SampleTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.events = Events()
        self.addCleanup(self.events.close)
        self.plugin = UnsureSamples(self.root, FIELD_PARAMS)
        self.events.subscribe(self.plugin, "unsure")
        self.image = np.zeros((12, 20, 3), np.uint8)
        self.image[0, 0] = [1, 2, 3]
        self.row = dict(row=9, col=7, operator="摆渡人", confidence=.99, dir="UP", dir_confidence=.3)
        self.answer = dict(row=9, col=7, dir="LEFT")

    def capture(self, rows, *, answers=(), hand=(), rnd=1, view="normal"):
        data = dict(scene="preparation", stage="m06", view=view, t=1, benchRows=hand,
                    fieldRows=rows, playerDirections=answers)
        self.plugin.capture(lambda kind, **kw: self.events.emit(kind, 0, rnd, **kw), 0, rnd, data, self.image)

    def saved(self):
        self.events.close()
        return [json.loads(path.read_text(encoding="utf-8")) for path in self.root.glob("*.json")]

    def test_jitter_and_shared_frame_with_late_correction(self):
        hand = [dict(slot=0, occupied=False), dict(slot=2, occupied=True, confidence=.4, top=[["A", .4]])]
        self.capture([self.row], hand=hand)
        self.image.fill(50)
        self.capture([dict(self.row, dir_confidence=.2)], hand=hand)
        self.capture([dict(self.row, dir_confidence=.9)], answers=[self.answer], view="shopExpanded")
        field, bench = sorted(self.saved(), key=lambda s: s["source"])
        self.assertEqual(field["truth"], {"dir": "LEFT", "source": "player"})
        self.assertEqual(field["prediction"]["dir"], "UP")
        self.assertEqual(bench["truth"], {})
        self.assertEqual(bench["prediction"]["top"], [["A", .4]])
        self.assertEqual(bench["frame"], field["frame"])
        self.assertEqual(len(list(self.root.glob("*.png"))), 1)
        with Image.open(self.root / field["frame"]) as image:
            self.assertEqual(image.getpixel((0, 0)), (3, 2, 1))

    def test_no_leak_after_move_replacement_or_round_change(self):
        self.capture([self.row])
        self.capture([dict(self.row, operator="折桠", dir_confidence=.99)], answers=[self.answer])
        self.image.fill(20)
        self.capture([self.row])
        self.capture([])
        self.capture([dict(self.row, dir_confidence=.99)], answers=[self.answer])
        self.image.fill(40)
        self.capture([self.row])
        self.capture([dict(self.row, dir_confidence=.99)], answers=[self.answer], rnd=2)
        samples = self.saved()
        self.assertEqual(len(samples), 1)
        self.assertTrue(all(not s["truth"] for s in samples))

    def test_flicker_does_not_flood_disk_or_lose_a_later_label(self):
        self.capture([self.row])
        for i in range(20):
            self.image = np.full_like(self.image, i+1)
            self.capture([dict(self.row, operator=f"guess{i}")])
            self.capture([])
        self.image = np.full_like(self.image, 42)
        other = dict(self.row, operator="折桠")
        self.capture([other])
        self.image = np.full_like(self.image, 99)
        self.capture([other], answers=[self.answer])
        self.capture([other], answers=[self.answer])
        samples = self.saved()
        self.assertEqual(len(samples), 2)
        self.assertEqual(len(list(self.root.glob("*.png"))), 2)
        labeled, = [s for s in samples if s["truth"]]
        self.assertEqual(labeled["prediction"]["operator"], "折桠")
        self.assertEqual(labeled["truth"]["dir"], "LEFT")
        with Image.open(self.root / labeled["frame"]) as image:
            self.assertEqual(image.getpixel((0, 0)), (42, 42, 42))

    def test_confidence_drop_without_replay_frame(self):
        observer = Observer.__new__(Observer)
        observer.review = FacingReview()
        observer.samples, observer.events = self.plugin, self.events
        observer.game, observer.round, observer.stage, observer.band = 0, 1, "m06", None
        observer.status = observer.notes = ()
        observer.frame_key = None
        observer.bench_rows = observer.hand_slots = observer.board_pieces = observer.player_directions = []
        observer.field_rows = [dict(self.row, dir_confidence=.9)]
        seen = SimpleNamespace(scene="preparation", view="normal", image=self.image, state={})
        replay = []
        self.events.subscribe(SimpleNamespace(on_event=lambda e: replay.append(e.data()), close=lambda: None), "observed")
        observer.record(seen)
        self.image.fill(42)
        observer.field_rows = [self.row]
        observer.record(seen)
        observer.player_directions = [self.answer]
        observer.record(seen)
        sample, = self.saved()
        self.assertNotIn("frame", replay[1])
        self.assertEqual(sample["truth"]["dir"], "LEFT")
        with Image.open(self.root / sample["frame"]) as image:
            self.assertEqual(image.getpixel((0, 0)), (42, 42, 42))

    def test_identical_pixels_share_png_but_not_truth_across_rounds(self):
        self.capture([self.row])
        self.capture([self.row], rnd=2, answers=[self.answer])
        self.capture([], rnd=2)
        self.capture([self.row], rnd=2)
        first, second = sorted(self.saved(), key=lambda s: s["round"])
        self.assertEqual(first["frame"], second["frame"])
        self.assertFalse(first["truth"])
        self.assertEqual(second["truth"]["dir"], "LEFT")

    def test_hand_and_board_choices_merge_with_direction_and_keep_raw_reads(self):
        review = FacingReview()
        bench = [dict(slot=2, occupied=True, confidence=.4, top=[["A", .4], ["B", .3], ["C", .2]])]
        field = [dict(self.row, operator=None, confidence=.6, top=[["D", .6], ["E", .3]])]
        scope = (0, 1, "m06", "normal")
        def tick():
            directions = review.update(scope, field, bench)
            data = dict(scene="preparation", stage="m06", view="normal", t=1, benchRows=bench,
                        fieldRows=field, playerDirections=[self.answer] if directions else [],
                        playerIdentities=[dict(position=p, operator=n) for p, n in review.names.items()])
            self.plugin.capture(lambda kind, **kw: self.events.emit(kind, 0, 1, **kw), 0, 1, data, self.image)
        tick()
        prompt = review.pending
        self.assertEqual(prompt.location, "手牌 3 号位")
        bench[0]["top"] = [["A", .5], ["C", .2], ["B", .1]]
        tick()
        self.assertIs(review.pending, prompt)
        review.clicks.put((prompt, wheel_hit(50, 73, prompt)))
        tick()
        self.assertEqual(review.pending.location, "战场 (9,7)")
        review.clicks.put((review.pending, wheel_hit(50, 73, review.pending)))
        tick()
        self.assertEqual(review.pending.name, "E")
        review.clicks.put((review.pending, "LEFT"))
        tick()
        board, hand = sorted(self.saved(), key=lambda s: s["source"])
        self.assertEqual(board["truth"], {"operator": "E", "dir": "LEFT", "source": "player"})
        self.assertEqual(hand["truth"], {"operator": "B", "source": "player"})
        self.assertEqual(hand["prediction"]["top"][1], ["B", .3])
        self.assertIsNone(board["prediction"]["operator"])
        self.assertEqual(review.corrected(bench[0], (2,))["operator"], "B")

    def test_stale_identity_clicks_and_skip(self):
        review = FacingReview()
        row = dict(slot=1, occupied=True, confidence=.4, top=[["A", .4], ["B", .3]])
        review.update((0, 1), [], [row])
        review.clicks.put((review.pending, "B"))
        review.update((0, 1), [], [dict(row, slot=2)])
        self.assertFalse(review.names)
        self.assertEqual(wheel_hit(50, 104, review.pending), "skip")
        review.clicks.put((review.pending, None))
        review.update((0, 1), [], [dict(row, slot=2)])
        self.assertFalse(review.names)
        self.assertIsNone(review.pending)
        review.update((0, 2), [], [dict(row, slot=2)])
        self.assertIsNotNone(review.pending)

    def test_uncertain_occupancy_and_player_empty_are_not_operator_labels(self):
        review = FacingReview()
        row = dict(self.row, row=12, col=6, operator=None, occupied=True, p_empty=.44,
                   confidence=.036, top=[["伊桑", .036]], point=[645, 120])
        hand = dict(row, slot=0)
        scope = (0, 10, "m06", "normal")
        def tick():
            review.update(scope, [row], [hand])
            data = dict(scene="preparation", stage="m06", view="normal", t=1, benchRows=[hand],
                        fieldRows=[row], playerDirections=[], playerEmpty=list(review.empty))
            self.plugin.capture(lambda kind, **kw: self.events.emit(kind, 0, 10, **kw), 0, 10, data, self.image)
            cell = review.corrected(row, (12, 6))
            return [label[1] for label in labels(dict(source="field", thresholds=FIELD_PARAMS, cells=[cell]), style="box")]
        self.assertEqual(tick(), [])
        self.assertFalse(review.on_board(row))
        spike = dict(row, p_empty=.1242, confidence=.1085)
        data = dict(source="field", thresholds=FIELD_PARAMS, cells=[spike])
        self.assertEqual([x[1] for x in labels(data, style="box")], ["?"])
        review.clicks.put((review.pending, wheel_hit(126, 72, review.pending)))
        self.assertEqual(tick(), ["?"])
        self.assertFalse(review.corrected(hand, (0,))["occupied"])
        review.clicks.put((review.pending, "empty"))
        self.assertEqual(tick(), [])
        self.assertIsNone(review.pending)
        samples = self.saved()
        self.assertEqual(len(samples), 2)
        self.assertTrue(all(s["truth"] == {"occupied": False, "source": "player"} for s in samples))
