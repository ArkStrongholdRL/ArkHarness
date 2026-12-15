"""Offline solo R0 through the launcher bridge, with no device input."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from harness.catalog import load, NEWSIM_CATALOG
from harness.core.checkpoint import GameState
from harness.core.errors import Stop
from harness.core.opening import squad_options
from harness.decision import create_decision_backend
from harness.live import Live
from harness.planning.rules import Rules
from harness.screen.capture import session
from harness.screen.live_bridge import dispatch
from harness.screen.native import OfflineController
from tools.agent_bridge import Bridge, decision_client


class Clicks(OfflineController):
    def touch_down(self, contact, x, y, pressure):
        self.points.append((x, y))
        return True

    def touch_up(self, contact):
        return True


def main():
    gd = load(NEWSIM_CATALOG).for_mode("mode_single_20")
    live = Live.__new__(Live)
    live.a = SimpleNamespace()
    live.gd = gd
    live.state = GameState()
    live.reader = SimpleNamespace()
    live.slots = {"commander": {}}
    live.mode = "auto"
    live.rules = Rules(gd)
    live.primary_poll = None
    live.facts = {}
    live.game_checkpoints = lambda: []
    live.save = Mock()
    live.catalog_dir = Path(".")
    groups = [["siracusaShip", "lethaniaShip", "kjeragShip", "iberiaShip", "egirShip"],
              ["ursusShip", "sargonShip", "kazimierzShip", "yanShip", "victoriaShip"]]
    live._briefing = dict(modeId=gd.mode_id, groups=groups, previewSelected=0, bossId="boss_13",
                          disabledBonds=groups[1], disabledAddonBonds=["arcaneShip"])
    controller = Clicks(np.zeros((720, 1280, 3), dtype=np.uint8))
    controller.points = []
    controller.set_screenshot_use_raw_size(True)
    controller.post_connection().wait()
    live.tasker = session(controller=controller, log_dir=Path("debug/mcp-opening").resolve()).tasker
    bridge = Bridge()
    live.backend = create_decision_backend(backend="mcp", mcp_handler=decision_client(bridge.start()), newsim=True)
    live.backend.configure(gd)
    pool = ThreadPoolExecutor(max_workers=1)

    def decision(phase):
        p = bridge.invoke("next_decision", {"wait": 3})
        assert p.get("screen") == phase and p["round"] == 0, p
        assert "假想敌" in p["brief"]
        return p

    def choose(p, index):
        assert bridge.invoke("choose_action", dict(decisionId=p["decisionId"], actionId=index))["accepted"]

    try:
        work = pool.submit(live.io_encode_opening)
        p = decision("bondGroup")
        assert p["state"]["match"]["disabledBonds"] == ["arcaneShip"]
        assert "乌萨斯" in p["brief"] and p["ctx"]["guideRecommendations"]
        assert "<在场6名不同【乌萨斯】干员>" in p["brief"]
        try:
            choose(p, 99)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid opening option accepted")
        choose(p, 1)
        p = decision("commander")
        assert p["state"]["match"]["disabledBonds"] == sorted(groups[0] + ["arcaneShip"])
        choice = next(a for a in p["legalActions"] if a["command"]["bandId"] == "band_cannot")
        assert "坎诺特" in p["brief"] and "利滚利" in p["brief"]
        assert "<在场6名不同【乌萨斯】干员>" in p["brief"]
        choose(p, choice["id"])
        work.result(3)
        assert live.state.pending_opening["group"] == 1
        with patch("harness.screen.commander.select", return_value={"commander": "坎诺特"}) as select:
            live.io_solo_commander()
            assert not select.call_args.kwargs["fallback_names"]
        assert live.state.band_id == "band_cannot"

        catalog = {"赤刃明霄陈": {"bonds": ["yanShip"]}, "莫菲丝": {"bonds": ["victoriaShip"]},
                   "不可用": {"bonds": ["egirShip"]}}
        def rows(node, **kwargs):
            if node == "Entry.ReadyButton":
                return [SimpleNamespace(box=(1080, 630, 60, 30))]
            assert node == "Entry.SquadName1"
            return [SimpleNamespace(text=n, score=1, box=(970 + i * 150, 280, 40, 20))
                    for i, n in enumerate(catalog)]
        with patch("harness.runtime.opening.squad_catalog", return_value=catalog), patch(
            "harness.screen.navigation.squad.Frame"
        ) as frame:
            frame.return_value.hit.return_value = True
            frame.return_value.rows.side_effect = rows
            live.io_phase_entry = Mock(side_effect=lambda entry: live.facts.update(phaseNode="Scene.LeftPreparation"))
            work = pool.submit(dispatch, live, "Opening.Squad", live.facts)
            p = decision("squad")
            assert len(p["legalActions"]) == 4 and "不可用" not in p["brief"]
            assert not controller.points
            choose(p, 3)
            assert work.result(5) == "Live.Yield"
            live.io_phase_entry.assert_called_once_with("Entry.LivePreparation")
            assert frame.call_count == 1
        assert controller.points == [(980, 190), (1130, 190), (1110, 645)], controller.points
        assert live.state.pending_opening["squadPicks"] == ["赤刃明霄陈", "莫菲丝"]
        assert len(squad_options(range(6))) == 22

        live.a.bond, live.a.commander = "炎", "华法琳"
        with patch.object(live.backend, "choose_opening", side_effect=AssertionError("forced choice requested")):
            live.io_encode_opening()
        assert live.state.pending_opening["group"] == 1 and live.state.pending_opening["name"] == "华法琳"
        live.a.bond = "arcaneShip"
        try:
            live.io_encode_opening()
        except Stop:
            pass
        else:
            raise AssertionError("disabled target accepted")
    finally:
        bridge.close()
        pool.shutdown()
    print("Solo R0 bridge, configured targets, squad filtering and one-frame clicks passed")


if __name__ == "__main__":
    main()
