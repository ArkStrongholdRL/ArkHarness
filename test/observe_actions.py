"""Offline action inference from observe-mode logs: settled reads only, every change accounted for."""
import ast
from pathlib import Path
from unittest import TestCase, main

from tools import observe_actions
from tools.observe_actions import infer


def row(rnd, funds, hand=(), board=(), *, lp=30, level=3, shop=None, t=0.0, scene="preparation", shown=()):
    return {"round": rnd, "t": t, "scene": scene, "shown": list(shown),
            "state": {"self": {"funds": funds, "lp": lp, "shop": {"level": level, "slots": shop}}},
            "pieces": {"hand": [{"kind": "chess", "id": pid, "items": []} if pid else None for pid in hand],
                       "board": [{"kind": "chess", "id": pid, "items": [], "row": r, "col": c, "dir": "RIGHT"}
                                 for pid, r, c in board]}}


def held(*rows):
    """Each read twice: a read counts once it holds still for two ticks."""
    return [copy for item in rows for copy in (item, item)]


def actions(rows):
    return [{k: v for k, v in item.items() if k not in ("type", "round", "t")} for item in infer(rows)
            if item["type"] == "action"]


class Inference(TestCase):
    def test_deploy_buy_and_sell(self):
        rows = held(row(3, 10, ["a", None]), row(3, 10, [None, None], [("a", 2, 4)]),
                    row(3, 7, ["b", None], [("a", 2, 4)]), row(3, 9, [None, None], [("a", 2, 4)]))
        self.assertEqual(actions(rows), [
            {"action": "deploy", "id": "a", "from": {"area": "hand", "slot": 0}, "to": {"area": "board", "tile": [2, 4]},
             "dir": "RIGHT"},
            {"action": "buy", "id": "b", "spent": 3},
            {"action": "sell", "id": "b", "earned": 2}])

    def test_a_single_misread_is_not_an_action(self):
        rows = held(row(3, 10, ["a"])) + [row(3, 10, ["x"])] + held(row(3, 10, ["a"]))
        self.assertEqual(actions(rows), [])

    def test_merge_refresh_and_level_up(self):
        shop = lambda *ids: [{"kind": "chess", "id": i, "price": 2, "sold": False} for i in ids]
        rows = held(row(4, 12, ["a", "a"], shop=shop("p", "q", "r")),
                    row(4, 10, ["a+", None], shop=shop("p", "q", "r")),
                    row(4, 8, ["a+", None], shop=shop("s", "t", "u")),
                    row(4, 4, ["a+", None], level=4, shop=shop("s", "t", "u")))
        self.assertEqual(actions(rows), [
            {"action": "merge", "gained": ["a+"], "lost": ["a", "a"], "spent": 2},
            {"action": "refresh", "spent": 2},
            {"action": "levelUp", "level": 4, "spent": 4}])

    def test_unexplained_changes_are_kept(self):
        rows = held(row(5, 10, [None]), row(5, 10, ["gift"]))
        self.assertEqual(actions(rows), [{"action": "unexplained", "gained": ["gift"], "lost": [], "spent": 0}])

    def test_each_round_records_its_lineup_and_the_life_lost(self):
        rows = held(row(2, 5, ["a"], lp=30, shown=["打开敌情预览"]), row(2, 5, [None], [("a", 1, 1)], lp=30,
                                                                          shown=["预测扣血 2"]))
        rows += [row(2, 5, scene="battle")] + held(row(3, 9, [None], [("a", 1, 1)], lp=27))
        rounds = [item for item in infer(rows) if item["type"] == "round"]
        self.assertEqual([(r["round"], r["loss"]) for r in rounds], [(2, 3), (3, None)])
        self.assertEqual(rounds[0]["board"], [{"id": "a", "area": "board", "tile": [1, 1], "dir": "RIGHT"}])
        self.assertEqual(rounds[0]["shown"], ["预测扣血 2"], "the notes shown when the lineup was final")

    def test_rounds_are_never_diffed_across(self):
        rows = held(row(2, 5, ["a"]), row(3, 9, [None], [("a", 1, 1)]))
        self.assertEqual(actions(rows), [])

    def test_the_tool_reads_only_the_log(self):
        tree = ast.parse(Path(observe_actions.__file__).read_text(encoding="utf-8"))
        modules = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        modules |= {node.module or "." for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertLessEqual(modules, {"argparse", "json", "pathlib"})


if __name__ == "__main__":
    main()
