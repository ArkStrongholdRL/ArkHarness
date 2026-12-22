"""Offline live event isolation, vote and HUD replay checks."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from harness.core.checkpoint import GameState
from harness.decision import LocalPolicyBackend
from harness.core.actions import ACT
from harness.core.events import Events
from harness.live import Live
from harness.plugins.broadcast import Broadcast, CardVote
from tools.obs_hud import Hud, PrimaryPoll


def check(value, msg):
    if not value:
        raise ValueError(msg)


def isolation():
    events = Events()
    blocked, release = Event(), Event()
    received = []

    class Slow:
        def on_event(self, event):
            blocked.set()
            release.wait(3)
            received.append(event)

        def close(self):
            pass

    sub = events.subscribe(Slow(), "decision", "match_result", capacity=2)
    original = {"a": [1]}
    events.emit("decision", 4, 1, "first", state=original)
    check(blocked.wait(1), "worker missing")
    original["a"][0] = 99
    events.emit("match_result", 4, 1, result={"outcome": "completed"})
    for i in range(50):
        events.emit("decision", 5, 1, str(i))
    check(len(sub.pending) == 2, "unbounded consumer")
    release.set()
    events.close()
    check(received[0].data()["state"]["a"] == [1], "snapshot mutated")
    check(received[1].kind == "match_result" and received[2].command_id == "49", "lost result or latest")


def fake_live():
    live = Live.__new__(Live)
    live.events, live.choice_source = Events(), None
    live.state, live.mode, live.sc, live.a = GameState(game=5, round=3), "auto", None, SimpleNamespace()
    live._ctx = lambda kind: SimpleNamespace(kind=kind)
    backend = live.backend = LocalPolicyBackend(SimpleNamespace(spec={"dataId": "test"}))
    backend.enc = SimpleNamespace(dim=3, blocks={}, vocab=SimpleNamespace(band_list=[]))
    backend.plan = SimpleNamespace(bond_ids=[])
    mask = np.zeros(ACT["BAND"], np.uint8)
    mask[ACT["CARD"]] = mask[ACT["CARD"] + 2] = 1
    backend.encode = lambda screen, ctx, **kwargs: (np.zeros(4), mask.copy(), ctx)

    def predict(obs, legal, capture=None):
        if capture is not None:
            capture.extend([np.zeros_like(legal), np.asarray([0.25])])
        return [ACT["CARD"]]

    backend.policy = SimpleNamespace(spec={"dataId": "test"}, act=predict)
    return live


def decision():
    live = fake_live()
    state = {"self": {}, "config": {"modeId": "mode_single_20"},
             "match": {"round": 3, "sp": {"cards": [{"name": "A"}, None, {"name": "B"}]}}}
    expected, _ = live.decide(state, "card")
    with patch("tools.obs_hud.Thread.start"):
        plugin = Broadcast(SimpleNamespace(danmaku_room=None, danmaku_control=False, danmaku_wait_seconds=1), None, True)
    hud = plugin.hud
    live.events.subscribe(plugin, "capabilities", "decision", "match_result")
    live.publish("capabilities", manifest=live.backend.capabilities.describe())
    broken = Mock()
    broken.on_event.side_effect = RuntimeError("disconnect")
    live.events.subscribe(broken, "decision")
    with patch("harness.core.events.LOG.exception") as report:
        actual, row = live.decide(state, "card")
        check(expected == actual and row["commandId"], "display changed command")
        for _ in range(2):
            live.publish("match_result", result={"outcome": "completed"})
        live.events.close()
        check(report.call_count == 1, "subscriber exception isolation")
    check("winProbability" in plugin.outputs, "missing adapter manifest")
    check(hud.wins == 1 and hud.losses == 0, "duplicate result")
    item = next(e for e in hud.pending if isinstance(e, tuple))
    snapshot = hud._decision(*item)
    check(len(snapshot["topK"]) == 2 and snapshot["game"]["winProb"] is not None, "PPO telemetry")
    with patch("tools.obs_hud.Thread.start"):
        hud = Hud(danmaku_control=True)
    live.choice_source = CardVote(hud)
    with patch.object(hud, "start_vote", return_value=SimpleNamespace(deadline=0, counts=[0, 3])):
        action, row = live.decide(state, "card")
    check(action == expected + 2 and row["decisionSource"] == "danmaku" and row["proposedActionId"] == expected,
          "sparse vote index")
    hud.close()
    check(live.decide(state, "card")[0] == expected, "closed vote source changed action")


def forecast():
    live = fake_live()
    plugin = Broadcast.__new__(Broadcast)
    with patch("tools.obs_hud.Thread.start"):
        plugin.hud = Hud()
    live.events.subscribe(plugin, "forecast", "phase")
    live.end = SimpleNamespace(rnd=3, board={}, final=[], plan={}, st={"self": {"lp": 6}},
                               receipts={"normalLayout": {"lpLoss": 2.5}})
    live.choose_end_layout = lambda *args: ({}, {})
    live.execute_end_layout = Mock()
    live.io_end_layout()
    live.publish("phase", phase="battle")
    live.end.receipts = {"normalLayout": {"lpLoss": 5, "executionFallback": "rejected"}}
    live.io_end_layout()
    live.state.round = live.end.rnd = 4
    live.publish("phase", phase="battle")
    live.end.receipts = {"leaderModel": {"lpLoss": 0}}
    live.io_end_layout()
    live.events.close()
    predicted = [event["stats"]["forecast"] for event in plugin.hud.pending]
    first = {"round": 3, "hp": 6, "loss": 2.5}
    check(predicted == [first, first, None, {"round": 4, "hp": 6, "loss": 0}], "forecast lifecycle")


def current_primary():
    from harness.catalog import NEWSIM_CATALOG, load

    gd = load(NEWSIM_CATALOG).for_mode("mode_single_20")
    with patch("tools.obs_hud.Thread.start"):
        hud = Hud()
    primary = {"bondId": "ursusShip", "layers": 17}
    other = {"bondId": "yanShip", "layers": 42}
    for entries, expected in [
        ([primary, other], 17), ([other, primary], 17),
        ([dict(primary, layers=0), other], 0), ([other], None),
        ([other, dict(primary, layers=None)], None),
    ]:
        state = {"self": {"bonds": entries}, "match": {"round": 3}}
        hud.decision(1, state, "prep", gd, {"primaryBond": "ursusShip"}, ACT["END"])
        event = hud._decision(*hud.pending.pop())
        check(event["plan"] == {"primaryBond": "ursusShip", "primaryBondName": "乌萨斯", "layers": expected},
              f"primary mismatch for {entries}: {event['plan']}")
    hud.close()


def next_primary():
    from dataclasses import asdict
    from harness.adapters.lifted import LiftedBackend, ROUTES

    backend = LiftedBackend(SimpleNamespace(spec={"dataId": "test"}))
    with patch("tools.obs_hud.Thread.start"):
        hud = Hud()
    poll = hud.primary = PrimaryPoll(dict(zip(ROUTES, ("乌萨斯", "莱塔尼亚", "炎", "维多利亚", "谢拉格", "叙拉古"),
                                              strict=True)))
    check(poll.take() is None and not hud.cast_vote("炎", 1), "first game must use default order")
    poll.start()
    card = hud.start_vote(2, [{"label": "A"}, {"label": "B"}], 0, None)
    check(hud.cast_vote("#2", 1) and hud.cast_vote("炎", 1), "concurrent votes")
    check(not hud.cast_vote("炎", 1) and not hud.cast_vote("炎！", 1), "invalid or duplicate vote")
    check(hud.cast_vote("叙拉古", 1) and hud.cast_vote("炎", 2), "change vote")
    check(hud.cast_vote("叙拉古", 3) and hud.cast_vote("维多利亚", 4), "other voters")
    check(card.counts == [0, 1] and not card.finished, "card vote changed")
    check(backend.primary_order(None) == list(ROUTES), "current game changed")
    vote = poll.take()
    check(list(vote["counts"].values()) == [0, 0, 1, 1, 0, 2], "tally")
    poll.start()
    check(poll.take() is None, "old votes leaked into following game")
    state = GameState(**json.loads(json.dumps(asdict(GameState(primary_vote=vote)))))
    view = backend.model_view({"self": {}, "config": {}}, state)
    check(view["config"]["primaryOrder"][:3] == ["siracusaShip", "yanShip", "victoriaShip"], "restored order")
    briefing = {"match": {"bondChoice": {"groups": [["ursusShip"], ["yanShip"]]},
                          "disabledBonds": ["siracusaShip", "yanShip"]}}
    result = backend.opening_bond_choice(briefing, 0, SimpleNamespace(bond_unavailable=lambda *_: False), vote=vote)
    check(result["group"] == 1 and result["bond"] == "yanShip", "disabled winner or incorrect group")
    hud.close()


def replay():
    import time
    with TemporaryDirectory() as root:
        directory = Path(root) / "game03"
        directory.mkdir()
        row = {"t": time.time(), "decision": "match end", "result": {"outcome": "interrupted"}}
        (directory / "decisions.jsonl").write_text((json.dumps(row) + "\n") * 2, encoding="utf8")
        with patch("tools.obs_hud.Thread.start"):
            hud = Hud(log_dir=Path(root))
        hud.record_result(False, game=3)
        check(hud.losses == 1, "duplicate result after restart")
        hud.close()


if __name__ == "__main__":
    isolation()
    decision()
    forecast()
    current_primary()
    next_primary()
    replay()
    print("Broadcast snapshots, backpressure, disconnect, sparse votes and result replay passed")
