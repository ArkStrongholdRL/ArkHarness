"""Replay a stale saved board with an operator on its previous tile."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

import numpy as np

from harness.runtime.prep_holdings import prep_read_details
from harness.catalog import NEWSIM_CATALOG, load
from harness.core.track import Track
from harness.screen import board_read as board
from harness.screen.holdings import reconcile_holdings


class BoardRelocation(TestCase):
    def setUp(self):
        self.layout = {(10, 5): ("杰克", "UP"), (12, 5): ("赫拉格", "UP")}
        self.ids = {(10, 5): "jack", (12, 5): "hellagur"}
        self.points = {(10, 5): (638, 365), (12, 5): (636, 231), (9, 9): (992, 439)}
        self.stage = "act3autochess_m03"
        self.reader = SimpleNamespace(stages={self.stage: {"options": {"characterLimit": 2}}},
                                      stage_hint=self.stage, deploy_cap_floor=0, tokens={})
        self.geometry = {"stageId": self.stage, "views": {"normal": {
            "heightCorrection": [], "groundCenters": [(*t, *p) for t, p in self.points.items()]}}}

    def replay(self, identity):
        frame = Mock()
        frame.scene.return_value = "preparation"
        frame.hit.side_effect = lambda node: node == "Rest.Text"
        args = SimpleNamespace(image=np.zeros((720, 1280, 3)), custom_recognition_param='"scan"')
        inspected = []

        @contextmanager
        def bind(tasker, name, recognition):
            self.rec = recognition
            yield

        def terminal(tasker, entry, *args_, **kwargs):
            if entry == "BoardRead.Scan":
                self.assertIsNotNone(self.rec.analyze(None, args))
                return
            tile = self.rec.tile
            inspected.append(tile)
            data = identity if tile == (9, 9) else None
            return SimpleNamespace(nodes=data, last="BoardRead.ReadDetails" if data else "BoardRead.Empty")

        with (patch.object(board, "deployment_tiles", return_value=set(self.points)),
              patch.object(board, "Frame", return_value=frame),
              patch.object(board, "screen_integer", side_effect=[7, 10, 1]),
              patch.object(board, "matches_facing", side_effect=lambda f, p, d: d == "LEFT"),
              patch.object(board, "task_recognition", bind),
              patch.object(board, "require_terminal", terminal),
              patch.object(board, "completed_data", lambda data, _: data),
              patch.object(board, "run_sequence", lambda t, steps, **kw: [step(t) for step in steps])):
            result = board.read_board_tiles(None, self.reader, self.geometry,
                                            known_layout=self.layout, saved_ids=self.ids)
        self.assertCountEqual(inspected, self.points)
        return result["pieces"]

    def test_saved_operator_on_another_tile(self):
        piece, = self.replay({"name": "杰克", "id": "jack"})
        self.assertEqual((piece["row"], piece["col"], piece["facing"]), (9, 9, "LEFT"))

    def test_wrong_identity_or_count_stops(self):
        with self.assertRaisesRegex(RuntimeError, "Unexpected operator"):
            self.replay({"name": "杰克", "id": "wrong"})
        with self.assertRaisesRegex(RuntimeError, "HUD reports"):
            self.replay(None)

    def test_resume_with_summon_outside_field_model(self):
        track = Track(load(NEWSIM_CATALOG))
        owner = track.board["10,5"] = track._new("chess", "chess_char_2_17_a")
        token = track.board["9,9"] = track._new("token", "token_10037_mitm_trshrb", owner=owner.uid)
        detail = dict(kind="token", id=token.id, candidateIds=[token.id], name="樱桃三号")

        @contextmanager
        def bind(tasker, name, rec):
            rec.hud = (6, 0, 1)
            rec.markers = {(10, 5): ("RIGHT",)}
            rec.field_pieces = {(10, 5): dict(row=10, col=5, facing="RIGHT", id=owner.id,
                                               candidateIds=[owner.id], name="渡桥")}
            self.rec = rec
            yield

        def terminal(tasker, entry, terminal, **kwargs):
            if entry == "BoardRead.Scan":
                return
            self.assertEqual(self.rec.tile, (9, 9))
            self.assertTrue(kwargs["allow_empty"])
            return SimpleNamespace(nodes=detail, last="BoardRead.ReadDetails" if detail else "BoardRead.Empty")

        with (patch.object(board, "deployment_tiles", return_value=set(self.points)),
              patch.object(board, "task_recognition", bind),
              patch.object(board, "require_terminal", terminal),
              patch.object(board, "completed_data", lambda data, _: data),
              patch.object(board, "run_sequence", lambda t, steps, **kw: [step(t) for step in steps])):
            def read():
                return board.read_board_tiles(None, self.reader, self.geometry,
                                              board_summons={(9, 9): None, (10, 5): "UP"})

            scan = read()
            result = reconcile_holdings(track, dict(scan, hand=None, temp=None, board=scan["pieces"]), deploy_cap=2)
            self.assertTrue(result["applied"], result)
            self.assertIs(track.board["9,9"], token)
            self.assertEqual(owner.dir, "RIGHT")
            track.replenish_summons()
            self.assertIsNone(track.hand[9])
            detail = None
            self.assertEqual(read()["markedTiles"], [(10, 5)])

    def test_plan_includes_hand_on_new_round_only(self):
        track = SimpleNamespace(board={"10,5": SimpleNamespace(kind="chess")}, hand=[], temp=[], gd=Mock())
        track.gd.band.return_value = {"buffs": []}
        track.gd.chess.return_value = {}
        track.gd.bond.return_value = {}
        track.board["10,5"].id = "jack"
        track.board["10,5"].items = []
        self.assertIn("hand", prep_read_details(track, "band_bonus", 7, 6, 0)[0])
        self.assertNotIn("hand", prep_read_details(track, "band_bonus", 7, 7, 0)[0])


if __name__ == "__main__":
    main()
