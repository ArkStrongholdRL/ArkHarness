"""Offline MCP protocol checks."""
import json
import subprocess
import sys
from pathlib import Path

from harness.core.actions import ACT, Ctx
from harness.core.errors import Stop
from harness.decision import create_decision_backend


def check_planning(state, move):
    server = Path(__file__).resolve().parents[1] / "tools/guide_rag/guide_mcp.py"
    query = {"bonds": ["乌萨斯"], "owned": ["卡达"], "round": 3}
    requests = [
        ("tools/list", {}),
        ("tools/call", {"name": "guide_context", "arguments": query}),
        ("tools/call", {"name": "move", "arguments": {k: v for k, v in move.items() if k != "name"}}),
    ]
    lines = [json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params})
             for i, (method, params) in enumerate(requests)]
    server_run = subprocess.run([sys.executable, "-B", "-X", "utf8", str(server)], input="\n".join(lines),
                                capture_output=True, encoding="utf8", timeout=15, check=True)
    listing, brief, layout = [json.loads(line)["result"] for line in server_run.stdout.splitlines()]
    assert {"guide_context", "move", "equip", "ready"} <= {t["name"] for t in listing["tools"]}
    text = brief["content"][0]["text"]
    assert "乌萨斯" in text and "R0-0" not in text
    calls = []

    def plan(payload):
        calls.append(payload)
        if len(calls) == 1:
            return {"command": {**query, "name": "guide_context", "round": 11}}
        assert payload["ctx"]["guideResult"] == text
        assert payload["legalActions"] == calls[0]["legalActions"]
        return json.loads(layout["content"][0]["text"])

    backend = create_decision_backend(backend="mcp", mcp_handler=plan)
    assert backend.decide(state, "prep", ctx=Ctx()).command == move
    assert len(calls) == 2
    repeated = []

    def repeat(payload):
        repeated.append(payload["round"])
        return {"command": {"name": "guide_context", **query}}

    backend = create_decision_backend(backend="mcp", mcp_handler=repeat)
    try:
        backend.decide(state, "prep", ctx=Ctx())
    except Stop as exc:
        assert "已返回攻略" in str(exc) and repeated == [3, 3]
    else:
        raise AssertionError("A second lookup cannot replace the requested game action")


def check_recommendations():
    from harness.adapters.guides import rank
    from harness.catalog import load

    me = {"shop": {"slots": []}, "board": [], "hand": []}
    state = {"match": {"round": 3}, "self": me}
    calls = []

    def decide(payload):
        context = payload["ctx"]
        calls.append(context)
        if context.get("guideRecommendations") and not context.get("guideResult"):
            best = context["guideRecommendations"][0]
            return {"command": {"name": "guide_context", "guideId": best["guideId"]}}
        return {"actionId": 0}

    backend = create_decision_backend(backend="mcp", mcp_handler=decide)
    backend.configure(load())

    def turn():
        backend.decide(state, "prep", ctx=Ctx())
        return calls[-1].get("guideRecommendations", [])

    assert not turn()
    me["hand"].append({"uid": 8, "kind": "chess", "id": "chess_char_1_09_a"})
    hand = turn()
    assert 1 <= len(hand) <= 2 and hand[0]["inHand"] == ["卡达"]
    assert hand[0]["title"] in calls[-1]["guideResult"]
    hits = rank.cache_info().hits
    me["shop"]["slots"] = [{"id": "other", "price": 3}]
    assert turn() == hand and rank.cache_info().hits > hits
    me["board"].append(me["hand"].pop())
    deployed = turn()
    assert deployed[0]["deployed"] == ["卡达"] and not deployed[0]["inHand"]
    me["bonds"] = [{"bondId": "ursusShip", "active": True}]
    assert turn()[0]["matchedBonds"] == ["乌萨斯"]
    state["match"]["disabledBonds"] = ["ursusShip"]
    assert all(not entry["matchedBonds"] for entry in turn())
    misses = rank.cache_info().misses
    state["match"]["round"] = 11
    turn()
    assert rank.cache_info().misses > misses


def main():
    check_recommendations()
    state = dict(match=dict(round=3), self=dict(hand=[None, dict(uid=8)], shop=dict(
        slots=[None, dict(id="a", price=2)], rewardOffer=dict(slots=[None, dict(id="b")]))))
    move = dict(name="move", uid=8, to=dict(area="board", row=10, col=7), dir="RIGHT")
    check_planning(state, move)
    replies = iter([{"action": "buy1"}, 15, {"command": move}, {"actionId": ACT["REWARD"] + 1}, 4])

    def handle(payload):
        json.dumps(payload)
        if payload["ctx"]["new_uids"] != [8]:
            raise ValueError(payload)
        payload["state"]["self"].clear()
        return next(replies)

    backend = create_decision_backend(backend="mcp", mcp_handler=handle)
    for expected in [dict(name="buy", slot=1), dict(name="sell", uid=8), move, dict(name="reward", slot=1)]:
        only = slice(41, 47) if expected["name"] == "reward" else None
        result = backend.decide(state, "prep", ctx=Ctx(new_uids={8}), only=only)
        if result.command != expected:
            raise ValueError(result)
    try:
        backend.decide(state, "prep", ctx=Ctx(new_uids={8}))
    except Stop:
        return
    raise ValueError("Accepted an empty shop slot")


if __name__ == "__main__":
    main()
