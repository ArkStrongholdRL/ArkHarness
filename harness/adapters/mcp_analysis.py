"""Read-only native MCP tools. Each evaluation gets a fresh shadow match."""

from ..catalog import load
from . import alpha_layout
from .mcp_brief import _bond_line, _traits


TABLES = {
    "inspect_operator": ("chess", "干员的基础属性、攻击范围、技能、天赋、卫戍特质及精锐版本"),
    "inspect_bond": ("bonds", "盟约的计数规则、效果和成员"),
    "inspect_enemy": ("enemies", "敌人的基础属性、能力和机制"),
    "inspect_item": ("items", "装备的效果、限制和进阶信息"),
}
ANALYSIS_TOOLS = [
    dict(name=name, description="按中文全名或目录 ID 查询" + label,
         inputSchema=dict(type="object", required=["query"], additionalProperties=False,
                          properties={"query": dict(type="string", minLength=1)}))
    for name, (_, label) in TABLES.items()
]
ANALYSIS_TOOLS.append(dict(
    name="evaluate_lineup",
    description="普通回合 prep 只读推演。自动包含当前阵容。plans 为最多三组买卖 actionId 数组，按顺序执行后自动补满空位、装上被动装备并布阵，不换下在场干员。省略 plans 仅评估现状。",
    inputSchema=dict(type="object", required=["decisionId"], additionalProperties=False, properties={
        "decisionId": dict(type="string"),
        "plans": dict(type="array", maxItems=3, items=dict(type="array", minItems=1, maxItems=6,
                      uniqueItems=True, items=dict(type="integer"))),
    })))


def _fields(record, keys):
    return {k: record[k] for k in keys.split() if record.get(k) is not None}


def _describe(gd, table, key, rec):
    result = dict(id=key, **_fields(rec, "name desc isGolden price sellPrice tier"))
    if table == "chess":
        result.update(_fields(rec, "stats rangeGrid canHitFly dmgType position subProfessionName"))
        result.update(bonds=[(gd.bond(b) or {}).get("name", b) for b in rec.get("bonds") or ()],
                      traits=_traits(gd, rec, ()),
                      skill=_fields(rec.get("skill") or {}, "name desc level initSp spCost spType duration rangeGrid"),
                      talents=[_fields(t, "name desc") for t in rec.get("talents") or () if t])
    elif table == "bonds":
        result.pop("desc", None)
        result.update(rule=_bond_line(gd, key),
                      members=[(gd.chess(k) or {}).get("name", k) for k in rec.get("visibleMembers") or ()])
    elif table == "enemies":
        result.update(_fields(rec, "rank level stats isFlyEnemy tags"))
        result["abilities"] = [a["text"] for a in rec.get("abilities") or () if a.get("text")]
    else:
        result.update(_fields(rec, "requiresBondId giveBondId duration mergeable upgradeNum upgradeChessId"))
    return result


def inspect_catalog(name, query):
    if not isinstance(query, str) or not query.strip():
        raise ValueError("请提供中文全名或目录 ID。")
    gd = load()
    table = TABLES[name][0]
    entries = gd.raw[table]
    query = query.strip()
    keys = [query] if query in entries else [
        k for k, row in entries.items() if row.get("name") == query
        or (row.get("isGolden") and "金色" + (row.get("name") or "") == query)]
    if not keys:
        raise ValueError("目录中没有匹配项，请尝试 state 中的 ID。")
    if table == "chess" and query in entries:
        golden = gd.golden_id_of(query)
        if golden in entries and golden != query:
            keys.append(golden)
    if len(keys) > 6:
        return {"message": "同名记录较多，请指定 ID。", "ids": keys}
    return {"basis": "目录基础值，未计局内增益及规程倍率",
            "records": [_describe(gd, table, k, entries[k]) for k in keys]}


def evaluate(pending, plans):
    state = pending["state"]
    if pending["screen"] != "prep" or pending.get("only") is not None or not state["self"].get("nextEnemies"):
        raise ValueError("仅支持已有敌情的普通准备阶段。")
    if pending["round"] in [state["config"].get(k) for k in ("bossRound", "hiddenRound")]:
        raise ValueError("首领回合暂不支持推演。")
    actions = {a["id"]: a["command"] for a in pending["legalActions"]
               if a["command"]["name"] in ("buy", "sell")}
    if not isinstance(plans, list) or len(plans) > 3:
        raise ValueError("最多比较三个方案。")
    for ids in plans:
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 6
                or any(type(i) is not int or i not in actions for i in ids) or len(set(ids)) != len(ids)):
            raise ValueError("每组请提供 1–6 个本次可用且不重复的买卖 actionId。")
    gd = load()
    results = []
    lp = state["self"]["lp"]
    for ids in [[], *plans]:
        try:
            row = alpha_layout.evaluate(state, [actions[j] for j in ids])
        except RuntimeError as exc:
            results.append(dict(actionIds=ids, error=str(exc)))
            continue
        summary = dict(actionIds=ids, loss=row["loss"], remainingLp=lp - row["loss"], defeated=row["loss"] >= lp,
                       leaks=row["leaks"], funds=row["funds"])
        if row["offers"]:
            summary["warning"] = "未计入待选招募奖励"
        summary["board"] = [
            dict(name=("金色" if gd.is_golden(key) else "") + (gd.chess(key) or {}).get("name", key),
                 items=[(gd.item(k) or {}).get("name", k) for k in items])
            for _, key, _, _, items in row["board"]]
        results.append(summary)
    return {"results": results,
            "basis": "首项为不买卖。单次快速自动布阵，非最终站位。loss 为预测扣血，受剩余生命限制。未知层数、随机奖励和敌情还原可能影响结果。"}
