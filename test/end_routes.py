"""Drive end-of-turn Pipeline continuations with real bridge callbacks."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from harness.adapters.contract import DecisionBackend
from harness.live import Live
from harness.live_overrides import LiveOverrides
from harness.screen.live_bridge import dispatch
from .execution_routes import offline


def exercise(tasker, pending):
    live = Live.__new__(Live)
    live.tasker = tasker
    live.gd = SimpleNamespace(boss_round=15, hidden_round=16)
    live.mode = "auto"
    live.state = SimpleNamespace(end_round=None, pending_equipment_reward=None, pending_mimic_recruit=None,
                                 dirty_areas=set())
    live.facts = dict(command="end")
    live.model_state = dict(match=dict(round=6, stageId="map"))
    live.row = {}
    live.save = Mock()
    live.log = Mock()
    live.rules = SimpleNamespace(command_end=lambda st: None, resolve_temp=lambda st: [("destroy", 4)])
    live.board_calibration = lambda stage: {"views": {v: {"groundCenters": []} for v in ("normal", "drag")}}
    live.backend = DecisionBackend()
    live.sc = Mock()
    live.sc.request.side_effect = [
        dict(ops=[dict(op="sell", uid=1)]),
        dict(ops=[dict(op="equip", item=2), dict(op="equip", item=3)], board=[]),
        dict(ops=[dict(op="sell", uid=5)]),
    ]
    calls = []

    def remove(op, uid, *args):
        calls.append((op, uid))
        return dict(receipt={})

    def equip(operation, *args):
        calls.append(("equip", operation["item"]))
        live.state.pending_equipment_reward = pending
        return {}

    live.remove_visible = remove
    live.apply_equipment = equip
    live.after_preparation_actions = lambda st, *args, **kwargs: st
    live.choose_end_layout = lambda *args: ({}, {})
    live.execute_end_layout = lambda *args: calls.append("layout")
    live.ready_battle = lambda st: calls.append("ready")
    live.io_battle = lambda: calls.append("battle_wait")
    expected = ["End.NextPlan", "Live.Yield"] if pending else [
        "End.NextPlan", "End.NextEquipment", "End.NextEquipment", "End.NextTemp", "End.NextTail", "Live.Yield"]
    entry = "Prep.End"
    for terminal in expected:
        actual = dispatch(live, entry, live.facts)
        if actual != terminal:
            raise ValueError((actual, terminal, calls))
        live.facts["previous"] = actual
        entry = "Live.Step"
    wanted = [("sell", 1), "layout", ("equip", 2)]
    if not pending:
        wanted.extend([("equip", 3), ("destroy", 4), ("sell", 5), "ready", "battle_wait"])
    if calls != wanted or live.state.end_round != (6 if pending else None):
        raise ValueError((calls, live.state.end_round))


if __name__ == "__main__":
    for node in json.loads(Path("assets/resource/pipeline/END_TURN.json").read_text()).values():
        if "custom_action_param" in node:
            getattr(LiveOverrides, "io_" + node["custom_action_param"][0])
    device = offline()
    exercise(device, None)
    exercise(device, {"kind": "reward"})
    print("End queue and reward interruption passed")
