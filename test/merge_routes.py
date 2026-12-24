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
from harness.screen.equipment_read import empty_rack_slots
from harness.screen.hand import bench_matches, read_hand, resolve_hand_details
from harness.screen.holdings import reconcile_holdings, review_hints
from harness.screen.live_bridge import dispatch
from harness.screen.read import chess_identity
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
        live.backend = Mock()
        live.tasker, live.gd, live.state = self.tasker, self.gd, GameState(round=2, prep_round=2)
        live.track = self.track = Track(self.gd)
        self.track.board = {"9,6": self.track._new("chess", BASE, dir="RIGHT"),
                            "9,7": self.track._new("chess", BASE, dir="LEFT")}
        live.reader = SimpleNamespace(bind_stand_ins=Mock(), tokens={}, shop_names={"Meteorite": [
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

    def test_ordinary_purchases_skip_inventory_and_duplicate_confirmation(self):
        live = self.live
        self.track.board.clear()
        live.facts = dict(command="g.ready", upper=False, confirm=False)
        live.io_commander = live.io_ready = live.io_battle = live.io_lp = Mock()
        live.io_dirty = Mock(side_effect=AssertionError("unexpected inventory scan"))
        live.io_decide = Mock()
        offer = dict(kind="chess", id=BASE, price=2)
        live.observed = {"match": {"round": 2}, "self": {
            "funds": 5, "shop": {"slots": [offer, offer]}, "deployCount": 0, "deployCap": 8}}
        live.save = live.log = Mock()

        def shown(funds, *sold):
            slots = [dict(offer, sold=i in sold) for i in range(2)]
            return {"match": {"round": 2}, "self": {"funds": funds, "shop": {"slots": slots}}}

        # The first click never lands: the next observation shows the offer and funds untouched.
        with patch("harness.screen.shop.buy_slot", side_effect=[
                dict(fundsBefore=5), dict(fundsBefore=5), dict(fundsBefore=3)]):
            for slot, after in ((0, shown(5)), (0, shown(3, 0)), (1, shown(1, 0, 1))):
                held = sum(map(bool, self.track.hand))
                live._buy(ACT["BUY"] + slot, live.observed, observed_next=True)
                self.assertEqual(sum(map(bool, self.track.hand)), held)
                live.settle_purchase(after)
                self.assertEqual(dispatch(live, "Prep.State", live.facts), "Live.Yield")
        self.assertEqual(live.io_decide.call_count, 3)
        self.assertEqual([i for i, p in enumerate(self.track.hand) if p], [8, 9])
        self.assertEqual([p.id for p in self.track.hand if p], [BASE, BASE])

    def test_hand_merge_uses_freed_slots_without_inventory(self):
        self.track.board.clear()
        for index in (7, 9):
            self.track.hand[index] = self.track._new("chess", BASE)
        state = {"self": {"shop": {"slots": [dict(kind="chess", id=BASE)]}}}
        self.assertTrue(self.live.record_gain(ACT["BUY"], state, BASE))
        self.assertEqual([(i, p.id) for i, p in enumerate(self.track.hand) if p], [(9, ELITE)])
        self.assertFalse(self.live.state.dirty_areas)

    def test_purchase_capacity_is_per_row_even_for_merge(self):
        from harness.adapters.local.encoder import Encoder
        from harness.adapters.mcp import choices
        from harness.core.actions import Ctx, TEMP

        item = "chess_item_3_12_e_a"
        offers = [dict(kind="chess", id=BASE, price=2), dict(kind="item", id=item, price=2)]
        encoder = Encoder(self.gd)
        for hand_full, rack_full in ((False, False), (True, False), (False, True), (True, True)):
            self.track.hand = [self.track._new("chess", ELITE) if hand_full else None for _ in range(HAND)]
            self.track.temp = [self.track._new("item", item) if rack_full else None for _ in range(TEMP)]
            state = self.track.to_screen()
            state["match"] = {"round": 2}
            state["self"].update(funds=5, shop=dict(slots=offers, level=1))
            expected = [not hand_full, not rack_full]
            legal = dict(choices(state, "prep", None))
            self.assertEqual([ACT["BUY"] + i in legal for i in range(2)], expected)
            _, mask = encoder.encode(state, Ctx())
            self.assertEqual([bool(mask[ACT["BUY"] + i]) for i in range(2)], expected)

    def test_full_hand_does_not_predict_a_purchase_slot(self):
        self.track.board.clear()
        self.track.hand = [self.track._new("chess", ELITE) for _ in range(HAND)]
        before = snapshot_holdings(self.track)
        self.live.record_gain(ACT["BUY"], {}, BASE)
        self.assertEqual(snapshot_holdings(self.track), before)
        self.assertIn("hand", self.live.state.dirty_areas)

    def test_board_merge_is_recorded_and_survives_a_normal_reading(self):
        self.assertTrue(self.live.record_gain(ACT["BUY"], {}, BASE))
        self.assertEqual({key: p.id for key, p in self.track.board.items()}, {"9,7": ELITE})
        self.assertFalse(self.live.state.dirty_areas)
        self.assertTrue(self.apply(self.observe(cell(7, "LEFT")), 1))
        self.assertEqual(self.track.board["9,7"].id, ELITE)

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

    def test_board_review_follows_swap_only_with_matching_sprite(self):
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        image[140:180, 180:220] = 180
        points = {(9, 6): (200, 200), (9, 7): (300, 200)}
        hints = review_hints(self.track, 2, "m11", set())

        def resolved(reviews):
            self.model.recognize.return_value = [cell(6, "RIGHT", score=0.43), cell(7, "LEFT", score=0.43)]
            return field_observation(self.model, self.live.reader, image, "m11", points,
                                     {}, 2, PARAMS, reviewed=reviews)[1]

        self.assertEqual(resolved(hints), {})
        pieces = self.observe(cell(6, "RIGHT"), cell(7, "LEFT"))
        pieces[0]["source"] = "details"
        scan = dict(board=pieces, hand=None, temp=None, unreadTiles=[], remaining=6, round=2, stageId="m11")
        self.assertTrue(reconcile_holdings(self.track, scan, deploy_cap=8, hints=hints)["applied"])
        self.assertEqual(self.track.reviewed_slots(2), {"board:9,6": BASE})
        self.assertEqual(snapshot_holdings(self.track), self.before)
        self.assertEqual(set(resolved(self.track.reviewed_slots(2))), {(9, 6)})
        hints = review_hints(self.track, 3, "m11", {"board"})
        self.assertEqual(self.track.reviewed_slots(3), {})
        pieces[0] = resolved(hints)[9, 6]
        self.assertEqual(pieces[0]["source"], "previousReview")
        image[140:180, 180:220] = 70
        self.assertEqual(resolved(hints), {})
        scan["round"] = 3
        self.assertTrue(reconcile_holdings(self.track, scan, deploy_cap=8, hints=hints)["applied"])
        self.assertEqual(self.track.reviewed_slots(3), {"board:9,6": BASE})
        self.assertTrue(self.track.move(self.track.board["9,6"].uid, (9, 7)))
        # Both copies have the same catalog ID. Only the reviewed instance moved to column 7.
        self.assertEqual(self.track.reviewed_slots(3), {})
        hints = review_hints(self.track, 3, "m11", set())
        self.assertEqual(set(hints.previous), {"board:9,7"})
        self.assertEqual(resolved(hints), {})
        image[140:180, 280:320] = 180
        self.assertEqual(set(resolved(hints)), {(9, 7)})
        self.assertEqual(set(resolved(review_hints(self.track, 4, "m11", {"board"}))), {(9, 7)})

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

    def test_operator_level_requires_confident_exact_match(self):
        reader = self.live.reader
        reader.chess_detail_names = {"凯瑟琳", "诗怀雅", "慕斯"}
        reader.chess_detail_expected = ".*"
        frame = Mock()
        for name, stem, text, score, suffix in (
            ("凯瑟琳", "3_21", "1", .99985, "a"),
            ("凯瑟琳", "3_21", "60", .99, "b"),
            ("凯瑟琳", "3_21", "1", .52, None),
            ("凯瑟琳", "3_21", "14", .525191, None),
            ("诗怀雅", "3_27", "17", .872105, None),
            ("凯瑟琳", "3_21", "16", .99, None),
            ("凯瑟琳", "3_21", "6", .99, None),
            ("慕斯", "1_05", "50", .99, "b"),
            ("慕斯", "1_05", "16", .99, None),
        ):
            prefix = f"chess_char_{stem}_"
            reader.shop_names[name] = [("chess", prefix + s, self.gd.chess(prefix + s)) for s in "ab"]
            frame.rows.side_effect = [[SimpleNamespace(text=name, score=.999)], [SimpleNamespace(text=text, score=score)]]
            self.assertEqual(chess_identity(reader, frame)["id"], prefix + suffix if suffix else None)

    def test_detail_name_disambiguates_bench_variant(self):
        row = dict(cell(6, "UP", score=.4758), operator=None, top=[("Meteorite", .4758)], slot=9)
        self.model.recognize_bench.return_value = [row]
        variants = []
        with patch("harness.screen.hand.recognizer", return_value=self.model):
            self.assertEqual(bench_matches(self.live.reader, IMAGE, variants=variants), [])
        details = dict(status="occupied", name="Meteorite", id=None, candidateIds=[BASE, ELITE])
        self.assertEqual(resolve_hand_details(details, variants[0])["id"], BASE)
        self.assertIsNone(resolve_hand_details(dict(details, name="Other"), variants[0])["id"])
        self.assertIsNone(resolve_hand_details(dict(details, candidateIds=[ELITE]), variants[0])["id"])
        self.assertEqual(resolve_hand_details(dict(details, id=ELITE), variants[0])["id"], ELITE)

    def test_rack_skips_only_confident_empty_slots(self):
        centers = [(100, 100), (200, 100), (300, 100)]
        image = np.array([[[12, 34, 56]]], dtype=np.uint8)
        self.model.recognize.return_value = [
            dict(slot=0, occupied=False, p_empty=.9999),
            dict(slot=1, occupied=False, p_empty=.9861),
            dict(slot=2, occupied=True, p_empty=.001, icon_id="ignored", confidence=.999)]
        with patch("harness.screen.equipment_read.equipment_recognizer", return_value=self.model):
            self.assertEqual(empty_rack_slots(image, centers), [0])
        self.assertEqual(self.model.recognize.call_args.kwargs["centers"], centers)
        self.assertEqual(self.model.recognize.call_args.args[0].tolist(), [[[56, 34, 12]]])
        with patch("harness.screen.equipment_read.equipment_recognizer", return_value=None), \
                patch("harness.screen.equipment_read.empty_slots", return_value=[1]):
            self.assertEqual(empty_rack_slots(image, centers), [1])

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

    def test_unresolved_mimic_on_resume_rescans_hand(self):
        live = self.live
        live.a = SimpleNamespace()
        for resolved in (False, True):
            pending = dict(round=2, handSlot=5, tier=2)
            if resolved:
                pending["id"] = BASE
            live.resume({"state": dict(round=2, pending_mimic_recruit=pending, dirty_areas=["board"]),
                         "track": self.before})
            self.assertEqual(live.state.pending_mimic_recruit, pending if resolved else None)
            self.assertEqual(live.state.dirty_areas, ["board"] if resolved else ["board", "hand"])
            live.reader.bind_stand_ins.assert_called_with(live.state.stand_ins)

    def test_count_conflict_enters_inventory_once_before_decision(self):
        live = self.live
        live.observed = {"match": {"round": 2}, "self": {"deployCount": 1}}
        live.facts = dict(command="g.ready", upper=False, confirm=False)
        live.io_lp = live.io_commander = live.io_ready = live.io_battle = Mock()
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
