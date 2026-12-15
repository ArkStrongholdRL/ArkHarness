"""Observe-mode samples are bound to the frame the player labelled, per occupant and camera view."""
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
CONTEXT = dict(kind="observe", game=0, round=3, stage="act3autochess_m06")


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

    def tick(self, view, shade, read, episode=1, edits=()):
        image = np.full((720, 1280, 3), shade, np.uint8)
        self.plugin.capture(self.publish, CONTEXT, view, image, {CELL: read}, {CELL: episode}, list(edits))

    def written(self):
        self.plugin.flush(self.publish)
        folder = self.root / "game00/samples"
        samples = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]
        shade = {s["id"]: Image.open(folder / s["frame"]).getpixel((0, 0))[0] for s in samples}
        return {s["view"]: (s["truth"], shade[s["id"]], s["status"]) for s in samples}

    def test_a_label_stays_with_the_frame_it_was_made_on(self):
        self.tick("normal", 1, row("A"))
        self.tick("shopExpanded", 2, row("B"), edits=[(*CELL, "open", None), (*CELL, "operator", "A")])
        self.tick("shopExpanded", 3, row("B"), edits=[(*CELL, "open", None), (*CELL, "operator", "B")])
        self.assertEqual(self.written(), {"normal": ({"occupied": True, "operator": "A"}, 1, "annotated"),
                                          "shopExpanded": ({"occupied": True, "operator": "B"}, 2, "annotated")})

    def test_an_unlabelled_sample_keeps_its_hardest_frame_and_a_new_occupant_is_a_new_sample(self):
        self.tick("normal", 1, row("A", .3))
        self.tick("normal", 2, row("A", .7))
        self.tick("normal", 3, row("B", .4), episode=2)
        samples = sorted(self.plugin.samples.values(), key=lambda s: s["episode"])
        self.assertEqual([(s["episode"], s["prediction"]["confidence"], s["_image"][0, 0, 0]) for s in samples],
                         [(1, .3, 1), (2, .4, 3)])
        self.assertEqual({s["status"] for s in samples}, {"pending"})

    def test_undo_returns_the_sample_to_pending(self):
        self.tick("normal", 1, row("A"))
        self.tick("normal", 2, row("A"), edits=[(*CELL, "open", None), (*CELL, "empty", None)])
        self.tick("normal", 3, row("A"), edits=[(*CELL, "undo", None)])
        self.assertEqual(self.written(), {"normal": ({}, 1, "pending")})


if __name__ == "__main__":
    main()
