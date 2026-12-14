"""Compact, catalog-backed display for MCP clients. IDs always come from this decision."""
from collections import Counter

PROFESSIONS = {
    "SNIPER": "狙击", "CASTER": "术师", "TANK": "重装", "PIONEER": "先锋",
    "WARRIOR": "近卫", "MEDIC": "医疗", "SUPPORT": "辅助", "SPECIAL": "特种",
}


def decision_brief(state, gd, legal):
    me, match = state["self"], state["match"]
    shop = me.get("shop") or {}
    band_id = me.get("bandId")
    band = gd.band(band_id) or {}
    economy = gd.raw.get("config", {}).get("economy", {})
    disabled = set(match.get("disabledBonds") or ())
    counts = Counter()
    lines = []
    actions = {a["name"]: a["id"] for a in legal}
    sales = {a["command"]["uid"]: a["id"] for a in legal if a["command"]["name"] == "sell"}

    def bond_name(key):
        return (gd.bond(key) or {}).get("name") or key

    def describe(piece):
        key = piece.get("id")
        chess = gd.chess(key)
        item = gd.item(key)
        info = chess or item or {}
        name = ("金色" if info.get("isGolden") else "") + (info.get("name") or key or "未知")
        if chess:
            tags = [PROFESSIONS.get(chess.get("profession")), chess.get("subProfessionName")]
            tags.extend(bond_name(b) for b in chess.get("bonds") or [] if b not in disabled)
            return " ".join(filter(None, [name, *tags]))
        if item:
            return f"{name} {(item.get('desc') or '')[:80]}".strip()
        return name

    funds = me.get("funds")
    balance = f"资金{funds}" if funds is not None else "资金未知"
    if band_id in (economy.get("leftoverFundsKeptByBands") or []):
        balance += "（可留存）"
    elif band_id and economy.get("leftoverFundsLost"):
        balance += "（回合结束清零）"
    lines.append(f"R{match['round']} 生命{me.get('lp', '?')} {balance} 商店Lv.{shop.get('level', '?')} "
                 f"部署{me.get('deployCount', '?')}/{me.get('deployCap', '?')}")
    if "deployTiles" in me:
        lines.append("可部署格（行,列） " + (" | ".join(me["deployTiles"]) or "无"))
    if band:
        ability = " ".join((band.get("desc") or "").splitlines())
        lines.append(f"指挥官 {band['name']} {ability}")
    enemies = []
    for enemy in me.get("nextEnemies") or []:
        if not enemy:
            continue
        key = enemy.get("enemyKey")
        name = (gd.enemy(key) or {}).get("name") or key or "未知"
        tags = "".join(label for k, label in (("fly", "空中"), ("elite", "精英"), ("boss", "首领")) if enemy.get(k))
        enemies.append(f"{name}×{enemy.get('count', '?')}{tags}")
    if enemies:
        lines.append("敌情 " + "、".join(enemies))
    active = [bond_name(b["bondId"]) for b in me.get("bonds") or [] if b and b.get("active") and b.get("bondId")]
    if active:
        lines.append("已激活 " + "、".join(active))

    for area, title in (("board", "场上"), ("hand", "手牌"), ("temp", "整备区")):
        roster = []
        for piece in me.get(area) or []:
            if not piece:
                continue
            key, uid = piece.get("id"), piece.get("uid")
            if gd.chess(key) and not gd.is_golden(key):
                counts[gd.base_id_of(key)] += 1
            sale = f" 售出#{sales[uid]}" if uid in sales else ""
            roster.append(f"{describe(piece)} uid={uid}{sale}")
        if roster:
            lines.append(title + " " + "；".join(roster))

    if "freeze" in actions:
        expensive = [f"{describe(offer)} {offer['price']}费" for offer in shop.get("slots") or []
                     if offer and not offer.get("sold") and offer.get("id") and type(offer.get("price")) is int
                     and funds is not None and offer["price"] > funds]
        if expensive:
            lines.append("暂时买不起 " + "；".join(expensive))
    lines.append("以下 #数字 为 actionId")
    cards = (match.get("sp") or {}).get("cards") or []
    rewards = (shop.get("rewardOffer") or {}).get("slots") or []
    for action in legal:
        cmd = action["command"]
        slot = cmd.get("slot")
        if cmd["name"] == "card":
            card = cards[slot]
            enemy = gd.enemy(card.get("enemyKey")) or {}
            title = card.get("name") or enemy.get("name") or card.get("id")
            detail = card.get("desc") or ""
            if card.get("kind") == "bounty" and card.get("payout") == "kill":
                detail = f"悬赏 ×{card.get('count', 1)} 持续{card.get('rounds', '?')}回合 击杀奖励{card.get('coin', '?')}资金"
            lines.append(f"#{action['id']} 选牌 {title} {detail}".strip())
        elif cmd["name"] in ("buy", "reward"):
            reward = cmd["name"] == "reward"
            offer = (rewards if reward else shop["slots"])[slot]
            verb = "领取" if reward else f"购买 {offer['price']}费"
            line = f"#{action['id']} {verb} {describe(offer)}"
            key = offer.get("id")
            if gd.chess(key) and not gd.is_golden(key) and gd.golden_id_of(key):
                need, have = gd.merge_count(key), counts[gd.base_id_of(key)]
                if need > 1:
                    line += f" 持有{have}/{need}"
                    if have + 1 >= need:
                        line += " ★拿到即可合金"
            lines.append(line)
    other = []
    for name, label in (("level", f"升级{shop.get('upgradePrice')}费"),
                        ("refresh", f"刷新{shop.get('refreshPrice')}费"),
                        ("freeze", "解冻" if shop.get("frozen") else "冻结"),
                        ("end", "自动布阵并开战")):
        if name in actions:
            other.append(f"#{actions[name]} {label}")
    if other:
        lines.append(" ｜ ".join(other))
    return "\n".join(lines)


def opening_brief(state, gd, legal):
    match = state["match"]
    choice = match["bondChoice"]
    boss = (gd.boss(match.get("bossId")) or {}).get("name") or match.get("bossId") or "未知"

    def names(keys):
        return "、".join((gd.bond(k) or {}).get("name", k) for k in keys) or "无"

    lines = [f"R0 单人开局 ｜ 首领 {boss}", "禁用盟约 " + names(match["disabledBonds"])]
    if choice["picked"] is not None:
        lines.append("已选组 " + names(choice["groups"][choice["picked"]]))
    if match.get("priorityBond"):
        lines.append("指定盟约 " + names([match["priorityBond"]]))
    if state["self"].get("bandId"):
        lines.append("指挥官 " + gd.band(state["self"]["bandId"])["name"])
    phase = legal[0]["command"]["name"]
    if phase == "bondGroup":
        lines.append("选一组保留，另一组禁用。组内盟约仍需上阵满足条件才能激活。")
    elif phase == "commander":
        lines.append("选择一名可执行的被动指挥官。")
    else:
        lines.append("自选编队决定商店候选，最多两名。选择一个完整组合。")
        for op in state["self"]["squadCandidates"]:
            lines.append(f"{op['name']} {PROFESSIONS.get(op.get('profession'), '')} {names(op['bonds'])}")
    for entry in legal:
        cmd = entry["command"]
        label = f"#{entry['id']} "
        if phase == "bondGroup":
            group = choice["groups"][cmd["group"]]
            lines.append(label + names(group))
            for key in group:
                bond = gd.bond(key) or {}
                desc = (bond.get("desc") or "").splitlines()
                if desc:
                    lines.append(f"  {bond['name']}（{bond.get('activeCount', '?')}人）{desc[0]}")
        elif phase == "commander":
            band = gd.band(cmd["bandId"])
            lines.append(label + f"{band['name']} 生命{gd.start_lp(cmd['bandId'])} " + " ".join((band.get("desc") or "").splitlines()))
        else:
            lines.append(label + ("、".join(cmd["picks"]) or "保留当前选择"))
    return "\n".join(lines)
