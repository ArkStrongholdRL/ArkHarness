"""Observe-mode samples are bound to the frame and occupant the player labelled."""
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, main

import numpy as np
from PIL import Image

from harness.plugins.observe_samples import RoundSamples

LIMITS = {"identity": .8, "direction": .8, "occupancy": .8}
CELL = ("field", (9, 7))


def row(name, confidence=.5):
    return dict(row=9, col=7, occupied=True, p_empty=.01, operator=name, confidence=confidence,
                top=[[name, confidence]], dir="UP", dir_confidence=.95)


class FrameBound(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.plugin = RoundSamples(self.root, LIMITS)
        self.publish = lambda kind, **data: self.plugin.on_event(SimpleNamespace(kind=kind, data=lambda: data))
        self.frame = 0

    def tick(self, view, shade, read, episode=1, edits=(), game=0, rnd=3, mirrored=False):
        """One frame; edits are (kind, value, ref) made on an earlier frame's chip."""
        self.frame += 1
        context = dict(kind="observe", game=game, round=rnd, stage="act3autochess_m06", mirrored=mirrored)
        image = np.full((720, 1280, 3), shade, np.uint8)
        self.plugin.capture(self.publish, context, view, image, {CELL: read}, {CELL: episode},
                            [(*CELL, kind, value, ref) for kind, value, ref in edits], frame=self.frame)
        return self.frame, episode

    def written(self):
        self.plugin.flush(self.publish)
        samples = []
        for path in sorted(self.root.glob("game*/samples/*.json")):
            sample = json.loads(path.read_text(encoding="utf-8"))
            shade = Image.open(path.parent / sample["frame"]).getpixel((0, 0))[0]
            samples.append((sample["game"], sample["view"], sample["truth"], shade, sample["status"]))
        return samples

    def test_an_old_menu_labels_the_frame_it_was_opened_on(self):
        a = self.tick("normal", 1, row("A"))
        b = self.tick("shopExpanded", 2, row("B"), edits=[("open", None, a)])
        self.tick("shopExpanded", 3, row("B"), edits=[("open", None, b), ("operator", "A", a), ("operator", "B", b)])
        self.assertEqual(self.written(), [(0, "normal", {"occupied": True, "operator": "A"}, 1, "annotated"),
                                          (0, "shopExpanded", {"occupied": True, "operator": "B"}, 2, "annotated")])

    def test_games_with_the_same_episode_numbers_stay_apart(self):
        self.tick("normal", 1, row("A"), game=0, rnd=1)
        b = self.tick("normal", 2, row("B"), game=1, rnd=1)
        self.tick("normal", 3, row("B"), game=1, rnd=1, edits=[("operator", "B", b)])
        self.assertEqual(self.written(), [(0, "normal", {}, 1, "pending"),
                                          (1, "normal", {"occupied": True, "operator": "B"}, 2, "annotated")])

    def test_unlabelled_samples_keep_their_hardest_frame_and_release_it_once_written(self):
        self.tick("normal", 1, row("A", .3))
        self.tick("normal", 2, row("A", .7))
        self.tick("normal", 3, row("B", .4), episode=2)
        self.assertEqual([s[3] for s in self.written()], [1, 3])
        self.assertFalse(any("_image" in s for s in self.plugin.samples.values()))

    def test_right_leader_board_records_screen_and_board_facing(self):
        a = self.tick("normal", 1, row("A"), mirrored=True)
        self.tick("normal", 2, row("A"), mirrored=True, edits=[("dir", "LEFT", a)])
        sample = next(iter(self.plugin.samples.values()))
        self.assertEqual((sample["truth"]["screenDir"], sample["truth"]["boardDir"]), ("LEFT", "RIGHT"))
        self.assertEqual((sample["prediction"]["dir"], sample["prediction"]["screenDir"]), ("UP", "UP"))


if __name__ == "__main__":
    main()
