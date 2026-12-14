"""Compact, catalog-backed display for MCP clients. IDs always come from this decision."""
from collections import Counter

PROFESSIONS = {
    "SNIPER": "狙击", "CASTER": "术师", "TANK": "重装", "PIONEER": "先锋",
    "WARRIOR": "近卫", "MEDIC": "医疗", "SUPPORT": "辅助", "SPECIAL": "特种",
}


def _bond_line(gd, key, progress=None):
    bond = gd.bond(key) or {}
    fields = [bond.get("name") or key]
    if progress:
        fields.append({True: "已激活", False: "未激活"}.get(progress.get("active"), "激活状态未知"))
        for field, label in (("count", "计数"), ("tier", "档位"), ("layers", "层数")):
            value = progress.get(field)
            fields.append(label + (str(value) if value is not None else "未知"))
    thresholds = bond.get("thresholds") or [bond.get("activeCount")]
    rule = {"BOARD_AND_DECK": "场上及手牌去重", "BOARD_ALL_CHESS": "场上全部精锐"}.get(
        bond.get("countMode"), "场上去重")
    if bond.get("thresholdTemplate") == "count_threshold_downward":
        rule = "场上仅限"
    if thresholds[0] is not None:
        fields.append(rule + "/".join(map(str, thresholds)) + "人")
    fields.append(" ".join((bond.get("desc") or "").splitlines()))
    return " ".join(fields).strip()


def _traits(gd, chess, disabled_names):
    parts = []
    trait = (chess.get("trait") or {}).get("desc")
    if trait:
        parts.append("职业特性 " + trait)
    for key in chess.get("garrisonIds") or ():
        desc = (gd.garrison(key) or {}).get("desc")
        if desc:
            for name in disabled_names:
                desc = desc.replace(f"【{name}】", f"【{name}·禁用】")
            parts.append("卫戍特质 " + desc)
    return " ｜ ".join(parts)


def _combat(chess):
    stats = chess.get("stats") or {}
    parts = [label + str(stats[k]) for k, label in (
        ("maxHp", "血"), ("atk", "攻"), ("def", "防"), ("res", "抗"), ("blockCnt", "阻挡"),
    ) if stats.get(k) is not None]
    if chess.get("canHitFly") is not None:
        parts.append("可对空" if chess["canHitFly"] else "不对空")
    return " ".join(parts)


def decision_brief(state, gd, legal, previous_lp=None):
    me, match = state["self"], state["match"]
    shop = me.get("shop") or {}
    band_id = me.get("bandId")
    band = gd.band(band_id) or {}
    economy = gd.raw.get("config", {}).get("economy", {})
    disabled = gd.mode_inactive_bonds.union(match.get("disabledBonds") or ())
    progress = {b["bondId"]: b for b in me.get("bonds") or ()
                if b and b.get("bondId") and b["bondId"] not in disabled}
    relevant = dict.fromkeys(progress)
    operators = {}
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
            operators[key] = name
            bonds = [b for b in chess.get("bonds") or () if b not in disabled]
            relevant.update(dict.fromkeys(bonds))
            if bonds:
                tags.append("盟约[" + "、".join(map(bond_name, bonds)) + "]")
            for item_id in piece.get("items") or ():
                gear = gd.item(item_id) or {}
                tags.append(f"装备[{gear.get('name') or item_id} {gear.get('desc') or ''}]")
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
    if previous_lp is not None and me.get("lp") is not None:
        lines.append(f"较上回合准备阶段生命变化 {previous_lp} → {me['lp']}（{me['lp'] - previous_lp:+}）")
    if "deployTiles" in me:
        lines.append("可部署格（行,列） " + (" | ".join(me["deployTiles"]) or "无"))
    if band:
        ability = " ".join((band.get("desc") or "").splitlines())
        lines.append(f"指挥官 {band['name']} {ability}")
    enemies = Counter()
    for enemy in me.get("nextEnemies") or []:
        if not enemy:
            continue
        key = enemy.get("enemyKey")
        name = (gd.enemy(key) or {}).get("name") or key or "未知"
        tags = "".join(label for k, label in (("fly", "空中"), ("elite", "精英"), ("boss", "首领")) if enemy.get(k))
        enemies[name + tags] += enemy.get("count") or 0
    if enemies:
        lines.append("敌情合计 " + "、".join(f"{name}×{n or '?'}" for name, n in enemies.items()))
    choice = match.get("bondChoice") or {}
    picked, groups = choice.get("picked"), choice.get("groups") or []
    if isinstance(picked, int) and 0 <= picked < len(groups):
        lines.append("已选主盟约组（选中不等于激活） " + "、".join(map(bond_name, groups[picked])))
    disabled_names = sorted(map(bond_name, disabled))
    if disabled_names:
        lines.append("禁用盟约 " + "、".join(disabled_names))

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
    if operators:
        lines.append("干员基础面板（未计装备和盟约）")
    for key, name in operators.items():
        chess = gd.chess(key)
        detail = " ｜ ".join(filter(None, (_combat(chess), _traits(gd, chess, disabled_names))))
        if detail:
            lines.append(f"{name} ｜ {detail}")
    if relevant:
        lines.append("相关盟约（无计数记录时仅列规则）")
        lines.extend(_bond_line(gd, key, progress.get(key)) for key in relevant)
    return "\n".join(lines)


def opening_brief(state, gd, legal):
    match = state["match"]
    choice = match["bondChoice"]
    boss = (gd.boss(match.get("bossId")) or {}).get("name") or match.get("bossId") or "未知"

    def names(keys):
        return "、".join((gd.bond(k) or {}).get("name", k) for k in keys) or "无"

    lines = [f"R0 单人开局 ｜ 首领 {boss}", "禁用盟约 " + names(match["disabledBonds"])]
    relevant = {}
    if choice["picked"] is not None:
        group = choice["groups"][choice["picked"]]
        lines.append("已选组 " + names(group))
        relevant.update(dict.fromkeys(group))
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
            relevant.update(dict.fromkeys(op["bonds"]))
    for entry in legal:
        cmd = entry["command"]
        label = f"#{entry['id']} "
        if phase == "bondGroup":
            group = choice["groups"][cmd["group"]]
            lines.append(label + names(group))
            lines.extend("  " + _bond_line(gd, key) for key in group)
        elif phase == "commander":
            band = gd.band(cmd["bandId"])
            lines.append(label + f"{band['name']} 生命{gd.start_lp(cmd['bandId'])} " + " ".join((band.get("desc") or "").splitlines()))
        else:
            lines.append(label + ("、".join(cmd["picks"]) or "保留当前选择"))
    lines.extend(_bond_line(gd, key) for key in relevant)
    return "\n".join(lines)
