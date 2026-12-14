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


def check_brief():
    from harness.catalog import NEWSIM_CATALOG, load
    from tools.guide_rag.guide_mcp import PLAYBOOK

    gd = load(NEWSIM_CATALOG)
    seen = []

    def choose(payload):
        seen.append(payload)
        return {"actionId": payload["legalActions"][0]["id"]}

    backend = create_decision_backend(backend="mcp", mcp_handler=choose)
    backend.configure(gd)
    meteorite = dict(kind="chess", id="chess_char_1_17_a")
    shop = dict(level=2, maxLevel=6, refreshPrice=1, upgradePrice=7,
                slots=[None, dict(meteorite, price=2), dict(meteorite, price=5), dict(meteorite, price=None)])
    me = dict(bandId="band_takecare", funds=4, lp=10, shop=shop,
              hand=[dict(meteorite, uid=1)], board=[dict(meteorite, uid=2)],
              temp=[dict(uid=3, id="chess_item_1_03_e_a", kind="item")])
    state = dict(match=dict(round=5), self=me)

    def turn(kind="prep"):
        backend.decide(state, kind, ctx=Ctx())
        return seen[-1]["brief"], {a["name"]: a["id"] for a in seen[-1]["legalActions"]}

    brief, actions = turn()
    assert "陨星" in brief and "持有2/3" in brief and "★" in brief and "清零" in brief
    assert actions["buy1"] == 5 and "#5 购买 2费 陨星" in brief
    assert brief.count("职业特性 攻击造成群体物理伤害") == 1
    assert brief.count("卫戍特质 <战斗中>") == 1 and "每回合至多叠加2层" in brief
    me["bonds"] = [dict(bondId="skillfulShip", count=2, tier=1, layers=4, active=True),
                   dict(bondId="swiftShip", count=1, tier=0, layers=None, active=False)]
    assert "迅捷 未激活 计数1 档位0 层数未知" in turn()[0]
    state["match"]["disabledBonds"] = ["swiftShip"]
    brief, _ = turn()
    assert "禁用盟约 迅捷" in brief and "迅捷 未激活" not in brief
    assert "【迅捷·禁用】【灵巧】层数+1" in brief
    assert "盟约[灵巧]" in brief and "灵巧 已激活 计数2 档位1 层数4 场上去重2人" in brief
    assert brief.count("<达到40层>生效范围变为") == 1
    assert not {"level", "buy2", "buy3", "sell10"} & actions.keys()
    assert "end" in PLAYBOOK and "ready" in PLAYBOOK and "guide_context" in PLAYBOOK
    me["bandId"] = "band_cannot"
    me["funds"] = 0
    shop.update(level=6, upgradePrice=0, refreshPrice=0)
    brief, actions = turn()
    assert "可留存" in brief and "清零" not in brief and "★" not in brief
    assert "refresh" in actions and "level" not in actions and "buy1" not in actions
    shop.update(level=5, refreshPrice=1)
    _, actions = turn()
    assert "refresh" not in actions and "level" in actions
    shop["rewardOffer"] = {"slots": [None, meteorite]}
    brief, actions = turn("reward")
    assert actions == {"reward1": ACT["REWARD"] + 1} and "领取 陨星" in brief
    me["hand"][0]["id"] = gd.golden_id_of(meteorite["id"])
    brief, _ = turn("reward")
    assert "★" not in brief and "金色陨星 ｜" in brief and "每回合至多叠加4层" in brief
    state["match"]["sp"] = {"cards": [None, {"name": "补给", "idx": 1}]}
    brief, actions = turn("card")
    assert actions == {"card1": ACT["CARD"] + 1} and "选牌 补给" in brief
    state["match"]["round"] += 1
    me.update(lp=3, nextEnemies=[dict(enemyKey="enemy_1043_zomsbr", count=5)] * 2)
    me["board"][0]["items"] = ["chess_item_3_14_e_a"]
    brief, _ = turn()
    assert "10 → 3（-7）" in brief and "宿主士兵×10" in brief
    assert "装备[伊比利亚骨刺刀" in brief and "攻680" in brief and "阻挡1 可对空" in brief


def main():
    check_brief()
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
