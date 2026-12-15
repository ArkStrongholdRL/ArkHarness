"""Observe-mode samples: one record per cell per round, carrying the player's final label."""
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, main

import numpy as np

from harness.plugins.observe_samples import RoundSamples

LIMITS = {"identity": .8, "direction": .8, "occupancy": .8}


class RoundRecords(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.plugin = RoundSamples(self.root, LIMITS)
        self.publish = lambda kind, **data: self.plugin.on_event(SimpleNamespace(kind=kind, data=lambda: data))

    def tick(self, rnd, labels, view="normal", shade=0):
        image = np.full((720, 1280, 3), shade, np.uint8)
        field = [dict(row=9, col=7, occupied=True, p_empty=.01, operator="A", confidence=.5,
                      top=[["A", .5], ["B", .3]], dir="UP", dir_confidence=.95),
                 dict(row=9, col=8, occupied=True, p_empty=.01, operator="C", confidence=.99,
                      top=[["C", .99]], dir="UP", dir_confidence=.99)]
        self.plugin.capture(self.publish, 0, rnd, "act3autochess_m06", view, image, [], field, labels)

    def test_each_round_keeps_one_record_per_cell_with_the_last_label(self):
        for name in ("A", "B"):  # The player clicks through the top names; only the last pick stays.
            self.tick(3, {(9, 7): {"operator": name}}, shade=1)
        self.tick(3, {(9, 7): {"operator": "B"}}, view="shopExpanded", shade=2)
        self.plugin.flush(self.publish)
        record = json.loads((self.root / "game00/samples/r03.json").read_text(encoding="utf-8"))
        self.assertEqual([(c["position"], c["truth"], c["view"]) for c in record["cells"]],
                         [([9, 7], {"operator": "B"}, "normal")])  # A confident, unlabelled cell is not a sample.
        self.assertTrue((self.root / "game00/samples" / record["cells"][0]["frame"]).is_file())

    def test_returning_to_preparation_rewrites_the_round(self):
        self.tick(4, {})
        self.plugin.flush(self.publish)  # The enemy preview opens.
        self.tick(4, {(9, 7): {"occupied": False}})
        self.tick(5, {})  # The next round flushes round 4 first.
        record = json.loads((self.root / "game00/samples/r04.json").read_text(encoding="utf-8"))
        self.assertEqual([c["truth"] for c in record["cells"]], [{"occupied": False}])
        self.assertEqual(len(list((self.root / "game00/samples").glob("*.png"))), 1)


if __name__ == "__main__":
    main()
