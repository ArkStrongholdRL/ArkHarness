"""One ark-play-core step per ArkHarness decision. The launcher owns final validation."""
from harness.core.actions import TEMP


def action_for(payload, item):
    cmd = item["command"]
    name = cmd.get("name")
    if name == "bondGroup":
        return dict(type="bondGroup", idx=cmd["group"], setupRevision=0)
    if name == "commander":
        return dict(type="band", bandId=cmd["bandId"])
    if name == "card":
        card = payload["state"]["match"]["sp"]["cards"][cmd["slot"]]
        if type(card.get("idx")) is int:
            return dict(type="choice", idx=card["idx"])
    if name == "reward":
        return dict(type="reward", idx=cmd["slot"])
    if name == "buy":
        return dict(type="buy", slot=cmd["slot"])
    if name == "sell":
        return dict(type="sell", uid=cmd["uid"])
    if name in ("refresh", "freeze", "level"):
        return dict(type="levelUp" if name == "level" else name)
    # Squad picks use names, and automatic layout has no native intent.
    return {"type": "select", "actionId": item["id"]}


def view(payload, revision):
    legal = [{**item, "action": action_for(payload, item)} for item in payload["legalActions"]]
    return dict(revision=revision, screen=payload["screen"], round=payload["round"],
                state=payload["state"], legalActions=legal, selectedUid=payload.get("selectedUid"),
                manualLayout=payload["screen"] == "prep" and payload.get("only") is None)


def resolve(payload, steps):
    if not isinstance(steps, list) or len(steps) != 1 or not isinstance(steps[0], dict):
        raise ValueError("每次局面只接受一个操作")
    action = steps[0].get("action")
    if not isinstance(action, dict):
        raise ValueError("缺少 action")
    if action.get("type") == "bondGroup":
        # The real client has no room reroll. Only its initial setup is addressable.
        action = {"setupRevision": 0, **action}
    for item in payload["legalActions"]:
        expected = action_for(payload, item)
        if expected == action and all(type(action[k]) is type(v) for k, v in expected.items()):
            return "choose_action", {"actionId": item["id"]}
    if payload["screen"] != "prep" or payload.get("only") is not None:
        raise ValueError("当前阶段不可执行该动作")
    args = action.copy()
    name = args.pop("type", None)
    if name == "ready" and (not args or set(args) == {"ready"} and args["ready"] is True):
        return "ready", {}
    own = payload["state"]["self"]
    rack = {p["uid"] for p in (own.get("temp") or [])[:TEMP] if p and p.get("kind") == "item"}
    if (name == "move" and set(args) <= {"uid", "to", "dir"}
            and type(args.get("uid")) is int and isinstance(args.get("to"), dict)):
        to = args["to"]
        if to.get("area") == "board":
            tiles = own.get("deployTiles") or {}
            if f"{to.get('row')},{to.get('col')}" not in tiles:
                raise ValueError("目标不可部署")
            args.setdefault("dir", "RIGHT")
        elif to.get("area") != "hand":
            raise ValueError("只能移动到棋盘或手牌")
        return "move", args
    if (name == "equip" and set(args) <= {"itemUid", "targetUid", "replaceUid", "replaceSlot"}
            and all(type(args.get(k)) is int for k in ("itemUid", "targetUid"))):
        if args.pop("replaceUid", None) is not None:
            raise ValueError("真机已穿戴装备没有公开 UID，请按 replaceSlot 指定槽位")
        target = next((p for area in ("hand", "board") for p in own.get(area) or []
                       if p and p["uid"] == args["targetUid"] and p["kind"] == "chess"), None)
        if args["itemUid"] not in rack or not target:
            raise ValueError("请选择可见装备栏物品和手牌或战场干员")
        if "replaceSlot" in args:
            slot, items = args["replaceSlot"], target.get("items") or []
            if type(slot) is not int or not 0 <= slot < len(items) or items.count(items[slot]) != 1:
                raise ValueError("替换槽位不存在或无法区分同名装备")
        return "equip", args
    if name == "destroy" and set(args) == {"uid"} and type(args["uid"]) is int and args["uid"] in rack:
        return "destroy", args
    raise ValueError("动作不支持或不在当前合法列表中")
