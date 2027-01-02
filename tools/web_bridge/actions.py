"""Translate one room intent against the current, local MCP decision."""
from harness.adapters.mcp.backend import decode
from harness.core.actions import HAND, TEMP, owned
from harness.core.execution import equipment_execution


def frame(payload, revision):
    state = payload["state"]
    return dict(t="harness.frame", revision=revision, screen=payload["screen"], round=payload["round"],
                state={key: state[key] for key in ("config", "match", "self")},
                legalActions=payload["legalActions"], selectedUid=payload.get("selectedUid"),
                manualLayout=payload["screen"] == "prep" and payload.get("only") is None,
                makeRoom=bool(payload.get("ctx", {}).get("makeRoom")))


def move(own, args):
    uid, to = args.get("uid"), args.get("to")
    if type(uid) is not int or not isinstance(to, dict) or args.keys() - {"uid", "to", "dir"}:
        raise ValueError("移动参数无效")
    hand = (own.get("hand") or [])[:HAND]
    board = own.get("board") or []
    if not any(p and p["uid"] == uid for p in hand + board):
        raise ValueError("请选择手牌或场上单位")
    if to.get("area") == "hand":
        idx = to.get("idx")
        if not any(p and p["uid"] == uid for p in board):
            raise ValueError("真机不支持手牌之间移动")
        if set(to) != {"area", "idx"} or type(idx) is not int or not 0 <= idx < HAND:
            raise ValueError("手牌槽位无效")
        return "move", dict(uid=uid, to=to)
    row, col = to.get("row"), to.get("col")
    if (to.get("area") != "board" or set(to) != {"area", "row", "col"}
            or type(row) is not int or type(col) is not int
            or f"{row},{col}" not in (own.get("deployTiles") or {})):
        raise ValueError("目标不可部署")
    if args.get("dir") not in ("RIGHT", "LEFT", "UP", "DOWN"):
        raise ValueError("请指定部署方向")
    return "move", args


def equip(gd, own, rack, args):
    if (args.keys() - {"itemUid", "targetUid", "replaceSlot"}
            or any(type(args.get(k)) is not int for k in ("itemUid", "targetUid"))):
        raise ValueError("装备参数无效")
    source = rack.get(args["itemUid"])
    target = next((p for area in ("hand", "board") for p in own.get(area) or []
                   if p and p["uid"] == args["targetUid"] and p["kind"] == "chess"), None)
    if not source or not target:
        raise ValueError("请选择可见装备栏物品和手牌或战场干员")
    execution = equipment_execution(gd.item(source["id"]) or {})
    if not execution.supported:
        raise ValueError("无法确认装备效果")
    items = target.get("items") or []
    if not execution.consumes and len(items) >= gd.equip_slots(target["id"]):
        slot = args.get("replaceSlot")
        if type(slot) is not int or not 0 <= slot < len(items):
            raise ValueError("装备已满，请明确选择要替换的槽位")
        names = [(gd.item(i["id"] if isinstance(i, dict) else i) or {}).get("name") for i in items]
        if not all(names) or names.count(names[slot]) != 1:
            raise ValueError("无法区分要替换的装备")
    elif "replaceSlot" in args:
        raise ValueError("本次装备无需替换")
    return "equip", args


def resolve(snapshot, action, gd):
    """Run the same validation as the launcher before spending the current revision."""
    name, args = _translate(snapshot, action, gd)
    command = args if name == "choose_action" else {"command": {"name": name, **args}}
    decode(command, snapshot["legalActions"], snapshot["state"]["self"],
           snapshot["manualLayout"], snapshot["makeRoom"], gd=gd)
    return name, args


def _translate(snapshot, action, gd):
    if not isinstance(action, dict):
        raise ValueError("缺少操作")
    args = action.copy()
    kind = args.pop("type", None)
    if kind == "select" and set(args) == {"actionId"} and type(args["actionId"]) is int:
        for item in snapshot["legalActions"]:
            if item["id"] == args["actionId"] and (not snapshot["makeRoom"] or item["command"]["name"] == "sell"):
                return "choose_action", args
        raise ValueError("当前局面没有该选项")
    if not snapshot["manualLayout"] or (snapshot["makeRoom"] and kind != "move"):
        raise ValueError("当前阶段不可执行该操作")
    own = snapshot["state"]["self"]
    # MCP addresses only the pieces in its current action space.
    visible = {p["uid"] for p in owned(own) if p}
    for key in ("uid", "targetUid", "itemUid"):
        if key in args and (type(args[key]) is not int or args[key] not in visible):
            raise ValueError("当前决策无法操作该单位")
    if kind == "ready" and not args:
        return "ready", {}
    if kind == "move":
        return move(own, args)
    rack = {p["uid"]: p for p in (own.get("temp") or [])[:TEMP] if p and p.get("kind") == "item"}
    if kind == "destroy" and set(args) == {"uid"} and args["uid"] in rack:
        return "destroy", args
    if kind == "equip":
        return equip(gd, own, rack, args)
    raise ValueError("不支持该操作")
