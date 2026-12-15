"""Observe mode reads only: boxes carry the top-1 guess, notes explain what cannot be shown."""
import ast
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

import numpy as np

from harness.core.events import Event
from harness.observe import FacingReview, Observer
from harness.plugins import observe_log
from harness.plugins.observe_log import ObservationLog
from harness.plugins.recognition_overlay import BOXES, NOTES_AT, FacingMenu, RecognitionOverlay, wheel_hit


def event(kind, **data):
    return SimpleNamespace(kind=kind, data=lambda: data)


def overlay():
    return RecognitionOverlay.__new__(RecognitionOverlay)


class BoxLabels(TestCase):
    def test_top1_names_every_box(self):
        item = overlay()
        item.style = "box"
        weak = dict(point=[100, 200], operator=None, top=[["A", .4], ["B", .3]], confidence=.4, dir_confidence=.9)
        sure = dict(point=[300, 200], operator="C", top=[["C", .9]], confidence=.9, dir_confidence=.9)
        item.on_event(event("recognition", source="field", cells=[weak, sure],
                            thresholds=dict(identity=.8, direction=.8)))
        self.assertEqual(item.latest, ((100, 200, "A", True, BOXES["field"]), (300, 200, "C", False, BOXES["field"])))

    def test_notes_are_drawn_with_the_boxes_and_hidden_with_the_panel(self):
        item = overlay()
        item.style = "box"
        slot = dict(points={"normal": [139, 609]}, operator="B", confidence=.9, top=[["B", .9]])
        item.on_event(event("recognition", source="hand", view="normal", cells=[slot]))
        item.on_event(event("notes", lines=["一", "二"]))
        self.assertIn((*NOTES_AT, "一\n二", False, "panel"), item.latest)
        item.on_event(event("inspect", open=True))
        self.assertFalse(item.latest)
        item.on_event(event("notes", lines=[]))
        item.on_event(event("inspect", open=False))
        self.assertEqual([entry[2] for entry in item.latest], ["B"])


class ObserverTicks(TestCase):
    def observer(self, reads):
        published = []
        item = Observer.__new__(Observer)
        item.stage = item.round = None
        item.events = SimpleNamespace(wants=lambda kind: False)
        item.game, item.frame_key, item.bench_rows, item.field_rows = 0, None, [], []
        item.band = item.tasker = None
        item.reader = SimpleNamespace(stages={"act3autochess_m06": {}})
        item.notes = ()
        item.review = FacingReview()
        item.status = item.roster = ()
        item.gd = SimpleNamespace(mode_id="mode_x", boss_round=10, hidden_round=20)
        item.own, item.enemies, item.forecast = {}, None, None
        item.board_pieces, item.hand_pieces, item.hand_slots = [], [], []
        item.guides = lambda: []
        item.publish = lambda kind, **data: published.append((kind, data))
        item.read = lambda: reads.pop(0)
        item.read_holdings = lambda image, view: published.append(("holdings", {"view": view}))
        return item, published

    @staticmethod
    def seen(scene, round_number, stage=None, **state):
        return SimpleNamespace(scene=scene, view="normal", image=None, state={"config": {"modeId": "mode_x"}, "self": {},
                                                               "match": {"round": round_number, "stageId": stage}, **state})

    def test_stage_is_kept_until_a_new_match(self):
        item, published = self.observer([self.seen("preparation", 1, "m05"), self.seen("preparation", 4),
                                         self.seen("battle", 4), self.seen("preparation", 1)])
        with patch("harness.screen.command.identify_commander", return_value="band_known") as identify:
            item.tick()
            item.tick()
            self.assertEqual(item.stage, "m05", "operators cover the terrain marker later in the match")
            item.tick()
            item.tick()
        self.assertEqual(identify.call_count, 2, "once per match, again after the round resets")
        self.assertEqual(item.game, 1, "the new match is logged separately")
        self.assertIsNone(item.stage)
        self.assertEqual(published[-1][0], "notes")
        self.assertIn("phase", [kind for kind, _ in published])

    def test_reads_and_boxes_share_the_shop_camera(self):
        item, _ = self.observer([])
        item.stage, item.round = "act3autochess_m06", 1
        item.reader = SimpleNamespace(report_recognition=Mock(), slots={"hand": {"centersByView": {}}},
                                      stages={item.stage: {"deployTiles": {"normal": {"melee": [[9, 8]]}}}})
        model = Mock()
        model.recognize_bench.return_value = []
        model.recognize.return_value = [dict(row=9, col=8, p_empty=0.9)]
        image = np.zeros((720, 1280, 3), np.uint8)
        with patch("harness.screen.board.field.recognizer", return_value=model):
            for view in ("shopExpanded", "normal"):
                Observer.read_holdings(item, image, view)
                self.assertEqual(model.recognize_bench.call_args.kwargs["view"], view)
                self.assertEqual(model.recognize.call_args.kwargs["view"], view)
                hand, field = item.reader.report_recognition.call_args_list[-2:]
                self.assertEqual([hand.kwargs["view"], field.kwargs["view"]], [view, view])
                cell, = field.kwargs["cells"]
                self.assertEqual(cell["point"], cell["points"][view])

    def test_status_changes_only_with_visible_values(self):
        item, published = self.observer([])
        item.bench_rows = [dict(slot=2, occupied=True, top=[["折桠", .5]])]
        item.roster = ["(9,7) 摆渡人?"]
        item.own = {"lp": 5, "funds": 0}
        with patch("sys.stderr") as log:
            item.update_status("preparation", "shopExpanded")
            item.bench_rows[0]["top"][0][1] = .6
            item.update_status("preparation", "shopExpanded")
            self.assertEqual(len(published), 1)
            for value in ("3 折桠", "(9,7) 摆渡人?", "金币 0", "商店展开"):
                self.assertIn(value, log.write.call_args_list[0].args[0])
            item.update_status("battle")
            self.assertNotIn("摆渡人", str(item.status))

    def test_wheel_answers_are_scoped_to_a_continuous_occupant(self):
        review = FacingReview()
        row = dict(row=9, col=7, operator="摆渡人", dir="UP", dir_confidence=.4)
        review.update((1,), [row])
        prompt = review.pending
        review.clicks.put((prompt, wheel_hit(122, 90)))
        self.assertEqual(review.update((1,), [row]), {(9, 7): "RIGHT"})
        self.assertEqual(row["dir"], "UP")
        self.assertIsInstance(review.pending, FacingMenu)
        self.assertFalse(review.update((2,), [row]))
        review.clicks.put((review.pending, "LEFT"))
        self.assertFalse(review.update((2,), [dict(row, operator="折桠")]))
        self.assertEqual(review.pending.name, "折桠")
        review.update((2,), [])
        review.update((2,), [row])
        review.clicks.put((review.pending, None))
        self.assertFalse(review.update((2,), [row]))
        self.assertIsInstance(review.pending, FacingMenu)
        self.assertEqual(wheel_hit(78, 90), "skip")
        self.assertIsNone(wheel_hit(0, 0))

    def test_manual_map_and_direction_when_confident(self):
        item, _ = self.observer([self.seen("preparation", 6), self.seen("preparation", 6),
                                 self.seen("preparation", 1, "act3autochess_m06")])
        item.band = "band_known"
        item.tick()
        review = item.review
        def click(x, y):
            review.clicks.put((review.pending, wheel_hit(x, y, review.pending)))
        click(25, 40)
        item.tick()
        self.assertEqual(item.stage, "act3autochess_m06")
        row = dict(row=9, col=7, operator="摆渡人", dir="UP", dir_confidence=.99)
        review.update((6,), [row])
        click(78, 16)
        review.update((6,), [row])
        click(39, 48)
        review.update((6,), [row])
        self.assertEqual(review.pending.name, "摆渡人")
        click(34, 90)
        self.assertEqual(review.update((6,), [row]), {(9, 7): "LEFT"})
        with patch("harness.screen.command.identify_commander", return_value="band_known"):
            item.tick()
        self.assertIsNone(item.stage)

    def test_forecast_asks_for_the_enemy_preview_once_per_round(self):
        item, published = self.observer([self.seen("preparation", 3, "m05"),
                                         self.seen("enemyPreview", 3, enemyKinds=["b", "a"]),
                                         self.seen("preparation", 4)])
        item.band = "band_known"
        item.hand_pieces = [{"kind": "chess", "id": "x", "items": []}]
        item.evaluate = lambda: ["预测扣血 2"]
        item.tick()
        self.assertEqual(published[-1][1]["lines"], ["打开敌情预览，即可预测本回合扣血"])
        item.tick()
        self.assertEqual(item.enemies, (3, ("a", "b")))
        self.assertEqual(published[-1][1]["lines"], ["预测扣血 2"])
        item.tick()
        self.assertEqual(published[-1][1]["lines"], ["打开敌情预览，即可预测本回合扣血"],
                         "last round's enemies do not forecast this round")

    def test_forecast_skips_leader_rounds_and_reuses_an_unchanged_roster(self):
        item, _ = self.observer([])
        item.round, item.stage, item.enemies = 10, "m05", (10, ("a",))
        item.hand_pieces = item.hand_slots = [{"kind": "chess", "id": "x", "items": []}]
        self.assertEqual(item.forecast_lines(), ["首领回合暂不预测扣血"])
        calls = []
        item.evaluate = lambda: calls.append(1) or ["预测扣血 1"]
        item.round, item.enemies = 5, (5, ("a",))
        item.forecast_lines()
        item.forecast_lines()
        self.assertEqual(len(calls), 1)
        item.board_pieces = [{"kind": "chess", "id": "y", "items": [], "row": 0, "col": 0, "dir": "RIGHT"}]
        item.forecast_lines()
        self.assertEqual(len(calls), 2, "a changed roster is evaluated again")

    def test_a_frame_is_kept_only_when_the_reads_change(self):
        item, published = self.observer([])
        item.events = SimpleNamespace(wants=lambda kind: kind == "observed")
        image = np.zeros((720, 1280, 3), np.uint8)
        seen = SimpleNamespace(scene="preparation", view="normal", image=image, state={"match": {"round": 2}})
        item.bench_rows = [{"slot": 0, "occupied": True, "confidence": .91, "top": [["A", .91]]}]
        item.record(seen)
        item.bench_rows = [{"slot": 0, "occupied": True, "confidence": .93, "top": [["A", .93]]}]
        item.record(seen)
        item.hand_slots = [{"kind": "chess", "id": "x", "items": []}]
        item.record(seen)
        observed = [data for kind, data in published if kind == "observed"]
        self.assertEqual(["frame" in data for data in observed], [True, False, True], "jitter alone keeps no frame")
        self.assertEqual(observed[1]["benchRows"][0]["confidence"], .93, "every tick keeps its raw read")

    def test_never_posts_a_task_with_actions(self):
        item, _ = self.observer([])
        tasks = []
        item.tasker, item.reader = object(), SimpleNamespace(stage_hint=None)
        with patch("harness.screen.session.run", side_effect=lambda tasker, entry, *a: tasks.append(entry)), \
                patch("harness.screen.session.task_recognition"):
            Observer.read(item)
        self.assertEqual(tasks, ["ReadScreen"])

    def test_manual_board_is_frozen_and_does_not_replace_own_roster(self):
        item, published = self.observer([])
        seen = self.seen("battle", 6)
        seen.image = np.zeros((720, 1280, 3), np.uint8)
        seen.detected_stage = "act3autochess_m06"
        item.stage, item.round = "act3autochess_m05", 5
        item.board_pieces = [{"id": "own"}]
        item.read = Mock(return_value=seen)
        item.reader = SimpleNamespace(report_recognition=Mock(), shop_names={},
                                      stages={seen.detected_stage: {"deployTiles": {"normal": {"melee": [[9, 8]]}}}})
        item.events = SimpleNamespace(wants=lambda kind: kind == "manual_board")
        model = Mock()
        model.recognize.return_value = [dict(row=9, col=8, p_empty=.01, confidence=.4, top=[["A", .4], ["B", .3]],
                                             dir="UP", dir_confidence=.9)]
        with patch("harness.screen.board.field.recognizer", return_value=model):
            item.review.requests.put("scan")
            item.tick()
            item.tick()
            review = item.review.manual
            review.clicks.put((review.pending, "B"))
            item.tick()
            model.recognize.assert_called_once()
            model.recognize_bench.assert_not_called()
            item.read.assert_called_once_with(manual=True)
        records = [data for kind, data in published if kind == "manual_board"]
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["stamp"], records[1]["stamp"])
        self.assertEqual(records[1]["truth"][0]["operator"], "B")
        self.assertIsNone(records[1]["frame"])
        self.assertFalse(item.review.names)
        item.review.requests.put("resume")
        self.assertFalse(item.manual_tick())
        self.assertIsNone(item.review.manual)
        self.assertEqual((item.stage, item.round, item.board_pieces), ("act3autochess_m05", 5, [{"id": "own"}]))

    def test_top1_read_maps_to_the_matching_variant(self):
        item, _ = self.observer([])
        variants = [("chess", "plain", {"tier": 3, "isGolden": False}), ("chess", "gold", {"tier": 3, "isGolden": True}),
                    ("item", "other", {})]
        item.reader = SimpleNamespace(shop_names={"A": variants})
        self.assertEqual(item.piece(dict(operator=None, top=[["A", .4]], tier=3, gold=True))["id"], "gold")
        self.assertEqual(item.piece(dict(operator="A", tier=5, gold=False))["id"], "plain", "no exact tier: first variant")
        self.assertIsNone(item.piece(dict(operator=None, top=[])))


class ObservationFiles(TestCase):
    def test_ticks_and_frames_are_written_per_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = ObservationLog(Path(tmp))
            payload = {"scene": "preparation", "shown": ["提示"], "frame": "AAEC"}
            log.on_event(Event("observed", 1, 3, None, json.dumps(payload).encode()))
            directory = log.root / "game01"
            row = json.loads((directory / "observations.jsonl").read_text(encoding="utf-8"))
            self.assertEqual((row["round"], row["shown"]), (3, ["提示"]))
            self.assertEqual((directory / row["frame"]).read_bytes(), b"\x00\x01\x02")

    def test_the_log_does_not_depend_on_the_harness(self):
        tree = ast.parse(Path(observe_log.__file__).read_text(encoding="utf-8"))
        modules = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        modules |= {node.module or "." for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertLessEqual(modules, {"base64", "json", "time"})


class ObserveLaunch(TestCase):
    def test_the_observe_flag_hands_the_session_to_the_observer(self):
        import sys
        from harness import live
        from harness.launch import parse_launch
        with patch.object(sys, "argv", ["live", "--observe"]):
            launch = parse_launch(live=True)
        self.assertEqual(launch.start, "observe")
        launch.backend = launch.commander = launch.bond = None
        with patch("harness.live.require_online") as online, \
                patch("harness.observe.run", return_value=0) as observe, \
                patch("harness.live.Live", side_effect=AssertionError("the live loop must not start")):
            self.assertEqual(live.main(launch=launch), 0)
        online.assert_called_once()
        observe.assert_called_once_with(None)


class ObserveRecording(TestCase):
    def test_the_switch_decides_whether_ticks_are_stored(self):
        from harness import observe
        for enabled in (True, False):
            subscribed = []
            options = SimpleNamespace(controller="win32", observe_record=enabled)
            with patch("harness.observe.settings", return_value=options), \
                    patch("harness.plugins.recognition_overlay.RecognitionOverlay"), \
                    patch("harness.observe.Observer"), \
                    patch("harness.observe.Events") as events:
                events.return_value.subscribe.side_effect = lambda plugin, *kinds, **_: subscribed.append(kinds)
                observe.run()
            self.assertEqual(("observed", "manual_board") in subscribed, enabled)
            self.assertEqual(("unsure",) in subscribed, enabled)


if __name__ == "__main__":
    main()
