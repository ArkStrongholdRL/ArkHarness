"""Render worker decisions for the launcher without changing the saved event stream."""

import json
from collections import Counter


FAILURES = (ValueError, TypeError, LookupError, AttributeError, OSError, RecursionError)


def decision_row(line):
    if not line.lstrip().startswith("{"):
        return None
    try:
        row = json.loads(line)
    except FAILURES:
        return None
    return row if isinstance(row, dict) and isinstance(row.get("decision"), str) else None


def display_line(line, *, dev, prefix=True):
    row = None if dev else decision_row(line)
    if row is None:
        return line
    try:
        message = describe(row)
        if message and row.get("round") and prefix:
            return f"第 {row['round']} 回合 · {message}"
        return message
    except FAILURES:
        # Unexpected worker payloads must never interrupt stdout draining.
        return line


def status_update(line):
    """Fields for the launcher's live status bar, or None when the line carries none."""
    row = decision_row(line)
    if row is None:
        return None
    try:
        update = {}
        decision, action = row["decision"], row.get("action")
        r = row.get("result") if isinstance(row.get("result"), dict) else {}
        if decision == "match start":
            band = name("bands", (action or {}).get("band"))
            bond = name("bonds", (action or {}).get("priorityBond"))
            update.update(round=None, funds=None, enemies=None, band=band, bond=bond)
        if type(row.get("round")) is int:
            update["round"] = row["round"]
        funds = r.get("fundsAfter", (r.get("after") or {}).get("funds"))
        if type(funds) is int:
            update["funds"] = funds
        if decision == "enemy preview":
            update["enemies"] = enemy_summary(r) or "未知"
        return update or None
    except FAILURES:
        return None


def name(table, key):
    from harness.catalog import NEWSIM_CATALOG, load

    return load(NEWSIM_CATALOG).raw[table].get(key, {}).get("name")


def funds(result):
    before = result.get("fundsBefore", result.get("before", {}).get("funds"))
    after = result.get("fundsAfter", result.get("after", {}).get("funds"))
    if before is None or after is None or before == after:
        return ""
    return f" · 资金 {before} → {after}"


def purchase(receipt):
    table = "items" if receipt.get("kind") == "item" else "chess"
    return receipt.get("name") or name(table, receipt.get("id")) or f"第 {receipt['screenSlot']} 格"


def enemy_summary(r):
    counts = Counter()
    for key, count in r.get("enemyCounts") or []:
        counts[name("enemies", key) or "未知敌人"] += count
    enemies = "、".join(f"{enemy} ×{n}" for enemy, n in counts.items())
    return enemies or "、".join(name("enemies", key) or "未知敌人" for key in r.get("kinds") or [])


def describe(row):
    decision = row["decision"]
    action = row.get("action")
    result = row.get("result")
    r = result if isinstance(result, dict) else {}
    error = row.get("error") or r.get("error")
    if error:
        label = {"stop": "运行停止", "retry": "正在重试"}.get(decision, "运行异常")
        return f"{label} · {error}"
    if decision == "match start":
        band = name("bands", action.get("band"))
        bond = name("bonds", action.get("priorityBond"))
        message = f"对局开始 · 指挥官 {band}" if band else "对局开始"
        return message + (f" · 主盟约 {bond}" if bond else "")
    if decision == "match end":
        label = "对局中断" if r.get("outcome") == "interrupted" else "对局结束"
        return f"{label} · 通过 {r['passedRounds']} 回合" if "passedRounds" in r else label
    if decision == "commander":
        return f"选择指挥官 {action}"
    if decision == "enemy preview":
        enemies = enemy_summary(r)
        label = "敌情预估" if r.get("approx") or r.get("partial") else "敌情"
        return f"{label} · {enemies}" if enemies else "敌情未知"
    if decision == "prep":
        op = action.rstrip("0123456789")
        if op == "buy":
            if r.get("submitted"):
                return f"已提交购买 {purchase(r)}"
            merge = " · 触发合成" if r.get("merge") else ""
            return f"购买 {purchase(r)}{funds(r)}{merge}"
        if op == "sell":
            return f"出售 {r.get('name') or '干员'}{funds(r)}"
        if op == "refresh":
            return "刷新商店" + funds(r)
        if op == "level":
            return f"商店升至 {r['after']['level']} 级{funds(r)}"
        if op == "freeze":
            return "冻结商店" if r["after"]["frozen"] else "解冻商店"
        if op in ("g.move", "move"):
            facing = {"RIGHT": "右", "LEFT": "左", "UP": "上", "DOWN": "下"}.get(r.get("facing"))
            direction = f"，朝{facing}" if facing else ""
            return f"部署 {r.get('name') or '干员'} 至 ({r['row']}, {r['col']}){direction}"
        if op == "g.destroy":
            return "销毁装备 · " + "、".join(item["receipt"]["name"] for item in result)
        if op == "g.equip":
            return f"使用装备 {r.get('name') or ''} · {r.get('operatorName') or '选择目标'}"
        if op in ("end", "upper_equip"):
            return None
        return f"准备阶段 · {action}"
    if decision in ("recruitment reward", "pager reward"):
        return f"招募奖励 · {purchase(r['receipt'])}"
    if decision == "board merge":
        names = "、".join(name("chess", key) or "干员" for key in r["ids"])
        return f"场上合成 · {names}" + (f" · 位置 ({r['tile']})" if r.get("tile") else "")
    if decision in ("card", "supply draft", "tactic draft"):
        card = r["card"]
        if card.get("kind") == "bounty":
            return "选择悬赏 · " + (name("enemies", card.get("enemyKey")) or "未知敌人")
        label = {"supply draft": "选择补给", "tactic draft": "选择战术"}.get(decision, "选择卡牌")
        return f"{label} · " + (card.get("name") or f"第 {r['slot'] + 1} 项")
    if decision == "target":
        return "使用装备 · " + (r.get("operatorName") or "选择目标")
    if decision == "starting battle" and (check := row.get("fieldCheck")):
        if reason := check.get("skipped"):
            reason = {"unknown stage": "地图未知", "boss round": "首领回合", "shop open": "商店展开",
                      "field model unavailable": "棋盘模型不可用"}.get(reason, reason)
            return f"开始战斗 · 跳过棋盘检查（{reason}）"
        return (f"开始战斗 · 棋盘检查 {check['tiles']} 格，{check['unsure']} 格不确定，"
                f"{check['diffs']} 处差异，耗时 {check['ms']} ms")
    if decision == "holdings refresh":
        return f"更新持有信息 · 耗时 {r['scanMs'] / 1000:.1f} 秒"
    if decision in {"deployment", "prep start", "boss replay input", "boss timing", "submit equipment task"}:
        return None
    return {
        "normal layout": "规划布阵",
        "leader layout": "规划首领战布阵",
        "starting battle": "开始战斗",
        "waiting for battle result": "等待战斗结果",
        "stop": "运行停止",
        "shop observation warning": "部分商店信息未能识别",
        "ready unverified": "尚未确认就绪状态",
        "prep cutoff": "准备时间即将结束",
        "make room": "腾出空位",
        "Doctor Projection": "使用博士投影",
        "Mimicry Material recruit": "拟态材料招募",
        "calibration": "校准中",
        "layout recovery kept tracked positions": "沿用已记录的站位",
        "layout step recovery": "恢复布阵步骤",
        "layout superseded": "已更新布阵方案",
        "layout recovery skipped": "跳过布阵恢复",
        "deployment count recovery": "恢复部署数量记录",
        "end recovery": "恢复回合结束流程",
        "layout recovery fallback": "采用备用布阵方案",
        "equipment reward already closed": "装备奖励界面已关闭",
        "resume ledger repair": "修复存档中的持有记录",
        "boss recording started": "开始记录首领战",
        "boss recording saved": "已保存首领战记录",
    }.get(decision, decision)
