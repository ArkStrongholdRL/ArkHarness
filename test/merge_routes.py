"""Offline roster regressions for merged, unmerged and relocated operators."""
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

import numpy as np

from harness.catalog import NEWSIM_CATALOG, load
from harness.core.actions import ACT, HAND
from harness.core.checkpoint import GameState, snapshot_holdings
from harness.core.track import Track
from harness.live import Live
from harness.screen.board.field import field_observation
from harness.screen.hand import bench_matches, read_hand
from harness.screen.holdings import reconcile_holdings
from harness.screen.live_bridge import dispatch
from .execution_routes import offline


BASE = "chess_char_1_17_a"
ELITE = "chess_char_1_17_b"
IMAGE = np.zeros((1, 1, 3), dtype=np.uint8)
PARAMS = dict(identity=0.8, direction=0.8, corroboratedIdentity=0.7)


def cell(col, facing, *, gold=False, score=0.97):
    return dict(row=9, col=col, operator="Meteorite", p_empty=0.001, confidence=score,
                dir=facing, dir_confidence=1, tier=1, gold=gold, tier_confidence=1)


class Roster(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gd = load(NEWSIM_CATALOG).for_mode("mode_single_20")
        cls.tasker = offline()

    def setUp(self):
        self.live = live = Live.__new__(Live)
        live.tasker, live.gd, live.state = self.tasker, self.gd, GameState(round=2, prep_round=2)
        live.track = self.track = Track(self.gd)
        self.track.board = {"9,6": self.track._new("chess", BASE, dir="RIGHT"),
                            "9,7": self.track._new("chess", BASE, dir="LEFT")}
        live.reader = SimpleNamespace(tokens={}, shop_names={"Meteorite": [
            ("chess", key, self.gd.chess(key)) for key in (BASE, ELITE)]})
        self.model = Mock()
        self.model.is_validated.return_value = True
        self.before = snapshot_holdings(self.track)

    def observe(self, *cells):
        self.model.recognize.return_value = cells
        layout = {(9, 6): ("Meteorite", "RIGHT"), (9, 7): ("Meteorite", "LEFT")}
        facings, pieces = field_observation(
            self.model, self.live.reader, IMAGE, "m11", {(9, c): () for c in (5, 6, 7)},
            dict.fromkeys(layout, BASE), len(cells), PARAMS, {k: v[1] for k, v in layout.items()})
        self.assertIsNone(self.model.recognize.call_args.kwargs["cells"])
        self.assertEqual(len(facings), len(cells))
        return list(pieces.values())

    def apply(self, pieces, count):
        scan = dict(board=pieces, hand=None, temp=None, unreadTiles=[], remaining=8-count)
        return reconcile_holdings(self.track, scan, deploy_cap=8)["applied"]

    def test_expanded_shop_shares_one_preparation_image(self):
        live = self.live
        live.reader.stages = {"m11": {"deployTiles": {"normal": {"melee": [(9, 6), (9, 7)]}}}}
        board = {"stageId": "m11", "views": {"shopExpanded": {
            "groundCenters": [[9, 6, 1, 2], [9, 7, 3, 4]], "heightCorrection": []}}}
        state = {"match": {"round": 2}, "self": {
            "funds": 5, "shop": {"slots": [{}]}, "deployCount": 2, "deployCap": 8}}
        live.reader.preparation_frame = (state, IMAGE)
        live._shop_open, live._fresh_opening, live.facts = True, False, {}
        live.state.dirty_areas = ["board", "hand"]
        self.model.recognize.return_value = [cell(6, "RIGHT"), cell(7, "LEFT")]
        rows = [dict(slot=i, p_empty=1) for i in range(HAND)]
        rows[3] = dict(cell(6, "UP", gold=True), slot=3)
        self.model.recognize_bench.return_value = rows
        with patch("harness.screen.holdings.recognizer", return_value=self.model), \
             patch("harness.screen.hand.recognizer", return_value=self.model), \
             patch("harness.screen.holdings.set_shop_open", side_effect=AssertionError("shop changed")):
            live.refresh_holdings(state, board, read_plan=(2, {}, 0))
        for method in (self.model.recognize, self.model.recognize_bench):
            method.assert_called_once()
            self.assertEqual(method.call_args.kwargs["view"], "shopExpanded")
            self.assertTrue(np.shares_memory(method.call_args.args[0], IMAGE))
        self.assertEqual(live.reader.preparation_frame, (None, None))
        self.assertEqual(self.track.hand[3].id, ELITE)
        self.assertTrue(live._shop_open)

    def test_ordinary_purchase_keeps_shop_open(self):
        live = self.live
        self.track.board.clear()
        live.state.holdings_round, live.state.band_id = 2, "band_random"
        live.a, live.log, live.save = SimpleNamespace(start="current"), Mock(), Mock()
        live._shop_open, live._fresh_opening, live._collapsed, live.facts = True, False, None, {}
        live.board_calibration = Mock(return_value={"stageId": "m11"})
        live.record_gain(ACT["BUY"], {}, BASE)
        live.observed = {"match": {"round": 2, "stageId": "m11"}, "self": {
            "funds": 3, "shop": {"slots": [{}]}, "deployCount": 0, "deployCap": 8}}
        live.reader.preparation_frame = (live.observed, IMAGE)
        rows = [dict(slot=i, p_empty=1) for i in range(HAND)]
        rows[9] = dict(cell(6, "UP"), slot=9)
        self.model.recognize_bench.return_value = rows
        with patch("harness.screen.holdings.recognizer", return_value=self.model), \
             patch("harness.screen.hand.recognizer", return_value=self.model), \
             patch("harness.screen.holdings.set_shop_open", side_effect=AssertionError("shop changed")):
            live.io_dirty()
        self.model.recognize.assert_not_called()
        self.model.recognize_bench.assert_called_once()
        self.assertTrue(live.facts["expanded"])
        self.assertEqual(self.track.hand[9].id, BASE)

    def test_submission_does_not_create_elite(self):
        self.live.record_gain(ACT["BUY"], {}, BASE)
        self.assertEqual(snapshot_holdings(self.track), self.before)
        self.assertTrue({"hand", "board"} <= set(self.live.state.dirty_areas))
        self.assertTrue(self.apply(self.observe(cell(6, "RIGHT"), cell(7, "LEFT", score=0.7546)), 2))
        self.assertEqual(snapshot_holdings(self.track), self.before)

    def test_elite_can_be_outside_the_old_pair(self):
        self.assertTrue(self.apply(self.observe(cell(5, "UP", gold=True)), 1))
        self.assertEqual(list(self.track.board), ["9,5"])
        self.assertEqual(self.track.board["9,5"].id, ELITE)

    def test_merge_returns_equipment_to_observed_rack_slot(self):
        item = self.track._new("item", "chess_item_3_12_e_a")
        self.track.board["9,6"].items.append(item)
        rack = [dict(screenSlot=3, status="occupied", id=item.id, candidateIds=[item.id])]
        scan = dict(board=self.observe(cell(5, "UP", gold=True)), hand=None, temp=rack,
                    rackSlots=[3], unreadTiles=[], remaining=7, round=2)
        self.assertTrue(reconcile_holdings(self.track, scan, deploy_cap=8)["applied"])
        self.assertIs(self.track.temp[3], item)
        self.assertEqual(self.track.board["9,5"].items, [])

    def test_board_review_expires_on_move_and_round_change(self):
        pieces = self.observe(cell(6, "RIGHT"), cell(7, "LEFT"))
        pieces[0]["source"] = "details"
        scan = dict(board=pieces, hand=None, temp=None, unreadTiles=[], remaining=6, round=2)
        self.assertTrue(reconcile_holdings(self.track, scan, deploy_cap=8)["applied"])
        self.assertEqual(self.track.reviewed_slots(2), {"board:9,6": BASE})
        self.assertEqual(snapshot_holdings(self.track), self.before)
        self.model.recognize.return_value = [cell(6, "RIGHT", score=0.43), cell(7, "LEFT", score=0.43)]

        def resolved(rnd):
            return field_observation(self.model, self.live.reader, IMAGE, "m11", {(9, 6): (), (9, 7): ()},
                                     {}, 2, PARAMS, reviewed=self.track.reviewed_slots(rnd))[1]

        self.assertEqual(set(resolved(2)), {(9, 6)})
        self.assertEqual(resolved(3), {})
        scan["round"] = 3
        self.assertTrue(reconcile_holdings(self.track, scan, deploy_cap=8)["applied"])
        self.assertTrue(self.track.move(self.track.board["9,6"].uid, (9, 7)))
        self.assertEqual(self.track.reviewed_slots(3), {})

    def test_hand_review_cannot_override_empty_or_changed_variant(self):
        hand = [dict(screenSlot=i, status="empty") for i in range(HAND)]
        hand[4] = dict(screenSlot=4, status="occupied", source="details", id=BASE, candidateIds=[BASE])
        scan = dict(round=2, board=None, hand=hand, temp=None, unreadTiles=[])
        self.assertTrue(reconcile_holdings(self.track, scan, deploy_cap=8)["applied"])
        row = dict(cell(6, "UP", score=0.35), slot=4, operator=None, top=[("Meteorite", 0.35)])
        self.model.recognize_bench.return_value = [row]
        with patch("harness.screen.hand.recognizer", return_value=self.model):
            def bench():
                return bench_matches(self.live.reader, IMAGE, view="shopExpanded", reviewed=self.track.reviewed_slots(2))
            self.assertEqual(bench()[0]["id"], BASE)
            row.update(gold=True)
            self.assertEqual(bench(), [])
            row.update(confidence=0.98, operator="Meteorite")
            self.assertEqual(bench()[0]["id"], ELITE)
            row.update(p_empty=0.99)
            self.assertEqual(bench()[0]["status"], "empty")

    def test_uncertain_variant_or_direction_cannot_replace_roster(self):
        for row in (cell(7, "LEFT", gold=True, score=0.75), cell(7, "UP", score=0.75),
                    dict(cell(6, "RIGHT"), tier_confidence=0.5)):
            self.assertFalse(self.apply(self.observe(row), 1))
            self.assertEqual(snapshot_holdings(self.track), self.before)

    def test_bench_can_add_and_remove_without_saved_identity(self):
        rows = [dict(slot=i, p_empty=1) for i in range(HAND)]
        rows[3] = dict(cell(6, "UP", gold=True), slot=3)
        self.model.recognize_bench.return_value = rows
        with patch("harness.screen.hand.recognizer", return_value=self.model):
            bench = bench_matches(self.live.reader, IMAGE)
        self.live.reader.slots = {"hand": {"centersByView": {"normal": list(range(HAND))}}}
        hud = dict(round=2, funds=5, remaining=6, stageId="m11")
        with patch("harness.screen.hand.run_task", side_effect=AssertionError("duplicate hand scan")):
            hand = read_hand(self.tasker, self.live.reader, skip_bare=True,
                             bare=dict(hud=hud, empty=[], bench=bench))["slots"]
        self.track.hand[2] = self.track._new("chess", BASE)
        result = reconcile_holdings(self.track, dict(hand=hand, board=None, temp=None, unreadTiles=[]), deploy_cap=8)
        self.assertTrue(result["applied"])
        self.assertIsNone(self.track.hand[2])
        self.assertEqual(self.track.hand[3].id, ELITE)

    def test_old_merge_checkpoint_requires_roster(self):
        live = self.live
        live.a = SimpleNamespace()
        live.resume({"state": dict(round=2, tracked_deploy_count_round=2,
                                   pending_board_merges=[{"before": self.before}]),
                     "track": snapshot_holdings(Track(self.gd))})
        self.assertEqual(snapshot_holdings(self.track), self.before)
        self.assertEqual(set(live.state.dirty_areas), {"board", "hand", "temp"})

    def test_count_conflict_enters_inventory_once_before_decision(self):
        live = self.live
        live.observed = {"match": {"round": 2}, "self": {"deployCount": 1}}
        live.facts = dict(acting=False, command="g.ready", upper=False, confirm=False)
        live.io_lp = live.io_commander = live.io_watch = live.io_observe_only = Mock()
        order = []

        def inventory():
            order.append("inventory")
            live.facts.update(holdingsApplied=True, expanded=True)

        live.io_dirty = inventory
        live.io_decide = lambda: order.append("decision")
        self.assertEqual(dispatch(live, "Prep.State", live.facts), "Live.Yield")
        self.assertEqual(order, ["inventory", "decision"])
        self.assertEqual(live.state.dirty_areas, ["board", "hand"])


if __name__ == "__main__":
    main()
