"""Offline checks for field diagnostics and selective detail inspection."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

import numpy as np

from harness.runtime.end_turn import LiveEndTurnMixin
from harness.screen.board.field import deployment_count, field_differences, field_observation, field_rows
from harness.screen.read import Reader
from harness.screen.board_read import BoardReadRecognition
from tools.launcher_log import describe


class FieldConfidence(TestCase):
    def test_details_with_occluded_withdraw_icon(self):
        reader = SimpleNamespace()
        recognition = BoardReadRecognition(reader, "stage", {})
        recognition.hud = (11, 11, 0)
        argv = SimpleNamespace(image=np.zeros((720, 1280, 3), dtype=np.uint8), custom_recognition_param='"read"')
        visible = {"Rest.Text", "Screen.OperatorDetailsVisible"}
        frame = Mock()
        frame.scene.return_value = "preparation"
        frame.hit.side_effect = visible.__contains__
        identity = dict(name="Miss.Christine", id="chess_char_2_09_b", candidateIds=["chess_char_2_09_b"])
        with patch("harness.screen.board_read.Frame", return_value=frame), \
                patch("harness.screen.board_read.screen_integer", side_effect=[11, 11] * 3), \
                patch("harness.screen.board_read.chess_identity", return_value=identity):
            self.assertIsNotNone(recognition.analyze(None, argv))
            visible.remove("Screen.OperatorDetailsVisible")
            self.assertIsNone(recognition.analyze(None, argv))
            visible.add("Screen.OperatorDetailsVisible")
            identity.update(id=None, candidateIds=[])
            self.assertIsNone(recognition.analyze(None, argv))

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
        facings, pieces = field_observation(
            model, reader, np.zeros((1, 1, 3)), "stage", {(9, 9): (), (9, 8): ()},
            {}, 2, {"direction": 0.8, "identity": 0.8})
        self.assertEqual(set(facings) - pieces.keys(), {(9, 8)})

    def test_m05_weak_facing_keeps_eight_positions(self):
        params = json.loads(Path("assets/resource/pipeline/BOARD_READ.json").read_bytes())["BoardRead.Anchor"]["custom_recognition_param"]
        tiles = [(9, 5), (9, 7), (10, 5), (10, 7), (11, 6), (11, 7), (12, 6), (12, 7)]
        model = Mock()
        model.is_validated.return_value = True
        model.recognize.return_value = [dict(self.row, row=r, col=c) for r, c in tiles]
        model.recognize.return_value[3].update(dir="UP", dir_confidence=0.7946, operator=None, confidence=0.2887)
        model.recognize.return_value[6].update(confidence=0.5557)
        reader = SimpleNamespace(shop_names={"杰克": [("chess", "jack", {})]})
        args = (model, reader, np.zeros((1, 1, 3)), "act3autochess_m05", dict.fromkeys(tiles), {}, 8, params)
        facings, pieces = field_observation(*args, {(10, 7): "UP"})
        self.assertEqual(set(facings), set(tiles))
        self.assertEqual(facings.keys() - pieces.keys(), {(10, 7), (12, 6)})

    def test_tracked_summons_stay_outside_operator_count(self):
        # m05 round 11: two summoned cats occupy tiles, but the HUD counts only the 8 operators.
        params = json.loads(Path("assets/resource/pipeline/BOARD_READ.json").read_bytes())["BoardRead.Anchor"]["custom_recognition_param"]
        operators = [(9, 4), (10, 4), (10, 5), (11, 4), (11, 5), (11, 6), (12, 4), (12, 5)]
        summons = {(9, 5), (12, 6)}
        model = Mock()
        model.is_validated.return_value = True
        model.recognize.return_value = [dict(self.row, row=r, col=c) for r, c in operators] + [
            dict(self.row, row=r, col=c, operator=None, confidence=0.3) for r, c in summons]
        reader = SimpleNamespace(shop_names={"杰克": [("chess", "jack", {})]})
        tiles = dict.fromkeys([*operators, *summons])
        args = (model, reader, np.zeros((1, 1, 3)), "act3autochess_m05", tiles, {}, 8, params)
        self.assertIsNone(field_observation(*args))
        facings, _ = field_observation(*args, summons=frozenset(summons))
        self.assertEqual(set(facings), set(operators))
        self.assertIsNone(field_observation(*args, {(10, 7): "DOWN"}))

    def test_right_leader_uses_own_board_coordinates(self):
        model = Mock()
        model.recognize.return_value = [self.row]
        reader = SimpleNamespace(shop_names={"杰克": [("chess", "jack", {})]})
        facings, pieces = field_observation(model, reader, np.zeros((1, 1, 3)), "stage",
                                            {(9, 9): (214, 440)}, {}, 1, dict(direction=0.8, identity=0.8),
                                            field="bossRight")
        self.assertEqual(facings, {(9, 9): "RIGHT"})
        self.assertEqual(pieces[9, 9]["facing"], "RIGHT")

    def test_model_count_needs_full_confident_coverage(self):
        points = {(9, 9): (), (9, 8): ()}
        empty = dict(row=9, col=8, occupied=False, p_empty=.98)
        self.assertEqual(deployment_count([dict(self.row, confidence=.1), empty], points, 8), 1)
        self.assertEqual(deployment_count([dict(empty, col=9), empty], points, 8), 0)
        self.assertIsNone(deployment_count([self.row, dict(self.row, col=8)], points, 1))
        for rows in ([self.row], [self.row, empty, empty], [self.row, dict(empty, p_empty=.79)],
                     [dict(self.row, p_empty=.21), empty]):
            self.assertIsNone(deployment_count(rows, points, 8))

    def test_readscreen_uses_model_count_before_ocr(self):
        reader = Reader.__new__(Reader)
        reader.stages = {"stage": {"options": {"characterLimit": 8}}}
        reader.mode_records = {}
        reader.count_field = Mock(side_effect=[0, 2, None, None])
        frame, own = Mock(), {}
        with patch("harness.screen.read.screen_integer", side_effect=[5, 9]) as ocr:
            for expanded, expected in [(True, 0), (False, 2)]:
                reader.read_deployment(frame, own, "stage", expanded)
                self.assertEqual(own["deployCount"], expected)
            ocr.assert_not_called()
            reader.read_deployment(frame, own, "stage", True)
            self.assertEqual(own["deployCount"], 3)
            ocr.assert_called_once_with(frame, "Screen.DeployExpanded")
            reader.read_deployment(frame, own, "stage", False)
            self.assertIsNone(own["deployCount"])
            ocr.assert_called_with(frame, "Screen.DeployCollapsed")

    def test_readscreen_reuses_same_frame_and_counts_only_chess(self):
        reader = Reader.__new__(Reader)
        stage = "act3autochess_m03"
        tiles = [(9, 7), (9, 8), (11, 5)]
        reader.stages = {stage: {"options": {"characterLimit": 1},
                                 "deployTiles": {"normal": {"melee": tiles}}}}
        reader.mode_records = {}
        reader.board_summons = lambda: {(9, 8)}
        frame = Mock(image=np.zeros((720, 1280, 3), np.uint8))
        frame.data.return_value = {"recognition": {"param": {"custom_recognition_param": {"occupancy": .8}}}}
        model = Mock()
        model.is_validated.return_value = True
        model.recognize.return_value = [dict(self.row, col=7), dict(self.row, col=8),
                                        dict(row=11, col=5, occupied=False, p_empty=.99)]
        own = {}
        with patch("harness.screen.board.field.recognizer", return_value=model), \
                patch("harness.screen.read.screen_integer", return_value=0) as ocr:
            reader.read_deployment(frame, own, stage, True)
            self.assertEqual(own, {"deployCap": 1, "deployCount": 1})
            self.assertTrue(model.recognize.call_args.kwargs["include_empty"])
            self.assertEqual(set(model.recognize.call_args.kwargs["cells"]), set(tiles))
            frame.image = frame.image.copy()
            reader.read_deployment(frame, own, stage, True)
            model.recognize.assert_called_once()
            ocr.assert_not_called()
            reader.board_summons = None
            reader.read_deployment(frame, own, stage, True)
            ocr.assert_called_once_with(frame, "Screen.DeployExpanded")
            frame.image[0, 0] = 1
            reader.read_deployment(frame, own, stage, True)
            self.assertEqual(model.recognize.call_count, 2)

    def test_model_count_excludes_tracked_summon_and_anchors_hand_without_ocr(self):
        points = {(9, 9): (), (9, 8): (), (9, 7): ()}
        reader = SimpleNamespace(stage_hint="stage", shop_names={"杰克": [("chess", "jack", {})]})
        recognition = BoardReadRecognition(reader, "stage", points, deploy_cap=8)
        recognition.summons = {(9, 8)}
        recognition.include_hand = True
        frame = Mock()
        frame.scene.return_value = "preparation"
        frame.hit.side_effect = {"Rest.Text"}.__contains__
        params = dict(kind="field", occupancy=.8, direction=.8, identity=.8)
        argv = SimpleNamespace(image=np.zeros((720, 1280, 3), np.uint8), custom_recognition_param=json.dumps(params))
        model = Mock()
        model.recognize.return_value = [self.row, dict(row=9, col=8, occupied=True, p_empty=.32),
                                        dict(row=9, col=7, occupied=False, p_empty=.99)]
        with patch("harness.screen.board_read.Frame", return_value=frame), \
                patch("harness.screen.board_read.screen_integer", side_effect=[2, 5] * 2), \
                patch("harness.screen.board_read.recognizer", return_value=model), \
                patch("harness.screen.hand.bare_hand") as hand:
            self.assertIsNotNone(recognition.analyze(None, argv))
            self.assertEqual(recognition.hud, (2, 5, 7))
            self.assertEqual(hand.call_args.args[2]["remaining"], 7)
            self.assertEqual(recognition.facings, {(9, 9): "LEFT"})
            recognition.tile = (9, 8)
            recognition.points[recognition.tile] = (12, 34)
            argv.custom_recognition_param = '"pick"'
            self.assertIsNotNone(recognition.analyze(None, argv))

    def test_calibrated_boards_return_empty_tiles_without_facing(self):
        model = Mock()
        model.recognize.return_value = [dict(self.row), dict(row=9, col=8, occupied=False, p_empty=.97)]
        rows = field_rows(model, np.zeros((1, 1, 3)), "stage", {(9, 9): (214, 440), (9, 8): (150, 440)},
                          {}, field="bossRight", include_empty=True)
        self.assertEqual([r.get("dir") for r in rows], ["RIGHT", None])

    def test_m03_changed_positions(self):
        model = Mock()
        model.is_validated.return_value = False
        model.recognize.return_value = [
            dict(self.row, row=9, col=9, p_empty=0.0001, confidence=0.93),
            dict(self.row, row=12, col=7, p_empty=0.36, operator=None, confidence=0.06),
        ]
        reader = SimpleNamespace(shop_names={"杰克": [("chess", "jack", {})]})
        params = dict(occupancy=0.8, direction=0.8, identity=0.8, assistStages=["act3autochess_m03"])
        result = field_observation(model, reader, np.zeros((1, 1, 3)), "act3autochess_m03",
                                   {(9, 9): (), (12, 7): ()},
                                   {(10, 5): "jack", (12, 5): "hellagur"}, 1, params)
        self.assertIsNone(model.recognize.call_args.kwargs["cells"])
        self.assertEqual(result, ({(9, 9): "LEFT"}, {}))

    def test_debug_files_for_confident_conflict(self):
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
