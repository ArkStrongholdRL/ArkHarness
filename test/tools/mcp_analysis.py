"""Real engine and native bridge, using a synthetic opening with no device."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

from harness.config import settings
from harness.adapters.mcp import McpDecisionBackend
from harness.catalog import NEWSIM_VERSION
from harness.core.actions import Ctx
from harness.sidecar import Sidecar
from tools.agent_bridge import Bridge, decision_client


def main():
    state = dict(
        config=dict(modeId="mode_single_20", bossRound=14, hiddenRound=15),
        match=dict(round=1, stageId="act3autochess_m04", bossId="boss_13", disabledBonds=[]),
        self=dict(bandId="band_victoria", board=[], temp=[], deployCap=8, lp=25, funds=2,
                  hand=[dict(uid=i, kind="chess", id="chess_char_1_19_a", items=[]) for i in (1, 2)] + [None] * 8,
                  nextEnemies=[dict(enemyKey="enemy_1007_slime", count=2), dict(enemyKey="enemy_1043_zomsbr", count=3)],
                  shop=dict(level=1, slots=[dict(id=k, kind="chess", price=2)
                                            for k in ("chess_char_1_20_a", "chess_char_1_19_a")])))
    sc = Sidecar(str(settings("paths").newsim_engine), version=NEWSIM_VERSION)
    pid = sc.p.pid
    bridge = Bridge()
    backend = McpDecisionBackend(handler=decision_client(bridge.start()), newsim=True)
    backend.bind_engine(sc)
    with ThreadPoolExecutor() as pool:
        try:
            original = sc.request("end", state)
            task = pool.submit(backend.decide, state, "prep", ctx=Ctx())
            before = deepcopy(bridge.invoke("next_decision", dict(wait=3)))
            key = before["decisionId"]
            for bad in ([[0]], [[4, 4]], [[True]], [[999]]):
                try:
                    bridge.invoke("evaluate_lineup", dict(decisionId=key, plans=bad))
                except ValueError:
                    continue
                raise AssertionError(bad)
            result = bridge.invoke("evaluate_lineup", dict(decisionId=key, plans=[[4], [4, 5], [5]]))
            assert result["decisionId"] == key and len(sc.ms["evaluateLineup"]) == 4
            assert bridge.invoke("evaluate_lineup", dict(decisionId=key))["results"] == result["results"][:1]
            base, first, invalid, last = result["results"]
            assert base["funds"] == 2 and first["funds"] == last["funds"] == 0, result
            assert "error" in invalid and "loss" not in invalid
            assert "镜匠" in str(first["board"]) and "金色地灵" in str(last["board"])
            assert "未计入" in last["warning"]
            assert all(r["remainingLp"] + r["loss"] == 25 for r in (base, first, last))
            assert bridge.invoke("next_decision", {}) == before and not task.done()
            bridge.invoke("choose_action", dict(decisionId=key, actionId=0))
            assert task.result(3).command == {"name": "end"}
            assert sc.request("end", state)["board"] == original["board"]
            assert sc.p.pid == pid and sc.p.poll() is None
        finally:
            bridge.close()
            sc.close()


if __name__ == "__main__":
    main()
