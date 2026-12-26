"""Identify the active commander and resolve equipment command choices."""

from pathlib import Path

from ..config import settings
from .read import clean, read_json
from .session import run as run_task


def identify_commander(tasker, *, navigate=False):
    """Read the HUD without input unless live play requests match info recovery."""
    override = {}
    if navigate:
        override["Command.Identify"] = {"timeout": 2500}
        override["Scene.RetryCloseMatchInfo"] = {"enabled": True}
    if settings("device").controller == "avd":
        # The locked HUD overlays a padlock and desaturates the portrait.
        override.update({node: {"threshold": 0.80} for node in tasker.resource.node_list
                         if node.startswith("Command.Hud.")})
    job = run_task(tasker, "Command.Identify", override)
    return job.last.removeprefix("Command.Hud.") if job.succeeded and job.last.startswith("Command.Hud.") else None


def click_command(tasker, band):
    """Bind the current portrait, keeping the bare click node disabled."""
    job = run_task(tasker, "Command.UseClick", {"Command.Click": {
        "enabled": True, "all_of": [f"Command.Hud.{band}", "Command.ClickReady"]}})
    if job.finished("Command.SkipClick"):
        return {"submitted": False, "reason": "command unavailable"}
    if not job.finished("Command.Click"):
        raise RuntimeError(f"指令点击未完成，末节点 {job.last}")
    return {"submitted": True}


def drag_command(tasker, slots, board, target, band):
    """BoardAccess folds the shop before binding the commander portrait."""
    if target["area"] == "hand":
        point = slots["hand"]["centersByView"]["drag"][target["idx"]]
    else:
        from .deploy import tile_point
        row, col = map(int, target["key"].split(","))
        point = tile_point(board, row, col)
    job = run_task(tasker, "Command.Use", {
        "Command.DragOperator": {"end": list(point)},
        "Command.OperatorSource": {"all_of": ["Scene.BoardVisible", f"Command.Hud.{band}"]}})
    if job.finished("Command.OperatorSource"):
        return {"submitted": False, "reason": "command unavailable"}
    if not job.finished("Command.DragOperator"):
        raise RuntimeError(f"指令拖动未完成，末节点 {job.last}")
    return {"submitted": True, "area": target["area"], "point": point}


def command_choice_names(catalog: Path) -> dict[str, str]:
    effects = read_json(catalog / "effects.json")
    bands = read_json(catalog / "bands.json")
    candidates = {}
    for band in bands.values():
        for skill in band.get("skills") or []:
            effect_id = skill["effectId"]
            for raw in (effects.get(effect_id, {}).get("name"), (skill.get("desc") or "").partition("\n")[0]):
                label = clean(raw or "").strip("【】[]")
                if label:
                    candidates.setdefault(label, {})[effect_id] = skill.get("type")
    ordered = sorted(((label, *next(iter(ids.items()))) for label, ids in candidates.items() if len(ids) == 1),
                     key=lambda row: (row[2] != "PASSIVE", row[0]))
    return {label: effect_id for label, effect_id, _ in ordered}
