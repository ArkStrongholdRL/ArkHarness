"""Offline MCP protocol checks."""
import json
from harness.core.actions import ACT, Ctx
from harness.decision import create_decision_backend
from harness.core.errors import Stop


def main():
    state = dict(match=dict(round=3), self=dict(hand=[None, dict(uid=8)], shop=dict(
        slots=[None, dict(id="a", price=2)], rewardOffer=dict(slots=[None, dict(id="b")]))))
    move = dict(name="move", uid=8, to=dict(area="board", row=10, col=7), dir="RIGHT")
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
